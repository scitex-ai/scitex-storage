#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""The snapshot status file and per-attempt run logs.

The status file is the seam between the backup job and the alarm. The job
writes a verdict per stage; ``scitex-storage alarm --snapshot-status FILE``
reads it. So the backup user needs no mail credential, and an alarm that
already works (and is already proven to deliver) carries the news.

It is WORLD-READABLE BY DESIGN (0644): it holds times, counts and restic's
error text -- never a password, key or repository content.
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from socket import gethostname

from .._transfer._durable import atomic_json, file_lock
from ._restic import now_iso

STATUS_SCHEMA = "scitex-storage.snapshot-status/v1"

#: Stages recorded in the status file, in pipeline order. ``unit`` is the
#: verdict on the whole scheduled run, reported from outside the verbs:
#: ``mark-failed`` from systemd ``OnFailure=`` (or a timeout), and
#: ``mark-succeeded`` as the unit's last ``ExecStart=``. Without the success
#: mark, an old failure would sit in the file for ever.
STAGES = ("create", "copy", "verify", "prune", "restore_test", "unit")

#: Who ran the verb. systemd sets ``INVOCATION_ID`` for every unit it starts,
#: so a verb run by hand records ``cli`` and the alarm can tell a scheduled run
#: from a manual one (a manual success must not hide a broken timer).
VIA_SYSTEMD = "systemd"
VIA_CLI = "cli"


def invoked_via() -> str:
    """``systemd`` inside a systemd unit, otherwise ``cli``."""
    return VIA_SYSTEMD if os.environ.get("INVOCATION_ID") else VIA_CLI


def read_status(path: str | Path) -> dict:
    """The status record, or an empty dict when absent or unreadable."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def record_stage(
    path: str | Path | None,
    stage: str,
    ok: bool,
    detail: str = "",
    **facts,
) -> dict | None:
    """Merge one stage verdict into the status file (atomic, locked).

    ``last_success_at`` advances only on a successful ``create``: it is the
    recovery point. ``last_failure_at``/``last_error`` record the most recent
    failure of any stage: they are history, not current state -- the current
    state is ``stages``. Every verdict carries ``via`` (:func:`invoked_via`).
    A ``None`` path records nothing (library callers without a status file).
    """
    if path is None:
        return None
    if stage not in STAGES:
        raise ValueError(f"unknown stage {stage!r}")
    path = Path(path)
    lock = path.with_name(f".{path.name}.lock")
    with file_lock(lock):
        status = read_status(path)
        now = now_iso()
        status["schema"] = STATUS_SCHEMA
        status["host"] = gethostname()
        status["updated_at"] = now
        stages = status.setdefault("stages", {})
        stages[stage] = {
            "ok": bool(ok),
            "at": now,
            "detail": detail,
            "via": invoked_via(),
            **facts,
        }
        if ok and stage == "create":
            status["last_success_at"] = now
            if facts.get("snapshot_time"):
                status["last_snapshot_time"] = facts["snapshot_time"]
        if not ok:
            status["last_failure_at"] = now
            status["last_error"] = f"{stage}: {detail}"[:500]
        atomic_json(path, status)
        os.chmod(path, 0o644)
    return status


def run_log(operation: str, entry: dict) -> None:
    """Private per-attempt JSON record under the runtime tree."""
    root = Path("~/.scitex/scitex-storage/runtime/snapshot-logs").expanduser()
    try:
        atomic_json(
            root / f"{uuid.uuid4().hex}.json",
            {
                "schema": "scitex-storage.snapshot-log/v1",
                "operation": operation,
                "local_host": gethostname(),
                "finished_at": now_iso(),
                **entry,
            },
        )
    except OSError:
        pass  # a full disk must never hide the original outcome


# EOF
