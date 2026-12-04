#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Create repositories and snapshots, refusing the quiet failures first.

The dangerous failures of a nightly snapshot are not the loud ones. They are
a source directory that is suddenly empty (unmounted, wiped) being recorded
as the newest truth, and a repository directory whose disk is not mounted,
so the job fills the system disk instead. Both are measured and refused in
:func:`plan_create`, before restic runs.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Sequence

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

    @property
    def may_apply(self) -> bool:
        return not self.refusals


def _same_dev(path: str, dev: int) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return st.st_dev == dev and not os.path.islink(path)


def count_tree(sources: Sequence[str]) -> tuple[int, int]:
    """Regular-file count and bytes under the sources (one fs, no symlinks)."""
    files = 0
    size = 0
    for source in sources:
        root_dev = os.lstat(source).st_dev
        for dirpath, dirnames, filenames in os.walk(source, onerror=lambda e: None):
            dirnames[:] = [
                d for d in dirnames if _same_dev(os.path.join(dirpath, d), root_dev)
            ]
            for name in filenames:
                try:
                    st = os.lstat(os.path.join(dirpath, name))
                except OSError:
                    continue
                files += 1
                size += st.st_size
    return files, size


def plan_create(
    sources: Sequence[str],
    repo: Repo,
    *,
    excludes: Sequence[str] = (),
    tags: Sequence[str] = (),
    min_file_ratio: float = DEFAULT_MIN_FILE_RATIO,
    require_mount: str | None = None,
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
    files, size = count_tree(present) if present else (0, 0)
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


def _fail(status_path, repo: str, detail: str, **extra) -> None:
    record_stage(status_path, "create", False, detail, **extra)
    run_log(
        "snapshot-create", {"repo": repo, "status": "failed", "error": detail, **extra}
    )


def apply_create(
    plan: CreatePlan,
    repo: Repo,
    *,
    status_path: str | Path | None = None,
    timeout: float | None = None,
    runner: Runner = subprocess.run,
) -> CreateResult:
    """Take the snapshot. A plan with refusals is refused and recorded."""
    if not plan.may_apply:
        reason = "; ".join(plan.refusals)
        _fail(status_path, plan.repo, f"refused: {reason}")
        raise SnapshotRefused(reason)
    args = ["backup", "--json", "--one-file-system", "--retry-lock", LOCK_WAIT]
    for pattern in plan.excludes:
        args += ["--exclude", pattern]
    for tag in plan.tags:
        args += ["--tag", tag]
    args += plan.sources
    result = run_restic(repo, args, timeout=timeout, runner=runner)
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
    out = CreateResult(
        snapshot_id=str(summary.get("snapshot_id", ""))[:8],
        snapshot_time=str(summary.get("backup_start", "")),
        files_new=int(summary.get("files_new", 0)),
        files_changed=int(summary.get("files_changed", 0)),
        total_files=int(summary.get("total_files_processed", 0)),
        total_bytes=int(summary.get("total_bytes_processed", 0)),
        data_added=int(summary.get("data_added", 0)),
        incomplete=incomplete,
    )
    if incomplete:
        detail = f"snapshot {out.snapshot_id} is INCOMPLETE: some files were unreadable"
        _fail(status_path, plan.repo, detail, **asdict(out))
        raise SnapshotError(detail, code=RESTIC_EXIT_INCOMPLETE)
    record_stage(
        status_path, "create", True, f"snapshot {out.snapshot_id}", **asdict(out)
    )
    run_log(
        "snapshot-create", {"repo": plan.repo, "status": "completed", **asdict(out)}
    )
    return out


# EOF
