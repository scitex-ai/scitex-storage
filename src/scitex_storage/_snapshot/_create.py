#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Create repositories and snapshots, refusing the quiet failures first.

The dangerous failures of a nightly snapshot are not the loud ones. They are
a source directory that is suddenly empty (unmounted, wiped) being recorded
as the newest truth, and a repository directory whose disk is not mounted,
so the job fills the system disk instead. Both are measured and refused in
:func:`plan_create`, before restic runs.

The quietest failure is a snapshot that silently lacks files. restic's
``--one-file-system`` dropped every file of an overlayfs source on
2026-12-05 and exited 0 (see ``_scope``). So scoping comes from mountinfo,
the flag is dropped for stacked sources, and :func:`apply_create` reads the
written snapshot back and fails unless each source's regular-file count and
bytes match a live count, and every direct child folder is there (see
``_coverage``).
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Sequence

from ._coverage import (
    DEFAULT_COVERAGE_TOLERANCE,
    CoverageError,
    judge,
    snapshot_counts,
    summarize,
)
from ._restic import (
    LOCK_WAIT,
    RESTIC_EXIT_INCOMPLETE,
    Repo,
    Runner,
    SnapshotError,
    SnapshotRefused,
    checked,
    error_text,
    json_lines,
    latest_snapshot,
    run_restic,
)
from ._scope import SourceCount, literal_pattern, walk_source
from ._status import record_stage, run_log

#: A new snapshot must see at least this fraction of the previous snapshot's
#: files, or the plan refuses (an unmounted or wiped source looks like this).
DEFAULT_MIN_FILE_RATIO = 0.5


def check_mount(location: str, require_mount: str | None) -> None:
    """Refuse a local repository unless it sits on the mounted ``require_mount``."""
    if not require_mount:
        return
    mount = Path(require_mount).resolve()
    if not os.path.ismount(mount):
        raise SnapshotRefused(
            f"{mount} is not a mount point (backup disk not mounted?)"
        )
    target = Path(location).resolve()
    if target != mount and mount not in target.parents:
        raise SnapshotRefused(
            f"repository {target} is not under required mount {mount}"
        )


def init_repo(
    repo: Repo,
    *,
    chunker_from: Repo | None = None,
    require_mount: str | None = None,
    runner: Runner = subprocess.run,
) -> str:
    """Create a repository; refuse when one already exists. Returns its id.

    ``chunker_from`` copies chunker parameters so ``copy`` between the two
    repositories deduplicates.
    """
    if repo.is_local:
        check_mount(repo.location, require_mount)
        if Path(repo.location, "config").exists():
            raise SnapshotRefused(f"repository already exists at {repo.location}")
    args = ["init", "--json"]
    if chunker_from is not None:
        args += [
            "--from-repo",
            chunker_from.location,
            "--from-password-file",
            chunker_from.password_file,
            "--copy-chunker-params",
        ]
    result = checked(run_restic(repo, args, runner=runner), "init")
    for obj in json_lines(result.stdout):
        if obj.get("message_type") == "initialized":
            return str(obj.get("id", ""))
    return ""


@dataclass
class CreatePlan:
    sources: list[str]
    repo: str
    source_files: int
    source_bytes: int
    previous_files: int | None = None
    previous_snapshot: str | None = None
    excludes: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    refusals: list[str] = field(default_factory=list)
    #: Per-source live counts taken by the plan (the "before" of coverage).
    source_counts: list[dict] = field(default_factory=list)
    #: Mount points below the sources, excluded explicitly (from mountinfo).
    mount_excludes: list[str] = field(default_factory=list)
    #: Sources whose entries report another st_dev than their root (overlay).
    stacked_sources: list[str] = field(default_factory=list)
    coverage_tolerance: float = DEFAULT_COVERAGE_TOLERANCE

    @property
    def may_apply(self) -> bool:
        return not self.refusals

    @property
    def one_file_system(self) -> bool:
        """restic's ``--one-file-system``, kept unless a source is stacked.

        It applies to the whole restic run, so one stacked source turns it off
        for all; the explicit mountpoint excludes still bound every source.
        """
        return not self.stacked_sources


def count_tree(sources: Sequence[str], excludes: Sequence[str] = ()) -> tuple[int, int]:
    """Regular-file count and bytes under the sources, scoped as the backup is."""
    counts = [walk_source(s, excludes=excludes) for s in sources]
    return sum(c.files for c in counts), sum(c.bytes for c in counts)


