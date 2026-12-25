"""``images prune`` keeps what a link outside the pruned folder points to."""

import os
import time

import pytest

from scitex_storage._images import apply_prune, plan_prune


@pytest.fixture
def images(tmp_path):
    """Five builds in ``store/containers/sac-base``; build 1 is the oldest."""
    folder = tmp_path / "store" / "containers" / "sac-base"
    folder.mkdir(parents=True)
    for number in range(1, 6):
        build = folder / f"sac-base-{number}.sif"
        build.write_text(str(number))
        then = time.time() - 1000 + number
        os.utime(build, (then, then))
    return folder


@pytest.mark.parametrize(
    "link",
    ["../sac-base.sif", "../../sac-base.sif", "../other/base.sif", "live/base.sif"],
)
def test_prune_keeps_the_build_a_link_elsewhere_points_to(images, link):
    # Arrange
    place = images / link
    place.parent.mkdir(exist_ok=True)
    place.symlink_to(images / "sac-base-1.sif")
    # Act
    apply_prune(plan_prune(images, keep=3))
    # Assert
    assert place.exists()


def test_prune_keeps_the_target_of_a_relative_outer_link(images):
    # Arrange -- the layout the module documents
    link = images.parent / "sac-base.sif"
    link.symlink_to("sac-base/sac-base-1.sif")
    # Act
    apply_prune(plan_prune(images, keep=3))
    # Assert
    assert link.exists()


def test_prune_still_removes_builds_no_link_points_to(images):
    # Arrange
    (images.parent / "sac-base.sif").symlink_to(images / "sac-base-1.sif")
    # Act
    result = apply_prune(plan_prune(images, keep=3))
    # Assert
    assert [c.path.name for c in result.removed] == ["sac-base-3.sif", "sac-base-2.sif"]


def test_apply_refuses_when_an_outer_link_appeared_after_the_plan(images):
    # Arrange
    plan = plan_prune(images, keep=3)
    (images.parent / "sac-base.sif").symlink_to(images / "sac-base-2.sif")
    # Act
    # Assert
    with pytest.raises(FileExistsError, match="a link points to it"):
        apply_prune(plan)
