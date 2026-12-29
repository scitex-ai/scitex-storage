#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Scheduled storage jobs (sweep, tier, maintain) as alarm rows.

WHY (measured 2026-12-17): the nightly ``sweep-restorable`` step on
scitex-nas-03 failed 20 nights out of 20 with a usage error, and the alarm
stayed green the whole time: it watched free space, and free space was fine.
A remediation job that silently stops running is the failure that lets a
disk fill "thousands of times". So every scheduled step records its outcome
in a job status file (``scitex-storage job run`` writes it, catching usage
errors too), and ``alarm --job-status FILE`` judges that file exactly as
``--snapshot-status`` judges a backup:

* any step whose latest run failed            -> WARN; failing without a
  success in between for twice ``max_age_hours`` -> CRITICAL
* no run of any step within ``max_age_hours``  -> WARN; twice that -> CRITICAL
* missing / unreadable file                   -> WARN (the job may not have
  run yet on a fresh install; it escalates through the age rule as soon as a
  file exists and goes stale)

One row per file, mount ``job:<path>``, so the per-row repeat window and the
recovery mail apply unchanged.
"""

from __future__ import annotations

import datetime
import json
import os
import socket
from pathlib import Path

from .._transfer._durable import atomic_json, file_lock
from ._decide import _SEVERITY, CRITICAL, OK, WARN, FilesystemAlarm

JOB_STATUS_SCHEMA = "scitex-storage.job-status/v1"
DEFAULT_JOB_MAX_AGE_HOURS = 26.0


def default_job_status_path(job: str) -> Path:
    """``~/.scitex/scitex-storage/runtime/jobs/<job>.json``."""
    return Path("~/.scitex/scitex-storage/runtime/jobs").expanduser() / f"{job}.json"


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def read_job_status(path: str | Path) -> dict:
    """The job record, or ``{}`` when absent or unreadable."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def record_job_step(
    path: str | Path,
    job: str,
    step: str,
    ok: bool,
    detail: str = "",
    **facts,
) -> dict:
    """Merge one step verdict into the job status file (atomic, locked).

    The latest verdict per step is current state, so a success clears that
    step's earlier failure and nothing else's.
    """
    path = Path(path)
    lock = path.with_name(f".{path.name}.lock")
    with file_lock(lock):
        status = read_job_status(path)
        now = _now_iso()
        status["schema"] = JOB_STATUS_SCHEMA
        status["job"] = job
        status["host"] = socket.gethostname()
        status["updated_at"] = now
        steps = status.setdefault("steps", {})
        before = steps.get(step)
        failing = isinstance(before, dict) and not before.get("ok", False)
        since = (before.get("failing_since") or before.get("at")) if failing else now
        steps[step] = {
            "ok": bool(ok),
            "at": now,
            "failing_since": None if ok else since,
            "detail": str(detail)[:500],
            "via": "systemd" if os.environ.get("INVOCATION_ID") else "cli",
            **facts,
        }
        if ok:
            status["last_success_at"] = now
        else:
            status["last_failure_at"] = now
            status["last_error"] = f"{step}: {detail}"[:500]
        atomic_json(path, status)
        os.chmod(path, 0o644)
    return status


def _age_hours(stamp, now: datetime.datetime) -> float | None:
    if not stamp:
        return None
    try:
        then = datetime.datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=datetime.timezone.utc)
    return (now - then).total_seconds() / 3_600


def evaluate_job_status(
    status: dict,
    *,
    label: str,
    now: datetime.datetime,
    max_age_hours: float = DEFAULT_JOB_MAX_AGE_HOURS,
) -> FilesystemAlarm:
    """Classify one parsed job record. Pure -- ``now`` is passed in."""
    host = status.get("host") or socket.gethostname()
    mount = f"job:{label}"
    if not status:
        return FilesystemAlarm(
            host=host,
            mount=mount,
            level=WARN,
            reasons=["job status file missing or unreadable (has the job run?)"],
        )
    level = OK
    reasons: list[str] = []

    def escalate(new: str, reason: str) -> None:
        nonlocal level
        reasons.append(reason)
        if _SEVERITY[new] > _SEVERITY[level]:
            level = new

    steps = status.get("steps") or {}
    newest = None
    for name, verdict in steps.items():
        if not isinstance(verdict, dict):
            continue
        age = _age_hours(verdict.get("at"), now)
        if age is not None and (newest is None or age < newest):
            newest = age
        if not verdict.get("ok", False):
            failing = _age_hours(verdict.get("failing_since"), now) or 0.0
            for_long = failing > 2 * max_age_hours
            escalate(
                CRITICAL if for_long else WARN,
                f"{status.get('job', 'job')} step {name} failed"
                + (f" for {failing:.0f} h" if for_long else "")
                + f": {verdict.get('detail', '')}"[:300],
            )
    if newest is None:
        escalate(CRITICAL, "no job step recorded")
    elif newest > 2 * max_age_hours:
        escalate(
            CRITICAL, f"last job run {newest:.1f} h ago (> {2 * max_age_hours:.0f} h)"
        )
    elif newest > max_age_hours:
        escalate(WARN, f"last job run {newest:.1f} h ago (> {max_age_hours:.0f} h)")
    return FilesystemAlarm(host=host, mount=mount, level=level, reasons=reasons)


def read_job_rows(
    paths,
    *,
    now: datetime.datetime | None = None,
    max_age_hours: float = DEFAULT_JOB_MAX_AGE_HOURS,
) -> list[FilesystemAlarm]:
    """One alarm row per job status file."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    return [
        evaluate_job_status(
            read_job_status(Path(p).expanduser()),
            label=str(Path(p).expanduser()),
            now=now,
            max_age_hours=max_age_hours,
        )
        for p in paths
    ]


# EOF
