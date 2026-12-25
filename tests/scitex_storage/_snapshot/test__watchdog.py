"""The restore watchdog kills a stalled or overlong restic and raises.

Real executables in tmp_path stand in for restic (via $SCITEX_STORAGE_RESTIC):
one that sleeps without I/O (the 2026-12-04 hang), one that keeps writing.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from scitex_storage._snapshot._restic import Repo, SnapshotError
from scitex_storage._snapshot._watchdog import io_bytes, run_restic_watched

from .conftest import capture, environ


def _script(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)
    return path


@pytest.fixture
def repo_handle(tmp_path):
    pw = tmp_path / "pw"
    pw.write_text("x")
    return Repo(str(tmp_path / "repo"), str(pw))


def test_io_bytes_reads_this_process():
    # Arrange
    pid = os.getpid()
    # Act
    value = io_bytes(pid)
    # Assert
    assert isinstance(value, int) and value > 0


def test_a_silent_restic_is_killed_as_stalled(tmp_path, repo_handle):
    # Arrange -- sleeps for a minute without reading or writing
    fake = _script(tmp_path / "restic", "sleep 60")
    # Act
    with environ(SCITEX_STORAGE_RESTIC=str(fake)):
        error = capture(
            lambda: run_restic_watched(
                repo_handle,
                ["restore", "latest"],
                stall_seconds=1.0,
                timeout=30.0,
                poll_seconds=0.2,
            )
        )
    # Assert
    assert isinstance(error, SnapshotError) and "stalled" in str(error)


def test_a_stalled_restic_is_killed_quickly(tmp_path, repo_handle):
    # Arrange
    fake = _script(tmp_path / "restic", "sleep 60")
    start = time.monotonic()
    # Act
    with environ(SCITEX_STORAGE_RESTIC=str(fake)):
        capture(
            lambda: run_restic_watched(
                repo_handle,
                ["restore", "latest"],
                stall_seconds=1.0,
                timeout=30.0,
                poll_seconds=0.2,
            )
        )
    # Assert
    assert time.monotonic() - start < 10


def test_a_restic_past_the_wall_clock_is_killed(tmp_path, repo_handle):
    # Arrange -- keeps writing (never stalls) but runs too long
    out = tmp_path / "sink"
    fake = _script(
        tmp_path / "restic",
        f"while :; do head -c 2097152 /dev/zero >> {out}; sleep 0.1; done",
    )
    # Act
    with environ(SCITEX_STORAGE_RESTIC=str(fake)):
        error = capture(
            lambda: run_restic_watched(
                repo_handle,
                ["restore", "latest"],
                stall_seconds=5.0,
                timeout=1.5,
                poll_seconds=0.2,
            )
        )
    # Assert
    assert isinstance(error, SnapshotError) and "exceeded" in str(error)


def test_a_working_restic_completes(tmp_path, repo_handle):
    # Arrange -- writes steadily, then exits 0
    out = tmp_path / "sink"
    fake = _script(
        tmp_path / "restic",
        f"for i in 1 2 3; do head -c 2097152 /dev/zero >> {out}; sleep 0.3; done; echo done",
    )
    # Act
    with environ(SCITEX_STORAGE_RESTIC=str(fake)):
        result = run_restic_watched(
            repo_handle,
            ["restore", "latest"],
            stall_seconds=2.0,
            timeout=30.0,
            poll_seconds=0.2,
        )
    # Assert
    assert result.returncode == 0 and "done" in result.stdout


def test_a_failing_restic_raises_with_its_code(tmp_path, repo_handle):
    # Arrange
    fake = _script(tmp_path / "restic", "echo boom >&2; exit 7")
    # Act
    with environ(SCITEX_STORAGE_RESTIC=str(fake)):
        error = capture(
            lambda: run_restic_watched(
                repo_handle,
                ["restore", "latest"],
                stall_seconds=5.0,
                timeout=30.0,
                poll_seconds=0.2,
            )
        )
    # Assert
    assert getattr(error, "code", None) == 7
