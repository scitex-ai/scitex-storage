#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""``scitex-storage snapshot validate-files``: every file read back and compared."""

from __future__ import annotations

import click

from .._snapshot import SnapshotError, validate_files, write_list
from ._compat import spec_command_kwargs
from ._snapshot_base import (
    EXIT_SNAPSHOT_COVERAGE,
    SnapshotContext,
    emit,
    fail,
    snapshot_group,
)


@snapshot_group.command(
    "validate-files",
    **spec_command_kwargs(
        summary="Read EVERY file of a directory back and compare it with the disk.",
        description=(
            "Streams DIRECTORY out of the snapshot, hashes each file and compares "
            "it with the file on disk; --out writes one line per file (path, "
            "sha256, size, verified, reason). Use it before originals are "
            "deleted: count allows a small shortfall and restore-test proves a "
            "sample. It deletes nothing. Exit 44 unless every file on disk is "
            "verified."
        ),
        examples=(
            (
                "{prog} snapshot --repo R --password-file PW validate-files "
                "/data/mail/2023 --out /data/mail/2023.verified.jsonl",
                "list which files are safely stored",
            ),
        ),
    ),
)
@click.argument("directory", type=click.Path())
@click.option("--snapshot", default="latest", show_default=True)
@click.option(
    "--out",
    type=click.Path(dir_okay=False),
    default=None,
    help="Write the list here (JSON lines, readable by the owner only).",
)
@click.option("--json", "local_json", is_flag=True, help="Emit JSON.")
@click.pass_obj
def validate_files_cmd(c: SnapshotContext, directory, snapshot, out, local_json):
    as_json = c.as_json or local_json
    try:
        report = validate_files(c.repo, directory, snapshot=snapshot)
    except SnapshotError as exc:
        fail(exc, as_json)
    if out:
        write_list(report, out)
    facts = {
        "ok": report.ok,
        "snapshot": report.snapshot,
        "path": report.path,
        "on_disk": report.on_disk,
        "verified": report.verified,
        "list": out,
        "not_verified": [r for r in report.rows if not r["verified"]][:20],
    }
    emit(facts, as_json, f"snapshot {report.snapshot}: {report.summary()}")
    if not report.ok:
        raise SystemExit(EXIT_SNAPSHOT_COVERAGE)


# EOF
