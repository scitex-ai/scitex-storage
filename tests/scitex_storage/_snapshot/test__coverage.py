"""Coverage: snapshots must hold what the sources hold, or ``create`` fails.

Real restic, real trees, real overlayfs/tmpfs mounts where the kernel allows.
"""

from __future__ import annotations

import dataclasses
import os

import pytest

from scitex_storage._snapshot import (
    CoverageError,
    SnapshotError,
    apply_create,
    coverage_report,
    plan_create,
    read_status,
    snapshot_counts,
)
from scitex_storage._snapshot._create import backup_args

from ._mounts import mount_split_overlay, mount_tmpfs, mounted, require_mounts
from .conftest import capture, make_tree


@pytest.fixture
def big_source(tmp_path):
    """60 files: dropping one tenant (20 files) exceeds the 10-file slack."""
    return make_tree(tmp_path / "users", tenants=3, files_per_tenant=20)


def test_create_records_coverage_per_source(big_source, repo, tmp_path):
    # Arrange
    status = tmp_path / "status.json"
    plan = plan_create([str(big_source)], repo)
    # Act
    apply_create(plan, repo, status_path=status)
    # Assert
    coverage = read_status(status)["stages"]["create"]["coverage"]
    assert [(c["snapshot_files"], c["live_files_before"]) for c in coverage] == [
        (60, 60)
    ]


def test_snapshot_missing_files_fails_the_coverage_check(big_source, repo):
    # Arrange -- restic is told to skip a tenant the live count still holds
    plan = plan_create([str(big_source)], repo)
    short = dataclasses.replace(plan, mount_excludes=[str(big_source / "user0")])
    # Act
    error = capture(lambda: apply_create(short, repo))
    # Assert
    assert isinstance(error, CoverageError)


def test_coverage_failure_is_recorded_as_failed_create(big_source, repo, tmp_path):
    # Arrange
    status = tmp_path / "status.json"
    plan = plan_create([str(big_source)], repo)
    short = dataclasses.replace(plan, mount_excludes=[str(big_source / "user0")])
    # Act
    capture(lambda: apply_create(short, repo, status_path=status))
    # Assert
    create = read_status(status)["stages"]["create"]
    assert (create["ok"], create["coverage"][0]["snapshot_files"]) == (False, 40)


def test_coverage_failure_does_not_advance_last_success(big_source, repo, tmp_path):
    # Arrange
    status = tmp_path / "status.json"
    plan = plan_create([str(big_source)], repo)
    short = dataclasses.replace(plan, mount_excludes=[str(big_source / "user0")])
    # Act
    capture(lambda: apply_create(short, repo, status_path=status))
    # Assert
    assert "last_success_at" not in read_status(status)


def _create_with_unreadable_file(source, repo, status):
    """apply_create over ``source`` with one mode-000 file; the error raised."""
    if os.geteuid() == 0:
        pytest.skip("root reads a mode-000 file")
    locked = source / "user0" / "proj" / "file0.txt"
    locked.chmod(0)
    try:
        plan = plan_create([str(source)], repo)
        return capture(lambda: apply_create(plan, repo, status_path=status))
    finally:
        locked.chmod(0o644)


def test_restic_exit_3_fails_create(source, repo, tmp_path):
    # Arrange -- an unreadable file makes restic write the snapshot and exit 3
    status = tmp_path / "status.json"
    # Act
    error = _create_with_unreadable_file(source, repo, status)
    # Assert
    assert isinstance(error, SnapshotError) and error.code == 3


def test_restic_exit_3_is_recorded_as_failed_create(source, repo, tmp_path):
    # Arrange
    status = tmp_path / "status.json"
    # Act
    _create_with_unreadable_file(source, repo, status)
    # Assert
    assert read_status(status)["stages"]["create"]["ok"] is False


def test_coverage_report_counts_a_path(big_source, repo):
    # Arrange
    apply_create(plan_create([str(big_source)], repo), repo)
    tenant = str(big_source / "user1")
    # Act
    report = coverage_report(repo, "latest", [tenant])
    # Assert
    assert (report["ok"], report["paths"][0]["files"]) == (True, 20)


def test_coverage_report_flags_an_absent_path(big_source, repo, tmp_path):
    # Arrange
    apply_create(plan_create([str(big_source)], repo), repo)
    # Act
    report = coverage_report(repo, "latest", [str(tmp_path / "elsewhere")])
    # Assert
    assert report["ok"] is False


def test_coverage_report_compare_live_flags_a_short_snapshot(big_source, repo):
    # Arrange
    plan = plan_create([str(big_source)], repo)
    short = dataclasses.replace(plan, mount_excludes=[str(big_source / "user0")])
    capture(lambda: apply_create(short, repo))
    # Act
    report = coverage_report(repo, "latest", [str(big_source)], compare_live=True)
    # Assert
    assert report["ok"] is False


def test_plain_source_keeps_one_file_system(big_source, repo):
    # Arrange
    plan = plan_create([str(big_source)], repo)
    # Act
    args = backup_args(plan)
    # Assert
    assert "--one-file-system" in args


def test_create_captures_every_file_of_a_split_overlay(tmp_path, repo):
    # Arrange -- files report another st_dev than dirs (the 2026-12-05 shape)
    require_mounts()
    with mounted() as points:
        merged = mount_split_overlay(tmp_path / "ovl", points)
        plan = plan_create([str(merged)], repo)
        # Act
        result = apply_create(plan, repo)
        _, counts = snapshot_counts(repo, result.snapshot_id, [str(merged)])
    # Assert
    assert (plan.stacked_sources, counts[str(merged)].files) == ([str(merged)], 75)


def test_one_file_system_on_a_split_overlay_fails_loudly(tmp_path, repo):
    # Arrange -- force the 0.8.2 argv (--one-file-system) onto a stacked source
    require_mounts()
    with mounted() as points:
        merged = mount_split_overlay(tmp_path / "ovl", points)
        plan = dataclasses.replace(plan_create([str(merged)], repo), stacked_sources=[])
        # Act
        error = capture(lambda: apply_create(plan, repo))
    # Assert
    assert isinstance(error, CoverageError) and "no files in snapshot" in str(error)


def test_create_excludes_a_real_mount_below_a_split_overlay(tmp_path, repo):
    # Arrange -- without --one-file-system, mountinfo must still stop the walk
    require_mounts()
    with mounted() as points:
        merged = mount_split_overlay(tmp_path / "ovl", points)
        inner = mount_tmpfs(merged / "user0" / "mnt")
        points.append(inner)
        (inner / "foreign.txt").write_text("must not be backed up")
        plan = plan_create([str(merged)], repo)
        # Act
        result = apply_create(plan, repo)
        _, counts = snapshot_counts(repo, result.snapshot_id, [str(inner)])
    # Assert
    assert (counts[str(inner)].files, plan.mount_excludes) == (0, [str(inner)])
