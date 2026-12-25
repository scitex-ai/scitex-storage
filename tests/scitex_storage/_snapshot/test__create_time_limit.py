"""A snapshot that runs into its time limit is a recorded failure."""

import pytest

from scitex_storage._snapshot import SnapshotError, apply_create, read_status
from scitex_storage._snapshot._create import CreatePlan
from scitex_storage._snapshot._restic import Repo

from .conftest import capture, environ


@pytest.fixture
def slow_create(tmp_path, password_file):
    """Take a snapshot with a stand-in restic that never gets ready."""
    program = tmp_path / "restic"
    program.write_text("#!/bin/sh\nexec sleep 30\n")
    program.chmod(0o755)
    folder = tmp_path / "src"
    folder.mkdir()
    (folder / "a").write_text("x")
    repo = Repo(str(tmp_path / "repo"), str(password_file))
    plan = CreatePlan(
        source_files=1, source_bytes=1, repo=repo.location, sources=[str(folder)]
    )

    def run():
        with environ(SCITEX_STORAGE_RESTIC=str(program)):
            apply_create(plan, repo, status_path=tmp_path / "status.json", timeout=0.5)

    return run


def test_time_limit_raises_a_snapshot_error(slow_create):
    # Arrange
    # Act
    error = capture(slow_create)
    # Assert
    assert isinstance(error, SnapshotError)


def test_time_limit_is_recorded_as_a_failure(slow_create, tmp_path):
    # Arrange
    # Act
    capture(slow_create)
    # Assert
    assert read_status(tmp_path / "status.json")["stages"]["create"]["ok"] is False
