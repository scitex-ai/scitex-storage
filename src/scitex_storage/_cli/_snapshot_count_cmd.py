#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""``scitex-storage snapshot count``: does a snapshot contain PATH? Counts only.

Answers from ``restic --no-lock ls`` (files, bytes, dirs per path), so nobody
needs a restore to check what a snapshot holds. ``--compare-live`` also
judges each path against a stat-only count of the live tree, exactly as
``create`` does after every backup.
"""

from __future__ import annotations

import click

from .._snapshot import DEFAULT_COVERAGE_TOLERANCE, SnapshotError, coverage_report
from .._snapshot._coverage import FINDING_TEXT
from ._compat import spec_command_kwargs
from ._snapshot_base import (
    EXIT_SNAPSHOT_COVERAGE,
    GIB,
    SnapshotContext,
    emit,
    fail,
    snapshot_group,
)


def _row_line(row: dict) -> str:
    if not row["present"]:
        return f"{row['path']}: ABSENT from the snapshot"
    line = (
        f"{row['path']}: {row['files']} files, {row['bytes'] / GIB:.3f} GiB "
        f"({row['bytes']} B), {row['dirs']} dirs"
    )
    live = row.get("live")
    if live is not None:
        if "live_files_before" in live:
            line += (
                f"; live {live['live_files_before']} files, "
                f"{live['live_bytes_before']} B"
            )
        line += " -- ok" if live["ok"] else f" -- SHORT: {', '.join(live['problems'])}"
        for kind, names in live.get("folders", {}).items():
            # repr: a name may hold a line break or bytes that are not UTF-8
            line += "".join(f"\n  {FINDING_TEXT[kind]}: {name!r}" for name in names)
    return line


@snapshot_group.command(
    "count",
    **spec_command_kwargs(
        summary="Files and bytes a snapshot holds per path (restic ls, no restore).",
        description=(
            "Lists the snapshot once (restic --no-lock ls --long --recursive, "
            "unfiltered) and counts regular files, bytes and directories under "
            "each PATH (default: the snapshot's own source paths). "
            "--compare-live also counts the live tree (stat only, same mount "
            "scoping as create) and fails when the snapshot is short. "
            "Exit 44 when a path is absent or short."
        ),
        examples=(
            (
                "{prog} snapshot --repo R --password-file PW count "
                "/opt/scitex/data/users",
                "how many files of this path the latest snapshot holds",
            ),
            (
                "{prog} snapshot --repo R --password-file PW count "
                "--name-folders /opt/scitex/data/users",
                "which folders a failed create could not find",
            ),
            (
                "{prog} snapshot --repo R --password-file PW count "
                "--snapshot 1a2b3c4d --compare-live /opt/scitex/data/users",
                "compare one snapshot with the live tree",
            ),
        ),
    ),
)
@click.argument("paths", nargs=-1)
@click.option("--snapshot", default="latest", show_default=True)
@click.option(
    "--compare-live",
    is_flag=True,
    help="Also count the live tree and judge the snapshot against it.",
)
@click.option(
    "--name-folders",
    is_flag=True,
    help="Also print the names of the direct child folders that are missing, "
    "without their files or not readable. Implies --compare-live.",
)
@click.option(
    "--exclude",
    "excludes",
    multiple=True,
    metavar="PATTERN",
    help="restic exclude pattern applied to the live count (as given to create).",
)
@click.option(
    "--coverage-tolerance",
    type=click.FloatRange(0, 0.5),
    default=DEFAULT_COVERAGE_TOLERANCE,
    show_default=True,
)
@click.option("--json", "local_json", is_flag=True, help="Emit JSON.")
@click.pass_obj
def count_cmd(
    c: SnapshotContext,
    paths,
    snapshot,
    compare_live,
    name_folders,
    excludes,
    coverage_tolerance,
    local_json,
):
    as_json = c.as_json or local_json
    try:
        report = coverage_report(
            c.repo,
            snapshot,
            paths,
            compare_live=compare_live or name_folders,
            name_folders=name_folders,
            excludes=excludes,
            tolerance=coverage_tolerance,
        )
    except SnapshotError as exc:
        fail(exc, as_json)
    human = "\n".join(
        [f"snapshot {report['snapshot']} ({report['snapshot_time']})"]
        + [_row_line(row) for row in report["paths"]]
    )
    emit(report, as_json, human)
    if not report["ok"]:
        raise SystemExit(EXIT_SNAPSHOT_COVERAGE)


# EOF
