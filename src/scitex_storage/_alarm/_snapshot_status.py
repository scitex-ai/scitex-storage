#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Turn a ``snapshot`` status file into an alarm row (a dead-man's switch).

A backup that fails loudly is the easy case. The hard cases are the silent
ones: the timer was disabled, the host was off, the unit file vanished in a
firmware update. None of those run any code that could report a failure. So
the alarm judges the status file by AGE, not only by the verdicts in it: no
successful snapshot within ``max_age_hours`` is an alarm, whatever the reason.

A MISSING OR UNREADABLE STATUS FILE IS CRITICAL, unlike an unreachable
filesystem (which is UNKNOWN). A filesystem we cannot see may be fine; a
backup whose record we cannot see must be presumed not to exist.

Each status file becomes one :class:`FilesystemAlarm` row with mount
``snapshot:<path>``, so the existing per-row memory, repeat window and
recovery mail apply unchanged.
"""

from __future__ import annotations

import datetime
import socket
from dataclasses import replace
from pathlib import Path

from .._snapshot._status import VIA_CLI, VIA_SYSTEMD, read_status
from ._decide import _SEVERITY, CRITICAL, OK, WARN, FilesystemAlarm, FleetAlarm

DEFAULT_MAX_AGE_HOURS = 26.0
DEFAULT_RESTORE_TEST_MAX_AGE_DAYS = 8.0


def _age_hours(stamp: str | None, now: datetime.datetime) -> float | None:
    if not stamp:
        return None
    try:
        then = datetime.datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=datetime.timezone.utc)
    return (now - then).total_seconds() / 3_600


def _later(newer, older: dict, now: datetime.datetime) -> bool:
    """True when the successful verdict ``newer`` was recorded after ``older``."""
    if not isinstance(newer, dict) or not newer.get("ok"):
        return False
    newer_age = _age_hours(newer.get("at"), now)
    older_age = _age_hours(older.get("at"), now)
    return newer_age is not None and older_age is not None and newer_age < older_age


def _superseded_by_scheduled_create(unit: dict, create, now) -> bool:
    """A unit failure is cleared by a later successful create run BY SYSTEMD.

    A create run by hand (``via: cli``) proves the backup can run, not that the
    timer does, so it leaves the unit failure standing. A verdict without
    ``via`` predates the field and counts as scheduled, as it always did.
    """
    if not _later(create, unit, now):
        return False
    return create.get("via", VIA_SYSTEMD) != VIA_CLI


def evaluate_snapshot_status(
    status: dict,
    *,
    label: str,
    now: datetime.datetime,
    max_age_hours: float = DEFAULT_MAX_AGE_HOURS,
    restore_test_max_age_days: float = DEFAULT_RESTORE_TEST_MAX_AGE_DAYS,
) -> FilesystemAlarm:
    """Classify one parsed status record. Pure -- ``now`` is passed in."""
    host = status.get("host") or socket.gethostname()
    mount = f"snapshot:{label}"
    if not status:
        return FilesystemAlarm(
            host=host,
            mount=mount,
            level=CRITICAL,
            reasons=["status file missing or unreadable"],
        )
    reasons: list[str] = []
    level = OK

    def escalate(new: str, reason: str) -> None:
        nonlocal level
        reasons.append(reason)
        if _SEVERITY[new] > _SEVERITY[level]:
            level = new

    age = _age_hours(status.get("last_success_at"), now)
    if age is None:
        escalate(CRITICAL, "no successful snapshot recorded")
    elif age > 2 * max_age_hours:
        escalate(
            CRITICAL,
            f"last successful snapshot {age:.1f} h ago (> {2 * max_age_hours:.0f} h)",
        )
    elif age > max_age_hours:
        escalate(
            WARN, f"last successful snapshot {age:.1f} h ago (> {max_age_hours:.0f} h)"
        )

    stages = status.get("stages") or {}
    for name, verdict in stages.items():
        if not isinstance(verdict, dict) or verdict.get("ok", True):
            continue
        reason = f"{name} failed: {verdict.get('detail', '')}"[:300]
        if name == "unit":
            if _superseded_by_scheduled_create(verdict, stages.get("create"), now):
                continue
            if _later(stages.get("create"), verdict, now):
                reason += " (a manual run since does not clear it)"
        escalate(CRITICAL, reason)

    copy = stages.get("copy")
    if isinstance(copy, dict) and copy.get("ok"):
        copy_age = _age_hours(copy.get("at"), now)
        if copy_age is not None and copy_age > max_age_hours:
            escalate(
                WARN, f"second copy {copy_age:.1f} h old (> {max_age_hours:.0f} h)"
            )
    test = stages.get("restore_test")
    if isinstance(test, dict) and test.get("ok"):
        test_age = _age_hours(test.get("at"), now)
        if test_age is not None and test_age > restore_test_max_age_days * 24:
            escalate(
                WARN,
                f"last restore test {test_age / 24:.1f} d ago "
                f"(> {restore_test_max_age_days:.0f} d)",
            )
    return FilesystemAlarm(host=host, mount=mount, level=level, reasons=reasons)


def read_snapshot_rows(
    paths,
    *,
    now: datetime.datetime | None = None,
    max_age_hours: float = DEFAULT_MAX_AGE_HOURS,
    restore_test_max_age_days: float = DEFAULT_RESTORE_TEST_MAX_AGE_DAYS,
) -> list[FilesystemAlarm]:
    """One alarm row per status file path."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    return [
        evaluate_snapshot_status(
            read_status(path),
            label=str(Path(path)),
            now=now,
            max_age_hours=max_age_hours,
            restore_test_max_age_days=restore_test_max_age_days,
        )
        for path in paths
    ]


def with_rows(alarm: FleetAlarm, rows: list[FilesystemAlarm]) -> FleetAlarm:
    """The fleet verdict with extra rows folded in; level is the max again."""
    if not rows:
        return alarm
    filesystems = list(alarm.filesystems) + list(rows)
    level = max((f.level for f in filesystems), key=lambda lv: _SEVERITY[lv])
    return replace(alarm, level=level, filesystems=filesystems)


# EOF
