"""Folders a process uses by NAME: its search path and its start arguments.

An interpreter that imported its code from a folder keeps no descriptor, no
mapping and no working directory there. The folder is named only in the
process's environment (``PYTHONPATH=/repo/.worktrees/x/src``) or in its
arguments (``python /repo/.worktrees/x/serve.py``), and the next lazy import or
restart fails once it is gone. A scan of open files calls such a folder unused:
``worktree reclaim`` removed one from under two running services (2026-12-24).

An environment holds secrets. Only the variables in ``SEARCH_PATHS`` are looked
at, and only the name of the variable and the matching folder are returned.
"""

from __future__ import annotations

import os
from pathlib import Path

#: Variables that say where a process loads code from. ``PWD``, ``TMPDIR`` and
#: the like are left out: children inherit them without using the folder.
SEARCH_PATHS = frozenset(
    {
        "LD_LIBRARY_PATH",
        "NODE_PATH",
        "PATH",
        "PERL5LIB",
        "PYTHONHOME",
        "PYTHONPATH",
        "RUBYLIB",
        "VIRTUAL_ENV",
    }
)


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _fields(file: Path) -> list[str]:
    return [os.fsdecode(f) for f in file.read_bytes().split(b"\0") if f]


def own_ancestors(proc: Path = Path("/proc")) -> frozenset[int]:
    """This process and its parents: ``sudo tool PATH`` names PATH to remove it."""
    found: set[int] = set()
    pid = os.getpid()
    while pid > 0 and pid not in found:
        found.add(pid)
        try:
            stat = (proc / str(pid) / "stat").read_text()
        except OSError:
            break
        # ``pid (comm) state ppid``; comm may itself contain spaces and brackets.
        pid = int(stat.rpartition(")")[2].split()[1])
    return frozenset(found)


def search_path_hits(entry: Path, target: str) -> list[str]:
    """``NAME=folder`` for every search-path entry of ``entry`` under ``target``.

    Raises ``PermissionError`` when the environment may not be read.
    """
    hits = []
    for field in _fields(entry / "environ"):
        name, _, value = field.partition("=")
        if name in SEARCH_PATHS:
            hits += [
                f"{name}={p}"
                for p in value.split(":")
                if p and _within(os.path.normpath(p), target)
            ]
    return hits


def argument_hits(entry: Path, target: str) -> list[str]:
    """``arg=path`` for every start argument of ``entry`` under ``target``.

    Reads ``/repo/x/run.py`` and ``--root=/repo/x``; a path inside a longer text
    (``bash -c "..."``) is not looked for.
    """
    hits = []
    for field in _fields(entry / "cmdline"):
        path = field.partition("=")[2] if field.startswith("-") else field
        if path.startswith("/") and _within(os.path.normpath(path), target):
            hits.append(f"arg={path}")
    return hits
