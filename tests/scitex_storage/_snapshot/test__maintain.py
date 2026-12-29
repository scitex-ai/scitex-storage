"""copy / verify / prune against real restic repositories."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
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

from scitex_storage._snapshot._restic import run_restic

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


def _in_days(days):
    return datetime.now(timezone.utc) + timedelta(days=days)


def test_the_counts_alone_keep_a_snapshot_of_any_age(source, repo):
    # Arrange
    _snap(source, repo, n=3)
    # Act
    plan = plan_prune(repo, RetentionPolicy(), now=_in_days(400))
    # Assert
    assert len(plan.keep) == 3


def test_max_age_removes_what_the_counts_keep(source, repo):
    # Arrange: the first is taken long before the second.
    _snap(source, repo, n=1)
    run_restic(repo, ["rewrite", "--forget", "--new-time", "2020-01-01 00:00:00", "latest"])
    _snap(source, repo, n=1)
    policy = RetentionPolicy(max_age_days=75)
    # Act
    apply_prune(plan_prune(repo, policy, min_keep=1), repo, policy)
    # Assert
    assert [t[:4] for t in _times(repo)] == [str(datetime.now().year)]


def test_a_newest_snapshot_beyond_the_age_is_refused(source, repo):
    # Arrange: the backups stopped long ago.
    _snap(source, repo, n=3)
    # Act
    plan = plan_prune(repo, RetentionPolicy(max_age_days=75), now=_in_days(80))
    # Assert
    assert "policy would remove the newest snapshot" in plan.refusals


def test_a_new_folder_keeps_the_old_snapshots_for_ever_without_group_by(source, repo):
    # Arrange
    _snap(source, repo, n=1)
    _one_with_another_folder(source, repo)
    # Act
    plan = plan_prune(repo, RetentionPolicy(keep_last=1, **ONLY_LAST), min_keep=1)
    # Assert
    assert len(plan.keep) == 2


def test_group_by_host_counts_them_together(source, repo):
    # Arrange
    _snap(source, repo, n=1)
    _one_with_another_folder(source, repo)
    policy = RetentionPolicy(keep_last=1, group_by="host", **ONLY_LAST)
    # Act
    plan = plan_prune(repo, policy, min_keep=1)
    # Assert
    assert len(plan.keep) == 1


def _one_with_another_folder(source, repo):
    second = source.parent / "second"
    second.mkdir()
    (second / "a.txt").write_text("a")
    apply_create(plan_create([str(source), str(second)], repo), repo)


def _times(repo):
    return [s["time"] for s in json.loads(run_restic(repo, ["snapshots", "--json"]).stdout)]
