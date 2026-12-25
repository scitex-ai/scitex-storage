"""Every source and every direct child folder must be in the snapshot.

The trees here are smaller than the 10-file slack, so only the folder rule can
see that one is missing. Real restic, real trees, real mounts where the kernel
allows. ``mount_excludes`` tells restic alone to skip a path that the live
count still holds: the shape of a silent loss.
"""

from __future__ import annotations

import dataclasses
import os
import subprocess

import pytest

from scitex_storage._snapshot import (
    CoverageError,
    apply_create,
    coverage_report,
    plan_create,
    read_status,
    snapshot_counts,
)
from scitex_storage._snapshot._restic import restic_binary

from ._mounts import mount_tmpfs, mounted, require_mounts
from .conftest import capture, environ, make_tree


def _create_without(source, repo, *lost, status=None):
    """The error of a run whose restic silently skips the ``lost`` paths."""
    plan = plan_create([str(source)], repo)
    short = dataclasses.replace(plan, mount_excludes=[str(p) for p in lost])
    return capture(lambda: apply_create(short, repo, status_path=status))


def _around_backup(before=None, after=None):
    """A runner: real restic, with something happening just before or after."""

    def run(command, **kwargs):
        is_backup = "backup" in command
        if is_backup and before:
            before()
        result = subprocess.run(command, **kwargs)
        if is_backup and after:
            after()
        return result

    return run


# --- what must fail ---------------------------------------------------------


def test_a_small_missing_folder_fails_create(source, repo):
    # Arrange
    lost = source / "user1"
    # Act
    error = _create_without(source, repo, lost)
    # Assert
    assert isinstance(error, CoverageError)


def test_a_missing_folder_without_files_fails_create(source, repo):
    # Arrange
    lost = source / "user9"
    lost.mkdir()
    # Act
    error = _create_without(source, repo, lost)
    # Assert
    assert isinstance(error, CoverageError)


def test_a_folder_stored_without_its_files_fails_create(source, repo):
    # Arrange -- the folder itself is stored, all it holds is not
    lost = source / "user1" / "proj"
    # Act
    error = _create_without(source, repo, lost)
    # Assert
    assert isinstance(error, CoverageError)


def test_a_missing_small_source_with_files_fails_create(source, repo, tmp_path):
    # Arrange
    small = make_tree(tmp_path / "small", tenants=1, files_per_tenant=1)
    plan = plan_create([str(source), str(small)], repo)
    short = dataclasses.replace(plan, mount_excludes=[str(small)])
    # Act
    error = capture(lambda: apply_create(short, repo))
    # Assert
    assert isinstance(error, CoverageError)


def test_a_missing_source_without_files_fails_create(source, repo, tmp_path):
    # Arrange -- away while restic runs (restic never excludes a listed source)
    empty = tmp_path / "empty"
    empty.mkdir()
    plan = plan_create([str(source), str(empty)], repo)
    away = _around_backup(before=empty.rmdir, after=empty.mkdir)
    # Act
    error = capture(lambda: apply_create(plan, repo, runner=away))
    # Assert
    assert "source not in snapshot" in str(error)


def test_compare_live_flags_a_small_missing_folder(source, repo):
    # Arrange
    _create_without(source, repo, source / "user1")
    # Act
    report = coverage_report(repo, "latest", [str(source)], compare_live=True)
    # Assert
    assert report["ok"] is False


@pytest.fixture
def stored(source, repo):
    """``source``, with a complete snapshot of it in ``repo``."""
    apply_create(plan_create([str(source)], repo), repo)
    return source


@pytest.fixture
def locked(source):
    """``user1`` of ``source``, which this user may not read."""
    if os.geteuid() == 0:
        pytest.skip("root reads a mode-000 folder")
    folder = source / "user1"
    folder.chmod(0)
    yield folder
    folder.chmod(0o755)


