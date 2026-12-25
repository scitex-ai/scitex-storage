"""What `sweep` puts into its tar, and when it must keep the folder.

Everything goes through ``_sweep_one`` on real folders, and the tar is unpacked
with the real ``tar`` program, as a user would do it. Changes "meanwhile" are
made by a real thread that waits until the tar under construction has grown.
"""

from __future__ import annotations

import os
import stat
import subprocess
import threading
import time
from pathlib import Path

import pytest

from scitex_storage._transfer._sweep import SweepCandidate, _sweep_one

BIG = 128 * 1024 * 1024
WHEN = 1_600_000_000


def _candidate(folder: Path) -> SweepCandidate:
    size = sum(p.lstat().st_size for p in folder.rglob("*"))
    return SweepCandidate(folder.name, folder, 1, size, 0.0)


def _refusal(folder: Path) -> str:
    """The refusal's text, or "" when the folder was swept."""
    try:
        _sweep_one(_candidate(folder))
    except (OSError, RuntimeError) as error:
        return str(error)
    return ""


def _sweep_and_unpack(folder: Path) -> Path:
    """Sweep, then unpack the tar elsewhere with the ``tar`` program."""
    result = _sweep_one(_candidate(folder))
    out = folder.parent / "unpacked"
    out.mkdir()
    subprocess.run(["tar", "-xpf", str(result.tar_path), "-C", str(out)], check=True)
    return out / folder.name


@pytest.fixture
def hog(tmp_path):
    """A folder holding every kind of entry a plain packing tends to lose."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("not mine")
    root = tmp_path / "hog"
    (root / "sub").mkdir(parents=True)
    (root / "empty").mkdir()
    (root / "sub" / "data.bin").write_bytes(b"0123456789")
    os.link(root / "sub" / "data.bin", root / "z-same-file")
    (root / "to-file").symlink_to("sub/data.bin")
    (root / "to-folder").symlink_to(outside)
    (root / "broken").symlink_to("nowhere")
    (root / os.fsdecode(b"bad-\xff-name")).write_bytes(b"odd")
    (root / "run.sh").write_bytes(b"#!/bin/sh\n")
    (root / "run.sh").chmod(0o751)
    (root / "empty").chmod(0o700)
    for name in ("empty", "sub", "."):
        os.utime(root / name, (WHEN, WHEN))
    return root


@pytest.fixture
def big(tmp_path):
    """A folder whose tar takes long enough to change something meanwhile."""
    root = tmp_path / "big"
    root.mkdir()
    (root / "data.bin").touch()
    os.truncate(root / "data.bin", BIG)
    return root


@pytest.fixture
def ordinary_user():
    """File modes stop an ordinary user, never root."""
    if os.geteuid() == 0:
        pytest.skip("root may read and remove everything")


def _while_packing(folder: Path, action) -> threading.Thread:
    """Run ``action(tar_path)`` once the unfinished tar holds a megabyte."""
    partial = folder.parent / f".{folder.name}.tar.sweeping"

    def wait() -> None:
        until = time.monotonic() + 60
        while time.monotonic() < until:
            try:
                if partial.stat().st_size > 2**20:
                    action(partial)
                    return
            except FileNotFoundError:
                pass
            time.sleep(0.0005)

    thread = threading.Thread(target=wait)
    thread.start()
    return thread


def _damage(partial: Path) -> None:
    with open(partial, "r+b") as stream:
        stream.seek(500_000)
        stream.write(b"damaged")


def _facts(root: Path) -> list:
    """Name, type and mode, time, link target and content of every entry."""
    facts = []
    for path in sorted([root, *root.rglob("*")]):
        info = path.lstat()
        target = os.readlink(path) if path.is_symlink() else None
        body = path.read_bytes() if stat.S_ISREG(info.st_mode) else None
        facts.append(
            (
                str(path.relative_to(root)),
                info.st_mode,
                int(info.st_mtime),
                target,
                body,
            )
        )
    return facts


# --- what the tar holds ----------------------------------------------------


def test_a_link_to_a_folder_is_in_the_tar_as_a_link(hog, tmp_path):
    # Arrange
    link = "to-folder"
    # Act
    unpacked = _sweep_and_unpack(hog)
    # Assert
    assert os.path.islink(unpacked / link)


def test_an_empty_folder_is_in_the_tar(hog):
    # Arrange
    name = "empty"
    # Act
    unpacked = _sweep_and_unpack(hog)
    # Assert
    assert (unpacked / name).is_dir()


def test_a_folder_keeps_its_time(hog):
    # Arrange
    name = "sub"
    # Act
    unpacked = _sweep_and_unpack(hog)
    # Assert
    assert (unpacked / name).stat().st_mtime == WHEN


def test_unpacking_gives_back_every_entry(hog):
    # Arrange
    before = _facts(hog)
    # Act
    unpacked = _sweep_and_unpack(hog)
    # Assert
    assert _facts(unpacked) == before


def test_hard_links_stay_one_file(hog):
    # Arrange
    names = ("z-same-file", "sub/data.bin")
    # Act
    unpacked = _sweep_and_unpack(hog)
    # Assert
    assert (unpacked / names[0]).samefile(unpacked / names[1])


# --- when the folder must stay ---------------------------------------------


def test_a_file_added_while_packing_is_not_lost(big):
    # Arrange
    late = big / "late.txt"
    thread = _while_packing(big, lambda _partial: late.write_text("late"))
    # Act
    _refusal(big)
    thread.join()
    # Assert
    assert late.is_file()


def test_a_change_while_packing_is_named_in_the_refusal(big):
    # Arrange
    thread = _while_packing(big, lambda _partial: (big / "late").mkdir())
    # Act
    refusal = _refusal(big)
    thread.join()
    # Assert
    assert refusal == f"{big} was not swept: it changed while it was being packed."


def test_a_damaged_tar_keeps_the_folder(big):
    # Arrange
    thread = _while_packing(big, _damage)
    # Act
    _refusal(big)
    thread.join()
    # Assert
    assert (big / "data.bin").is_file()


def test_a_damaged_tar_is_removed(big):
    # Arrange
    thread = _while_packing(big, _damage)
    # Act
    _refusal(big)
    thread.join()
    # Assert
    assert [p.name for p in big.parent.iterdir()] == ["big"]


def test_a_socket_keeps_the_folder(hog):
    # Arrange
    os.mknod(hog / "service.sock", stat.S_IFSOCK | 0o600)
    # Act
    _refusal(hog)
    # Assert
    assert (hog / "service.sock").exists()


def test_a_folder_that_cannot_be_emptied_gets_no_tar(hog, ordinary_user):
    # Arrange
    (hog / "sub").chmod(0o555)
    # Act
    _refusal(hog)
    (hog / "sub").chmod(0o755)
    # Assert
    assert not (hog.parent / "hog.tar").exists()


def test_an_unreadable_file_keeps_the_folder(hog, ordinary_user):
    # Arrange
    (hog / "run.sh").chmod(0o000)
    before = sorted(p.name for p in hog.iterdir())
    # Act
    _refusal(hog)
    # Assert
    assert sorted(p.name for p in hog.iterdir()) == before


# EOF
