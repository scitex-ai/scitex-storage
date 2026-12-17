#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""``alarm --maintain``: a warn/critical disk triggers the maintenance policy.

An alarm alone told a human, and the disk kept filling until one acted. With
``--maintain`` the same gather that raises WARN also runs ``maintenance run --yes``
at that level, so the stepped rules (expire, worktree reclaim, docker
reclaim, ...) free space before anyone reads the mail. Only filesystem rows
trigger it: a failed job or stale snapshot is not a full disk.
"""

from __future__ import annotations

_ALARMING = ("warn", "critical")


def disk_level(alarm) -> str:
    """Worst level over real filesystem rows (not ``job:``/``snapshot:``)."""
    rank = {"ok": 0, "unknown": 0, "warn": 1, "critical": 2}
    worst = "ok"
    for fs in alarm.filesystems:
        if str(fs.mount).startswith(("job:", "snapshot:")):
            continue
        if rank.get(fs.level, 0) > rank[worst]:
            worst = fs.level
    return worst


def remediate(alarm, kinds: str | None, policy_path: str | None = None) -> dict | None:
    """Run the policy at the disk level when it is warn/critical, else ``None``."""
    level = disk_level(alarm)
    if level not in _ALARMING:
        return None
    from .._maintain import load_policy, run_policy

    try:
        policy = load_policy(policy_path)
        selected = [k.strip() for k in kinds.split(",")] if kinds else None
        report = run_policy(policy, apply=True, level=level, kinds=selected)
    except Exception as exc:  # noqa: BLE001 -- remediation must not hide the alarm
        return {"level": level, "error": f"{type(exc).__name__}: {exc}"}
    return {
        "level": level,
        "policy": report["policy"],
        "rules": [
            {"name": r["name"], "ran": r.get("ran"), "ok": r.get("ok")}
            for r in report["rules"]
        ],
        "filesystems_after": report["filesystems_after"],
    }


# EOF
