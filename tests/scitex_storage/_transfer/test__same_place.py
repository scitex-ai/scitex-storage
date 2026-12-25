"""A copy that is the source itself is not a copy."""

import pytest

from scitex_storage._transfer._archive import apply_archive, plan_archive
from scitex_storage._transfer._retire import (
    RetireRefusedError,
    apply_retire,
    plan_retire,
)

DESTINATION = "scitex-nas-02"

pytestmark = pytest.mark.requires_fd


@pytest.fixture
def source(tmp_path, nas):
    folder = tmp_path / "only-copy"
    folder.mkdir()
    (folder / "data.bin").write_text("ONLY COPY")
    return folder


def _backup(source, remote_path):
    return apply_archive(
        plan_archive(source, DESTINATION, remote_path=str(remote_path)),
        remove_source=False,
        verify_content_too=True,
    )


def test_backup_refuses_the_source_as_its_own_target(source):
    # Arrange
    # Act
    # Assert
    with pytest.raises(RuntimeError, match="same place"):
        _backup(source, source)


def test_backup_refuses_a_link_to_the_source(source, nas):
    # Arrange
    (nas / "alias").symlink_to(source)
    # Act
    # Assert
    with pytest.raises(RuntimeError, match="same place"):
        _backup(source, nas / "alias")


def test_refused_backup_leaves_nothing_behind_in_the_source(source):
    # Arrange
    # Act
    try:
        _backup(source, source)
    except RuntimeError:
        pass
    # Assert
    assert [p.name for p in source.iterdir()] == ["data.bin"]


def test_backup_leaves_only_the_data_at_the_target(source, nas):
    # Arrange
    # Act
    _backup(source, nas / "copy")
    # Assert
    assert [p.name for p in (nas / "copy").iterdir()] == ["data.bin"]


def _retire_after_the_target_became_the_source(source, nas):
    """The place of the backup is now a link to the source."""
    _backup(source, nas / "copy")
    (nas / "copy").rename(nas / "moved")
    (nas / "copy").symlink_to(source)
    return plan_retire(plan_archive(source, DESTINATION).manifest_path)


def test_retire_refuses_when_the_archive_is_the_source(source, nas):
    # Arrange
    plan = _retire_after_the_target_became_the_source(source, nas)
    # Act
    # Assert
    with pytest.raises(RetireRefusedError, match="same place"):
        apply_retire(plan)


def test_refused_retire_keeps_the_only_copy(source, nas):
    # Arrange
    plan = _retire_after_the_target_became_the_source(source, nas)
    # Act
    try:
        apply_retire(plan)
    except RetireRefusedError:
        pass
    # Assert
    assert (source / "data.bin").read_text() == "ONLY COPY"


def test_retire_deletes_the_source_when_the_archive_is_elsewhere(source, nas):
    # Arrange
    _backup(source, nas / "copy")
    plan = plan_retire(plan_archive(source, DESTINATION).manifest_path)
    # Act
    apply_retire(plan)
    # Assert
    assert not source.exists()


def test_backup_refuses_a_target_inside_the_source(source):
    # Arrange
    # Act
    # Assert
    with pytest.raises(RuntimeError, match="overlap"):
        _backup(source, source / "deep" / "keep")


def test_refused_backup_inside_the_source_copies_nothing(source):
    # Arrange
    # Act
    try:
        _backup(source, source / "deep" / "keep")
    except RuntimeError:
        pass
    # Assert
    assert [p for p in source.rglob("*") if p.is_file()] == [source / "data.bin"]


@pytest.fixture
def inside(source, nas):
    """The place of a verified backup is a link into the source by now.

    The copy lies in ``source/keep``; the record is the one of a tree that
    holds the copy, as if every other check agreed.
    """
    _backup(source, nas / "copy")
    (nas / "copy").rename(source / "keep")
    (nas / "copy").symlink_to(source / "keep")
    return plan_retire(plan_archive(source, DESTINATION).manifest_path)


def test_retire_refuses_when_the_archive_lies_inside_the_source(inside):
    # Arrange
    # Act
    # Assert
    with pytest.raises(RetireRefusedError, match="overlap"):
        apply_retire(inside)


def test_retire_refuses_when_the_archive_is_a_sibling_to_delete(source, nas, tmp_path):
    # Arrange -- the backup went to a tree of hard links to the source
    twin = tmp_path / "twin"
    twin.mkdir()
    (twin / "data.bin").hardlink_to(source / "data.bin")
    _backup(source, twin)
    record = plan_archive(source, DESTINATION).manifest_path
    plan = plan_retire(record, (str(twin),))
    # Act
    # Assert
    with pytest.raises(RetireRefusedError, match="same place"):
        apply_retire(plan)


def test_backup_of_one_file_goes_to_a_folder_beside_it(source):
    # Arrange
    plan = plan_archive(
        source / "data.bin",
        DESTINATION,
        remote_path=str(source / "keep"),
        allow_file=True,
    )
    # Act
    manifest = apply_archive(plan, remove_source=False, verify_content_too=True)
    # Assert
    assert manifest.verified == "verified"
