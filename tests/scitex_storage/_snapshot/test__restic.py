"""restic invocation: binary lookup, password handling, errors, JSON parsing."""

from __future__ import annotations

from scitex_storage._snapshot._restic import (
    RESTIC_EXIT_BAD_PASSWORD,
    Repo,
    SnapshotError,
    _env,
    json_lines,
    latest_snapshot,
    restic_binary,
)

from .conftest import capture, environ


def test_restic_binary_refuses_non_executable_override(tmp_path):
    # Arrange
    fake = tmp_path / "restic"
    fake.write_text("not executable")
    # Act
    with environ(SCITEX_STORAGE_RESTIC=str(fake)):
        error = capture(restic_binary)
    # Assert
    assert isinstance(error, SnapshotError)


def test_restic_binary_refuses_when_missing():
    # Arrange
    empty_path = ""
    # Act
    with environ(SCITEX_STORAGE_RESTIC=None, PATH=empty_path):
        error = capture(restic_binary)
    # Assert
    assert isinstance(error, SnapshotError)


def test_env_drops_inherited_password():
    # Arrange
    leaked = "leaked"
    # Act
    with environ(RESTIC_PASSWORD=leaked):
        env = _env("/run/pw")
    # Assert
    assert "RESTIC_PASSWORD" not in env


def test_env_points_restic_at_the_password_file():
    # Arrange
    password_file = "/run/pw"
    # Act
    env = _env(password_file)
    # Assert
    assert env["RESTIC_PASSWORD_FILE"] == password_file


def test_repo_sftp_location_is_not_local():
    # Arrange
    location = "sftp:scitex-nas-02:restic/hub"
    # Act
    repo = Repo(location, "/pw")
    # Assert
    assert repo.is_local is False


def test_repo_path_location_is_local():
    # Arrange
    location = "/volume1/backups/restic/hub"
    # Act
    repo = Repo(location, "/pw")
    # Assert
    assert repo.is_local is True


def test_json_lines_skips_progress_text():
    # Arrange
    text = 'progress 50%\n{"message_type": "summary", "files_new": 1}\nnot json {'
    # Act
    parsed = json_lines(text)
    # Assert
    assert parsed == [{"message_type": "summary", "files_new": 1}]


def test_latest_snapshot_of_empty_repo_is_none(repo):
    # Arrange
    empty = repo
    # Act
    newest = latest_snapshot(empty)
    # Assert
    assert newest is None


def test_wrong_password_raises_with_restic_code(repo, tmp_path):
    # Arrange
    wrong = tmp_path / "wrong.pass"
    wrong.write_text("not the password")
    # Act
    error = capture(lambda: latest_snapshot(Repo(repo.location, str(wrong))))
    # Assert
    assert getattr(error, "code", None) == RESTIC_EXIT_BAD_PASSWORD
