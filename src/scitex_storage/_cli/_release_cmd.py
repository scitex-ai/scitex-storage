#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""``scitex-storage release swap|rollback|list`` -- audited switch of a served release.

The CLI over :mod:`.._transfer._release`. ``swap`` and ``rollback`` are
dry-runs by default and write nothing; ``--yes`` plans again, writes the
audit record, and flips the link (or, with ``--record-only``, only records a
switch performed elsewhere). ``list`` reads the audit records back.

EXIT CODES, matching ``purge``:

  0   planned (dry-run, every guard passed), swapped, recorded, or listed
  18  refused: a guard failed, the served release was not changed
"""

from __future__ import annotations

import json

import click

from ._compat import spec_command_kwargs, spec_group_kwargs

EXIT_REFUSED = 18


@click.group(
    "release",
    **spec_group_kwargs(
        summary="Switch the served release of a dataset, audited and reversible.",
    ),
)
def release_group() -> None:
    pass


def _common(function):
    function = click.option(
        "--json", "as_json", is_flag=True, help="Emit JSON instead of text."
    )(function)
    function = click.option(
        "--yes", "-y", "confirmed", is_flag=True, help="Actually switch (or record)."
    )(function)
    function = click.option(
        "--dry-run",
        is_flag=True,
        help="Preview only (explicit spelling of the default; wins over --yes).",
    )(function)
    function = click.option(
        "--reason", required=True, help="Why the release changes (kept in the audit)."
    )(function)
    function = click.option(
        "--dataset", required=True, help="Dataset name, e.g. openalex ([A-Za-z0-9._-])."
    )(function)
    return function


@release_group.command(
    "swap",
    **spec_command_kwargs(
        summary="Point a dataset's 'current' symlink at a new release.",
        description=(
            "Flips --link atomically (a temporary symlink renamed over it) from "
            "--from to --to, after checking that --to exists, is non-empty, is "
            "not already current and lies inside an allowed --root (default: the "
            "link's directory), and that the link still points at --from. With "
            "--record-only nothing is touched: FROM and TO are names (e.g. "
            "PostgreSQL schemas renamed by hand) and only the audit is written. "
            "With --yes an fsynced audit record (who, host, when, both sides with "
            "sizes and a stat-only fingerprint, reason, rollback command) is "
            "written under ~/.scitex/scitex-storage/runtime/release-logs/ before "
            "the flip. Nothing is deleted. Defaults to a dry-run.",
        ),
        examples=(
            (
                "{prog} release swap --dataset openalex --link /data/openalex/current "
                "--from /data/openalex/2026-11 --to /data/openalex/2026-12 --reason 'monthly update'",
                "plan only",
            ),
            (
                "{prog} release swap --dataset openalex --link /data/openalex/current "
                "--to /data/openalex/2026-12 --keep-previous --reason 'monthly update' --yes",
                "audit, flip, keep current.previous",
            ),
            (
                "{prog} release swap --dataset openalex --record-only --from openalex_2026_11 "
                "--to openalex_2026_12 --reason 'schema rename' --yes",
                "record a switch done in PostgreSQL",
            ),
        ),
    ),
)
@_common
@click.option(
    "--to",
    "to",
    required=True,
    help="The new release (absolute path, or a name with --record-only).",
)
@click.option(
    "--from",
    "from_",
    default=None,
    help="The release being replaced (default: what --link points at).",
)
@click.option("--link", default=None, help="The 'current' symlink consumers read.")
@click.option(
    "--root",
    "roots",
    multiple=True,
    help="Allowed root for --to (repeatable; default: the link's directory).",
)
@click.option(
    "--record-only",
    is_flag=True,
    help="The switch was done elsewhere; only write the audit.",
)
@click.option(
    "--keep-previous",
    is_flag=True,
    help="Also point <link>.previous at the outgoing release.",
)
@click.option(
    "--no-measure",
    is_flag=True,
    help="Skip the stat-only size/fingerprint walk of both sides.",
)
def release_swap_cmd(
    dataset,
    reason,
    dry_run,
    confirmed,
    as_json,
    to,
    from_,
    link,
    roots,
    record_only,
    keep_previous,
    no_measure,
) -> None:
    from .._transfer._release import plan_release_swap

    plan = plan_release_swap(
        dataset,
        to=to,
        from_=from_,
        link=link,
        roots=roots,
        reason=reason,
        record_only=record_only,
        keep_previous=keep_previous,
        measure=not no_measure,
    )
    _finish(plan, confirmed and not dry_run, as_json)


@release_group.command(
    "rollback",
    **spec_command_kwargs(
        summary="Switch back to the release before the latest recorded change.",
        description=(
            "Reads the newest applied record for --dataset (and --link, when "
            "given) and swaps from its TO back to its FROM, with the same guards "
            "and audit as `release swap` (operation `rollback`, `rolls_back` = "
            "that record's id). A record-only change must be reverted where it "
            "was made; then `rollback --record-only --yes` records it. Running "
            "rollback twice returns to where you started. Defaults to a dry-run.",
        ),
        examples=(
            (
                "{prog} release rollback --dataset openalex --reason 'bad release'",
                "plan only",
            ),
            (
                "{prog} release rollback --dataset openalex --reason 'bad release' --yes",
                "audit, flip back",
            ),
        ),
    ),
)
@_common
@click.option("--link", default=None, help="Restrict to records for this link.")
@click.option(
    "--root", "roots", multiple=True, help="Allowed roots (default: those recorded)."
)
@click.option(
    "--record-only", is_flag=True, help="The revert was done elsewhere; only record it."
)
@click.option(
    "--no-measure", is_flag=True, help="Skip the stat-only size/fingerprint walk."
)
def release_rollback_cmd(
    dataset, reason, dry_run, confirmed, as_json, link, roots, record_only, no_measure
) -> None:
    from .._transfer._release import plan_release_rollback

    plan = plan_release_rollback(
        dataset,
        reason=reason,
        link=link,
        roots=roots,
        record_only=record_only,
        measure=not no_measure,
    )
    _finish(plan, confirmed and not dry_run, as_json)


@release_group.command(
    "list",
    **spec_command_kwargs(
        summary="List recorded release changes, newest first.",
        examples=(
            ("{prog} release list", "every dataset"),
            ("{prog} release list --dataset openalex --json", "one dataset, JSON"),
        ),
    ),
)
@click.option("--dataset", default=None, help="Only this dataset.")
@click.option(
    "--limit", type=int, default=20, show_default=True, help="At most this many."
)
@click.option("--json", "as_json", is_flag=True, help="Emit JSON instead of text.")
def release_list_cmd(dataset, limit, as_json) -> None:
    from .._transfer._release_log import list_releases

    records = list_releases(dataset)[: max(limit, 0)]
    if as_json:
        click.echo(json.dumps({"records": records}, indent=2))
        return
    if not records:
        click.echo("no release changes recorded")
        return
    for r in records:
        click.echo(
            f"{r['id']}  {r.get('dataset')}  {r.get('operation')}/{r.get('mode')}  "
            f"{r.get('status')}  {(r.get('from') or {}).get('ref')} -> "
            f"{(r.get('to') or {}).get('ref')}  {r.get('user')}@{r.get('host')}"
        )


def _finish(plan, apply: bool, as_json: bool) -> None:
    from .._transfer._release import ReleaseRefusedError, apply_release_swap

    audit = refused = None
    if apply:
        try:
            audit = apply_release_swap(plan)
        except ReleaseRefusedError as exc:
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


def _format(p: dict) -> str:
    lines = [
        f"scitex-storage release {p['operation']} ({p['mode']})",
        f"  dataset: {p['dataset']}",
        f"  link:    {p['link'] or '-'}",
        f"  from:    {p['from_ref'] or '-'}{_size(p['from_side'])}",
        f"  to:      {p['to_ref'] or '-'}{_size(p['to_side'])}",
        f"  reason:  {p['reason']}",
    ]
    if p["refused"]:
        lines.append(f"  REFUSED: {p['refused']}")
    elif not p["applied"]:
        lines.append("  (dry-run -- pass --yes to re-check, audit, and switch)")
    else:
        a = p["audit"]
        lines.append(f"  {a['status'].upper()}: audit {a['audit_log']}")
        lines.append(
            f"  undo:    {a['rollback_command'] or '(first release; nothing before it)'}"
        )
    return "\n".join(lines)


def _size(side: dict) -> str:
    if "apparent_bytes" not in side:
        return ""
    return (
        f"  ({side['entries']:,} entries, {side["apparent_bytes"] / 2**30:.2f} GiB)"
    )


# EOF
