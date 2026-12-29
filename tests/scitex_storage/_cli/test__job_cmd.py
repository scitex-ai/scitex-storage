"""``job run`` records every step outcome, usage errors included; the alarm
warns, and turns CRITICAL when a step keeps failing. Real files under a sandboxed $HOME."""

import datetime
import json
import os
import subprocess

import pytest
from click.testing import CliRunner

from scitex_storage._alarm._job_status import (
    evaluate_job_status,
    read_job_status,
    record_job_step,
)
from scitex_storage._cli import main
from scitex_storage._cli._size import parse_size

NOW = datetime.datetime.now(datetime.timezone.utc)


@pytest.fixture
def sandbox_home(tmp_path):
    previous = os.environ.get("HOME")
    os.environ["HOME"] = str(tmp_path)
    try:
        yield tmp_path
    finally:
        if previous is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = previous


def _job_argv(status, *verb):
    head = ["job", "run", "--job", "tier", "--step", "sweep", "--status-file"]
    return head + [str(status), "--", *verb]


@pytest.mark.parametrize(
    "spelled, expected",
    [("4TiB", 4 * 1024**4), ("2T", 2 * 1024**4), ("500M", 500 * 1024**2), ("17", 17)],
)
def test_parse_size_accepts_binary_suffixes(spelled, expected):
    # Arrange
    value = spelled
    # Act
    size = parse_size(value)
    # Assert
    assert size == expected


def test_sweep_restorable_accepts_tib_max_bytes(sandbox_home):
    # Arrange: the nightly unit's exact spelling, which failed 20 of 20 nights
    argv = ["sweep-restorable", "--max-bytes", "4TiB"]
    # Act
    result = CliRunner().invoke(main, argv)
    # Assert
    assert (result.exit_code, "not a valid integer" in result.output) == (0, False)


def test_job_run_records_usage_error_as_failed(sandbox_home):
    # Arrange
    status = sandbox_home / "jobs" / "tier.json"
    argv = _job_argv(status, "sweep-restorable", "--max-bytes", "lots")
    # Act
    result = CliRunner().invoke(main, argv)
    # Assert
    step = read_job_status(status)["steps"]["sweep"]
    assert (result.exit_code, step["ok"], step["exit_code"]) == (2, False, 2)


def test_job_run_records_success(sandbox_home):
    # Arrange
    status = sandbox_home / "jobs" / "tier.json"
    argv = _job_argv(status, "sweep-restorable", "--max-bytes", "4TiB")
    # Act
    result = CliRunner().invoke(main, argv)
    # Assert
    step = read_job_status(status)["steps"]["sweep"]
    assert (result.exit_code, step["ok"]) == (0, True)


def test_failed_step_warns(sandbox_home):
    # Arrange
    path = sandbox_home / "job.json"
    record_job_step(path, "tier", "sweep", False, "usage: bad --max-bytes")
    record_job_step(path, "tier", "tier", True, "ok")
    # Act
    row = evaluate_job_status(read_job_status(path), label=str(path), now=NOW)
    # Assert
    assert (row.level, row.mount) == ("warn", f"job:{path}")


def test_step_that_keeps_failing_turns_critical(sandbox_home):
    # Arrange: the second failure is new, the first is what counts
    path = sandbox_home / "job.json"
    record_job_step(path, "tier", "sweep", False, "x")
    status = read_job_status(path)
    since = (NOW - datetime.timedelta(hours=60)).isoformat()
    status["steps"]["sweep"]["failing_since"] = since
    path.write_text(json.dumps(status))
    record_job_step(path, "tier", "sweep", False, "x")
    # Act
    row = evaluate_job_status(read_job_status(path), label="j", now=NOW)
    # Assert
    assert row.level == "critical"


def test_a_success_ends_the_time_of_failing(sandbox_home):
    # Arrange
    path = sandbox_home / "job.json"
    for ok in (False, True, False):
        record_job_step(path, "tier", "sweep", ok, "x")
    # Act
    step = read_job_status(path)["steps"]["sweep"]
    # Assert
    assert step["failing_since"] == step["at"]


def test_later_success_clears_the_step(sandbox_home):
    # Arrange
    path = sandbox_home / "job.json"
    record_job_step(path, "tier", "sweep", False, "x")
    record_job_step(path, "tier", "sweep", True, "ok")
    # Act
    row = evaluate_job_status(read_job_status(path), label="j", now=NOW)
    # Assert
    assert row.level == "ok"


def test_stale_job_warns_then_goes_critical():
    # Arrange
    at = "2026-01-01T00:00:00+00:00"
    status = {"job": "tier", "steps": {"sweep": {"ok": True, "at": at}}}
    t0 = datetime.datetime.fromisoformat(at)
    # Act
    levels = [
        evaluate_job_status(
            status, label="j", now=t0 + datetime.timedelta(hours=h)
        ).level
        for h in (1, 30, 60)
    ]
    # Assert
    assert levels == ["ok", "warn", "critical"]


def test_missing_job_file_warns():
    # Arrange
    status = {}
    # Act
    row = evaluate_job_status(status, label="j", now=NOW)
    # Assert
    assert row.level == "warn"


def test_alarm_folds_failed_job_into_a_warning(sandbox_home):
    # Arrange
    path = sandbox_home / "job.json"
    record_job_step(path, "tier", "sweep", False, "exit 2")
    argv = ["alarm", "--dry-run", "--json", "--path", str(sandbox_home)]
    argv += ["--job-status", str(path)]
    # Act
    result = CliRunner().invoke(main, argv)
    # Assert
    rows = {r["mount"]: r["level"] for r in json.loads(result.output)["filesystems"]}
    assert rows[f"job:{path}"] == "warn"


@pytest.fixture
def failed_maintenance(sandbox_home):
    """A maintenance run whose only rule fails: a real repository without a known PR state."""
    repo, origin = sandbox_home / "one", sandbox_home / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(repo)], check=True)
    policy = sandbox_home / "policy.yaml"
    policy.write_text(
        f"watch: [{sandbox_home}]\nrules:\n"
        f"  - {{name: worktrees, kind: worktree-reclaim, repos: ['{repo}']}}\n"
    )
    status = sandbox_home / "status.json"
    argv = ["job", "run", "--job", "m", "--step", "maintenance", "--status-file"]
    verb = ["maintenance", "run", "--policy", str(policy)]
    result = CliRunner().invoke(main, [*argv, str(status), "--", *verb])
    return result, read_job_status(status)


def test_a_failed_maintenance_keeps_its_exit_code(failed_maintenance):
    # Arrange
    result, _ = failed_maintenance
    # Act
    code = result.exit_code
    # Assert
    assert code == 23, result.output


def test_the_alarm_names_the_rule_and_the_reason(failed_maintenance):
    # Arrange
    _, status = failed_maintenance
    # Act
    row = evaluate_job_status(status, label="m", now=NOW)
    # Assert
    assert "worktrees: worktree reclaim: all 1 repo(s) refused" in " ".join(row.reasons)
