#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""``scitex-storage docker-volumes prune`` -- audited removal of orphaned anonymous volumes.

The CLI over :mod:`.._transfer._docker_volumes`. Dry-run by default; ``--yes``
plans again, writes the audit record, removes each volume with
``docker volume rm``, and records free space of the Docker root.

EXIT CODES, matching ``purge``/``retire``:

  0   planned (dry-run) or removed
  18  refused: a guard failed, nothing was removed
  19  partial: some volumes could not be removed (see the audit)
"""

from __future__ import annotations

import json

import click

from ._compat import spec_command_kwargs, spec_group_kwargs

EXIT_REFUSED = 18
EXIT_PARTIAL = 19


@click.group(
    "docker-volumes",
    **spec_group_kwargs(summary="Orphaned anonymous Docker volume cleanup."),
)
def docker_volumes_group() -> None:
    pass


@docker_volumes_group.command(
    "prune",
    **spec_command_kwargs(
        summary="Remove dangling ANONYMOUS Docker volumes older than N days, audited.",
        description=(
            "Candidates are volumes Docker reports as dangling (no container "
            "references them) AND labels com.docker.volume.anonymous AND that "
            "were created at least --older-than-days ago. Named volumes are "
            "never removed, only listed. With --yes it plans again, writes an "
            "fsynced audit record under "
            "~/.scitex/scitex-storage/runtime/docker-volume-prune-logs/ before "
            "the first removal, runs `docker volume rm` per volume, and records "
            "free space of the Docker root before and after. Nothing can be "
            "restored. Run as root to measure sizes. Defaults to a dry-run."
        ),
        examples=(
            (
                "sudo {prog} docker-volumes prune --reason 'CI leftovers'",
                "plan only, sizes measured",
            ),
            (
                "sudo {prog} docker-volumes prune --older-than-days 3 --reason 'CI leftovers' --yes",
                "plan again, audit, remove",
            ),
        ),
    ),
)
@click.option(
    "--older-than-days",
    type=float,
    default=7.0,
    show_default=True,
    help="Only volumes created at least this long ago.",
)
@click.option(
    "--reason", required=True, help="Why these are disposable (kept in the audit)."
)
@click.option(
    "--max-items", type=int, default=None, help="Remove at most N (oldest first)."
)
@click.option("--no-measure", is_flag=True, help="Skip per-volume size measurement.")
@click.option(
    "--dry-run",
    is_flag=True,
    help="Preview only (explicit spelling of the default; wins over --yes).",
)
@click.option("--yes", "-y", "confirmed", is_flag=True, help="Actually remove.")
@click.option("--json", "as_json", is_flag=True, help="Emit JSON instead of text.")
def docker_volumes_prune_cmd(
    older_than_days: float,
    reason: str,
    max_items: int | None,
    no_measure: bool,
    dry_run: bool,
    confirmed: bool,
    as_json: bool,
) -> None:
    from .._transfer._docker_volumes import (
        VolumePruneRefusedError,
        apply_volume_prune,
        plan_volume_prune,
    )

    plan = plan_volume_prune(
        reason=reason,
        older_than_days=older_than_days,
        max_items=max_items,
        measure=not no_measure,
    )
    audit = None
    refused = None
    if confirmed and not dry_run:
        try:
            audit = apply_volume_prune(plan)
        except VolumePruneRefusedError as exc:
            refused = str(exc)
    elif not plan.ready:
        refused = "; ".join(plan.refusals)

    payload = {
        **plan.to_dict(),
        "applied": audit is not None,
        "refused": refused,
        "audit": audit,
    }
    click.echo(json.dumps(payload, indent=2) if as_json else _format(payload))
    if refused:
        raise SystemExit(EXIT_REFUSED)
    if audit is not None and audit.get("failed"):
        raise SystemExit(EXIT_PARTIAL)


def _format(p: dict) -> str:
    gib = 1024**3
    lines = [
        "scitex-storage docker-volumes prune",
        f"  docker root:  {p['docker_root']}",
        f"  reason:       {p['reason']}",
        f"  candidates:   {p['candidate_count']:,} anonymous dangling volumes older than "
        f"{p['older_than_days']:g} days",
        f"  measured:     {p['measured_bytes'] / gib:.1f} GiB"
        + (
            f"  ({p['unmeasured']:,} unreadable -- run as root)"
            if p["unmeasured"]
            else ""
        ),
        f"  kept:         {len(p['kept_named']):,} named (never removed), "
        f"{p['kept_recent']:,} too recent",
    ]
    for name in p["kept_named"][:20]:
        lines.append(f"    named: {name}")
    if p["refused"]:
        lines.append(f"  REFUSED: {p['refused']}")
    elif not p["applied"]:
        lines.append("  (dry-run -- pass --yes to re-check, audit, and remove)")
    else:
        a = p["audit"]
        freed = a.get("bytes_freed")
        lines.append(
            f"  REMOVED: {len(a['removed']):,} volumes, failed {len(a['failed']):,}; "
            f"freed {(freed or 0) / gib:.1f} GiB in {a['seconds']}s; audit {a['audit_log']}"
        )
    return "\n".join(lines)


# EOF
