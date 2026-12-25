#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generational, encrypted, incremental snapshots of directory trees (restic).

``backup`` keeps ONE verified mirror: it answers "is there a second copy",
not "can I get last Tuesday's file back", and it cannot age copies out. This
engine adds generations. Each run is a restic snapshot (content-defined
chunks, deduplicated, always encrypted); retention is a stated policy;
a restore test proves that what was stored comes back.

restic does the byte work, as rsync does under ``archive``. This package owns
the contract around it: plan before apply, dry-run by default at the CLI,
refusal before damage, a private log per applied attempt, and a world-readable
status file that ``alarm --snapshot-status`` reads without any credential.

Modules: ``_restic`` (invocation), ``_status`` (status file, run logs),
``_create`` (init, plan/apply create), ``_maintain`` (copy, verify, prune),
``_restore`` (restore, restore test, status), ``_scope`` (mount scoping and
the stat-only live count), ``_coverage`` (snapshot contents from ``restic ls``),
``_files`` (every file read back and compared).
"""

from ._coverage import (
    DEFAULT_COVERAGE_TOLERANCE,
    CoverageError,
    PathCount,
    coverage_report,
    snapshot_counts,
)
from ._create import (
    DEFAULT_MIN_FILE_RATIO,
    CreatePlan,
    CreateResult,
    apply_create,
    check_mount,
    init_repo,
    plan_create,
)
from ._files import FilesReport, stored_hashes, validate_files, write_list
from ._maintain import (
    PrunePlan,
    RetentionPolicy,
    apply_prune,
    copy_snapshots,
    plan_prune,
    verify_repo,
)
from ._restic import (
    RESTIC_ENV,
    Repo,
    SnapshotError,
    SnapshotRefused,
    latest_snapshot,
    restic_binary,
)
from ._restore import (
    SCRATCH_MARKER,
    RestoreTestResult,
    list_nodes,
    repo_status,
    restore,
    restore_test,
)
from ._scope import SourceCount, walk_source
from ._status import STAGES, read_status, record_stage

__all__ = [
    "DEFAULT_COVERAGE_TOLERANCE",
    "DEFAULT_MIN_FILE_RATIO",
    "RESTIC_ENV",
    "SCRATCH_MARKER",
    "STAGES",
    "CoverageError",
    "CreatePlan",
    "CreateResult",
    "FilesReport",
    "PathCount",
    "PrunePlan",
    "Repo",
    "RestoreTestResult",
    "RetentionPolicy",
    "SnapshotError",
    "SnapshotRefused",
    "SourceCount",
    "apply_create",
    "apply_prune",
    "check_mount",
    "copy_snapshots",
    "coverage_report",
    "init_repo",
    "latest_snapshot",
    "list_nodes",
    "plan_create",
    "plan_prune",
    "read_status",
    "record_stage",
    "repo_status",
    "restic_binary",
    "restore",
    "restore_test",
    "snapshot_counts",
    "stored_hashes",
    "validate_files",
    "verify_repo",
    "walk_source",
    "write_list",
]
