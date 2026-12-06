#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Shared group, context and exit-code contract for ``scitex-storage snapshot``.

Every verb that writes a repository previews by default; ``--yes`` applies and
``--dry-run`` always wins. Exit codes (domain verdicts start at 10; this verb
owns 40-44): 40 refused before any byte moved, 41 restic failed, 42 restore
test found a problem, 43 snapshot written but incomplete (restic exit 3, or
any unreadable or skipped item reported), 44 snapshot written but short of
files or bytes against the live sources (coverage check).
"""

from __future__ import annotations

import json

import click

from .._snapshot import CoverageError, Repo, SnapshotError, SnapshotRefused
from .._snapshot._restic import RESTIC_EXIT_INCOMPLETE
from ._compat import spec_group_kwargs

EXIT_SNAPSHOT_REFUSED = 40
EXIT_SNAPSHOT_FAILED = 41
EXIT_RESTORE_TEST_FAILED = 42
EXIT_SNAPSHOT_INCOMPLETE = 43
EXIT_SNAPSHOT_COVERAGE = 44

MIB = 1 << 20
GIB = 1 << 30

#: Verbs that write to a repository and so need restic's lock (no --no-lock).
WRITE_VERBS = frozenset({"init", "create", "copy", "prune"})


class SnapshotContext:
    """What every subcommand needs: the repository and output choices."""

    def __init__(self, repo: Repo, status_file, as_json: bool, timeout):
        self.repo = repo
        self.status_file = status_file
        self.as_json = as_json
        self.timeout = timeout


def emit(payload: dict, as_json: bool, human: str) -> None:
    click.echo(json.dumps(payload, indent=2, default=str) if as_json else human)


def fail(exc: SnapshotError, as_json: bool):
    """Report a refusal/failure in the declared shape and exit with its code."""
    refused = isinstance(exc, SnapshotRefused)
    status = "refused" if refused else "failed"
    emit(
        {"status": status, "error": str(exc), "restic_rc": exc.code},
        as_json,
        f"{status.upper()}: {exc}",
    )
    if refused:
        raise SystemExit(EXIT_SNAPSHOT_REFUSED)
    if isinstance(exc, CoverageError):
        raise SystemExit(EXIT_SNAPSHOT_COVERAGE)
    if exc.code == RESTIC_EXIT_INCOMPLETE:
        raise SystemExit(EXIT_SNAPSHOT_INCOMPLETE)
    raise SystemExit(EXIT_SNAPSHOT_FAILED)


def applies(yes: bool, dry_run: bool) -> bool:
    return yes and not dry_run


yes_option = click.option("--yes", "-y", is_flag=True, help="Apply (default: preview).")
dry_run_option = click.option(
    "--dry-run", is_flag=True, help="Preview only (wins over --yes)."
)


@click.group(
    "snapshot",
    **spec_group_kwargs(
        summary="Encrypted, incremental, generational snapshots (restic).",
        description=(
            "Snapshots directory trees into a restic repository, copies them to "
            "a second repository, ages generations out by policy, and proves "
            "restores. Writes preview by default; --yes applies. A status file "
            "records each stage for `alarm --snapshot-status`."
        ),
    ),
)
@click.option(
    "--repo",
    required=True,
    envvar="SCITEX_STORAGE_SNAPSHOT_REPO",
    help="Repository (path or restic URL, e.g. sftp:host:/path).",
)
@click.option(
    "--password-file",
    required=True,
    envvar="SCITEX_STORAGE_SNAPSHOT_PASSWORD_FILE",
    type=click.Path(exists=True, dir_okay=False),
    help="File holding the repository password (never passed on argv).",
)
@click.option(
    "--option",
    "-o",
    "options",
    multiple=True,
    metavar="KEY=VALUE",
    help="restic -o option for this repository (repeatable).",
)
@click.option(
    "--status-file",
    envvar="SCITEX_STORAGE_SNAPSHOT_STATUS",
    type=click.Path(dir_okay=False),
    default=None,
    help="Status file recording stage verdicts (read by `alarm`).",
)
@click.option(
    "--timeout",
    type=click.FloatRange(min=1),
    default=None,
    help="Seconds before a restic call is abandoned.",
)
@click.option(
    "--no-lock",
    is_flag=True,
    help=(
        "Open the repository without restic's lock files, for read-only access "
        "to a mirror (e.g. read-only sftp). Reading verbs only; "
        f"{', '.join(sorted(WRITE_VERBS))} refuse it."
    ),
)
@click.option("--json", "as_json", is_flag=True, help="Emit JSON.")
@click.pass_context
def snapshot_group(
    ctx, repo, password_file, options, status_file, timeout, no_lock, as_json
):
    if no_lock and ctx.invoked_subcommand in WRITE_VERBS:
        raise click.UsageError(
            f"--no-lock is for reading a repository; `{ctx.invoked_subcommand}` "
            "writes to it and needs restic's lock"
        )
    ctx.obj = SnapshotContext(
        Repo(repo, password_file, tuple(options), no_lock=no_lock),
        status_file,
        as_json,
        timeout,
    )


# EOF
