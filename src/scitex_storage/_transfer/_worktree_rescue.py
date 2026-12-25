"""Find the ignored files ``git worktree remove`` would delete, and rescue some.

``git worktree remove`` (without ``--force``) refuses a worktree with tracked
changes or untracked files, but deletes IGNORED files without a word. Notes,
logs and scratch results kept under an ignored directory vanish with it.

So before a removal the ignored paths are enumerated, matched against a rescue
list, and the matching ones are copied out. git reports a wholly ignored
directory as one bare entry (``GITIGNORED/``), so a pattern is matched against
that entry AND every path beneath it. Symlinks are copied as symlinks, never
followed: a dangling link is a file to keep, not an error, and following links
could copy whole trees from outside the worktree.

The same walk finds any ``.git`` inside an ignored directory: a nested
repository or worktree there would be deleted silently, so it blocks removal.
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from ._content_verify import digest_file

DEFAULT_RESCUE: tuple[str, ...] = ("GITIGNORED/**",)

#: Directories a tool rebuilds by itself. Anything else that git ignores may be
#: the only copy (release archives, videos, results) and counts as data. Build
#: outputs (``build/``, ``dist/``) are data here: releases are kept there too.
CACHE_DIRS = frozenset(
    {
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".ipynb_checkpoints",
        ".tox",
        ".nox",
        ".venv",
        "node_modules",
    }
)
CACHE_FILES = ("*.pyc", ".coverage", ".coverage.*", ".testmondata*")


def is_cache(rel: str) -> bool:
    """True for a path inside a cache directory, or a cache file by name."""
    parts = rel.rstrip("/").split("/")
    return (
        not CACHE_DIRS.isdisjoint(parts)
        or any(part.endswith(".egg-info") for part in parts)  # pip install -e
        or matches(rel, CACHE_FILES)
    )


def _glob_regex(pattern: str) -> re.Pattern:
    """``**`` spans directories, ``*`` and ``?`` stay within one component."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def matches(rel: str, patterns) -> bool:
    """True when ``rel`` (a path relative to the worktree) matches a pattern.

    A pattern without ``/`` matches the basename at any depth (``*.log``),
    like a gitignore line.
    """
    rel = rel.rstrip("/")
    for pattern in patterns:
        if "/" in pattern.rstrip("/"):
            if _glob_regex(pattern.lstrip("/")).match(rel):
                return True
        elif _glob_regex(pattern.rstrip("/")).match(rel.rsplit("/", 1)[-1]):
            return True
    return False


@dataclass
class IgnoredInventory:
    """Ignored content of one worktree, split by the rescue list."""

    rescue: list[str] = field(default_factory=list)  # file/symlink paths, relative
    lost: dict[str, int] = field(
        default_factory=dict
    )  # ignored entry -> files not rescued
    data: list[str] = field(default_factory=list)  # lost files that are no cache
    nested_git: list[str] = field(default_factory=list)  # relative dirs holding a .git

    def lost_summary(self, limit: int = 20) -> list[str]:
        items = sorted(self.lost.items(), key=lambda kv: (-kv[1], kv[0]))
        lines = [
            f"{entry} ({count} file{'s' if count != 1 else ''})"
            for entry, count in items[:limit]
        ]
        if len(items) > limit:
            lines.append(f"... and {len(items) - limit} more ignored entries")
        return lines


def inventory(worktree: Path, entries, patterns, skip=()) -> IgnoredInventory:
    """Walk each ignored entry; ``skip`` holds absolute dirs not to descend."""
    inv = IgnoredInventory()
    skip = {str(s) for s in skip}
    for entry in entries:
        top = worktree / entry.rstrip("/")
        if top.is_symlink() or not top.is_dir():
            if matches(entry, patterns):
                inv.rescue.append(entry.rstrip("/"))
            else:
                inv.lost[entry] = 1
                if not is_cache(entry):
                    inv.data.append(entry)
            continue
        lost = 0
        for dirpath, dirnames, filenames in os.walk(top, followlinks=False):
            base = Path(dirpath)
            if ".git" in dirnames or ".git" in filenames:
                inv.nested_git.append(str(base.relative_to(worktree)))
            kept = []
            for name in dirnames:
                child = base / name
                if str(child) in skip or name == ".git":
                    continue
                if child.is_symlink():
                    filenames.append(name)  # a link to a dir is copied as a link
                else:
                    kept.append(name)
            dirnames[:] = kept
            for name in filenames:
                if name == ".git":
                    continue
                rel = str((base / name).relative_to(worktree))
                if matches(rel, patterns):
                    inv.rescue.append(rel)
                else:
                    lost += 1
                    if not is_cache(rel):
                        inv.data.append(rel)
        if lost:
            inv.lost[entry] = lost
    return inv


def rescue(worktree: Path, rel_paths, destination: Path) -> list[str]:
    """Copy ``rel_paths`` under ``destination`` and compare; symlinks stay symlinks.

    An existing target is refused: it is somebody else's rescued file.
    """
    copied: list[str] = []
    for rel in rel_paths:
        source = worktree / rel
        target = destination / rel
        if os.path.lexists(target):
            raise FileExistsError(f"refusing to write over {target}")
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_symlink():
            os.symlink(os.readlink(source), target)
        elif source.is_file():
            shutil.copy2(source, target, follow_symlinks=False)
            if digest_file(str(source)) != digest_file(str(target)):
                raise OSError(f"the copy of {source} differs from it")
        else:
            continue  # vanished, or a socket/fifo: nothing to copy
        copied.append(rel)
    return copied


# EOF
