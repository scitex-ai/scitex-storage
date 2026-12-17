"""Mount scoping and the stat-only live count, on real trees and real mounts."""

from __future__ import annotations

import os

import pytest

from scitex_storage._snapshot._scope import (
    literal_pattern,
    mountpoints,
    mounts_below,
    restic_excludes,
    walk_source,
)

from ._mounts import mount_split_overlay, mount_tmpfs, mounted, require_mounts
from .conftest import make_tree


def test_mountpoints_unescapes_spaces(tmp_path):
    # Arrange -- the kernel writes a space in a mount point as \040
    info = tmp_path / "mountinfo"
    info.write_text(
        "22 1 0:21 / / rw - ext4 /dev/sda1 rw\n"
        "30 22 0:30 / /srv/my\\040data rw - tmpfs tmpfs rw\n"
    )
    # Act
    points = mountpoints(str(info))
    # Assert
    assert points == ["/", "/srv/my data"]


def test_mounts_below_keeps_only_outermost_strictly_below():
    # Arrange
    points = ["/", "/srv", "/srv/users/a", "/srv/users/a/b", "/srv/usersX"]
    # Act
    below = mounts_below("/srv/users", points)
    # Assert
    assert below == ["/srv/users/a"]


def test_literal_pattern_escapes_glob_characters():
    # Arrange
    path = "/srv/a*b[1]"
    # Act
    pattern = literal_pattern(path)
    # Assert
    assert restic_excludes(pattern, "/srv/a*b[1]") and not restic_excludes(
        pattern, "/srv/aXb1"
    )


@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("*.tmp", "/srv/u/x.tmp", True),
        ("*.tmp", "/srv/u/x.txt", False),
        ("/srv/u/cache", "/srv/u/cache", True),
        ("/srv/u/cache", "/srv/x/u/cache", False),
        ("cache", "/srv/x/u/cache", True),
        ("/srv/**/node_modules", "/srv/a/b/node_modules", True),
        ("/srv/*/cache", "/srv/a/b/cache", False),
    ],
)
def test_restic_excludes_follows_restic_pattern_rules(pattern, path, expected):
    # Arrange
    absolute = path
    # Act
    matched = restic_excludes(pattern, absolute)
    # Assert
    assert matched is expected


def test_walk_source_counts_regular_files_and_bytes(tmp_path):
    # Arrange
    source = make_tree(tmp_path / "users")
    os.symlink(source / "user0", source / "link")
    expected = sum(p.stat().st_size for p in source.rglob("*.txt"))
    # Act
    count = walk_source(str(source))
    # Assert
    assert (count.files, count.bytes) == (12, expected)


def test_walk_source_applies_user_excludes(tmp_path):
    # Arrange
    source = make_tree(tmp_path / "users")
    # Act
    count = walk_source(str(source), excludes=["user0"])
    # Assert
    assert count.files == 8


def test_walk_source_on_one_filesystem_is_not_stacked(tmp_path):
    # Arrange
    source = make_tree(tmp_path / "users")
    # Act
    count = walk_source(str(source))
    # Assert
    assert count.stacked is False


def test_walk_source_does_not_enter_a_real_mount_below(tmp_path):
    # Arrange -- a tmpfs mounted inside the source, holding 5 files
    require_mounts()
    source = make_tree(tmp_path / "users")
    with mounted() as points:
        inner = mount_tmpfs(source / "user0" / "mnt")
        points.append(inner)
        for i in range(5):
            (inner / f"m{i}.txt").write_text("m")
        # Act
        count = walk_source(str(source))
    # Assert
    assert (count.files, count.mount_excludes) == (12, [str(inner)])


def test_split_overlay_reports_another_st_dev_for_files_than_dirs(tmp_path):
    # Arrange -- the precondition the overlay tests rely on
    require_mounts()
    with mounted() as points:
        merged = mount_split_overlay(tmp_path, points)
        # Act
        dir_dev = os.lstat(merged / "user0").st_dev
        file_dev = os.lstat(merged / "user0" / "proj" / "lower0.txt").st_dev
    # Assert
    assert dir_dev != file_dev


def test_walk_source_marks_a_split_overlay_stacked(tmp_path):
    # Arrange
    require_mounts()
    with mounted() as points:
        merged = mount_split_overlay(tmp_path, points)
        # Act
        count = walk_source(str(merged))
    # Assert
    assert (count.stacked, count.files) == (True, 75)
