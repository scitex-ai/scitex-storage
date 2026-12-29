#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""What a snapshot of a source should contain: mount scoping and a live count.

restic's ``--one-file-system`` keeps a backup from crossing into other
mounts by comparing every entry's ``st_dev`` with the source root's. On a
STACKED filesystem that comparison is wrong. On overlayfs whose layers sit
on different filesystems (``xino`` off or unavailable), directories report
the overlay's ``st_dev`` while regular files report the ``st_dev`` of the
layer holding them. Measured 2026-12-05 on a host whose root is
``overlay lowerdir=/rom,upperdir=/overlay/upper``: dirs 35, files 36. restic
then skips every file, without an error, and exits 0.

So the mount boundary is taken from where the kernel actually records
mounts, ``/proc/self/mountinfo``. Every mountpoint strictly below a source
is excluded explicitly, always. ``--one-file-system`` is kept as a second
guard, unless a source is stacked. A source is stacked when one of its
entries (outside those mountpoints and the user excludes) has an ``st_dev``
different from the source root's, which is exactly what restic would
silently drop.

:func:`walk_source` is the stat-only live count. It applies the same
mountpoint and user excludes as the backup and counts regular files only
(restic's ``type: file``). The coverage check compares a snapshot with it.
"""

from __future__ import annotations

import functools
import os
import re
import stat
from dataclasses import dataclass, field
from typing import Iterable, Sequence

MOUNTINFO = "/proc/self/mountinfo"

#: Most entries a walk records as evidence that a source is stacked.
STACKED_EXAMPLES = 3

#: The source among ``SourceCount.denied``; no child folder can have this name.
SOURCE_ITSELF = "."


def _unescape_mountinfo(text: str) -> str:
    """mountinfo escapes space, tab, newline and backslash as ``\\ooo``."""
    out = []
    i = 0
    while i < len(text):
        if text[i] == "\\" and i + 3 < len(text) and text[i + 1 : i + 4].isdigit():
            out.append(chr(int(text[i + 1 : i + 4], 8)))
            i += 4
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def mountpoints(mountinfo: str = MOUNTINFO) -> list[str]:
    """Every mount point of this mount namespace (field 5 of mountinfo)."""
    try:
        with open(mountinfo, encoding="utf-8", errors="surrogateescape") as stream:
            lines = stream.read().splitlines()
    except OSError:
        return []
    points = []
    for line in lines:
        fields = line.split(" ")
        if len(fields) > 4:
            points.append(_unescape_mountinfo(fields[4]))
    return points


def mounts_below(source: str, points: Iterable[str]) -> list[str]:
    """Mount points strictly below ``source``, outermost only, sorted."""
    root = source.rstrip("/") or "/"
    prefix = root if root.endswith("/") else root + "/"
    below = sorted({p.rstrip("/") for p in points if p.startswith(prefix)})
    outermost: list[str] = []
    for point in below:
        if not any(point.startswith(kept + "/") for kept in outermost):
            outermost.append(point)
    return outermost


def literal_pattern(path: str) -> str:
    """``path`` as a restic exclude pattern that matches only that path."""
    return "".join("\\" + ch if ch in "*?[]\\" else ch for ch in path)


@functools.lru_cache(maxsize=1_024)
def _component_regex(pattern: str) -> re.Pattern:
    """Go ``filepath.Match`` syntax (restic's) as a regex for one component.

    ``*`` and ``?`` never match ``/``; ``[...]`` is a class, ``[^...]`` its
    negation; a backslash makes the next character literal.
    """
    out = []
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\" and i + 1 < len(pattern):
            out.append(re.escape(pattern[i + 1]))
            i += 2
            continue
        if ch == "*":
            out.append("[^/]*")
        elif ch == "?":
            out.append("[^/]")
        elif ch == "[":
            end = pattern.find("]", i + 2)
            if end < 0:
                out.append(re.escape(ch))
            else:
                body = pattern[i + 1 : end]
                negate = body.startswith("^")
                body = body[1:] if negate else body
                body = re.sub(r"\\(.)", r"\1", body).replace("\\", "\\\\")
                out.append(f"[{'^' if negate else ''}{body}]")
                i = end
        else:
            out.append(re.escape(ch))
        i += 1
    return re.compile("".join(out) + r"\Z", re.DOTALL)


def _match_parts(pattern: list[str], parts: list[str]) -> bool:
    """Does ``pattern`` match the leading components of ``parts``?

    restic's rule: components match like ``filepath.Match``, ``**`` matches
    any number of components, and a match of a parent excludes its subtree.
    """
    if not pattern:
        return True
    head, rest = pattern[0], pattern[1:]
    if head == "**":
        return any(_match_parts(rest, parts[i:]) for i in range(len(parts) + 1))
    if not parts:
        return False
    return bool(_component_regex(head).match(parts[0])) and _match_parts(
        rest, parts[1:]
    )


def restic_excludes(pattern: str, path: str) -> bool:
    """True when restic's ``--exclude pattern`` excludes absolute ``path``.

    A pattern without a leading ``/`` matches at any depth.
    """
    pattern = pattern.rstrip("/")
    if not pattern:
        return False
    if not pattern.startswith("/"):
        pattern = "/**/" + pattern
    return _match_parts(pattern.split("/")[1:], path.split("/")[1:])


@dataclass
class SourceCount:
    """A stat-only count of one source, with the scoping it was taken under."""

    source: str
    files: int = 0
    bytes: int = 0
    unreadable: int = 0
    mount_excludes: list[str] = field(default_factory=list)
    stacked: bool = False
    stacked_examples: list[str] = field(default_factory=list)
    #: Files under each direct child folder, by name. None: the folder is
    #: out of scope (a mount point, or excluded by the user).
    folders: dict[str, int | None] = field(default_factory=dict)
    #: Direct child folders with something inside that this user may not read,
    #: so their count is too small. ``SOURCE_ITSELF`` stands for the source.
    denied: list[str] = field(default_factory=list)

    def deny(self, folder: str | None) -> None:
        name = folder or SOURCE_ITSELF
        if name not in self.denied:
            self.denied.append(name)


def _is_folder(entry: os.DirEntry) -> bool:
    """A directory, not a link; False when a dead mount does not even answer."""
    try:
        return entry.is_dir(follow_symlinks=False)
    except OSError:
        return False


def walk_source(
    source: str,
    *,
    excludes: Sequence[str] = (),
    points: Iterable[str] | None = None,
) -> SourceCount:
    """Count regular files and bytes under ``source`` as the backup scopes it.

    Mount points below ``source`` (from mountinfo) and paths matching the user
    ``excludes`` are not entered. Symlinks are never followed. Records whether
    the source is stacked (see the module docstring), and the files under each
    direct child folder. A folder that may not be read is listed in ``denied``:
    its files are not known, which is not the same as having none.
    """
    source = source.rstrip("/") or "/"
    below = mounts_below(source, mountpoints() if points is None else points)
    skip = set(below)
    out = SourceCount(source=source, mount_excludes=below)
    root_dev = os.lstat(source).st_dev
    stack: list[tuple[str, str | None]] = [(source, None)]
    while stack:
        current, folder = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError as exc:
            out.unreadable += 1
            if isinstance(exc, PermissionError):
                out.deny(folder)
            continue
        for entry in entries:
            path = entry.path
            if path in skip or any(restic_excludes(p, path) for p in excludes):
                if folder is None and _is_folder(entry):
                    out.folders[entry.name] = None
                continue
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError as exc:
                out.unreadable += 1
                if isinstance(exc, PermissionError):
                    out.deny(folder)
                continue
            if st.st_dev != root_dev:
                out.stacked = True
                if len(out.stacked_examples) < STACKED_EXAMPLES:
                    out.stacked_examples.append(
                        f"{path} (st_dev {st.st_dev} != {root_dev})"
                    )
            if stat.S_ISDIR(st.st_mode):
                if folder is None:
                    out.folders[entry.name] = 0
                stack.append((path, folder or entry.name))
            elif stat.S_ISREG(st.st_mode):
                out.files += 1
                out.bytes += st.st_size
                if folder is not None:
                    out.folders[folder] += 1
    return out


# EOF
