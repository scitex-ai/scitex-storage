#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Restore, and prove that restore works.

An untested backup is a hope. :func:`restore_test` restores one random tenant
directory plus a random sample of files into a fresh scratch directory and
proves them four ways: restic's own ``--verify``; every selected file present
at its recorded size; sha256 equal to the LIVE file wherever the live file
still has the snapshot's size and mtime; and ``git fsck`` of every restored
git repository. :func:`restore` never writes into a non-empty target.
"""

from __future__ import annotations

import datetime
import hashlib
import os
import random
import shutil
import subprocess
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Sequence

from ._restic import (
    LOCK_WAIT,
    Repo,
    Runner,
    SnapshotError,
    SnapshotRefused,
    checked,
    json_lines,
    latest_snapshot,
    run_restic,
)
from ._sample import DEFAULT_MAX_TENANT_FILES, dump_file, sample_snapshot, tenant_nodes
from ._status import read_status, record_stage, run_log
from ._watchdog import (
    DEFAULT_RESTORE_TIMEOUT,
    DEFAULT_STALL_SECONDS,
    run_restic_watched,
)

#: Marker in a restore-test scratch directory. Cleanup removes a directory
#: only when this marker holds this run's id.
SCRATCH_MARKER = ".stx-snapshot-restore-test"


def list_nodes(
    repo: Repo, snapshot: str = "latest", *, runner: Runner = subprocess.run
) -> tuple[dict, list[dict]]:
    """(snapshot record, nodes) of a snapshot via ``restic ls --json``."""
    result = checked(
        run_restic(
            repo, ["ls", "--json", "--retry-lock", LOCK_WAIT, snapshot], runner=runner
        ),
        "ls",
    )
    snap: dict = {}
    nodes: list[dict] = []
    for obj in json_lines(result.stdout):
        kind = obj.get("struct_type") or obj.get("message_type")
        if kind == "snapshot":
            snap = obj
        elif kind == "node":
            nodes.append(obj)
    return snap, nodes


def restore(
    repo: Repo,
    target: str | Path,
    *,
    snapshot: str = "latest",
    includes: Sequence[str] = (),
    timeout: float | None = DEFAULT_RESTORE_TIMEOUT,
    runner: Runner = subprocess.run,
    stall_seconds: float = DEFAULT_STALL_SECONDS,
    exclude_xattrs: Sequence[str] = (),
) -> Path:
    """Restore into an empty (or absent) ``target`` with ``--verify``. Never overwrites.

    ``includes`` are snapshot-internal paths (as ``restic ls`` prints them).
    ``exclude_xattrs`` are passed as ``--exclude-xattr`` patterns; ``("*",)``
    restores no extended attributes at all (restic then neither sets nor
    removes them on the target).
    """
    target = Path(target)
    if target.exists() and any(target.iterdir()):
        raise SnapshotRefused(
            f"restore target {target} is not empty; refusing to overwrite"
        )
    target.mkdir(parents=True, exist_ok=True)
    args = [
        "restore",
        snapshot,
        "--target",
        str(target),
        "--verify",
        "--retry-lock",
        LOCK_WAIT,
    ]
    for pattern in exclude_xattrs:
        args += ["--exclude-xattr", pattern]
    include_file = None
    if includes:
        include_file = target.parent / f".{target.name}.includes"
        include_file.write_text("\n".join(includes) + "\n", encoding="utf-8")
        args += ["--include-file", str(include_file)]
    try:
        run_restic_watched(repo, args, timeout=timeout, stall_seconds=stall_seconds)
    finally:
        if include_file is not None:
            include_file.unlink(missing_ok=True)
    return target


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _timestamp(text: str) -> float | None:
    try:
        return datetime.datetime.fromisoformat(text).timestamp()
    except (TypeError, ValueError):
        return None


@dataclass
class RestoreTestResult:
    snapshot: str
    tenant: str | None
    sampled_files: int
    restored_files: int = 0
    compared_with_live: int = 0
    mismatches: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    git_repos_checked: int = 0
    git_failures: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        clean = not (self.mismatches or self.missing or self.git_failures)
        return clean and self.restored_files > 0

    def summary(self) -> str:
        line = (
            f"{self.restored_files}/{self.sampled_files} restored, "
            f"{self.compared_with_live} sha256-matched live, "
            f"{self.git_repos_checked} git repos fsck"
        )
        if self.ok:
            return line
        return (
            f"FAILED: {len(self.missing)} missing, {len(self.mismatches)} mismatched, "
            f"{len(self.git_failures)} git fsck failures ({line})"
        )


def tenant_dirs(snap: dict, nodes: list[dict]) -> list[str]:
    """Immediate child directories of the snapshot's source paths."""
    roots = {p.rstrip("/") for p in snap.get("paths", [])}
    return [
        n["path"]
        for n in nodes
        if n.get("type") == "dir" and str(Path(n["path"]).parent) in roots
    ]


def _check_file(result: RestoreTestResult, target: Path, path: str, node: dict) -> None:
    restored = target / path.lstrip("/")
    if not restored.is_file():
        result.missing.append(path)
        return
    result.restored_files += 1
    size = restored.stat().st_size
    if size != int(node.get("size", -1)):
        result.mismatches.append(f"{path}: size")
        return
    snap_mtime = _timestamp(node.get("mtime", ""))
    try:
        live = os.stat(path)
    except OSError:
        return  # deleted since the snapshot: nothing to compare against
    if (
        snap_mtime is None
        or live.st_size != size
        or abs(live.st_mtime - snap_mtime) > 1e-3
    ):
        return  # changed since the snapshot
    result.compared_with_live += 1
    if _sha256(Path(path)) != _sha256(restored):
        result.mismatches.append(f"{path}: sha256")


