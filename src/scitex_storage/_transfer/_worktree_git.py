"""Read-only git and gh queries behind ``worktree reclaim``.

Every call here only LOOKS: it lists worktrees, reads status, counts commits,
reads PR state. Nothing is written to a repository, and git runs with
``GIT_OPTIONAL_LOCKS=0`` so ``git status`` does not even refresh the index.

The index mtime is never used as an activity signal. ``git status`` rewrites
the index whenever it refreshes stat data, so reading the index mtime after a
status call reports "modified a second ago" for a worktree nobody touched.
That exact misreading happened in the manual cleanup this verb replaces.
Activity is measured from the last commit and from the worktree's own
reflog entries and ``HEAD`` in its gitdir, which only move when a human or
agent commits, checks out or resets.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

GIT_TIMEOUT = 120
GH_TIMEOUT = 60
GH_LIMIT = 1000


class GitQueryError(RuntimeError):
    """A git command needed for a verdict failed."""


def _env() -> dict:
    return {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}


def git(path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    """Run ``git -C path ARGS`` and capture text output."""
    result = subprocess.run(
        ["git", "-C", str(path), *args],
        capture_output=True,
        text=True,
        env=_env(),
        timeout=GIT_TIMEOUT,
        check=False,
    )
    if check and result.returncode != 0:
        raise GitQueryError(
            f"git -C {path} {' '.join(args)} exited {result.returncode}: "
            f"{result.stderr.strip()}"
        )
    return result


@dataclass
class WorktreeInfo:
    """One entry of ``git worktree list --porcelain``."""

    path: str
    head: str | None = None
    branch: str | None = None  # short name, None when detached
    detached: bool = False
    bare: bool = False
    locked: str | None = None  # reason ("" when locked without one)
    prunable: str | None = None
    main: bool = False


def list_worktrees(repo) -> list[WorktreeInfo]:
    """Every worktree of ``repo``; the first one is flagged ``main``."""
    out = git(repo, "worktree", "list", "--porcelain", "-z").stdout
    entries: list[WorktreeInfo] = []
    current: WorktreeInfo | None = None
    for field_ in out.split("\0"):
        if not field_:
            current = None
            continue
        key, _, value = field_.partition(" ")
        if key == "worktree":
            current = WorktreeInfo(path=value)
            entries.append(current)
        elif current is None:
            continue
        elif key == "HEAD":
            current.head = value
        elif key == "branch":
            current.branch = value.removeprefix("refs/heads/")
        elif key == "detached":
            current.detached = True
        elif key == "bare":
            current.bare = True
        elif key == "locked":
            current.locked = value
        elif key == "prunable":
            current.prunable = value
    if entries:
        entries[0].main = True
    return entries


def main_worktree(repo) -> Path:
    """The main worktree of the repository ``repo`` belongs to."""
    entries = list_worktrees(repo)
    if not entries:
        raise GitQueryError(f"{repo}: git listed no worktrees")
    return Path(entries[0].path)


def status_lines(worktree) -> list[str]:
    """Tracked changes and untracked files (ignored files excluded)."""
    out = git(
        worktree,
        "status",
        "--porcelain",
        "--untracked-files=normal",
        "--ignore-submodules=none",
    ).stdout
    return [line for line in out.splitlines() if line.strip()]


def ignored_entries(worktree) -> list[str]:
    """Ignored paths as git reports them; a wholly ignored dir ends in ``/``."""
    out = git(
        worktree,
        "status",
        "--porcelain=v1",
        "-z",
        "--ignored=traditional",
        "--untracked-files=normal",
    ).stdout
    return [f[3:] for f in out.split("\0") if f.startswith("!! ")]


def unpushed_count(worktree, remote: str) -> int:
    """Commits reachable from HEAD but from no ``remote`` tracking ref."""
    result = git(
        worktree,
        "rev-list",
        "--count",
        "HEAD",
        "--not",
        f"--remotes={remote}",
        check=False,
    )
    if result.returncode != 0:
        # Unborn HEAD: nothing committed, so nothing can be lost.
        if "unknown revision" in result.stderr or "bad revision" in result.stderr:
            return 0
        raise GitQueryError(result.stderr.strip())
    return int(result.stdout.strip() or 0)


def _reflog_time(log: Path) -> float | None:
    """Time of the newest entry IN a reflog; None when it holds no entry.

    Never the file's mtime when an entry can be read: ``git gc`` (which git also
    starts by itself) expires reflogs and so rewrites every worktree's
    ``logs/HEAD``. In a busy repository that made each worktree look active for
    ever.
    """
    lines = log.read_text(errors="replace").splitlines()
    if not lines:
        return None
    # "<old> <new> <name> <<mail>> <seconds> <zone>\t<message>"
    stamp = lines[-1].split("\t", 1)[0].rpartition("> ")[2].split(" ")[0]
    return float(stamp) if stamp.isdigit() else log.stat().st_mtime


def last_activity(worktree) -> float:
    """Newest of: last commit, last reflog entry, mtime of the gitdir's ``HEAD``."""
    times: list[float] = []
    commit = git(worktree, "log", "-1", "--format=%ct", check=False).stdout.strip()
    if commit.isdigit():
        times.append(float(commit))
    gitdir = Path(git(worktree, "rev-parse", "--absolute-git-dir").stdout.strip())
    try:
        times.append(_reflog_time(gitdir / "logs" / "HEAD") or 0.0)
    except OSError:
        pass
    try:
        times.append((gitdir / "HEAD").stat().st_mtime)
    except OSError:
        pass
    return max(times) if times else 0.0


