"""A folder that a process only names is in use. Real processes, real /proc."""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scitex_storage._transfer._process_paths import (
    argument_hits,
    own_ancestors,
    search_path_hits,
)
from scitex_storage._transfer._purge import _find_holders

SLEEP = "import time; time.sleep(60)"


@pytest.fixture
def folder(tmp_path):
    path = tmp_path / "repo" / ".worktrees" / "live"
    (path / "src").mkdir(parents=True)
    return path


@pytest.fixture
def start(tmp_path):
    """Start a process elsewhere; give its /proc entry once it runs our program."""
    children = []

    def _start(*args, **env):
        child = subprocess.Popen(
            [sys.executable, "-S", "-c", SLEEP, *args],
            cwd="/",
            env={"PATH": "/usr/bin:/bin", **env},
        )
        children.append(child)
        entry = Path(f"/proc/{child.pid}")
        for _ in range(500):
            if SLEEP.encode() in (entry / "cmdline").read_bytes():
                break
            time.sleep(0.01)
        return entry

    yield _start
    for child in children:
        child.kill()
        child.wait()


def _table(tmp_path, entry):
    proc = tmp_path / "proc"
    proc.mkdir()
    (proc / entry.name).symlink_to(entry)
    return proc


def test_a_python_path_into_the_folder_is_found(folder, start):
    # Arrange
    entry = start(PYTHONPATH=f"/opt/x:{folder}/src")
    # Act
    hits = search_path_hits(entry, str(folder))
    # Assert
    assert hits == [f"PYTHONPATH={folder}/src"]


def test_a_neighbour_with_the_same_beginning_is_not_found(folder, start):
    # Arrange
    entry = start(PYTHONPATH=f"{folder}-2/src")
    # Act
    hits = search_path_hits(entry, str(folder))
    # Assert
    assert hits == []


def test_an_inherited_working_directory_name_is_not_a_use(folder, start):
    # Arrange
    entry = start(OLDPWD=str(folder), TMPDIR=f"{folder}/tmp")
    # Act
    hits = search_path_hits(entry, str(folder))
    # Assert
    assert hits == []


@pytest.mark.parametrize("form", ["{}/run.py", "--root={}/run.py"])
def test_a_start_argument_in_the_folder_is_found(folder, start, form):
    # Arrange
    entry = start(form.format(folder))
    # Act
    hits = argument_hits(entry, str(folder))
    # Assert
    assert hits == [f"arg={folder}/run.py"]


def test_a_path_inside_a_longer_text_is_not_found(folder, start):
    # Arrange
    entry = start(f"look at {folder}/run.py")
    # Act
    hits = argument_hits(entry, str(folder))
    # Assert
    assert hits == []


def test_the_caller_and_its_parent_are_ancestors():
    # Arrange
    expected = {os.getpid(), os.getppid()}
    # Act
    found = own_ancestors()
    # Assert
    assert expected <= found


def test_the_holder_scan_reports_a_python_path(folder, start, tmp_path):
    # Arrange
    entry = start(PYTHONPATH=f"{folder}/src")
    # Act
    holders, _ = _find_holders(folder, _table(tmp_path, entry))
    # Assert
    assert len(holders) == 1 and f"PYTHONPATH={folder}/src" in holders[0]


def test_the_holder_scan_tells_nothing_else_of_the_environment(
    folder, start, tmp_path
):
    # Arrange
    entry = start(PYTHONPATH=f"/opt/other:{folder}/src", SOME_WORD="not-for-the-log")
    # Act
    holders, _ = _find_holders(folder, _table(tmp_path, entry))
    # Assert
    assert "not-for-the-log" not in holders[0] and "/opt/other" not in holders[0]
