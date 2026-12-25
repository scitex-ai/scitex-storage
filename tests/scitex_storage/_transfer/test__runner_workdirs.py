"""Tests for pruning stale checkouts of CI runners.

Busyness is measured from REAL processes: a test that needs a busy runner
starts a real child whose cwd is inside the checkout. The ``proc`` seam
narrows the process table to processes this test owns, because a non-root
runner cannot inspect other users' processes and the engine rightly refuses
when it cannot look.
"""

import os
import subprocess
import time
from pathlib import Path

import pytest

from scitex_storage._transfer._runner_workdirs import (
    apply_runner_prune,
    find_work_dirs,
    plan_runner_prune,
)

DAY = 86_400


def _age(path: Path, days: float) -> None:
    stamp = time.time() - days * DAY
    for dirpath, dirnames, filenames in os.walk(path, topdown=False):
        for name in filenames + dirnames:
            os.utime(os.path.join(dirpath, name), (stamp, stamp), follow_symlinks=False)
        os.utime(dirpath, (stamp, stamp))


@pytest.fixture
def home(tmp_path):
    path = tmp_path / "home"
    path.mkdir()
    previous = os.environ.get("HOME")
    os.environ["HOME"] = str(path)
    yield path
    if previous is None:
        os.environ.pop("HOME", None)
    else:
        os.environ["HOME"] = previous


@pytest.fixture
def runners(tmp_path):
    """runners/r1/_work/{old-repo (10 d), new-repo (today), _temp (10 d)}."""
    work = tmp_path / "runners" / "r1" / "_work"
    for name in ("old-repo", "new-repo", "_temp"):
        (work / name / "src").mkdir(parents=True)
        (work / name / "src" / "f.bin").write_bytes(b"x" * 4_096)
    _age(work / "old-repo", 10)
    _age(work / "_temp", 10)
    return tmp_path / "runners"


@pytest.fixture
def proc(tmp_path):
    path = tmp_path / "proc"
    path.mkdir()
    (path / "self").symlink_to(f"/proc/{os.getpid()}")
    return path


def _with_pid(proc: Path, pid: int) -> Path:
    (proc / str(pid)).symlink_to(f"/proc/{pid}")
    return proc


def _names(plan):
    return sorted(Path(c.path).name for r in plan.runners for c in r.candidates)


def test_find_work_dirs_finds_runner_below_root(runners):
    # Arrange
    root = str(runners)
    # Act
    found = find_work_dirs([root])
    # Assert
    assert [p.parent.name for p in found] == ["r1"]


def test_plan_selects_only_stale_non_underscore_checkout(runners, proc):
    # Arrange
    roots = [str(runners)]
    # Act
    plan = plan_runner_prune(roots, idle_days=3, proc=proc)
    # Assert
    assert _names(plan) == ["old-repo"]


def test_plan_refuses_idle_days_below_one(runners, proc):
    # Arrange
    roots = [str(runners)]
    # Act
    plan = plan_runner_prune(roots, idle_days=0.5, proc=proc)
    # Assert
    assert not plan.ready


def test_plan_marks_runner_busy_when_a_process_works_in_it(runners, proc):
    # Arrange
    child = subprocess.Popen(["sleep", "30"], cwd=runners / "r1" / "_work" / "new-repo")
    try:
        # Act
        plan = plan_runner_prune(
            [str(runners)], idle_days=3, proc=_with_pid(proc, child.pid)
        )
    finally:
        child.kill()
        child.wait()
    # Assert
    assert plan.runners[0].busy


def test_apply_purges_stale_checkout_of_idle_runner(runners, proc, home):
    # Arrange
    plan = plan_runner_prune([str(runners)], idle_days=3, proc=proc)
    # Act
    apply_runner_prune(plan, proc=proc)
    # Assert
    assert not (runners / "r1" / "_work" / "old-repo").exists()


def test_apply_keeps_recent_checkout_and_runner_dirs(runners, proc, home):
    # Arrange
    plan = plan_runner_prune([str(runners)], idle_days=3, proc=proc)
    # Act
    apply_runner_prune(plan, proc=proc)
    # Assert
    assert sorted(p.name for p in (runners / "r1" / "_work").iterdir()) == [
        "_temp",
        "new-repo",
    ]


