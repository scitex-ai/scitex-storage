#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""The alarm's state file: the previous level, the UNKNOWN streak and the
per-filesystem memory. The only part of ``alarm`` that touches disk; see
``_alarm_cmd`` for why state lives in the CLI and not in the pure rule.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from .._alarm import UNKNOWN


def _default_state_path(paths: tuple[str, ...] | list[str] | None = None) -> Path:
    """Where the previous alarm level is remembered.

    Resolved fresh on every call rather than as a module constant so a test
    can sandbox it via ``$HOME`` -- the same reason
    ``_fleet_status_cmd._default_output`` does it that way.

    With explicit ``paths`` the file name carries a digest of the sorted
    path set. Sharing one file between two differently-scoped alarms would
    let each overwrite the other's level, and then a transition seen by one
    reads as "unchanged" to the other -- a silenced alarm.
    """
    root = Path("~/.scitex/scitex-storage/runtime").expanduser()
    if not paths:
        return root / "alarm-state.json"
    key = "\n".join(sorted(os.path.abspath(os.path.expanduser(p)) for p in paths))
    return root / f"alarm-state-{hashlib.sha256(key.encode()).hexdigest()[:12]}.json"


def read_previous_level(path: Path) -> str | None:
    """The level recorded by the last run, or ``None`` if unknown.

    Every failure mode -- absent file, unreadable file, malformed JSON,
    missing key -- collapses to ``None``, and that is deliberate: they all
    mean "we do not know what we last said". They must NOT mean "the same
    as now", which is what returning the current level would imply and
    which would silence a fresh process standing in front of a full disk.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    level = data.get("level") if isinstance(data, dict) else None
    return level if isinstance(level, str) else None


def read_unknown_streak(path: Path) -> int:
    """Consecutive UNKNOWN gathers recorded so far, or 0 if unknown.

    Zero on every failure mode, matching :func:`read_previous_level`: a lost
    counter restarts the count rather than inventing history. That delays a
    sustained-blindness page by at most the streak length; claiming a streak
    we cannot substantiate would be worse than being slightly late.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    streak = data.get("unknown_streak") if isinstance(data, dict) else None
    return streak if isinstance(streak, int) and streak >= 0 else 0


def read_memory(path: Path) -> dict:
    """Per-filesystem memory (``announced`` / ``sent_at``), or ``{}``.

    Empty on every failure mode, and on a state file written before this
    field existed: an empty memory re-announces whatever is alarming now,
    once -- the loud direction, as for :func:`read_previous_level`.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    memory = data.get("filesystems") if isinstance(data, dict) else None
    return memory if isinstance(memory, dict) else {}


def next_unknown_streak(previous_streak: int, current_level: str) -> int:
    """Advance the blindness counter. Pure, so the caller can test it.

    Counts consecutive UNKNOWN gathers INCLUDING the current one, and resets
    to zero the moment anything is measured. The reset is the important half:
    a streak that survived a successful gather would eventually fire a
    blindness page about a filesystem we can currently read.
    """
    return previous_streak + 1 if current_level == UNKNOWN else 0


def write_level(
    path: Path,
    level: str,
    generated_at: str,
    unknown_streak: int = 0,
    memory: dict | None = None,
) -> None:
    """Record the level for the next run. Atomic: a reader never sees half.

    Temp + rename, matching ``_observe._atomic_write``. A half-written
    state file would be unparseable, which reads as ``None``, which makes
    the next run re-announce an alarm the reader already has -- recoverable,
    but noisy, and avoidable for the cost of a rename.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(
        json.dumps(
            {
                "level": level,
                "generated_at": generated_at,
                "unknown_streak": unknown_streak,
                "filesystems": memory or {},
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    tmp.replace(path)


# EOF
