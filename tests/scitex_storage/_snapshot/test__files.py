"""Every file read back from a real restic repository and compared with the disk."""

from __future__ import annotations

import json
import os

import pytest

from scitex_storage._snapshot import (
    SnapshotError,
    SnapshotRefused,
    apply_create,
    plan_create,
    validate_files,
    write_list,
)

from .conftest import capture


@pytest.fixture
def stored(source, repo):
    """A snapshot of ``source`` (12 files); returns the directory."""
    apply_create(plan_create([str(source)], repo), repo)
    return source


def _reasons(report) -> dict:
    return {
        os.path.relpath(r["path"], report.path): r["reason"]
        for r in report.rows
        if not r["verified"]
    }


def test_an_unchanged_directory_is_verified_file_by_file(stored, repo):
    # Arrange
    expected = (True, 12, 12)
    # Act
    report = validate_files(repo, stored)
    # Assert
    assert (report.ok, report.verified, report.on_disk) == expected


def test_each_kind_of_unverified_file_is_named(stored, repo):
    # Arrange
    (stored / "user0/proj/file0.txt").write_text("edited\n")
    (stored / "user1/new.txt").write_text("written after the snapshot\n")
    (stored / "user1/link").symlink_to("proj/file0.txt")
    (stored / "user2/proj/file3.txt").unlink()
    # Act
    reasons = _reasons(validate_files(repo, stored))
    # Assert
    assert reasons == {
        "user0/proj/file0.txt": "content differs from the snapshot",
        "user1/new.txt": "not in the snapshot",
        "user1/link": "not a regular file",
        "user2/proj/file3.txt": "not on disk",
    }


def test_an_edit_that_keeps_size_and_time_is_found(stored, repo):
    # Arrange
    victim = stored / "user0/proj/file0.txt"
    before = victim.stat()
    victim.write_text(victim.read_text().replace("tenant 0", "tenant 9"))
    os.utime(victim, ns=(before.st_atime_ns, before.st_mtime_ns))
    # Act
    report = validate_files(repo, stored)
    # Assert
    assert _reasons(report) == {
        "user0/proj/file0.txt": "content differs from the snapshot"
    }


def test_a_subdirectory_and_unusual_names_are_checked(source, repo):
    # Arrange
    folder = source / "user0"
    (folder / ("long-" * 40 + ".eml")).write_text("long name\n")
    (folder / "請求書 [2].eml").write_text("non-ASCII name\n")
    apply_create(plan_create([str(source)], repo), repo)
    # Act
    report = validate_files(repo, folder)
    # Assert
    assert (report.ok, report.verified) == (True, 6)


def test_a_damaged_repository_is_an_error_and_not_a_list(stored, repo):
    # Arrange: overwrite the start of every pack file
    for where, _, names in os.walk(f"{repo.location}/data"):
        for name in names:
            pack = os.path.join(where, name)
            os.chmod(pack, 0o600)
            with open(pack, "r+b") as stream:
                stream.write(b"\0" * 64)
    # Act
    error = capture(lambda: validate_files(repo, stored))
    # Assert
    assert isinstance(error, SnapshotError)


def test_a_directory_that_was_never_stored_is_not_verified(stored, repo, tmp_path):
    # Arrange
    other = tmp_path / "other"
    other.mkdir()
    (other / "a.txt").write_text("a\n")
    # Act
    report = validate_files(repo, other)
    # Assert
    assert (report.ok, _reasons(report)) == (False, {"a.txt": "not in the snapshot"})


def test_a_path_through_a_link_is_refused(stored, repo, tmp_path):
    # Arrange
    link = tmp_path / "link"
    link.symlink_to(stored)
    # Act
    error = capture(lambda: validate_files(repo, link))
    # Assert
    assert isinstance(error, SnapshotRefused)


def test_the_list_is_private_and_has_one_line_per_file(stored, repo, tmp_path):
    # Arrange
    report = validate_files(repo, stored)
    # Act
    target = write_list(report, tmp_path / "list.jsonl")
    # Assert
    lines = [json.loads(line) for line in target.read_text().splitlines()]
    mode = target.stat().st_mode & 0o777
    assert (len(lines), all(x["verified"] for x in lines), mode) == (12, True, 0o600)