@dataclass
class PrState:
    """Branch names with an open PR and with a merged PR in one repository.

    ``open`` is ``None`` when it could not be determined (gh missing, not a
    GitHub remote, not authenticated); ``error`` says why. ``merged`` is then
    empty, so the merged-PR alternative to "pushed" simply does not apply.
    """

    open: frozenset[str] | None = field(default_factory=frozenset)
    merged: frozenset[str] = field(default_factory=frozenset)
    error: str | None = None
    #: Seconds since GitHub gave this answer, when it is a stored one.
    stored_age: float | None = None


#: Variables that make ``gh`` answer for another repository than its cwd.
#: ``BASH_ENV`` is one where ``gh`` is a bash wrapper: the file it names runs
#: first and may ``cd`` elsewhere, so an open PR was reported as "none".
_REDIRECTS_GH = ("BASH_ENV", "ENV", "GH_REPO", "GIT_DIR", "GIT_WORK_TREE")


def _gh_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in _REDIRECTS_GH}


def _gh_branches(repo, state: str) -> frozenset[str]:
    result = subprocess.run(
        [
            "gh",
            "pr",
            "list",
            "--state",
            state,
            "--limit",
            str(GH_LIMIT),
            "--json",
            "headRefName",
        ],
        cwd=str(repo),
        env=_gh_env(),
        capture_output=True,
        text=True,
        timeout=GH_TIMEOUT,
        check=False,
    )
    if result.returncode != 0:
        raise GitQueryError(f"gh pr list --state {state}: {result.stderr.strip()}")
    return frozenset(row["headRefName"] for row in json.loads(result.stdout or "[]"))


def gh_pr_state(repo) -> PrState:
    """Query gh for open and merged PR branches; never raises."""
    if shutil.which("gh") is None:
        return PrState(open=None, error="gh is not installed")
    try:
        opened = _gh_branches(repo, "open")
    except (GitQueryError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return PrState(open=None, error=str(exc))
    try:
        merged = _gh_branches(repo, "merged")
    except (GitQueryError, OSError, ValueError, subprocess.TimeoutExpired):
        merged = frozenset()
    return PrState(open=opened, merged=merged)


def du_kb(path, timeout: float) -> int | None:
    """``du -xsk`` in KiB, or ``None`` when it times out or fails."""
    try:
        result = subprocess.run(
            ["du", "-xsk", str(path)],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    first = result.stdout.split("\t", 1)[0].strip()
    return int(first) if first.isdigit() else None


# EOF