def test_an_unreadable_folder_fails_create(source, repo, locked):
    # Arrange
    plan = plan_create([str(source)], repo)
    # Act
    error = capture(lambda: apply_create(plan, repo))
    # Assert
    assert "1 folder(s) not readable, files unknown (no. 2 by name)" in str(error)


def test_compare_live_does_not_take_an_unreadable_folder_for_empty(
    stored, locked, repo
):
    # Arrange -- stored whole, then closed: only the live side is unknown
    paths = [str(stored)]
    # Act
    report = coverage_report(repo, "latest", paths, compare_live=True)
    # Assert
    assert report["paths"][0]["live"]["folders_unreadable"] == 1


def test_an_unreadable_folder_that_is_excluded_does_not_fail_create(
    source, repo, locked
):
    # Arrange
    plan = plan_create([str(source)], repo, excludes=[locked.name])
    # Act
    result = apply_create(plan, repo)
    # Assert
    assert result.coverage[0]["folders_unreadable"] == 0


# --- what others read: a count and a position, no folder name -----------------


def test_the_error_gives_the_position_of_the_missing_folder(source, repo):
    # Arrange
    lost = source / "user1"
    # Act
    error = _create_without(source, repo, lost)
    # Assert
    assert "1 folder(s) not in snapshot (no. 2 by name)" in str(error)


def test_the_position_counts_excluded_folders_too(source, repo):
    # Arrange -- the operator lists the disk, where the excluded folder is there
    (source / "cache").mkdir()
    plan = plan_create([str(source)], repo, excludes=["cache"])
    short = dataclasses.replace(plan, mount_excludes=[str(source / "user1")])
    # Act
    error = capture(lambda: apply_create(short, repo))
    # Assert
    assert "(no. 3 by name)" in str(error)


def test_the_status_file_does_not_name_the_missing_folder(source, repo, tmp_path):
    # Arrange
    status = tmp_path / "status.json"
    # Act
    _create_without(source, repo, source / "user1", status=status)
    # Assert
    coverage = read_status(status)["stages"]["create"]["coverage"]
    assert "user1" not in str(coverage)


def test_a_missing_folder_is_recorded_as_failed_create(source, repo, tmp_path):
    # Arrange
    status = tmp_path / "status.json"
    # Act
    _create_without(source, repo, source / "user1", status=status)
    # Assert
    create = read_status(status)["stages"]["create"]
    assert (create["ok"], create["coverage"][0]["folders_absent"]) == (False, 1)


def test_the_error_says_which_command_shows_the_names(source, repo):
    # Arrange
    lost = source / "user1"
    # Act
    error = _create_without(source, repo, lost)
    # Assert
    assert "snapshot count --name-folders" in str(error)


def test_name_folders_names_the_missing_folder(source, repo):
    # Arrange
    _create_without(source, repo, source / "user1")
    # Act
    report = coverage_report(
        repo, "latest", [str(source)], compare_live=True, name_folders=True
    )
    # Assert
    assert report["paths"][0]["live"]["folders"]["absent"] == ["user1"]


# --- cost ---------------------------------------------------------------------


def test_create_lists_the_snapshot_once(source, repo, tmp_path):
    # Arrange -- a wrapper writes down each call and runs the real restic
    calls = tmp_path / "calls.txt"
    wrapper = tmp_path / "restic-logged"
    wrapper.write_text(
        f'#!/bin/sh\necho "$*" >> {calls}\nexec {restic_binary()} "$@"\n'
    )
    wrapper.chmod(0o755)
    plan = plan_create([str(source)], repo)
    # Act
    with environ(SCITEX_STORAGE_RESTIC=str(wrapper)):
        apply_create(plan, repo)
    # Assert
    assert sum(" ls " in line for line in calls.read_text().splitlines()) == 1


# --- what must not fail -------------------------------------------------------


def test_an_excluded_folder_does_not_fail_create(source, repo):
    # Arrange
    plan = plan_create([str(source)], repo, excludes=["user1"])
    # Act
    result = apply_create(plan, repo)
    # Assert
    assert result.coverage[0]["folders_checked"] == 2


