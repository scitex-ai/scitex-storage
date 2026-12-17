#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Keep repositories healthy: copy to a second repository, check, prune.

Prune is the only operation here that deletes snapshots, so it is split like
every destructive verb in this package: :func:`plan_prune` asks restic what
the policy would remove (``forget --dry-run``) and refuses outcomes that can
only be mistakes -- removing the newest snapshot, or leaving fewer than
``min_keep``. :func:`apply_prune` then runs exactly that policy.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from ._restic import (
    LOCK_WAIT,
    Repo,
    Runner,
    SnapshotError,
    SnapshotRefused,
    checked,
    latest_snapshot,
    run_restic,
)
from ._status import record_stage, run_log


def copy_snapshots(
    source: Repo,
    target: Repo,
    *,
    status_path: str | Path | None = None,
    timeout: float | None = None,
    runner: Runner = subprocess.run,
) -> dict:
    """Copy snapshots missing in ``target`` from ``source``, then check ``target``."""
    try:
        checked(
            run_restic(
                target,
                [
                    "copy",
                    "--from-repo",
                    source.location,
                    "--from-password-file",
                    source.password_file,
                    "--retry-lock",
                    LOCK_WAIT,
                ],
                timeout=timeout,
                runner=runner,
            ),
            "copy",
        )
        checked(
            run_restic(
                target,
                ["check", "--retry-lock", LOCK_WAIT],
                timeout=timeout,
                runner=runner,
            ),
            "check (copy target)",
        )
        newest = latest_snapshot(target, runner=runner)
    except SnapshotError as exc:
        record_stage(status_path, "copy", False, str(exc), target=target.location)
        run_log(
            "snapshot-copy",
            {
                "repo": source.location,
                "target": target.location,
                "status": "failed",
                "error": str(exc),
            },
        )
        raise
    facts = {
        "target": target.location,
        "target_latest": (newest or {}).get("short_id"),
        "target_latest_time": (newest or {}).get("time"),
    }
    record_stage(
        status_path, "copy", True, f"target holds {facts['target_latest']}", **facts
    )
    run_log("snapshot-copy", {"repo": source.location, "status": "completed", **facts})
    return facts


def verify_repo(
    repo: Repo,
    *,
    read_data_subset: str | None = None,
    status_path: str | Path | None = None,
    timeout: float | None = None,
    runner: Runner = subprocess.run,
) -> str:
    """``restic check``, optionally reading a subset of the pack data."""
    args = ["check", "--retry-lock", LOCK_WAIT]
    if read_data_subset:
        args += ["--read-data-subset", read_data_subset]
    try:
        checked(run_restic(repo, args, timeout=timeout, runner=runner), "check")
    except SnapshotError as exc:
        record_stage(status_path, "verify", False, str(exc), repo=repo.location)
        raise
    scope = f"read {read_data_subset}" if read_data_subset else "metadata"
    detail = f"check ok ({scope})"
    record_stage(status_path, "verify", True, detail, repo=repo.location)
    return detail


@dataclass
class RetentionPolicy:
    keep_last: int = 3
    keep_daily: int = 14
    keep_weekly: int = 8
    keep_monthly: int = 12

    def args(self) -> list[str]:
        return [
            "--keep-last",
            str(self.keep_last),
            "--keep-daily",
            str(self.keep_daily),
            "--keep-weekly",
            str(self.keep_weekly),
            "--keep-monthly",
            str(self.keep_monthly),
        ]


@dataclass
class PrunePlan:
    repo: str
    keep: list[str]
    remove: list[str]
    refusals: list[str] = field(default_factory=list)

    @property
    def may_apply(self) -> bool:
        return not self.refusals


def plan_prune(
    repo: Repo,
    policy: RetentionPolicy,
    *,
    min_keep: int = 3,
    runner: Runner = subprocess.run,
) -> PrunePlan:
    """``forget --dry-run`` under the policy; refuse outcomes that are mistakes."""
    result = checked(
        run_restic(
            repo,
            [
                "forget",
                "--json",
                "--dry-run",
                "--retry-lock",
                LOCK_WAIT,
                *policy.args(),
            ],
            runner=runner,
        ),
        "forget --dry-run",
    )
    try:
        groups = json.loads(result.stdout or "[]") or []
    except ValueError as exc:
        raise SnapshotError(f"forget: unparseable output ({exc})") from exc
    keep = [s for g in groups for s in (g.get("keep") or [])]
    remove = [s for g in groups for s in (g.get("remove") or [])]
    refusals = []
    every = keep + remove
    if every:
        newest = max(every, key=lambda s: s.get("time", ""))
        if any(s.get("id") == newest.get("id") for s in remove):
            refusals.append("policy would remove the newest snapshot")
    if remove and len(keep) < min_keep:
        refusals.append(f"policy would leave {len(keep)} snapshots (< {min_keep})")
    return PrunePlan(
        repo=repo.location,
        keep=[s.get("short_id", "") for s in keep],
        remove=[s.get("short_id", "") for s in remove],
        refusals=refusals,
    )


def apply_prune(
    plan: PrunePlan,
    repo: Repo,
    policy: RetentionPolicy,
    *,
    status_path: str | Path | None = None,
    timeout: float | None = None,
    runner: Runner = subprocess.run,
) -> PrunePlan:
    """Forget + prune under the planned policy. A refused plan stays refused."""
    if not plan.may_apply:
        reason = "; ".join(plan.refusals)
        record_stage(
            status_path, "prune", False, f"refused: {reason}", repo=repo.location
        )
        raise SnapshotRefused(reason)
    try:
        checked(
            run_restic(
                repo,
                ["forget", "--prune", "--retry-lock", LOCK_WAIT, *policy.args()],
                timeout=timeout,
                runner=runner,
            ),
            "forget --prune",
        )
    except SnapshotError as exc:
        record_stage(status_path, "prune", False, str(exc), repo=repo.location)
        raise
    record_stage(
        status_path,
        "prune",
        True,
        f"kept {len(plan.keep)}, removed {len(plan.remove)}",
        repo=repo.location,
        kept=len(plan.keep),
        removed=len(plan.remove),
    )
    run_log(
        "snapshot-prune",
        {
            "repo": repo.location,
            "status": "completed",
            "kept": plan.keep,
            "removed": plan.remove,
        },
    )
    return plan


# EOF
