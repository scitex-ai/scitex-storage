"""A move carries hard links and extended attributes to the new place."""

import os

import pytest

from scitex_storage._transfer._move import (
    MoveRecoveryRequired,
    apply_move,
    plan_move,
)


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


@pytest.fixture
def refusing_target(tmp_path):
    """rsync as it ends on a target that holds no attributes (NFS, exFAT)."""
    programs = tmp_path / "programs"
    programs.mkdir()
    (programs / "rsync").write_text(
        "#!/bin/sh\n"
        "echo 'rsync: [receiver] rsync_xal_set: lsetxattr(\"/t/a\",\"user.owner\")"
        " failed: Operation not supported (95)' >&2\n"
        "exit 23\n"
    )
    (programs / "rsync").chmod(0o755)
    previous = os.environ["PATH"]
    os.environ["PATH"] = f"{programs}{os.pathsep}{previous}"
    yield
    os.environ["PATH"] = previous


def test_move_says_that_the_target_cannot_hold_attributes(
    source, tmp_path, refusing_target
):
    # Arrange
    # Act
    # Assert
    with pytest.raises(MoveRecoveryRequired, match="cannot hold the ACLs or ext"):
        _move(source, tmp_path)


def test_source_stays_when_the_target_cannot_hold_attributes(
    source, tmp_path, refusing_target
):
    # Arrange
    # Act
    try:
        _move(source, tmp_path)
    except MoveRecoveryRequired:
        pass
    # Assert
    assert sorted(p.name for p in source.iterdir()) == ["a", "b"]
