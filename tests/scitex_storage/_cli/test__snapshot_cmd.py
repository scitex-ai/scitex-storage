"""``scitex-storage snapshot`` end to end through the real CLI and real restic."""

from __future__ import annotations

import json
import os
import secrets
import shutil

import pytest
from click.testing import CliRunner

from scitex_storage._cli import main
from scitex_storage._cli._snapshot_base import (
    EXIT_SNAPSHOT_COVERAGE,
    EXIT_SNAPSHOT_REFUSED,
)


@pytest.fixture
def env(tmp_path):
    if not (os.environ.get("SCITEX_STORAGE_RESTIC") or shutil.which("restic")):
        message = "restic not installed (CI installs it); this is not snapshot coverage"
        if os.environ.get("SCITEX_STORAGE_TESTS_REQUIRE_RESTIC") == "1":
            pytest.fail(message)
        pytest.skip(message)
    password = tmp_path / "pw"
    password.write_text(secrets.token_urlsafe(32))
    source = tmp_path / "users" / "alice"
    source.mkdir(parents=True)
    (source / "a.txt").write_text("alpha")
    home = tmp_path / "home"
    home.mkdir()
    return {
        "repo": str(tmp_path / "repo"),
        "pw": str(password),
        "source": str(tmp_path / "users"),
        "status": str(tmp_path / "status.json"),
        "env": {"HOME": str(home), "RESTIC_CACHE_DIR": str(tmp_path / "cache")},
        "tmp": tmp_path,
    }


def _run(env, *args):
    base = [
        "snapshot",
        "--repo",
        env["repo"],
        "--password-file",
        env["pw"],
        "--status-file",
        env["status"],
    ]
    return CliRunner().invoke(main, [*base, *args], env=env["env"])


def test_init_without_yes_writes_nothing(env):
    # Arrange
    repo = env["tmp"] / "repo"
    # Act
    _run(env, "init")
    # Assert
    assert not repo.exists()


def test_init_with_yes_creates_the_repository(env):
    # Arrange
    config = env["tmp"] / "repo" / "config"
    # Act
    _run(env, "init", "--yes")
    # Assert
    assert config.is_file()


def test_create_preview_does_not_snapshot(env):
    # Arrange
    _run(env, "init", "--yes")
    # Act
    _run(env, "create", env["source"])
    # Assert
    assert not os.path.exists(env["status"])


def test_create_with_yes_records_success(env):
    # Arrange
    _run(env, "init", "--yes")
    # Act
    _run(env, "create", env["source"], "--yes")
    # Assert
    assert json.loads(open(env["status"]).read())["stages"]["create"]["ok"] is True


def test_dry_run_wins_over_yes(env):
    # Arrange
    _run(env, "init", "--yes")
    # Act
    _run(env, "create", env["source"], "--yes", "--dry-run")
    # Assert
    assert not os.path.exists(env["status"])


def test_create_of_empty_source_exits_refused(env):
    # Arrange
    _run(env, "init", "--yes")
    empty = env["tmp"] / "empty"
    empty.mkdir()
    # Act
    result = _run(env, "create", str(empty), "--yes")
    # Assert
    assert result.exit_code == EXIT_SNAPSHOT_REFUSED


def test_restore_test_exits_zero_after_a_snapshot(env):
    # Arrange
    _run(env, "init", "--yes")
    _run(env, "create", env["source"], "--yes")
    # Act
    result = _run(
        env, "restore-test", "--scratch", str(env["tmp"] / "scratch"), "--yes"
    )
    # Assert
    assert result.exit_code == 0


def test_mark_failed_marks_the_unit_failed(env):
    # Arrange
    detail = "scitex-backup-snapshot.service"
    # Act
    _run(env, "mark-failed", "--detail", detail)
    # Assert
    assert json.loads(open(env["status"]).read())["stages"]["unit"]["ok"] is False


def _chmod_tree(root, writable: bool):
    for dirpath, dirnames, filenames in os.walk(root):
        for name in [*dirnames, *filenames]:
            path = os.path.join(dirpath, name)
            mode = os.stat(path).st_mode
            os.chmod(path, mode | 0o200 if writable else mode & ~0o222)
    mode = os.stat(root).st_mode
    os.chmod(root, mode | 0o200 if writable else mode & ~0o222)


