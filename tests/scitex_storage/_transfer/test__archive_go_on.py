"""An interrupted copy can be finished at the place the command named."""

import os
import shlex

import pytest
from click.testing import CliRunner

from scitex_storage._cli import main


@pytest.fixture
def source(tmp_path, nas):
    folder = tmp_path / "exp"
    folder.mkdir()
    for name in ("a.csv", "b.csv"):
        (folder / name).write_text(name)
    return folder


@pytest.fixture
def interrupted(tmp_path, nas, source):
    """The output of a backup whose rsync stops after the first file."""
    program = tmp_path / "programs" / "rsync"
    program.write_text(
        "#!/bin/sh\n"
        "for last; do :; done\n"
        f"to='{nas}'/${{last#*:??}}\n"
        f"mkdir -p \"$to\" && cp -f '{source}/a.csv' \"$to/\"\n"
        "echo connection lost >&2; exit 12\n"
    )
    program.chmod(0o755)
    result = CliRunner().invoke(
        main, ["backup", str(source), "--to", "scitex-nas-02", "--yes"]
    )
    os.unlink(program)
    return result.output


def _named_command(output):
    line = next(ln for ln in output.splitlines() if "--remote-path" in ln)
    return shlex.split(line)[1:]


@pytest.mark.requires_fd
def test_named_command_finishes_the_interrupted_copy(interrupted):
    # Arrange
    command = _named_command(interrupted)
    # Act
    result = CliRunner().invoke(main, command)
    # Assert
    assert result.exit_code == 0


@pytest.mark.requires_fd
def test_finished_copy_lies_at_the_first_place(interrupted, nas):
    # Arrange
    command = _named_command(interrupted)
    # Act
    CliRunner().invoke(main, command)
    # Assert
    assert len(list(nas.rglob("a.csv"))) == 1


def test_backup_help_points_to_snapshot_for_regular_backups():
    # Arrange
    # Act
    result = CliRunner().invoke(main, ["backup", "--help"])
    # Assert
    assert "for regular backups use `snapshot`" in " ".join(result.output.split())