def _overlaps(sources: Sequence[str]) -> list[str]:
    out = []
    for a in sources:
        for b in sources:
            if a != b and b.startswith(a.rstrip("/") + "/"):
                out.append(f"source {b} lies inside source {a}")
    return out


def plan_create(
    sources: Sequence[str],
    repo: Repo,
    *,
    excludes: Sequence[str] = (),
    tags: Sequence[str] = (),
    min_file_ratio: float = DEFAULT_MIN_FILE_RATIO,
    require_mount: str | None = None,
    coverage_tolerance: float = DEFAULT_COVERAGE_TOLERANCE,
    runner: Runner = subprocess.run,
) -> CreatePlan:
    """Measure the sources and the previous snapshot; collect refusals. Reads only."""
    resolved = [str(Path(s).resolve()) for s in sources]
    refusals: list[str] = []
    present = []
    for source in resolved:
        if os.path.isdir(source):
            present.append(source)
        else:
            refusals.append(f"source {source} is not a directory")
    refusals += _overlaps(present)
    counts = [walk_source(s, excludes=excludes) for s in present]
    files = sum(c.files for c in counts)
    size = sum(c.bytes for c in counts)
    if present and files == 0:
        refusals.append("sources contain no files (unmounted or wiped?)")
    if repo.is_local:
        try:
            check_mount(repo.location, require_mount)
        except SnapshotRefused as exc:
            refusals.append(str(exc))
    previous = None
    if not refusals:
        try:
            previous = latest_snapshot(repo, runner=runner)
        except SnapshotError as exc:
            refusals.append(f"repository not readable: {exc}")
    previous_files = previous_id = None
    if previous:
        previous_id = previous.get("short_id") or previous.get("id")
        previous_files = (previous.get("summary") or {}).get("total_files_processed")
        if previous_files and files < previous_files * min_file_ratio:
            refusals.append(
                f"sources hold {files} files, under {min_file_ratio:.0%} of the "
                f"previous snapshot's {previous_files} (unmounted or wiped?)"
            )
    return CreatePlan(
        sources=resolved,
        repo=repo.location,
        source_files=files,
        source_bytes=size,
        previous_files=previous_files,
        previous_snapshot=previous_id,
        excludes=list(excludes),
        tags=list(tags),
        refusals=refusals,
        source_counts=[asdict(c) for c in counts],
        mount_excludes=[m for c in counts for m in c.mount_excludes],
        stacked_sources=[c.source for c in counts if c.stacked],
        coverage_tolerance=coverage_tolerance,
    )


@dataclass
class CreateResult:
    snapshot_id: str
    snapshot_time: str
    files_new: int
    files_changed: int
    total_files: int
    total_bytes: int
    data_added: int
    incomplete: bool = False
    #: restic's error lines (unreadable or skipped items), first few only.
    errors: list[str] = field(default_factory=list)
    one_file_system: bool = True
    stacked_sources: list[str] = field(default_factory=list)
    mount_excludes: list[str] = field(default_factory=list)
    #: Per-source verdicts from :func:`judge` (snapshot vs live counts).
    coverage: list[dict] = field(default_factory=list)

    @property
    def coverage_ok(self) -> bool:
        return all(v["ok"] for v in self.coverage)


#: Most restic error lines kept in the status file and the run log.
MAX_ERRORS_KEPT = 10


def backup_args(plan: CreatePlan) -> list[str]:
    """The ``restic backup`` argv (after ``restic -r REPO``) for ``plan``."""
    args = ["backup", "--json"]
    if plan.one_file_system:
        args.append("--one-file-system")
    args += ["--retry-lock", LOCK_WAIT]
    for pattern in plan.excludes:
        args += ["--exclude", pattern]
    for mountpoint in plan.mount_excludes:
        args += ["--exclude", literal_pattern(mountpoint)]
    for tag in plan.tags:
        args += ["--tag", tag]
    return args + plan.sources


def _error_items(stderr: str) -> list[str]:
    """restic's ``message_type: error`` lines as ``item: message`` strings."""
    out = []
    for obj in json_lines(stderr):
        if obj.get("message_type") != "error":
            continue
        error = obj.get("error")
        message = error.get("message", "") if isinstance(error, dict) else error
        out.append(f"{obj.get('item', '?')}: {message}".strip())
    return out


