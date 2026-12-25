"""Restore neither trusts nor replaces local files without looking."""

import os

import pytest

from scitex_storage._transfer._archive import apply_archive, plan_archive
from scitex_storage._transfer._restore import apply_restore, plan_restore

pytestmark = pytest.mark.requires_fd


@pytest.fixture
def backed_up(tmp_path, nas):
    """A folder that has a verified backup and is still there."""
    source = tmp_path / "exp"
    source.mkdir()
    (source / "data.bin").write_text("GOOD DATA")
    apply_archive(
        plan_archive(source, "scitex-nas-02"),
        remove_source=False,
        verify_content_too=True,
    )
    return source


def _damage(file):
    """Other content, same size and same time."""
    before = file.stat()
    file.write_text("BAD?!DATA")
    os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))


def test_delete_remote_keeps_the_archive_when_local_data_differs(backed_up, nas):
    # Arrange
    _damage(backed_up / "data.bin")
    # Act
    try:
        apply_restore(plan_restore(backed_up), delete_remote=True)
    except (RuntimeError, FileExistsError):
        pass
    # Assert
    assert [p.read_text() for p in nas.rglob("data.bin")] == ["GOOD DATA"]


def test_delete_remote_removes_the_archive_after_equal_content(backed_up, nas):
    # Arrange
    (backed_up / "data.bin").unlink()
    backed_up.rmdir()
    # Act
    apply_restore(plan_restore(backed_up), delete_remote=True)
    # Assert
    assert list(nas.rglob("data.bin")) == []
