#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""``scitex-storage docker reclaim`` -- audited reclaim of disposable Docker state.

The CLI over :mod:`.._transfer._docker_reclaim`. Dry-run by default; ``--yes``
plans again, writes the audit record, removes dangling images and anonymous
volumes one by one, prunes old idle build cache, and records free space of
the Docker root.

EXIT CODES, matching ``purge``/``retire``:

  0   planned (dry-run) or removed
  18  refused: a guard failed, nothing was removed
  19  partial: some objects could not be removed (see the audit)
"""

from __future__ import annotations

import json

import click

from ._compat import spec_command_kwargs, spec_group_kwargs

EXIT_REFUSED = 18
EXIT_PARTIAL = 19
_KINDS = ("build-cache", "images", "volumes")


@click.group(
    "docker",
    **spec_group_kwargs(
        summary="Disposable Docker state (build cache, images, volumes)."
    ),
)
def docker_group() -> None:
    pass


@docker_group.command(
    "reclaim",
    **spec_command_kwargs(
        summary=(
            "Remove old build cache, dangling images and anonymous volumes, audited."
        ),
        description=(
            "Build cache: idle BuildKit records last used at least "
            "--older-than-hours ago (`docker builder prune --filter until=`). "
            "Images: dangling images that old and referenced by NO container "
            "in any state (`docker image rm`, never --force). Volumes: dangling "
            "volumes labelled com.docker.volume.anonymous by the daemon and that "
            "old (`docker volume rm`); named volumes are only listed. Running "
            "containers, their images and volumes in use are never touched. "
            "With --yes it plans again, removes only objects present in both "
            "plans, writes an fsynced audit record under "
            "~/.scitex/scitex-storage/runtime/docker-reclaim-logs/ before the "
            "first removal, and records free space before and after on the "
            "Docker root and, with the containerd image store, the containerd "
            "root. Nothing can be restored. Defaults to a dry-run."
        ),
        examples=(
            ("{prog} docker reclaim --reason 'CI leftovers'", "plan only"),
            (
                "{prog} docker reclaim --older-than-hours 48 --kind images "
                "--kind build-cache --reason 'CI leftovers' --yes",
                "plan again, audit, remove",
            ),
        ),
    ),
)
@click.option(
    "--older-than-hours",
    type=float,
    default=24.0,
    show_default=True,
    help="Only objects created (images, volumes) or last used (cache) this long ago.",
)
@click.option(
    "--kind",
    "kinds",
    type=click.Choice(_KINDS),
    multiple=True,
    help="Restrict to these kinds (repeatable). Default: all three.",
)
@click.option(
    "--reason", required=True, help="Why these are disposable (kept in the audit)."
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Preview only (explicit spelling of the default; wins over --yes).",
)
@click.option("--yes", "-y", "confirmed", is_flag=True, help="Actually remove.")
@click.option("--json", "as_json", is_flag=True, help="Emit JSON instead of text.")
def docker_reclaim_cmd(
    older_than_hours: float,
    kinds: tuple[str, ...],
    reason: str,
    dry_run: bool,
    confirmed: bool,
    as_json: bool,
) -> None:
    from .._transfer._docker_reclaim import (
        DockerReclaimRefusedError,
        apply_docker_reclaim,
        plan_docker_reclaim,
    )

    plan = plan_docker_reclaim(
        reason=reason,
        older_than_hours=older_than_hours,
        kinds=kinds or _KINDS,
    )
    audit = None
    refused = None
    if confirmed and not dry_run:
        try:
            audit = apply_docker_reclaim(plan)
        except DockerReclaimRefusedError as exc:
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
    gb = 1e9
    lines = [
        "scitex-storage docker reclaim",
        f"  docker root:  {p['docker_root']}",
        f"  measured on:  {', '.join(p['storage_roots']) or '-'}",
        f"  reason:       {p['reason']}",
        f"  older than:   {p['older_than_hours']:g} h",
    ]
    for kind in p["kinds"]:
        lines.append(
            f"  {kind + ':':13} {p['counts'][kind]:,} candidates, "
            f"~{p['estimated_bytes'][kind] / gb:.1f} GB estimated; "
            f"{p['kept_recent'].get(kind, 0):,} too recent or in use"
        )
    if p["kept_in_use_images"]:
        lines.append(
            f"  kept:         {len(p['kept_in_use_images']):,} "
            "dangling images used by a container"
        )
    if p["kept_named_volumes"]:
        lines.append(
            f"  kept:         {len(p['kept_named_volumes']):,} "
            "named dangling volumes (never removed)"
        )
        for name in p["kept_named_volumes"][:20]:
            lines.append(f"    named: {name}")
    if p["refused"]:
        lines.append(f"  REFUSED: {p['refused']}")
    elif not p["applied"]:
        lines.append("  (dry-run -- pass --yes to re-check, audit, and remove)")
    else:
        a = p["audit"]
        freed = a.get("bytes_freed")
        counts = ", ".join(f"{k} {len(v):,}" for k, v in a["removed"].items())
        lines.append(
            f"  REMOVED: {counts}; failed {len(a['failed']):,}; "
            f"freed {(freed or 0) / gb:.1f} GB in {a['seconds']}s; "
            f"audit {a['audit_log']}"
        )
    return "\n".join(lines)


# EOF