def test_a_folder_whose_files_are_all_excluded_does_not_fail_create(source, repo):
    # Arrange
    plan = plan_create([str(source)], repo, excludes=[f"{source}/user1/*"])
    # Act
    result = apply_create(plan, repo)
    # Assert
    assert result.coverage[0]["folders_checked"] == 3


def test_an_empty_folder_does_not_fail_create(source, repo):
    # Arrange
    (source / "user9").mkdir()
    plan = plan_create([str(source)], repo)
    # Act
    result = apply_create(plan, repo)
    # Assert
    assert result.coverage_ok


def test_a_link_to_a_folder_is_not_a_folder(source, repo):
    # Arrange
    (source / "link").symlink_to(source / "user0")
    plan = plan_create([str(source)], repo)
    # Act
    result = apply_create(plan, repo)
    # Assert
    assert result.coverage[0]["folders_checked"] == 3


def test_a_folder_name_that_is_not_utf8_does_not_fail_create(source, repo):
    # Arrange -- restic lists each such byte as U+FFFD
    folder = os.fsencode(source) + b"/caf\xe9\xe3\x81"
    os.mkdir(folder)
    with open(folder + b"/f.txt", "w") as stream:
        stream.write("x")
    plan = plan_create([str(source)], repo)
    # Act
    result = apply_create(plan, repo)
    # Assert
    assert result.coverage[0]["folders_checked"] == 4


def test_a_folder_created_during_the_run_does_not_fail_create(source, repo):
    # Arrange
    plan = plan_create([str(source)], repo)
    late = _around_backup(after=lambda: make_tree(source / "late", 1, 1))
    # Act
    result = apply_create(plan, repo, runner=late)
    # Assert
    assert result.coverage[0]["folders_checked"] == 3


def test_a_folder_removed_during_the_run_does_not_fail_create(source, repo):
    # Arrange
    gone = source / "gone"
    gone.mkdir()
    plan = plan_create([str(source)], repo)
    # Act
    result = apply_create(plan, repo, runner=_around_backup(before=gone.rmdir))
    # Assert
    assert result.coverage[0]["folders_checked"] == 3


def test_a_folder_emptied_during_the_run_does_not_fail_create(source, repo):
    # Arrange
    only = source / "user9" / "only.txt"
    only.parent.mkdir()
    only.write_text("x")
    plan = plan_create([str(source)], repo)
    # Act
    result = apply_create(plan, repo, runner=_around_backup(before=only.unlink))
    # Assert
    assert result.coverage_ok


@pytest.mark.parametrize("where", ["user1", "mnt"])
def test_a_mount_point_does_not_fail_create(source, repo, where):
    # Arrange
    require_mounts()
    with mounted() as points:
        points.append(mount_tmpfs(source / where))
        (source / where / "foreign.txt").write_text("not ours")
        plan = plan_create([str(source)], repo)
        # Act
        error = capture(lambda: apply_create(plan, repo))
    # Assert
    assert error is None


def test_a_folder_mounted_over_during_the_run_does_not_fail_create(source, repo):
    # Arrange
    require_mounts()
    with mounted() as points:
        plan = plan_create([str(source)], repo)
        late = _around_backup(
            before=lambda: points.append(mount_tmpfs(source / "user1"))
        )
        # Act
        error = capture(lambda: apply_create(plan, repo, runner=late))
    # Assert
    assert error is None


# --- counting nested paths ----------------------------------------------------


def test_a_path_inside_another_counts_for_both(source, repo):
    # Arrange
    apply_create(plan_create([str(source)], repo), repo)
    inner = str(source / "user1")
    # Act
    _, counts = snapshot_counts(repo, "latest", [str(source), inner])
    # Assert
    assert (counts[str(source)].files, counts[inner].files) == (12, 4)
