"""Restore neither trusts nor replaces local files without looking."""

import os

import pytest
from click.testing import CliRunner

from scitex_storage._cli import main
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


def test_restore_refuses_to_replace_local_files(backed_up):
    # Arrange
    (backed_up / "data.bin").write_text("much work since then")
    # Act
    # Assert
    with pytest.raises(FileExistsError, match="--overwrite"):
        apply_restore(plan_restore(backed_up))


def test_refused_restore_keeps_the_newer_file(backed_up):
    # Arrange
    (backed_up / "data.bin").write_text("much work since then")
    # Act
    try:
        apply_restore(plan_restore(backed_up))
    except FileExistsError:
        pass
    # Assert
    assert (backed_up / "data.bin").read_text() == "much work since then"


def test_overwrite_replaces_a_file_of_the_same_size_and_time(backed_up):
    # Arrange
    _damage(backed_up / "data.bin")
    # Act
    apply_restore(plan_restore(backed_up), overwrite=True)
    # Assert
    assert (backed_up / "data.bin").read_text() == "GOOD DATA"


def test_overwrite_with_delete_remote_keeps_the_archive_beside_other_files(
    backed_up, nas
):
    # Arrange
    (backed_up / "later.txt").write_text("not in the archive")
    # Act
    try:
        apply_restore(plan_restore(backed_up), delete_remote=True, overwrite=True)
    except RuntimeError:
        pass
    # Assert
    assert [p.read_text() for p in nas.rglob("data.bin")] == ["GOOD DATA"]


def test_restore_fills_an_empty_folder(backed_up):
    # Arrange
    (backed_up / "data.bin").unlink()
    # Act
    apply_restore(plan_restore(backed_up))
    # Assert
    assert (backed_up / "data.bin").read_text() == "GOOD DATA"


def test_dry_run_says_that_the_restore_would_be_refused(backed_up):
    # Arrange
    runner = CliRunner()
    # Act
    result = runner.invoke(main, ["restore", str(backed_up)])
    # Assert
    assert "WOULD REFUSE" in result.output


def test_restore_command_replaces_local_files_when_told_to(backed_up):
    # Arrange
    (backed_up / "data.bin").write_text("to be replaced")
    # Act
    CliRunner().invoke(main, ["restore", str(backed_up), "--overwrite", "--yes"])
    # Assert
    assert (backed_up / "data.bin").read_text() == "GOOD DATA"


def test_restore_command_exits_nonzero_when_refused(backed_up):
    # Arrange
    runner = CliRunner()
    # Act
    result = runner.invoke(main, ["restore", str(backed_up), "--yes"])
    # Assert
    assert result.exit_code == 1
