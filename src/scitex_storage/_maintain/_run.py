#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Run a maintenance policy once: measure the level, run the due rules.

Each rule delegates to the verb that owns its guards and audit:

* ``expire``           -> :mod:`._expire` (purge's audited deletion)
* ``worktree-reclaim`` -> ``worktree reclaim REPO... --min-idle X``
* ``docker-reclaim``   -> ``docker reclaim --kind K --older-than-hours H``
* ``images-prune``     -> ``images prune DIR --keep N``
* ``runners-prune``    -> ``runners prune ROOT... --idle-days N``
* ``cache-prune``      -> ``cache prune MANAGER`` for each installed manager

Verbs run in-process through the same invoker as ``job run``, so a usage
error in a policy is reported per rule instead of aborting the others. Every
rule's outcome is recorded as one step of the ``maintain`` job, which
``alarm --job-status`` turns into CRITICAL when a rule fails.
"""

from __future__ import annotations

import contextlib
import glob
import io
import json
import os
import shutil
import time

from .._alarm._job_status import default_job_status_path, record_job_step
from ._containers import run_stale_containers
from ._expire import run_expire
from ._policy import Policy, Rule

OK, WARN, CRITICAL = "ok", "warn", "critical"
_RANK = {OK: 0, WARN: 1, CRITICAL: 2}
_WHEN_RANK = {"always": 0, "warn": 1, "critical": 2}
#: Exit codes meaning "ran, some candidates refused" rather than failure: 18 is
#: worktree reclaim's verdict when a repo's PR state is unknown. Anything else
#: marks the rule failed, and so does a worktree-reclaim that refused EVERY
#: repo (see :func:`_all_repos_refused`). A docker-reclaim refusal is always a
#: failure: it refuses as a whole (no access to the daemon, a query that
#: failed) and removes nothing. Counted as ok, it hid a timer without access to
#: Docker for five days.
_OK_EXITS = {"worktree-reclaim": (0, 18)}


def measure(policy: Policy) -> tuple[str, list[dict]]:
    """Worst level over the watched filesystems that exist."""
    rows, worst = [], OK
    for path in policy.watch:
        if not os.path.exists(path):
            continue
        usage = shutil.disk_usage(path)
        free_pct = 100.0 * usage.free / usage.total if usage.total else 0.0
        if free_pct <= policy.critical_free_percent:
            level = CRITICAL
        elif free_pct <= policy.warn_free_percent:
            level = WARN
        else:
            level = OK
        rows.append({"path": path, "free_percent": round(free_pct, 1), "level": level})
        if _RANK[level] > _RANK[worst]:
            worst = level
    return worst, rows


def due(rule: Rule, level: str) -> bool:
    return _WHEN_RANK[rule.when] <= _RANK[level]


def _expand_all(patterns) -> list[str]:
    out: list[str] = []
    for pattern in patterns or []:
        hits = sorted(glob.glob(os.path.expandvars(os.path.expanduser(pattern))))
        out += [h for h in hits if os.path.isdir(h) and not os.path.islink(h)]
    return out


def _protected(entries) -> list[str]:
    """A rule's ``protect`` list with its patterns filled in.

    A name without a slash is a worktree's folder name and stays as it is; so
    does a path that matches nothing now, because it may exist at the next run.
    """
    out: list[str] = []
    for entry in map(str, entries or []):
        if "/" not in entry:
            out.append(entry)
            continue
        path = os.path.expandvars(os.path.expanduser(entry))
        out += [os.path.realpath(p) for p in sorted(glob.glob(path)) or [path]]
    return out


def verb_argvs(rule: Rule, apply: bool) -> list[list[str]]:
    """The CLI invocations a delegating rule stands for."""
    o, yes = rule.options, (["--yes"] if apply else [])
    if rule.kind == "worktree-reclaim":
        protect = _protected(o.get("protect"))
        repos = [
            r
            for r in _expand_all(o.get("repos"))
            if os.path.isdir(f"{r}/.git") and os.path.realpath(r) not in protect
        ]
        if not repos:
            return []
        return [
            [
                "worktree",
                "reclaim",
                *repos,
                "--min-idle",
                str(o.get("min_idle", "24h")),
                *(arg for item in protect for arg in ("--protect", item)),
                *(["--no-pr-check"] if o.get("no_pr_check") else []),
                *(
                    ["--pr-state-max-age", str(o["pr_state_max_age"])]
                    if "pr_state_max_age" in o
                    else []
                ),
                "--json",
                *yes,
            ]
        ]
    if rule.kind == "docker-reclaim":
        if not shutil.which("docker"):
            return []
        hours = str(o.get("older_than_hours", 24))
        return [
            [
                "docker",
                "reclaim",
                "--kind",
                kind,
                "--older-than-hours",
                hours,
                "--reason",
                f"maintain rule {rule.name}",
                "--json",
                *yes,
            ]
            for kind in o.get("kinds", ["build-cache"])
        ]
    if rule.kind == "images-prune":
        keep = str(o.get("keep", 3))
        apply_flag = ["--apply"] if apply else []
        return [
            ["images", "prune", d, "--keep", keep, "--json", *apply_flag]
            for d in _expand_all(o.get("dirs"))
        ]
    if rule.kind == "runners-prune":
        roots = _expand_all(o.get("roots"))
        if not roots:
            return []
        return [
            [
                "runners",
                "prune",
                *roots,
                "--idle-days",
                str(o.get("idle_days", 2)),
                "--json",
                *yes,
            ]
        ]
    if rule.kind == "cache-prune":
        from .._transfer._cache_prune import DEFAULT_OLDER_THAN_DAYS, is_installed

        days = str(o.get("older_than_days", DEFAULT_OLDER_THAN_DAYS))
        return [
            [
                "cache",
                "prune",
                manager,
                "--older-than-days",
                days,
                "--reason",
                f"maintain rule {rule.name}",
                "--json",
                *yes,
            ]
            for manager in o["managers"]
            if is_installed(manager)
        ]
    raise ValueError(f"rule {rule.name}: {rule.kind} is not a delegating rule")


def _all_repos_refused(output: str) -> str | None:
    """Why a worktree-reclaim did nothing at all, or None when it looked somewhere.

    One refused repo is a caution. All of them refused is a broken run (typically
    ``gh`` without a login under a timer): nothing can ever be removed, and
    calling that "ok" hides a disk filling up.
    """
    try:
        payload = json.loads(output)
    except ValueError:
        return None
    refusals = payload.get("refusals") or {}
    if not refusals or len(refusals) < len(payload.get("repos") or []):
        return None
    why = " ".join(str(next(iter(refusals.values()))).split())
    trees = payload.get("worktrees") or []
    size = sum(w.get("size_kb") or 0 for w in trees) / 1024**2
    waiting = f"{len(trees)} worktree(s), {size:.1f} GiB, not checked; " if trees else ""
    return (
        f"all {len(refusals)} repo(s) refused, nothing could be removed: "
        f"{waiting}{why[:300]}"
    )


def _docker_refusal(output: str) -> str | None:
    """The reason a docker-reclaim gave for refusing, on one line."""
    try:
        refused = json.loads(output).get("refused")
    except (ValueError, AttributeError):
        return None
    return " ".join(str(refused).split())[:300] if refused else None


def run_policy(
    policy: Policy,
    *,
    apply: bool,
    level: str | None = None,
    kinds: list[str] | None = None,
    record: bool = True,
    job: str = "maintain",
) -> dict:
    """Run every due rule once. ``level`` overrides the measured level."""
    from .._cli import main
    from .._cli._job_cmd import _invoke  # the CLI owns the in-process invoker

    measured, rows = measure(policy)
    level = level or measured
    report = {
        "policy": policy.source,
        "level": level,
        "measured_level": measured,
        "filesystems": rows,
        "applied": apply,
        "rules": [],
    }
    status = default_job_status_path(job)
    for rule in policy.rules:
        if kinds and rule.kind not in kinds:
            continue
        entry = {"name": rule.name, "kind": rule.kind, "when": rule.when}
        if not due(rule, level):
            entry["ran"] = False
            report["rules"].append(entry)
            continue
        started = time.monotonic()
        ok, detail = True, "ok"
        try:
            if rule.kind == "stale-containers":
                entry["result"] = run_stale_containers(rule, apply=apply)
                if entry["result"]["errors"]:
                    ok, detail = False, "some containers could not be removed"
            elif rule.kind == "expire":
                entry["result"] = run_expire(rule, apply=apply)
            else:
                calls = []
                for argv in verb_argvs(rule, apply):
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        code, why = _invoke(main, argv)
                    calls.append(
                        {
                            "argv": argv,
                            "exit": code,
                            "detail": why,
                            "output_tail": buf.getvalue()[-2000:],
                        }
                    )
                    if code not in _OK_EXITS.get(rule.kind, (0,)):
                        if rule.kind == "docker-reclaim":
                            why = _docker_refusal(buf.getvalue()) or why
                        ok, detail = False, f"{' '.join(argv[:2])}: {why}"
                    elif rule.kind == "worktree-reclaim":
                        refused = _all_repos_refused(buf.getvalue())
                        if refused:
                            ok, detail = False, f"worktree reclaim: {refused}"
                entry["calls"] = calls
        except Exception as exc:  # noqa: BLE001 -- one rule must not stop the rest
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        entry.update(
            ran=True, ok=ok, detail=detail, seconds=round(time.monotonic() - started, 1)
        )
        report["rules"].append(entry)
        if record and apply:
            try:
                record_job_step(status, job, rule.name, ok, detail)
            except OSError:
                pass
    report["filesystems_after"] = measure(policy)[1]
    return report


# EOF
