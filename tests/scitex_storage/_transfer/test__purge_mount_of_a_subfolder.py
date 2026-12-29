"""Purge sees a bind mount when the file system is itself mounted in part."""

import os

import pytest

from scitex_storage._transfer import _purge


@pytest.fixture
def tables(tmp_path):
    """A mount table: ``<fs>/sub`` is mounted at ``B``, ``<fs>/sub/x`` at ``/C``."""
    folder = tmp_path / "B" / "x"
    folder.mkdir(parents=True)
    device = os.lstat(folder).st_dev
    number = f"{os.major(device)}:{os.minor(device)}"
    own = tmp_path / "proc" / "self"
    (own / "ns").mkdir(parents=True)
    (own / "ns" / "mnt").symlink_to("mnt:[4026500000]")
    (own / "mountinfo").write_text(
        f"100 1 {number} /sub {tmp_path / 'B'} rw - ext4 /dev/x rw\n"
        f"101 1 {number} /sub/x /C rw - ext4 /dev/x rw\n"
    )
    return folder, tmp_path / "proc"


def test_bind_mount_is_seen_through_a_mounted_subfolder(tables):
    # Arrange
    folder, proc = tables
    # Act
    found, _ = _purge._find_mounts(folder, proc)
    # Assert
    assert found == ["bind mount of /sub/x at /C"]
