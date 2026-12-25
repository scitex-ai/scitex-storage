"""A move carries hard links and extended attributes to the new place."""

import os

import pytest

from scitex_storage._transfer._move import apply_move, plan_move


@pytest.fixture
def source(tmp_path):
    folder = tmp_path / "src"
    folder.mkdir()
    (folder / "a").write_text("x" * 100)
    os.link(folder / "a", folder / "b")
    return folder


def _move(source, tmp_path):
    target = tmp_path / "dst"
    apply_move(plan_move(source, target, state_dir=tmp_path / "home" / "moves"))
    return target


def test_move_keeps_two_names_of_one_file(source, tmp_path):
    # Arrange
    # Act
    target = _move(source, tmp_path)
    # Assert
    assert (target / "a").samefile(target / "b")


@pytest.fixture
def marked(source):
    try:
        os.setxattr(source / "a", "user.owner", b"lab 3")
    except OSError:
        pytest.skip("this file system holds no user attributes")
    return source


def test_move_keeps_an_extended_attribute(marked, tmp_path):
    # Arrange
    # Act
    target = _move(marked, tmp_path)
    # Assert
    assert os.getxattr(target / "a", "user.owner") == b"lab 3"
