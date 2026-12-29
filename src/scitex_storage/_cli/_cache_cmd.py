#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""``scitex-storage cache prune`` -- a package manager's own pruning, on record.

The CLI over :mod:`.._transfer._cache_prune`. Dry-run by default.

EXIT CODES, matching ``purge``/``docker reclaim``:

  0   planned (dry-run) or pruned
  18  refused: nothing was started
  19  the manager's command failed (see the audit)
"""

from __future__ import annotations

import json

import click

from .._transfer._cache_prune import DEFAULT_OLDER_THAN_DAYS, MANAGERS
from ._compat import spec_command_kwargs, spec_group_kwargs

EXIT_REFUSED = 18
EXIT_FAILED = 19


@click.group(
    "cache",
    **spec_group_kwargs(summary="Package-manager caches (uv, pip, npm, apptainer)."),
)
def cache_group() -> None:
    pass


@cache_group.command(
    "prune",
    **spec_command_kwargs(
        summary="Run a package manager's own cache pruning, audited.",
        description=(
            "Nothing is deleted by scitex-storage itself: the manager's command "
            "runs. uv: `uv cache prune` (unreferenced entries; uv waits for its "
            "own lock, never --force). The others take no lock. pip: "
            "`pip cache purge` (the whole cache). npm: `npm cache verify` "
            "(unreferenced entries). apptainer: `apptainer cache clean --days N`. "
            "With --yes an fsynced record under "
            "~/.scitex/scitex-storage/runtime/cache-prune-logs/ precedes the "
            "command and then gets the size and free space before and after, as "
            "measured on disk. Defaults to a dry-run."
        ),
        examples=(
            ("{prog} cache prune uv --reason 'disk at 95%'", "size and command only"),
            ("{prog} cache prune uv --reason 'disk at 95%' --yes", "record and prune"),
        ),
    ),
)
@click.argument("manager", type=click.Choice(sorted(MANAGERS)))
@click.option("--reason", required=True, help="Why now (kept in the audit).")
@click.option(
    "--older-than-days",
    type=click.IntRange(min=1),
    default=DEFAULT_OLDER_THAN_DAYS,
    show_default=True,
    help="apptainer only: keep entries younger than this.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Preview only (explicit spelling of the default; wins over --yes).",
)
@click.option("--yes", "-y", "confirmed", is_flag=True, help="Actually prune.")
@click.option("--json", "as_json", is_flag=True, help="Emit JSON instead of text.")
def cache_prune_cmd(
    manager: str,
    reason: str,
    older_than_days: int,
    dry_run: bool,
    confirmed: bool,
    as_json: bool,
) -> None:
    from .._transfer._cache_prune import (
        CachePruneRefusedError,
        apply_cache_prune,
        plan_cache_prune,
    )

    plan = plan_cache_prune(manager, reason=reason, older_than_days=older_than_days)
    audit, refused = None, None
    if confirmed and not dry_run:
        try:
            audit = apply_cache_prune(plan)
        except CachePruneRefusedError as exc:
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
    if audit is not None and audit["status"] == "failed":
        raise SystemExit(EXIT_FAILED)


def _format(p: dict) -> str:
    gib = 1024**3
    lines = [
        f"scitex-storage cache prune {p['manager']}",
        f"  cache:    {p['cache_dir'] or 'unknown'}",
        f"  holds:    {p['allocated_bytes'] / gib:.1f} GiB in {p['entries']:,} entries",
        f"  removes:  {p['removes']}",
        f"  command:  {' '.join(p['command']) or '-'}",
    ]
    audit = p["audit"]
    if p["refused"]:
        lines.append(f"  REFUSED: {p['refused']}")
    elif audit is None:
        lines.append("  (dry-run -- pass --yes to record and prune)")
    elif audit["status"] == "nothing-to-do":
        lines.append("  nothing to do: the cache does not exist")
    else:
        word = "PRUNED" if audit["status"] == "pruned" else "FAILED"
        lines.append(
            f"  {word}: freed {audit['bytes_freed'] / gib:.1f} GiB in "
            f"{audit['seconds']}s; audit {audit['audit_log']}"
        )
        if word == "FAILED":
            lines.append(f"  {audit['output']}")
    return "\n".join(lines)


# EOF
