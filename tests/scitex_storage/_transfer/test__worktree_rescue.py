"""Tests for the rescue-list matcher and the ignored-file inventory."""

import os
from pathlib import Path

import pytest

from scitex_storage._transfer._worktree_rescue import inventory, matches, rescue


def test_double_star_matches_deep_paths():
    # Arrange
    patterns = ["GITIGNORED/**"]
    # Act
    hit = matches("GITIGNORED/a/b/c.md", patterns)
    # Assert
    assert hit


def test_double_star_does_not_match_a_sibling_prefix():
    # Arrange
    patterns = ["GITIGNORED/**"]
    # Act
    hit = matches("GITIGNORED-old/a.md", patterns)
    # Assert
    assert not hit


def test_single_star_stays_in_one_component():
    # Arrange
    patterns = ["logs/*.txt"]
    # Act
    hit = matches("logs/deep/a.txt", patterns)
    # Assert
    assert not hit


def test_slashless_pattern_matches_basename_at_any_depth():
    # Arrange
    patterns = ["*.log"]
    # Act
    hit = matches("a/b/run.log", patterns)
    # Assert
    assert hit


def test_bare_ignored_directory_is_matched_through_its_contents(tmp_path):
    # Arrange: git reports `GITIGNORED/` as one entry
    (tmp_path / "GITIGNORED" / "sub").mkdir(parents=True)
    (tmp_path / "GITIGNORED" / "sub" / "n.md").write_text("x")
    # Act
    inv = inventory(tmp_path, ["GITIGNORED/"], ["GITIGNORED/**"])
    # Assert
    assert inv.rescue == ["GITIGNORED/sub/n.md"]


def test_symlinked_directory_is_listed_not_followed(tmp_path):
    # Arrange
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "big.bin").write_bytes(b"x")
    (tmp_path / "GITIGNORED").mkdir()
    (tmp_path / "GITIGNORED" / "link").symlink_to(tmp_path / "outside")
    # Act
    inv = inventory(tmp_path, ["GITIGNORED/"], ["GITIGNORED/**"])
    # Assert
    assert inv.rescue == ["GITIGNORED/link"]


def test_rescue_recreates_symlinks_as_symlinks(tmp_path):
    # Arrange
    src = tmp_path / "wt"
    src.mkdir()
    (src / "dangling").symlink_to("missing-target")
    # Act
    rescue(src, ["dangling"], tmp_path / "out")
    # Assert
    assert os.readlink(tmp_path / "out" / "dangling") == "missing-target"


def test_rescue_refuses_a_target_that_exists(tmp_path):
    # Arrange
    for folder, text in (("wt", "mine"), ("out", "theirs")):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "notes.md").write_text(text)
    # Act
    # Assert
    with pytest.raises(FileExistsError, match="refusing to write over"):
        rescue(tmp_path / "wt", ["notes.md"], tmp_path / "out")


def test_lost_summary_counts_files_per_entry(tmp_path):
    # Arrange
    (tmp_path / "build").mkdir()
    for name in ("a", "b"):
        (tmp_path / "build" / name).write_text(name)
    # Act
    inv = inventory(tmp_path, ["build/"], ["GITIGNORED/**"])
    # Assert
    assert inv.lost_summary() == ["build/ (2 files)"]


@pytest.fixture
def changing_folder():
    # A kernel folder whose file uuid reads differently every time.
    folder = Path("/proc/sys/kernel/random")
    if not (folder / "uuid").exists():
        pytest.skip("needs a Linux /proc")
    return folder


def test_a_rescued_copy_that_differs_is_refused(tmp_path, changing_folder):
    # Arrange
    out = tmp_path / "out"
    # Act
    # Assert
    with pytest.raises(OSError, match="differs"):
        rescue(changing_folder, ["uuid"], out)


# EOF
