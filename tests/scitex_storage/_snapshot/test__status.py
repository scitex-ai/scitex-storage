"""The status file read by `alarm --snapshot-status`."""

from __future__ import annotations

import os
import stat

import pytest

from scitex_storage._snapshot._status import read_status, record_stage

from .conftest import capture


def test_read_status_of_missing_file_is_empty(tmp_path):
    # Arrange
    path = tmp_path / "absent.json"
    # Act
    status = read_status(path)
    # Assert
    assert status == {}


def test_read_status_of_garbage_is_empty(tmp_path):
    # Arrange
    path = tmp_path / "s.json"
    path.write_text("{not json")
    # Act
    status = read_status(path)
    # Assert
    assert status == {}


def test_successful_create_sets_recovery_point(tmp_path):
    # Arrange
    path = tmp_path / "s.json"
    # Act
    record_stage(path, "create", True, "snapshot abc")
    # Assert
    assert "last_success_at" in read_status(path)


def test_failed_stage_does_not_set_recovery_point(tmp_path):
    # Arrange
    path = tmp_path / "s.json"
    # Act
    record_stage(path, "copy", False, "ssh refused")
    # Assert
    assert "last_success_at" not in read_status(path)


def test_failed_stage_records_last_error(tmp_path):
    # Arrange
    path = tmp_path / "s.json"
    # Act
    record_stage(path, "copy", False, "ssh refused")
    # Assert
    assert read_status(path)["last_error"] == "copy: ssh refused"


def test_stages_merge_rather_than_replace(tmp_path):
    # Arrange
    path = tmp_path / "s.json"
    record_stage(path, "create", True, "snapshot abc")
    # Act
    record_stage(path, "copy", True, "copied")
    # Assert
    assert set(read_status(path)["stages"]) == {"create", "copy"}


def test_status_file_is_world_readable(tmp_path):
    # Arrange
    path = tmp_path / "s.json"
    # Act
    record_stage(path, "create", True, "snapshot abc")
    # Assert
    assert stat.S_IMODE(path.stat().st_mode) == 0o644


def test_unknown_stage_is_rejected(tmp_path):
    # Arrange
    path = tmp_path / "s.json"
    # Act
    error = capture(lambda: record_stage(path, "bogus", True))
    # Assert
    assert isinstance(error, ValueError)


def _invocation_id(value):
    """Set (or unset, for None) INVOCATION_ID; yield; restore the original."""
    saved = os.environ.pop("INVOCATION_ID", None)
    if value is not None:
        os.environ["INVOCATION_ID"] = value
    try:
        yield
    finally:
        os.environ.pop("INVOCATION_ID", None)
        if saved is not None:
            os.environ["INVOCATION_ID"] = saved


@pytest.fixture
def no_systemd_env():
    yield from _invocation_id(None)


@pytest.fixture
def systemd_env():
    yield from _invocation_id("0123456789abcdef0123456789abcdef")


def test_verdict_outside_systemd_is_marked_cli(tmp_path, no_systemd_env):
    # Arrange
    path = tmp_path / "s.json"
    # Act
    record_stage(path, "create", True, "snapshot abc")
    # Assert
    assert read_status(path)["stages"]["create"]["via"] == "cli"


def test_verdict_inside_systemd_is_marked_systemd(tmp_path, systemd_env):
    # Arrange
    path = tmp_path / "s.json"
    # Act
    record_stage(path, "create", True, "snapshot abc")
    # Assert
    assert read_status(path)["stages"]["create"]["via"] == "systemd"


def test_none_path_records_nothing():
    # Arrange
    path = None
    # Act
    result = record_stage(path, "create", True)
    # Assert
    assert result is None
