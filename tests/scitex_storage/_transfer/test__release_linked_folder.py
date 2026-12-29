"""``release swap`` on a link that is reached through a linked folder."""

import os

import pytest

from scitex_storage._transfer._release import apply_release_swap, plan_release_swap


@pytest.fixture
def served(tmp_path):
    """``srv -> store/deep/rel`` and, inside it, the relative ``current -> v1``."""
    previous = os.environ.get("HOME")
    os.environ["HOME"] = str(tmp_path / "home")
    for version in ("v1", "v2"):
        folder = tmp_path / "store" / "deep" / "rel" / version
        folder.mkdir(parents=True)
        (folder / "data").write_text(version)
    (tmp_path / "srv").symlink_to("store/deep/rel")
    link = tmp_path / "srv" / "current"
    link.symlink_to("v1")
    yield link
    if previous is None:
        os.environ.pop("HOME", None)
    else:
        os.environ["HOME"] = previous


def _swap(link):
    new = link.parent.resolve() / "v2"
    plan = plan_release_swap("ds", link=str(link), to=str(new), reason="monthly")
    return apply_release_swap(plan)


def test_swap_through_a_linked_folder_serves_the_new_release(served):
    # Arrange
    # Act
    _swap(served)
    # Assert
    assert (served / "data").read_text() == "v2"


def test_swap_through_a_linked_folder_keeps_the_link_relative(served):
    # Arrange
    # Act
    _swap(served)
    # Assert
    assert os.readlink(served) == "v2"
