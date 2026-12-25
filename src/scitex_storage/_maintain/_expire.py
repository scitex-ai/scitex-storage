#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""``expire``: delete disposable units (cache / TMPDIR / scratchpad entries)
once nothing in them changed for ``idle_days``.

Each glob match is one unit. A unit is deleted only through
:func:`.._transfer._purge.apply_purge` -- audited, and refused when a process
holds it, it is a mount, or it is a symlink -- and only after these guards,
which exist because ``expire`` is the one rule that takes arbitrary paths:

* never under ``~/proj`` unless inside a ``.worktrees`` directory... and not
  even then: worktrees are the ``worktree-reclaim`` rule's job, which checks
  git state. So nothing under ``~/proj`` at all;
* never a git repository or worktree (``.git`` at the unit's top), since it
  may hold unpushed work;
* never a live database directory (``PG_VERSION`` or a ``postmaster.pid``
  within three levels);
* never key material (``~/.ssh``, ``~/.gnupg``, ``~/.pw``, ``~/.scitex``,
  or any path segment containing ``secret`` / ``key``);
* never a unit with a file modified within ``idle_days`` (a bounded walk; a
  tree too large to walk within the bound is skipped, not guessed).
"""

from __future__ import annotations

import glob
import os
import time
from pathlib import Path

from .._transfer._purge import apply_purge, plan_purge

MAX_WALK_ENTRIES = 500_000

_PROTECTED_HOME = ("proj", ".ssh", ".gnupg", ".pw", ".scitex", ".dotfiles")
_DB_MARKERS = ("PG_VERSION", "postmaster.pid")


def expand(pattern: str) -> list[Path]:
    pattern = os.path.expandvars(os.path.expanduser(pattern))
    return [Path(p) for p in sorted(glob.glob(pattern))]


def refusal(unit: Path) -> str | None:
    """Why ``unit`` must never be expired, or ``None``."""
    if unit.is_symlink():
        return "symlink"
    if not unit.exists():
        return "missing"
    real = Path(os.path.realpath(unit))
    home = Path.home().resolve()
    for name in _PROTECTED_HOME:
        root = home / name
        if real == root or root in real.parents:
            return f"protected location {root}"
    lowered = [part.lower() for part in real.parts]
    if any("secret" in part or part.endswith(("key", "keys")) for part in lowered):
        return "looks like key material"
    if real.is_dir():
        if (real / ".git").exists():
            return "git repository or worktree"
        if _has_db_marker(real, depth=3):
            return "live database directory"
    return None


def _has_db_marker(root: Path, depth: int) -> bool:
    if any((root / m).exists() for m in _DB_MARKERS):
        return True
    if depth <= 0:
        return False
    try:
        children = [c for c in root.iterdir() if c.is_dir() and not c.is_symlink()]
    except OSError:
        return False
    return any(_has_db_marker(c, depth - 1) for c in children[:200])


def newest_mtime(unit: Path, limit: int = MAX_WALK_ENTRIES) -> float | None:
    """Newest mtime in the tree, or ``None`` when the walk exceeds ``limit``."""
    newest = unit.lstat().st_mtime
    if not unit.is_dir():
        return newest
    seen = 0
    for root, dirs, files in os.walk(unit):
        for name in dirs + files:
            seen += 1
            if seen > limit:
                return None
            try:
                newest = max(newest, os.lstat(os.path.join(root, name)).st_mtime)
            except OSError:
                pass
    return newest


def run_expire(
    rule, *, apply: bool, now: float | None = None, proc: Path = Path("/proc")
) -> dict:
    """Plan (and with ``apply`` delete) every idle unit the rule's globs match."""
    now = now or time.time()
    idle_days = float(rule.options.get("idle_days", 7))
    reason = f"maintain rule {rule.name}: idle > {idle_days:g} days"
    seen: set[str] = set()
    result = {"deleted": [], "would_delete": [], "skipped": [], "freed_bytes": 0}
    for pattern in rule.options.get("paths", []):
        for unit in expand(pattern):
            key = os.path.realpath(unit)
            if key in seen:
                continue
            seen.add(key)
            why = refusal(unit)
            if why is None:
                newest = newest_mtime(unit)
                if newest is None:
                    why = f"more than {MAX_WALK_ENTRIES} entries; not walked"
                elif now - newest < idle_days * 86_400:
                    continue  # active: not a skip worth reporting
            if why:
                result["skipped"].append({"path": str(unit), "why": why})
                continue
            plan = plan_purge(unit, reason=reason, confirm=str(unit), proc=proc)
            if not plan.ready:
                result["skipped"].append({"path": str(unit), "why": plan.refusals})
                continue
            if not apply:
                result["would_delete"].append(
                    {"path": str(unit), "bytes": plan.expected_bytes_freed}
                )
                continue
            outcome = apply_purge(plan, proc=proc)
            if outcome.get("status") == "purged":
                result["deleted"].append(str(unit))
                result["freed_bytes"] += max(int(outcome.get("bytes_freed") or 0), 0)
            else:
                result["skipped"].append({"path": str(unit), "why": outcome})
    return result


# EOF