@pytest.fixture
def readonly_repo(env):
    """A repository with one snapshot, then made read-only (a mirror)."""
    _run(env, "init", "--yes")
    _run(env, "create", env["source"], "--yes")
    _chmod_tree(env["repo"], writable=False)
    try:
        yield env
    finally:
        _chmod_tree(env["repo"], writable=True)


def test_no_lock_restore_test_reads_a_readonly_repository(readonly_repo):
    # Arrange
    scratch = str(readonly_repo["tmp"] / "scratch")
    # Act
    result = _run(
        readonly_repo, "--no-lock", "restore-test", "--scratch", scratch, "--yes"
    )
    # Assert
    assert result.exit_code == 0, result.output


def test_no_lock_validate_reads_a_readonly_repository(readonly_repo):
    # Arrange
    verb = "validate"
    # Act
    result = _run(readonly_repo, "--no-lock", verb)
    # Assert
    assert result.exit_code == 0, result.output


def test_no_lock_is_refused_for_a_writing_verb(env):
    # Arrange
    verb = "create"
    # Act
    result = _run(env, "--no-lock", verb, env["source"], "--yes")
    # Assert
    assert result.exit_code == 2 and "--no-lock" in result.output


def test_mark_succeeded_clears_the_unit_failure(env):
    # Arrange
    detail = "scitex-backup-snapshot.service"
    _run(env, "mark-failed", "--detail", detail)
    # Act
    _run(env, "mark-succeeded", "--detail", detail)
    # Assert
    assert json.loads(open(env["status"]).read())["stages"]["unit"]["ok"] is True


def test_status_json_names_latest_snapshot(env):
    # Arrange
    _run(env, "init", "--yes")
    _run(env, "create", env["source"], "--yes")
    # Act
    result = _run(env, "--json", "status")
    # Assert
    assert json.loads(result.output)["latest"]


def test_count_reports_the_files_of_a_path(env):
    # Arrange
    _run(env, "init", "--yes")
    _run(env, "create", env["source"], "--yes")
    # Act
    result = _run(env, "--no-lock", "--json", "count", env["source"])
    # Assert
    assert json.loads(result.output)["paths"][0]["files"] == 1


def test_count_of_an_absent_path_exits_44(env):
    # Arrange
    _run(env, "init", "--yes")
    _run(env, "create", env["source"], "--yes")
    # Act
    result = _run(env, "count", str(env["tmp"] / "absent"))
    # Assert
    assert result.exit_code == EXIT_SNAPSHOT_COVERAGE, result.output


def test_count_name_folders_prints_the_name_of_a_missing_folder(env):
    # Arrange
    _run(env, "init", "--yes")
    _run(env, "create", env["source"], "--yes")
    (env["tmp"] / "users" / "bob").mkdir()
    # Act
    result = _run(env, "count", "--name-folders", env["source"])
    # Assert
    assert "not in snapshot: 'bob'" in result.output


def test_count_compare_live_does_not_print_the_name(env):
    # Arrange
    _run(env, "init", "--yes")
    _run(env, "create", env["source"], "--yes")
    (env["tmp"] / "users" / "bob").mkdir()
    # Act
    result = _run(env, "count", "--compare-live", env["source"])
    # Assert
    assert "bob" not in result.output


def test_validate_files_lists_every_file_through_a_read_only_access(env):
    # Arrange
    _run(env, "init", "--yes")
    _run(env, "create", env["source"], "--yes")
    out = env["tmp"] / "list.jsonl"
    # Act
    _run(env, "--no-lock", "validate-files", env["source"], "--out", str(out))
    # Assert
    assert [json.loads(x)["verified"] for x in out.read_text().splitlines()] == [True]


def test_validate_files_exits_44_when_a_file_is_not_stored(env):
    # Arrange
    _run(env, "init", "--yes")
    _run(env, "create", env["source"], "--yes")
    (env["tmp"] / "users" / "alice" / "later.txt").write_text("later")
    # Act
    result = _run(env, "validate-files", env["source"])
    # Assert
    assert result.exit_code == EXIT_SNAPSHOT_COVERAGE, result.output


def test_create_json_reports_coverage(env):
    # Arrange
    _run(env, "init", "--yes")
    # Act
    result = _run(env, "--json", "create", env["source"], "--yes")
    # Assert
    assert json.loads(result.output)["coverage"][0]["ok"] is True
