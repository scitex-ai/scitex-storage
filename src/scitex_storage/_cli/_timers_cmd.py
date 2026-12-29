#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""``scitex-storage timers install|list|remove`` -- scheduled jobs as systemd timers."""

from __future__ import annotations

import json
import shlex

import click

from ._compat import spec_command_kwargs, spec_group_kwargs


@click.group(
    "timers",
    **spec_group_kwargs(summary="Install scitex-storage jobs as systemd timers."),
)
def timers_group() -> None:
    pass


@timers_group.command(
    "install",
    **spec_command_kwargs(
        summary="Render and enable a .service/.timer pair for one job.",
        description=(
            "JOB is one of: alarm, runners-prune, sweep-restorable, tier, maintenance, placement-validate, "
            "docker-reclaim. Each runs through `job run`, so its outcome lands in "
            "runtime/jobs/NAME.json for `alarm --job-status`. --args is the job's own argument string; "
            "mutating jobs get --yes appended, every job gets --json. The unit "
            "runs THIS installation's scitex-storage. --scope user writes "
            "~/.config/systemd/user; --scope system writes /etc/systemd/system "
            "and runs as root (needed by runners-prune, which must inspect every "
            "process). Units carry a marker; an existing unit without it is "
            "never overwritten. Dry-run prints both units."
        ),
        examples=(
            (
                "sudo {prog} timers install runners-prune --scope system --every 1h "
                "--args '/scratch/ywatanabe/runners --idle-days 2' --yes",
                "hourly stale-checkout purge on a CI host",
            ),
            (
                "{prog} timers install alarm --name alarm-scratch --every 10min "
                "--env-file /home/u/.scitex/scitex-storage/alarm-scratch.env "
                "--args '--path /scratch --warn-free-gib 100 --crit-free-gib 30 --notify email' --yes",
                "free-space alarm on /scratch",
            ),
        ),
    ),
)
@click.argument("job")
@click.option("--name", default=None, help="Unit name suffix (default: JOB).")
@click.option(
    "--args", "args_text", default="", help="Arguments for the job, as one string."
)
@click.option(
    "--every", default="1h", show_default=True, help="Interval: 30min, 1h, 6h, 1d."
)
@click.option(
    "--scope", type=click.Choice(["user", "system"]), default="user", show_default=True
)
@click.option(
    "--env-file", default=None, help="Absolute EnvironmentFile for the service."
)
@click.option(
    "--executable", default=None, help="scitex-storage to run (default: this one)."
)
@click.option(
    "--dry-run", is_flag=True, help="Preview only (the default; wins over --yes)."
)
@click.option(
    "--yes", "-y", "confirmed", is_flag=True, help="Write and enable the units."
)
@click.option("--json", "as_json", is_flag=True, help="Emit JSON instead of text.")
def timers_install_cmd(
    job,
    name,
    args_text,
    every,
    scope,
    env_file,
    executable,
    dry_run,
    confirmed,
    as_json,
):
    from .._timers import apply_timer, plan_timer

    confirmed = confirmed and not dry_run
    plan = plan_timer(
        job,
        name=name,
        args=shlex.split(args_text),
        every=every,
        scope=scope,
        executable=executable,
        env_file=env_file,
    )
    if not plan.ready:
        raise click.ClickException("; ".join(plan.refusals))
    result = apply_timer(plan) if confirmed else None
    if as_json:
        click.echo(
            json.dumps(
                {
                    "unit": plan.unit,
                    "unit_dir": plan.unit_dir,
                    "service": plan.service_text,
                    "timer": plan.timer_text,
                    "applied": result,
                },
                indent=2,
            )
        )
        return
    click.echo(f"# {plan.unit_dir}/{plan.unit}.service\n{plan.service_text}")
    click.echo(f"# {plan.unit_dir}/{plan.unit}.timer\n{plan.timer_text}")
    if result is None:
        click.echo("(dry-run -- pass --yes to write and enable)")
    else:
        click.echo(
            f"written: {', '.join(result['written'])}; enabled: {result['enabled']}"
            + (f" ({result['systemctl']})" if result["systemctl"] else "")
        )
        if not result["enabled"]:
            raise SystemExit(1)


@timers_group.command(
    "list",
    **spec_command_kwargs(
        summary="List timers written by `timers install`.",
        examples=(("sudo {prog} timers list --scope system", "managed system timers"),),
    ),
)
@click.option(
    "--scope", type=click.Choice(["user", "system"]), default="user", show_default=True
)
@click.option("--json", "as_json", is_flag=True, help="Emit JSON instead of text.")
def timers_list_cmd(scope, as_json):
    from .._timers import list_timers

    rows = list_timers(scope)
    if as_json:
        click.echo(json.dumps(rows, indent=2))
        return
    for row in rows:
        click.echo(f"{row['unit']}\t{row['exec']}")


@timers_group.command(
    "remove",
    **spec_command_kwargs(
        summary="Disable and delete one managed timer.",
        examples=(
            (
                "sudo {prog} timers remove runners-prune --scope system --yes",
                "remove one pair",
            ),
        ),
    ),
)
@click.argument("name")
@click.option(
    "--scope", type=click.Choice(["user", "system"]), default="user", show_default=True
)
@click.option(
    "--dry-run", is_flag=True, help="Preview only (the default; wins over --yes)."
)
@click.option("--yes", "-y", "confirmed", is_flag=True, help="Actually remove.")
def timers_remove_cmd(name, scope, dry_run, confirmed):
    from .._timers import remove_timer

    if dry_run or not confirmed:
        click.echo(
            f"would disable and delete scitex-storage-{name}.{{timer,service}} ({scope}); pass --yes"
        )
        return
    for path in remove_timer(name, scope):
        click.echo(f"removed {path}")


# EOF
