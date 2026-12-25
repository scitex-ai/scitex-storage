#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""``scitex-storage runners prune`` -- stale checkouts of CI runners, audited.

EXIT CODES:

  0   planned (dry-run) or pruned (individual purge refusals are reported, not fatal)
  18  refused: the plan could not be trusted (e.g. processes not inspectable)
"""

from __future__ import annotations

import json

import click

from ._compat import spec_command_kwargs, spec_group_kwargs

EXIT_REFUSED = 18


@click.group(
    "runners", **spec_group_kwargs(summary="Self-hosted CI runner work-dir cleanup.")
)
def runners_group() -> None:
    pass


@runners_group.command(
    "prune",
    **spec_command_kwargs(
        summary="Purge CI runners' _work/<repo> checkouts untouched for N days.",
        description=(
            "Each ROOT is a runner directory (holding _work) or a directory of "
            "runner directories. Every _work/<repo> (names starting with '_' are "
            "the runner's own) with nothing modified for --idle-days is deleted "
            "through `purge`, which refuses a checkout that any process or mount "
            "uses and writes an audit record under runtime/purge-logs/ first. A "
            "runner that is running a job keeps the checkout of that job; its "
            "other stale checkouts are removed. In a checkout that stays, the .venv a finished job left "
            "behind is removed after --env-idle-minutes. A run summary goes to runtime/runner-prune-logs/. Run as root "
            "so every process can be inspected; otherwise the plan refuses. "
            "Defaults to a dry-run."
        ),
        examples=(
            ("sudo {prog} runners prune /scratch/ywatanabe/runners", "plan only"),
            (
                "sudo {prog} runners prune /scratch/ywatanabe/runners --idle-days 2 --yes",
                "purge checkouts untouched for 2 days",
            ),
        ),
    ),
)
@click.argument(
    "roots", nargs=-1, required=True, type=click.Path(exists=True, file_okay=False)
)
@click.option(
    "--idle-days",
    type=click.FloatRange(min=1),
    default=3.0,
    show_default=True,
    help="A checkout is stale when nothing in it was modified for this long.",
)
@click.option(
    "--env-idle-minutes",
    type=click.FloatRange(min=10),
    default=60.0,
    show_default=True,
    help="Remove a left-over .venv from a recent checkout after this long.",
)
@click.option("--dry-run", is_flag=True, help="Preview only (wins over --yes).")
@click.option("--yes", "-y", "confirmed", is_flag=True, help="Actually purge.")
@click.option("--json", "as_json", is_flag=True, help="Emit JSON instead of text.")
def runners_prune_cmd(
    roots: tuple[str, ...],
    idle_days: float,
    env_idle_minutes: float,
    dry_run: bool,
    confirmed: bool,
    as_json: bool,
) -> None:
    from .._transfer._runner_workdirs import apply_runner_prune, plan_runner_prune

    plan = plan_runner_prune(
        list(roots), idle_days=idle_days, env_idle_minutes=env_idle_minutes
    )
    run = apply_runner_prune(plan) if confirmed and not dry_run else None
    payload = {**plan.to_dict(), "applied": run is not None, "run": run}
    click.echo(json.dumps(payload, indent=2) if as_json else _format(payload))
    if not plan.ready:
        raise SystemExit(EXIT_REFUSED)


def _format(p: dict) -> str:
    gib = 1024**3
    lines = [
        "scitex-storage runners prune",
        f"  roots:      {', '.join(p['roots'])}",
        f"  idle after: {p['idle_days']:g} days",
    ]
    for r in p["runners"]:
        job = " (running a job)" if r["busy"] else ""
        lines.append(
            f"  {r['work_dir']}: {len(r['candidates'])} stale, "
            f"{r['kept_recent']} recent, {len(r['environments'])} left-over .venv{job}"
        )
    for refusal in p["refusals"]:
        lines.append(f"  REFUSED: {refusal}")
    if p["run"]:
        run = p["run"]
        lines.append(
            f"  PURGED {len(run['purged'])} dirs, freed {run['bytes_freed'] / gib:.1f} GiB; "
            f"refused {len(run['refused'])}; busy runners {len(run['busy_runners'])}; log {run['log_path']}"
        )
    elif p["ready"]:
        lines.append(
            f"  {p['candidate_count']} stale checkouts, {p['environment_count']} left-over "
            ".venv (dry-run -- pass --yes to purge)"
        )
    return "\n".join(lines)


# EOF