def _fail(status_path, repo: str, detail: str, **extra) -> None:
    record_stage(status_path, "create", False, detail, **extra)
    run_log(
        "snapshot-create", {"repo": repo, "status": "failed", "error": detail, **extra}
    )


def check_coverage(plan: CreatePlan, repo: Repo, snapshot_id: str) -> list[dict]:
    """Per-source verdicts: the written snapshot's counts vs the live counts.

    The live count is the plan's (before the backup) and a fresh walk (after).
    The snapshot is read with ``restic --no-lock ls``; nothing is restored.
    """
    before = {c["source"]: SourceCount(**c) for c in plan.source_counts}
    after = {s: walk_source(s, excludes=plan.excludes) for s in plan.sources}
    _, counts = snapshot_counts(repo, snapshot_id, plan.sources)
    return [
        judge(
            source,
            counts[source],
            before.get(source, after[source]),
            after[source],
            plan.coverage_tolerance,
        )
        for source in plan.sources
    ]


def apply_create(
    plan: CreatePlan,
    repo: Repo,
    *,
    status_path: str | Path | None = None,
    timeout: float | None = None,
    runner: Runner = subprocess.run,
) -> CreateResult:
    """Take the snapshot, then prove it holds the sources. Fails loudly.

    Raises (and records a failed ``create`` stage) when the plan is refused,
    restic fails, restic exits 3 or reports any unreadable/skipped item
    (:class:`SnapshotError` with code 3), or the coverage check finds a source
    short of files or bytes (:class:`CoverageError`).
    """
    if not plan.may_apply:
        reason = "; ".join(plan.refusals)
        _fail(status_path, plan.repo, f"refused: {reason}")
        raise SnapshotRefused(reason)
    try:
        result = run_restic(repo, backup_args(plan), timeout=timeout, runner=runner)
    except SnapshotError as exc:
        _fail(status_path, plan.repo, str(exc))
        raise
    summary = next(
        (
            o
            for o in reversed(json_lines(result.stdout))
            if o.get("message_type") == "summary"
        ),
        None,
    )
    incomplete = result.returncode == RESTIC_EXIT_INCOMPLETE
    if (result.returncode != 0 and not incomplete) or summary is None:
        detail = error_text(result)
        _fail(status_path, plan.repo, detail)
        raise SnapshotError(f"backup: {detail}", code=result.returncode)
    errors = _error_items(result.stderr)
    full_id = str(summary.get("snapshot_id", ""))
    out = CreateResult(
        snapshot_id=full_id[:8],
        snapshot_time=str(summary.get("backup_start", "")),
        files_new=int(summary.get("files_new", 0)),
        files_changed=int(summary.get("files_changed", 0)),
        total_files=int(summary.get("total_files_processed", 0)),
        total_bytes=int(summary.get("total_bytes_processed", 0)),
        data_added=int(summary.get("data_added", 0)),
        incomplete=incomplete or bool(errors),
        errors=errors[:MAX_ERRORS_KEPT],
        one_file_system=plan.one_file_system,
        stacked_sources=list(plan.stacked_sources),
        mount_excludes=list(plan.mount_excludes),
    )
    try:
        out.coverage = check_coverage(plan, repo, full_id)
    except SnapshotError as exc:
        detail = f"snapshot {out.snapshot_id}: coverage check could not run: {exc}"
        _fail(status_path, plan.repo, detail, **asdict(out))
        raise CoverageError(detail, code=exc.code) from exc
    problems = []
    if not out.coverage_ok:
        problems.append(f"coverage FAILED: {summarize(out.coverage)}")
    if out.incomplete:
        problems.append(
            f"INCOMPLETE: restic exit {result.returncode}, {len(errors)} "
            f"unreadable/skipped item(s): {'; '.join(errors[:3])}"
        )
    if problems:
        detail = f"snapshot {out.snapshot_id}: " + " | ".join(problems)
        _fail(status_path, plan.repo, detail, **asdict(out))
        if not out.coverage_ok:
            raise CoverageError(detail)
        raise SnapshotError(detail, code=RESTIC_EXIT_INCOMPLETE)
    record_stage(
        status_path,
        "create",
        True,
        f"snapshot {out.snapshot_id}; coverage ok: {summarize(out.coverage)}",
        **asdict(out),
    )
    run_log(
        "snapshot-create", {"repo": plan.repo, "status": "completed", **asdict(out)}
    )
    return out


# EOF
