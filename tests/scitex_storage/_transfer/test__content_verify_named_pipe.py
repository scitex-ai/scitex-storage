"""A named pipe in a tree is refused, never waited for."""

import os
import subprocess
import sys

import pytest

from scitex_storage._transfer._remote_digest import (
    REMOTE_DIGEST_CMD,
    parse_remote_manifest,
)

_DIGEST = """
import sys
from scitex_storage._transfer._content_verify import digest_tree
print(sorted(digest_tree(sys.argv[1]).unreadable))
"""

_MOVE = """
import sys
from scitex_storage._transfer._move import apply_move, plan_move
apply_move(plan_move(sys.argv[1], sys.argv[2], state_dir=sys.argv[3]))
"""


@pytest.fixture
def tree(tmp_path):
    folder = tmp_path / "src"
    folder.mkdir()
    (folder / "a").write_text("x")
    os.mkfifo(folder / "pipe")
    return folder


def _python(code, *args):
    """A process of its own, ended after 20 seconds."""
    return subprocess.run(
        [sys.executable, "-c", code, *map(str, args)],
        capture_output=True,
        text=True,
        timeout=20,
    )


def test_a_pipe_is_named_as_unreadable(tree):
    # Arrange
    # Act
    done = _python(_DIGEST, tree)
    # Assert
    assert done.stdout.strip() == "['pipe']"


def test_move_refuses_a_tree_with_a_pipe(tree, tmp_path):
    # Arrange
    # Act
    done = _python(_MOVE, tree, tmp_path / "dst", tmp_path / "home" / "moves")
    # Assert
    assert done.returncode == 1


def test_refused_move_leaves_the_tree(tree, tmp_path):
    # Arrange
    # Act
    _python(_MOVE, tree, tmp_path / "dst", tmp_path / "home" / "moves")
    # Assert
    assert sorted(p.name for p in tree.iterdir()) == ["a", "pipe"]


def test_the_command_for_the_storage_host_names_the_pipe(tree):
    # Arrange
    command = REMOTE_DIGEST_CMD.format(path=tree)
    # Act
    done = subprocess.run(
        ["timeout", "20", "sh", "-c", command], capture_output=True, text=True
    )
    # Assert
    assert list(parse_remote_manifest(done.stdout).unreadable) == ["pipe"]
