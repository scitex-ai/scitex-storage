#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Check/prove verbs of ``scitex-storage snapshot``: validate, restore-test,
restore, status, mark-failed."""

from __future__ import annotations

from dataclasses import asdict

import click

from .._snapshot import (
    STAGES,
    SnapshotError,
    record_stage,
    repo_status,
    restore,
    restore_test,
    verify_repo,
)
from ._compat import spec_command_kwargs
from ._snapshot_base import (
    EXIT_RESTORE_TEST_FAILED,
    SnapshotContext,
    applies,
    dry_run_option,
    emit,
    fail,
    snapshot_group,
    yes_option,
)

_json_option = click.option("--json", "local_json", is_flag=True, help="Emit JSON.")


@snapshot_group.command(
    "validate",
    **spec_command_kwargs(
        summary="restic check, optionally reading a subset of the data.",
        examples=(
            (
                "{prog} snapshot --repo R --password-file PW validate --read-data-subset 10%",
                "check metadata and read 10% of the data",
            ),
        ),
    ),
)
@click.option(
    "--read-data-subset",
    default=None,
    metavar="N%|n/t",
    help="Also read and check this subset of pack data (e.g. 10%).",
)
@_json_option
@click.pass_obj
def validate_cmd(c: SnapshotContext, read_data_subset, local_json):
    as_json = c.as_json or local_json
    try:
        detail = verify_repo(
            c.repo,
            read_data_subset=read_data_subset,
            status_path=c.status_file,
            timeout=c.timeout,
        )
    except SnapshotError as exc:
        fail(exc, as_json)
    emit({"ok": True, "detail": detail}, as_json, detail)


@snapshot_group.command(
    "restore-test",
    **spec_command_kwargs(
        summary="Restore a random tenant + sample into scratch and prove it (sha256, git fsck).",
        description=(
            "Writes only into a fresh directory under --scratch that it marks and "
            "removes afterwards. Previews by default; --yes runs it. Exit 42 when "
            "anything is missing or differs."
        ),
        examples=(
            (
                "{prog} snapshot --repo R --password-file PW restore-test "
                "--scratch /volume1/backups/restore-test --yes",
                "weekly restore test",
            ),
        ),
    ),
)
@click.option(
    "--scratch",
    required=True,
    type=click.Path(file_okay=False),
    help="Directory under which a fresh scratch dir is created.",
)
@click.option("--sample", type=click.IntRange(min=1), default=200, show_default=True)
@click.option(
    "--seed", type=int, default=None, help="Random seed (reproducible picks)."
)
@click.option(
    "--keep-scratch", is_flag=True, help="Leave the restored tree for inspection."
)
@click.option(
    "--stall-minutes",
    type=click.FloatRange(min=0.1),
    default=10.0,
    show_default=True,
    help="Kill restic and FAIL when it reads/writes under 1 MiB for this long.",
)
@yes_option
@dry_run_option
@click.pass_obj
def restore_test_cmd(
    c: SnapshotContext, scratch, sample, seed, keep_scratch, stall_minutes, yes, dry_run
):
    if not applies(yes, dry_run):
        emit(
            {"applied": False, "scratch": scratch, "sample": sample},
            c.as_json,
            f"WOULD RESTORE-TEST latest into a fresh dir under {scratch} (pass --yes)",
        )
        return
    try:
        result = restore_test(
            c.repo,
            scratch,
            sample=sample,
            seed=seed,
            status_path=c.status_file,
            keep_scratch=keep_scratch,
            timeout=c.timeout,
            stall_seconds=stall_minutes * 60,
        )
    except SnapshotError as exc:
        fail(exc, c.as_json)
    emit(
        {"ok": result.ok, **asdict(result)},
        c.as_json,
        f"restore test {'PASSED' if result.ok else 'FAILED'}: {result.summary()}",
    )
    if not result.ok:
        raise SystemExit(EXIT_RESTORE_TEST_FAILED)


@snapshot_group.command(
    "restore",
    **spec_command_kwargs(
        summary="Restore a snapshot into an EMPTY target directory (never overwrites).",
        examples=(
            (
                "{prog} snapshot --repo R --password-file PW restore latest "
                "--target /volume1/backups/restore/incident --yes",
                "restore into an empty directory",
            ),
        ),
    ),
)
@click.argument("snapshot", default="latest")
@click.option("--target", required=True, type=click.Path(file_okay=False))
@click.option(
    "--include",
    "includes",
    multiple=True,
    help="Snapshot-internal path to restore (repeatable; default: everything).",
)
@yes_option
@dry_run_option
@click.pass_obj
def restore_cmd(c: SnapshotContext, snapshot, target, includes, yes, dry_run):
    if not applies(yes, dry_run):
        emit(
            {"applied": False, "snapshot": snapshot, "target": target},
            c.as_json,
            f"WOULD RESTORE {snapshot} -> {target} (pass --yes)",
        )
        return
    try:
        out = restore(
            c.repo, target, snapshot=snapshot, includes=includes, timeout=c.timeout
        )
    except SnapshotError as exc:
        fail(exc, c.as_json)
    emit(
        {"applied": True, "target": str(out)},
        c.as_json,
        f"restored {snapshot} into {out} (verified)",
    )


@snapshot_group.command(
    "status",
    **spec_command_kwargs(
        summary="Newest snapshot and recorded stage verdicts.",
        examples=(
            (
                "{prog} snapshot --repo R --password-file PW --status-file S status --json",
                "show the latest snapshot",
            ),
        ),
    ),
)
@_json_option
@click.pass_obj
def status_cmd(c: SnapshotContext, local_json):
    as_json = c.as_json or local_json
    try:
        facts = repo_status(c.repo, status_path=c.status_file)
    except SnapshotError as exc:
        fail(exc, as_json)
    human = (
        f"{facts['repo']}: latest {facts['latest']} at "
        f"{facts['latest_time']}, {facts['latest_files']} files"
    )
    create = ((facts.get("status") or {}).get("stages") or {}).get("create") or {}
    if create:
        verdict = "ok" if create.get("ok") else "FAILED"
        human += (
            f"\nlast create ({create.get('at')}): {verdict}: {create.get('detail')}"
        )
    emit(facts, as_json, human)


@snapshot_group.command(
    "mark-failed",
    **spec_command_kwargs(
        summary="Mark a stage failed in the status file (for systemd OnFailure=).",
        examples=(
            (
                "{prog} snapshot --repo R --password-file PW --status-file S "
                "mark-failed --detail scitex-backup-snapshot.service",
                "mark the run failed",
            ),
        ),
    ),
)
@click.option("--stage", type=click.Choice(STAGES), default="unit", show_default=True)
@click.option("--detail", required=True, help="What failed (e.g. the unit name).")
@click.pass_obj
def mark_failed_cmd(c: SnapshotContext, stage, detail):
    if not c.status_file:
        raise click.UsageError(
            "--status-file (or $SCITEX_STORAGE_SNAPSHOT_STATUS) is required"
        )
    record_stage(c.status_file, stage, False, detail)
    emit(
        {"recorded": True, "stage": stage, "detail": detail},
        c.as_json,
        f"marked failed: {stage}: {detail}",
    )


@snapshot_group.command(
    "mark-succeeded",
    **spec_command_kwargs(
        summary="Mark a stage succeeded (the unit's last ExecStart=).",
        examples=(
            (
                "{prog} snapshot --repo R --password-file PW --status-file S "
                "mark-succeeded --detail scitex-backup-snapshot.service",
                "mark the whole scheduled run successful",
            ),
        ),
    ),
)
@click.option("--stage", type=click.Choice(STAGES), default="unit", show_default=True)
@click.option("--detail", required=True, help="What succeeded (e.g. the unit name).")
@click.pass_obj
def mark_succeeded_cmd(c: SnapshotContext, stage, detail):
    if not c.status_file:
        raise click.UsageError(
            "--status-file (or $SCITEX_STORAGE_SNAPSHOT_STATUS) is required"
        )
    record_stage(c.status_file, stage, True, detail)
    emit(
        {"recorded": True, "stage": stage, "detail": detail},
        c.as_json,
        f"marked succeeded: {stage}: {detail}",
    )


# EOF