def _fsck_repos(result: RestoreTestResult, target: Path, tenant: str) -> None:
    env = {
        **os.environ,
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "safe.directory",
        "GIT_CONFIG_VALUE_0": "*",
    }
    for git_dir in sorted((target / tenant.lstrip("/")).rglob(".git")):
        if not git_dir.is_dir():
            continue
        result.git_repos_checked += 1
        fsck = subprocess.run(
            [
                "git",
                "-C",
                str(git_dir.parent),
                "fsck",
                "--connectivity-only",
                "--no-dangling",
            ],
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
            env=env,
        )
        if fsck.returncode != 0:
            message = (fsck.stderr or fsck.stdout).strip()[:200]
            result.git_failures.append(
                f"{git_dir.parent.relative_to(target)}: {message}"
            )


def restore_test(
    repo: Repo,
    scratch_root: str | Path,
    *,
    sample: int = 200,
    seed: int | None = None,
    status_path: str | Path | None = None,
    keep_scratch: bool = False,
    timeout: float | None = None,
    runner: Runner = subprocess.run,
    max_tenant_files: int = DEFAULT_MAX_TENANT_FILES,
    stall_seconds: float = DEFAULT_STALL_SECONDS,
    restore_xattrs: bool = False,
) -> RestoreTestResult:
    """Restore a random tenant (at most ``max_tenant_files`` files) whole, plus
    ``sample`` random files fetched one by one, from the latest snapshot; prove them.

    Extended attributes are NOT restored by default (``restore_xattrs``): the
    test proves file content, and on 2026-12-04 restoring xattrs onto a vendor
    ext4 volume crashed the host kernel in ``removexattr`` five times.

    Bounded memory: one streaming pass over ``restic ls`` (reservoir sample and
    per-tenant counts), then a listing of the chosen tenant only.
    """
    rng = random.Random(seed)
    try:
        picked = sample_snapshot(repo, sample=sample, rng=rng)
        if not picked.files_seen:
            raise SnapshotError("latest snapshot holds no files")
        tenant = picked.pick_tenant(rng, max_tenant_files)

        scratch_root = Path(scratch_root)
        scratch_root.mkdir(parents=True, exist_ok=True)
        run_id = uuid.uuid4().hex[:12]
        scratch = scratch_root / f"restore-test-{run_id}"
        scratch.mkdir()
        (scratch / SCRATCH_MARKER).write_text(run_id, encoding="utf-8")
        target = scratch / "tree"
        by_path: dict[str, dict] = {}
        if tenant:
            # The tenant is restored as a DIRECTORY (one include): a file list
            # drops empty directories, and a git repository without its empty
            # objects/ or refs/heads/ is "not a git repository".
            restore(
                repo,
                target,
                includes=[tenant],
                timeout=timeout or DEFAULT_RESTORE_TIMEOUT,
                runner=runner,
                stall_seconds=stall_seconds,
                exclude_xattrs=() if restore_xattrs else ("*",),
            )
            by_path.update({n["path"]: n for n in tenant_nodes(repo, tenant)})
        target.mkdir(parents=True, exist_ok=True)
        for node in picked.sample:
            path = node["path"]
            if path in by_path:
                continue
            dump_file(repo, path, target / path.lstrip("/"), timeout=timeout)
            by_path[path] = node

        result = RestoreTestResult(
            snapshot=str(picked.snapshot.get("short_id", "")),
            tenant=tenant,
            sampled_files=len(by_path),
        )
        for path, node in by_path.items():
            _check_file(result, target, path, node)
        if tenant:
            _fsck_repos(result, target, tenant)
        if not keep_scratch:
            remove_scratch(scratch, run_id)
    except SnapshotError as exc:
        record_stage(status_path, "restore_test", False, str(exc), repo=repo.location)
        run_log(
            "snapshot-restore-test",
            {"repo": repo.location, "status": "failed", "error": str(exc)},
        )
        raise
    facts = asdict(result)
    for key in ("mismatches", "missing", "git_failures"):
        facts[key] = facts[key][:20]
    record_stage(
        status_path,
        "restore_test",
        result.ok,
        result.summary(),
        repo=repo.location,
        **facts,
    )
    run_log(
        "snapshot-restore-test",
        {
            "repo": repo.location,
            "status": "completed" if result.ok else "failed",
            **facts,
        },
    )
    return result


def remove_scratch(scratch: Path, run_id: str) -> bool:
    """Delete a restore-test scratch dir only when it carries this run's marker."""
    try:
        if (scratch / SCRATCH_MARKER).read_text(encoding="utf-8") != run_id:
            return False
    except OSError:
        return False
    for dirpath, dirnames, _ in os.walk(scratch):
        for name in dirnames:  # restored dirs keep their snapshot modes
            folder = os.path.join(dirpath, name)
            if os.path.islink(folder):  # chmod would change where it leads
                continue
            try:
                os.chmod(folder, 0o700)
            except OSError:
                pass
    shutil.rmtree(scratch)
    return True


def repo_status(
    repo: Repo,
    *,
    status_path: str | Path | None = None,
    runner: Runner = subprocess.run,
) -> dict:
    """Newest snapshot facts plus the recorded stage verdicts."""
    newest = latest_snapshot(repo, runner=runner) or {}
    summary = newest.get("summary") or {}
    return {
        "repo": repo.location,
        "latest": newest.get("short_id"),
        "latest_time": newest.get("time"),
        "latest_files": summary.get("total_files_processed"),
        "latest_bytes": summary.get("total_bytes_processed"),
        "status_file": str(status_path) if status_path else None,
        "status": read_status(status_path) if status_path else None,
    }


# EOF
