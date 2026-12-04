"""copy / verify / prune against real restic repositories."""

from __future__ import annotations

from pathlib import Path

from scitex_storage._snapshot import (
    Repo,
    RetentionPolicy,
    SnapshotError,
    SnapshotRefused,
    apply_create,
    apply_prune,
    copy_snapshots,
    latest_snapshot,
    plan_create,
    plan_prune,
    read_status,
    verify_repo,
)

from .conftest import capture

ONLY_LAST = dict(keep_daily=0, keep_weekly=0, keep_monthly=0)


def _snap(source, repo, n=1):
    for i in range(n):
        (source / "user0" / f"new{i}.txt").write_text(f"change {i}")
        apply_create(plan_create([str(source)], repo), repo)


def test_copy_brings_the_snapshot_to_the_second_repo(source, repo, second_repo):
    # Arrange
    _snap(source, repo)
    # Act
    facts = copy_snapshots(repo, second_repo)
    # Assert
    assert facts["target_latest"] is not None


def test_copy_records_success(source, repo, second_repo, tmp_path):
    # Arrange
    _snap(source, repo)
    status = tmp_path / "status.json"
    # Act
    copy_snapshots(repo, second_repo, status_path=status)
    # Assert
    assert read_status(status)["stages"]["copy"]["ok"] is True


def test_copy_to_missing_repo_records_failure(source, repo, tmp_path, password_file):
    # Arrange
    _snap(source, repo)
    status = tmp_path / "status.json"
    missing = Repo(str(tmp_path / "never-initialised"), str(password_file))
    # Act
    capture(lambda: copy_snapshots(repo, missing, status_path=status))
    # Assert
    assert read_status(status)["stages"]["copy"]["ok"] is False


def test_verify_passes_on_healthy_repo(source, repo):
    # Arrange
    _snap(source, repo)
    # Act
    detail = verify_repo(repo, read_data_subset="100%")
    # Assert
    assert detail.startswith("check ok")


def test_verify_fails_on_a_damaged_pack(source, repo):
    # Arrange
    _snap(source, repo)
    pack = next(p for p in (Path(repo.location) / "data").rglob("*") if p.is_file())
    pack.chmod(0o600)
    pack.write_bytes(b"corrupted" + pack.read_bytes()[9:])
    # Act
    error = capture(lambda: verify_repo(repo, read_data_subset="100%"))
    # Assert
    assert isinstance(error, SnapshotError)


def test_plan_prune_keeps_the_newest(source, repo):
    # Arrange
    _snap(source, repo, n=4)
    newest = latest_snapshot(repo)["short_id"]
    # Act
    plan = plan_prune(repo, RetentionPolicy(keep_last=1, **ONLY_LAST), min_keep=1)
    # Assert
    assert plan.keep == [newest]


def test_plan_prune_refuses_leaving_too_few(source, repo):
    # Arrange
    _snap(source, repo, n=4)
    policy = RetentionPolicy(keep_last=1, **ONLY_LAST)
    # Act
    plan = plan_prune(repo, policy, min_keep=3)
    # Assert
    assert plan.may_apply is False


def test_apply_prune_refuses_a_refused_plan(source, repo):
    # Arrange
    _snap(source, repo, n=4)
    policy = RetentionPolicy(keep_last=1, **ONLY_LAST)
    plan = plan_prune(repo, policy, min_keep=3)
    # Act
    error = capture(lambda: apply_prune(plan, repo, policy))
    # Assert
    assert isinstance(error, SnapshotRefused)


def test_apply_prune_removes_what_was_planned(source, repo):
    # Arrange
    _snap(source, repo, n=4)
    policy = RetentionPolicy(keep_last=2, **ONLY_LAST)
    plan = plan_prune(repo, policy, min_keep=2)
    # Act
    apply_prune(plan, repo, policy)
    # Assert
    assert plan_prune(repo, policy, min_keep=2).remove == []
