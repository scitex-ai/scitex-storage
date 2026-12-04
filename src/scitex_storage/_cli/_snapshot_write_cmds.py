#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Write verbs of ``scitex-storage snapshot``: init, create, copy, prune."""

from __future__ import annotations

from dataclasses import asdict

import click

from .._snapshot import (
    Repo,
    RetentionPolicy,
    SnapshotError,
    apply_create,
    apply_prune,
    copy_snapshots,
    init_repo,
    plan_create,
    plan_prune,
)
from ._compat import spec_command_kwargs
from ._snapshot_base import (
    EXIT_SNAPSHOT_REFUSED,
    GIB,
    MIB,
    SnapshotContext,
    applies,
    dry_run_option,
    emit,
    fail,
    snapshot_group,
    yes_option,
)


@snapshot_group.command(
    "init",
    **spec_command_kwargs(
        summary="Create a repository (refuses an existing one).",
        examples=(
            (
                "{prog} snapshot --repo /volume1/backups/restic/hub --password-file PW init --yes",
                "create the repository",
            ),
        ),
    ),
)
@click.option(
    "--chunker-from", default=None, help="Copy chunker params from this repository."
)
@click.option(
    "--chunker-from-password-file",
    default=None,
    type=click.Path(exists=True, dir_okay=False),
)
@click.option(
    "--require-mount",
    default=None,
    help="Refuse unless the repo is on this mounted fs.",
)
@yes_option
@dry_run_option
@click.pass_obj
def init_cmd(
    c: SnapshotContext,
    chunker_from,
    chunker_from_password_file,
    require_mount,
    yes,
    dry_run,
):
    if not applies(yes, dry_run):
        emit(
            {"applied": False, "repo": c.repo.location},
            c.as_json,
            f"WOULD INIT {c.repo.location} (pass --yes)",
        )
        return
    source = None
    if chunker_from:
        source = Repo(chunker_from, chunker_from_password_file or c.repo.password_file)
    try:
        repo_id = init_repo(c.repo, chunker_from=source, require_mount=require_mount)
    except SnapshotError as exc:
        fail(exc, c.as_json)
    emit(
        {"applied": True, "repo": c.repo.location, "id": repo_id},
        c.as_json,
        f"initialized {c.repo.location} ({repo_id[:8]})",
    )


@snapshot_group.command(
    "create",
    **spec_command_kwargs(
        summary="Snapshot SOURCES (refuses empty/shrunken sources and an unmounted repo disk).",
        examples=(
            (
                "{prog} snapshot --repo R --password-file PW create /opt/scitex/data/users --yes",
                "take a snapshot",
            ),
        ),
    ),
)
@click.argument("sources", nargs=-1, required=True)
@click.option("--exclude", "excludes", multiple=True, metavar="PATTERN")
@click.option("--tag", "tags", multiple=True)
@click.option(
    "--min-file-ratio",
    type=click.FloatRange(0, 1),
    default=0.5,
    show_default=True,
    help="Refuse when sources hold fewer files than this fraction of the "
    "previous snapshot.",
)
@click.option(
    "--require-mount",
    default=None,
    help="Refuse unless the repo is on this mounted fs.",
)
@yes_option
@dry_run_option
@click.pass_obj
def create_cmd(
    c: SnapshotContext,
    sources,
    excludes,
    tags,
    min_file_ratio,
    require_mount,
    yes,
    dry_run,
):
    try:
        plan = plan_create(
            sources,
            c.repo,
            excludes=excludes,
            tags=tags,
            min_file_ratio=min_file_ratio,
            require_mount=require_mount,
        )
        if not applies(yes, dry_run):
            verdict = (
                ("REFUSED: " + "; ".join(plan.refusals))
                if plan.refusals
                else "WOULD SNAPSHOT"
            )
            emit(
                {"applied": False, **asdict(plan)},
                c.as_json,
                f"{verdict} -- {plan.source_files} files ({plan.source_bytes / GIB:.2f} GiB); "
                f"previous {plan.previous_snapshot} had {plan.previous_files}",
            )
            if plan.refusals:
                raise SystemExit(EXIT_SNAPSHOT_REFUSED)
            return
        result = apply_create(
            plan, c.repo, status_path=c.status_file, timeout=c.timeout
        )
    except SnapshotError as exc:
        fail(exc, c.as_json)
    emit(
        {"applied": True, **asdict(result)},
        c.as_json,
        f"snapshot {result.snapshot_id}: {result.total_files} files, {result.files_new} new, "
        f"{result.files_changed} changed, {result.data_added / MIB:.1f} MiB added",
    )


