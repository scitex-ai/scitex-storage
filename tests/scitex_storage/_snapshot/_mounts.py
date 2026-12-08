"""Real kernel mounts for snapshot scoping tests (tmpfs, overlayfs).

Mounting needs root. The tests use ``sudo -n`` (GitHub's runners and the
developer hosts allow it) or run directly as root. Without either they skip,
which is NOT overlay coverage; ``SCITEX_STORAGE_TESTS_REQUIRE_MOUNTS=1``
(set in CI) turns the skip into a failure.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REQUIRE_ENV = "SCITEX_STORAGE_TESTS_REQUIRE_MOUNTS"


def _as_root(*argv: str) -> list[str]:
    return list(argv) if os.geteuid() == 0 else ["sudo", "-n", *argv]


def can_mount() -> bool:
    if os.geteuid() == 0:
        return True
    if not shutil.which("sudo"):
        return False
    probe = subprocess.run(
        ["sudo", "-n", "true"], capture_output=True, timeout=10, check=False
    )
    return probe.returncode == 0


def require_mounts() -> None:
    if can_mount():
        return
    message = "cannot mount (needs root or passwordless sudo); not overlay coverage"
    if os.environ.get(REQUIRE_ENV) == "1":
        pytest.fail(message)
    pytest.skip(message)


def root_run(*argv: str) -> None:
    subprocess.run(_as_root(*argv), check=True, capture_output=True, timeout=60)


def mount_tmpfs(where: Path) -> Path:
    """A fresh tmpfs at ``where``, owned by the current user."""
    where.mkdir(parents=True, exist_ok=True)
    options = f"size=64m,mode=0755,uid={os.getuid()},gid={os.getgid()}"
    root_run("mount", "-t", "tmpfs", "-o", options, "tmpfs", str(where))
    return where


@contextlib.contextmanager
def mounted():
    """Collects mount points; unmounts them (innermost first) on exit."""
    points: list[Path] = []
    try:
        yield points
    finally:
        for point in reversed(points):
            subprocess.run(
                _as_root("umount", "-l", str(point)),
                capture_output=True,
                timeout=60,
                check=False,
            )


def mount_split_overlay(base: Path, points: list[Path]) -> Path:
    """An overlay whose lower and upper layers are two separate filesystems.

    With ``xino=off`` the kernel reports the overlay's st_dev for directories
    and the holding layer's st_dev for files: the shape of a host whose root
    is ``overlay lowerdir=/rom,upperdir=/overlay/upper``.
    """
    lower = mount_tmpfs(base / "lower")
    points.append(lower)
    upperfs = mount_tmpfs(base / "upperfs")
    points.append(upperfs)
    (upperfs / "upper").mkdir()
    (upperfs / "work").mkdir()
    merged = base / "merged"
    merged.mkdir()
    for t in range(3):
        for f in range(20):
            path = lower / f"user{t}" / "proj" / f"lower{f}.txt"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"lower {t} {f}\n" * (f + 1))
    options = (
        f"lowerdir={lower},upperdir={upperfs / 'upper'},"
        f"workdir={upperfs / 'work'},xino=off"
    )
    root_run("mount", "-t", "overlay", "overlay", "-o", options, str(merged))
    points.append(merged)
    for t in range(3):
        for f in range(5):
            (merged / f"user{t}" / "proj" / f"upper{f}.txt").write_text(
                f"upper {t} {f}\n"
            )
    return merged
