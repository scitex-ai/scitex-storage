"""A folder is dropped as planned although junk was taken out of it first."""

import os

import pytest

from scitex_storage._transfer._relocate import (
    apply_relocate,
    plan_relocate,
    restore_relocate,
)

SPEC = {"moves": [{"from": "a", "to": "z"}], "drop": ["old"]}


@pytest.fixture
def tree(tmp_path):
    previous = os.environ.get("HOME")
    os.environ["HOME"] = str(tmp_path / "home")
    root = tmp_path / "tree"
    for name in ("old/~$x.docx", "old/keep.txt", "a/b.txt"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(name)
    yield root
    if previous is None:
        os.environ.pop("HOME", None)
    else:
        os.environ["HOME"] = previous


def _files(root):
    return sorted(
        str(p.relative_to(root))
        for p in root.rglob("*")
        if p.is_file() and ".old" not in p.parts
    )


def test_run_completes_when_a_dropped_folder_held_junk(tree):
    # Arrange
    plan = plan_relocate(SPEC, tree, run_id="r1")
    # Act
    manifest = apply_relocate(plan)
    # Assert
    assert manifest.complete


def test_dropped_folder_leaves_only_the_moved_file(tree):
    # Arrange
    plan = plan_relocate(SPEC, tree, run_id="r1")
    # Act
    apply_relocate(plan)
    # Assert
    assert _files(tree) == ["z/b.txt"]


def test_restore_brings_back_the_folder_and_its_junk(tree):
    # Arrange
    before = _files(tree)
    apply_relocate(plan_relocate(SPEC, tree, run_id="r1"))
    # Act
    restore_relocate("r1")
    # Assert
    assert _files(tree) == before