@snapshot_group.command(
    "copy",
    **spec_command_kwargs(
        summary="Copy missing snapshots to a second repository, then check it.",
    examples=(("{prog} snapshot --repo R --password-file PW copy --to sftp:scitex-nas-02:restic/hub --yes", "copy to the second host"),),
    ),
)
@click.option("--to", "to_repo", required=True, help="Target repository.")
@click.option(
    "--to-password-file",
    default=None,
    type=click.Path(exists=True, dir_okay=False),
    help="Target password file (default: the source's).",
)
@click.option("--to-option", "to_options", multiple=True, metavar="KEY=VALUE")
@yes_option
@dry_run_option
@click.pass_obj
def copy_cmd(c: SnapshotContext, to_repo, to_password_file, to_options, yes, dry_run):
    target = Repo(to_repo, to_password_file or c.repo.password_file, tuple(to_options))
    if not applies(yes, dry_run):
        emit(
            {"applied": False, "from": c.repo.location, "to": to_repo},
            c.as_json,
            f"WOULD COPY {c.repo.location} -> {to_repo} (pass --yes)",
        )
        return
    try:
        facts = copy_snapshots(
            c.repo, target, status_path=c.status_file, timeout=c.timeout
        )
    except SnapshotError as exc:
        fail(exc, c.as_json)
    emit(
        {"applied": True, **facts},
        c.as_json,
        f"copied; {to_repo} latest {facts['target_latest']}",
    )


@snapshot_group.command(
    "prune",
    **spec_command_kwargs(
        summary="Age snapshots out by policy (refuses removing the newest or keeping too few).",
    examples=(("{prog} snapshot --repo R --password-file PW prune --yes", "keep 3 last, 14 daily, 8 weekly, 12 monthly"),),
    ),
)
@click.option("--keep-last", type=click.IntRange(min=1), default=3, show_default=True)
@click.option("--keep-daily", type=click.IntRange(min=0), default=14, show_default=True)
@click.option("--keep-weekly", type=click.IntRange(min=0), default=8, show_default=True)
@click.option(
    "--keep-monthly", type=click.IntRange(min=0), default=12, show_default=True
)
@click.option("--min-keep", type=click.IntRange(min=1), default=3, show_default=True)
@yes_option
@dry_run_option
@click.pass_obj
def prune_cmd(
    c: SnapshotContext,
    keep_last,
    keep_daily,
    keep_weekly,
    keep_monthly,
    min_keep,
    yes,
    dry_run,
):
    policy = RetentionPolicy(keep_last, keep_daily, keep_weekly, keep_monthly)
    try:
        plan = plan_prune(c.repo, policy, min_keep=min_keep)
        if not applies(yes, dry_run):
            verdict = (
                ("REFUSED: " + "; ".join(plan.refusals))
                if plan.refusals
                else "WOULD PRUNE"
            )
            emit(
                {"applied": False, **asdict(plan)},
                c.as_json,
                f"{verdict} -- keep {len(plan.keep)}, remove {len(plan.remove)}",
            )
            if plan.refusals:
                raise SystemExit(EXIT_SNAPSHOT_REFUSED)
            return
        apply_prune(plan, c.repo, policy, status_path=c.status_file, timeout=c.timeout)
    except SnapshotError as exc:
        fail(exc, c.as_json)
    emit(
        {"applied": True, **asdict(plan)},
        c.as_json,
        f"pruned: kept {len(plan.keep)}, removed {len(plan.remove)}",
    )


# EOF