def test_apply_purges_stale_checkout_while_a_job_runs_in_another(runners, proc, home):
    # Arrange
    child = subprocess.Popen(["sleep", "30"], cwd=runners / "r1" / "_work" / "new-repo")
    try:
        busy = _with_pid(proc, child.pid)
        plan = plan_runner_prune([str(runners)], idle_days=3, proc=busy)
        # Act
        apply_runner_prune(plan, proc=busy)
    finally:
        child.kill()
        child.wait()
    # Assert
    assert not (runners / "r1" / "_work" / "old-repo").exists()


def test_apply_keeps_the_checkout_the_running_job_works_in(runners, proc, home):
    # Arrange: old files, but a process is in there.
    plan = plan_runner_prune([str(runners)], idle_days=3, proc=proc)
    child = subprocess.Popen(["sleep", "30"], cwd=runners / "r1" / "_work" / "old-repo")
    try:
        # Act
        apply_runner_prune(plan, proc=_with_pid(proc, child.pid))
    finally:
        child.kill()
        child.wait()
    # Assert
    assert (runners / "r1" / "_work" / "old-repo").exists()


def test_apply_keeps_a_checkout_that_a_new_job_refreshed(runners, proc, home):
    # Arrange
    plan = plan_runner_prune([str(runners)], idle_days=3, proc=proc)
    (runners / "r1" / "_work" / "old-repo" / "src" / "f.bin").write_bytes(b"new")
    # Act
    apply_runner_prune(plan, proc=proc)
    # Assert
    assert (runners / "r1" / "_work" / "old-repo").exists()


def test_apply_writes_purge_audit_for_each_deleted_checkout(runners, proc, home):
    # Arrange
    plan = plan_runner_prune([str(runners)], idle_days=3, proc=proc)
    # Act
    run = apply_runner_prune(plan, proc=proc)
    # Assert
    assert (
        all(Path(p["audit_log"]).exists() for p in run["purged"])
        and len(run["purged"]) == 1
    )


@pytest.fixture
def leftover(runners):
    """A two-hour-old ``.venv`` in the checkout that was used today."""
    env = runners / "r1" / "_work" / "new-repo" / "new-repo" / ".venv"
    (env / "lib").mkdir(parents=True)
    (env / "lib" / "big.so").write_bytes(b"x" * 4_096)
    _age(env, 2 / 24)
    return env


def _environments(plan):
    return [c.path for r in plan.runners for c in r.environments]


def test_plan_finds_the_environment_a_job_left_in_a_recent_checkout(
    leftover, runners, proc
):
    # Arrange
    roots = [str(runners)]
    # Act
    plan = plan_runner_prune(roots, idle_days=3, proc=proc)
    # Assert
    assert _environments(plan) == [str(leftover)]


def test_plan_keeps_an_environment_used_within_the_limit(leftover, runners, proc):
    # Arrange
    limit = 180
    # Act
    plan = plan_runner_prune([str(runners)], env_idle_minutes=limit, proc=proc)
    # Assert
    assert _environments(plan) == []


def test_apply_removes_the_environment_and_keeps_its_checkout(
    leftover, runners, proc, home
):
    # Arrange
    plan = plan_runner_prune([str(runners)], idle_days=3, proc=proc)
    # Act
    apply_runner_prune(plan, proc=proc)
    # Assert
    assert (leftover.exists(), leftover.parent.exists()) == (False, True)


def test_apply_keeps_the_environment_a_process_works_in(leftover, runners, proc, home):
    # Arrange
    child = subprocess.Popen(["sleep", "30"], cwd=leftover)
    try:
        plan = plan_runner_prune([str(runners)], proc=_with_pid(proc, child.pid))
        # Act
        apply_runner_prune(plan, proc=proc)
        # Assert
        assert leftover.exists()
    finally:
        child.kill()
        child.wait()


def test_plan_refuses_an_environment_limit_below_ten_minutes(runners, proc):
    # Arrange
    limit = 5
    # Act
    plan = plan_runner_prune([str(runners)], env_idle_minutes=limit, proc=proc)
    # Assert
    assert not plan.ready
