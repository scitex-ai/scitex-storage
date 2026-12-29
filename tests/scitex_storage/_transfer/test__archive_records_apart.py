"""Every archive keeps its own record, and restore reads the right one."""

import json
import time

import pytest

from scitex_storage._transfer._archive import (
    apply_archive,
    iter_manifests,
    plan_archive,
)
from scitex_storage._transfer._archive_transport import _manifest_dir
from scitex_storage._transfer._remote_target import remote_target_verifier
from scitex_storage._transfer._restore import apply_restore, plan_restore
from scitex_storage._transfer._retention import sweep_restorable

DESTINATION = "scitex-nas-02"


def _archive(folder, text, remote_path=None):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "x").write_text(text)
    return apply_archive(plan_archive(folder, DESTINATION, remote_path=remote_path))


@pytest.fixture
def two_folders(tmp_path, nas):
    """``a--b`` and ``a/b``: the same name when ``/`` becomes ``--``."""
    _archive(tmp_path / "a--b", "AAA")
    _archive(tmp_path / "a" / "b", "BBB")
    return tmp_path


@pytest.mark.requires_fd
@pytest.mark.parametrize("name", ["a--b", "a/b"])
def test_plan_names_the_folder_that_was_asked_for(two_folders, name):
    # Arrange
    folder = two_folders / name
    # Act
    plan = plan_restore(folder)
    # Assert
    assert plan.manifest.source == str(folder)


@pytest.mark.requires_fd
@pytest.mark.parametrize("name, text", [("a--b", "AAA"), ("a/b", "BBB")])
def test_restore_brings_back_the_folder_that_was_asked_for(two_folders, name, text):
    # Arrange
    folder = two_folders / name
    # Act
    apply_restore(plan_restore(folder))
    # Assert
    assert (folder / "x").read_text() == text


def _old_record(source):
    """A record under the name older versions used."""
    flattened = str(source).lstrip("/").replace("/", "--")
    path = _manifest_dir() / f"{flattened}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "source": str(source),
        "destination": DESTINATION,
        "remote_path": "~/old",
        "size_bytes": 3,
        "file_count": 1,
        "checksummed": True,
        "archived_at": 0.0,
    }
    path.write_text(json.dumps(record))


def test_plan_finds_a_record_under_its_older_name(tmp_path, nas):
    # Arrange
    _old_record(tmp_path / "a--b")
    # Act
    plan = plan_restore(tmp_path / "a--b")
    # Assert
    assert plan.manifest.remote_path == "~/old"


def test_plan_refuses_the_record_of_another_folder(tmp_path, nas):
    # Arrange
    _old_record(tmp_path / "a--b")
    # Act
    # Assert
    with pytest.raises(FileNotFoundError, match="another folder"):
        plan_restore(tmp_path / "a" / "b")


@pytest.mark.requires_fd
def test_second_archive_keeps_the_record_of_the_first(tmp_path, nas):
    # Arrange
    _archive(tmp_path / "exp", "old", "~/one")
    # Act
    _archive(tmp_path / "exp", "new", "~/two")
    # Assert
    assert {m.remote_path for m in iter_manifests()} == {"~/one", "~/two"}


@pytest.mark.requires_fd
def test_sweep_still_deletes_the_expired_original_of_the_first(tmp_path, nas):
    # Arrange
    first = _archive(tmp_path / "exp", "old", "~/one")
    second = _archive(tmp_path / "exp", "new", "~/two")
    # Act
    report = sweep_restorable(
        dry_run=False,
        now=time.time() + 8 * 86400,
        target_verifier=remote_target_verifier(),
    )
    # Assert
    assert sorted(report.removed) == sorted([first.staged_path, second.staged_path])
