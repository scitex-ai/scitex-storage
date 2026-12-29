"""init / plan_create / apply_create against real restic repositories."""

from __future__ import annotations

import shutil

from scitex_storage._snapshot import (
    SnapshotRefused,
    apply_create,
    init_repo,
    latest_snapshot,
    plan_create,
    read_status,
)
from scitex_storage._snapshot._create import check_mount, count_tree

from .conftest import capture


def test_init_refuses_existing_repository(repo):
    # Arrange
    existing = repo
    # Act
    error = capture(lambda: init_repo(existing))
    # Assert
    assert isinstance(error, SnapshotRefused)


def test_count_tree_counts_regular_files(source):
    # Arrange
    roots = [str(source)]
    # Act
    files, _ = count_tree(roots)
    # Assert
    assert files == 12


def test_check_mount_refuses_a_plain_directory(tmp_path):
    # Arrange -- a directory that is not a mount point stands for an unmounted disk
    mountpoint = tmp_path / "volume1"
    mountpoint.mkdir()
    # Act
    error = capture(lambda: check_mount(str(mountpoint / "repo"), str(mountpoint)))
    # Assert
    assert isinstance(error, SnapshotRefused)


def test_check_mount_refuses_repo_outside_the_mount(tmp_path):
    # Arrange -- /proc is always a mount point and tmp_path is never under it
    repo_path = str(tmp_path / "repo")
    # Act
    error = capture(lambda: check_mount(repo_path, "/proc"))
    # Assert
    assert isinstance(error, SnapshotRefused)


def test_plan_create_on_healthy_source_has_no_refusals(source, repo):
    # Arrange
    sources = [str(source)]
    # Act
    plan = plan_create(sources, repo)
    # Assert
    assert plan.refusals == []


def test_plan_create_refuses_missing_source(tmp_path, repo):
    # Arrange
    sources = [str(tmp_path / "absent")]
    # Act
    plan = plan_create(sources, repo)
    # Assert
    assert plan.may_apply is False


def test_plan_create_refuses_empty_source(tmp_path, repo):
    # Arrange
    empty = tmp_path / "empty"
    empty.mkdir()
    # Act
    plan = plan_create([str(empty)], repo)
    # Assert
    assert any("no files" in r for r in plan.refusals)


def test_plan_create_refuses_a_source_that_shrank_by_half(source, repo):
    # Arrange
    apply_create(plan_create([str(source)], repo), repo)
    shutil.rmtree(source / "user0")
    shutil.rmtree(source / "user1")
    # Act
    plan = plan_create([str(source)], repo)
    # Assert
    assert any("previous snapshot" in r for r in plan.refusals)


def test_apply_create_writes_a_snapshot(source, repo):
    # Arrange
    plan = plan_create([str(source)], repo)
    # Act
    result = apply_create(plan, repo)
    # Assert
    assert latest_snapshot(repo)["short_id"] == result.snapshot_id


def test_apply_create_reports_file_total(source, repo):
    # Arrange
    plan = plan_create([str(source)], repo)
    # Act
    result = apply_create(plan, repo)
    # Assert
    assert result.total_files == 12


def test_apply_create_records_success_in_status(source, repo, tmp_path):
    # Arrange
    status = tmp_path / "status.json"
    plan = plan_create([str(source)], repo)
    # Act
    apply_create(plan, repo, status_path=status)
    # Assert
    assert read_status(status)["stages"]["create"]["ok"] is True


def test_apply_create_refuses_a_refused_plan(tmp_path, repo):
    # Arrange
    plan = plan_create([str(tmp_path / "absent")], repo)
    # Act
    error = capture(lambda: apply_create(plan, repo))
    # Assert
    assert isinstance(error, SnapshotRefused)


def test_refused_create_is_recorded_as_failure(tmp_path, repo):
    # Arrange
    status = tmp_path / "status.json"
    plan = plan_create([str(tmp_path / "absent")], repo)
    # Act
    capture(lambda: apply_create(plan, repo, status_path=status))
    # Assert
    assert read_status(status)["stages"]["create"]["ok"] is False
