#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Run a restic command that must make progress, and kill it if it stops.

Measured 2026-12-04 on a prod repository: ``restic restore`` of one directory
sat for 3 h with every thread waiting and no repository file open. A restore
test that never returns never reports, and the alarm stays green. This runner
watches the bytes the process writes (``/proc/<pid>/io`` ``wchar``) and the
wall clock; no progress for ``stall_seconds`` or a run past ``timeout`` kills
restic and raises :class:`SnapshotError`, which the restore test records as a
failed stage -- so the alarm fires.
"""

from __future__ import annotations

import subprocess
import tempfile
import time
from pathlib import Path
from typing import Callable, Sequence

from ._restic import Repo, SnapshotError, error_text, restic_binary
from ._restic import _env as restic_env

DEFAULT_STALL_SECONDS = 600.0
DEFAULT_RESTORE_TIMEOUT = 4 * 3600.0
POLL_SECONDS = 5.0


#: Less than this many bytes read+written within ``stall_seconds`` is a stall.
#: (The hung restore of 2026-12-04 still moved a few dozen bytes per minute.)
MIN_PROGRESS_BYTES = 1 << 20


def io_bytes(pid: int) -> int | None:
    """Bytes the process has read plus written so far, or None when unreadable.

    Reads count too: ``restore --verify`` re-reads restored files and writes
    nothing for a while, which must not look like a stall.
    """
    try:
        fields = dict(
            line.split(":", 1) for line in Path(f"/proc/{pid}/io").read_text().splitlines()
        )
        return int(fields["rchar"]) + int(fields["wchar"])
    except (OSError, ValueError, KeyError):
        return None


def run_restic_watched(
    repo: Repo,
    args: Sequence[str],
    *,
    stall_seconds: float = DEFAULT_STALL_SECONDS,
    timeout: float | None = DEFAULT_RESTORE_TIMEOUT,
    progress: Callable[[int], int | None] = io_bytes,
    min_progress_bytes: int = MIN_PROGRESS_BYTES,
    clock: Callable[[], float] = time.monotonic,
    poll_seconds: float = POLL_SECONDS,
    what: str = "restore",
) -> subprocess.CompletedProcess:
    """Run ``restic -r REPO ARGS``; kill it on a stall or timeout; raise on failure.

    ``progress(pid)`` returns a monotonically growing counter (default: bytes
    read + written). Less than ``min_progress_bytes`` of growth within
    ``stall_seconds`` is a stall. When it cannot be read, only the wall-clock
    timeout applies.
    """
    command = [restic_binary(), "-r", repo.location]
    for option in repo.options:
        command += ["-o", option]
    command += list(args)
    # Output goes to temporary files, not pipes: a full pipe buffer would block
    # restic and turn the watchdog's own plumbing into the stall it detects.
    out = tempfile.TemporaryFile(mode="w+")
    err = tempfile.TemporaryFile(mode="w+")
    proc = subprocess.Popen(command, env=restic_env(repo.password_file), stdout=out, stderr=err)
    start = window_start = clock()
    window_value = progress(proc.pid)
    reason = None
    while proc.poll() is None:
        time.sleep(poll_seconds)
        now = clock()
        value = progress(proc.pid)
        if value is not None and (window_value is None or value - window_value >= min_progress_bytes):
            window_value, window_start = value, now
        if timeout is not None and now - start > timeout:
            reason = f"{what} exceeded {timeout:.0f} s"
        elif window_value is not None and now - window_start > stall_seconds:
            reason = f"{what} made no progress for {stall_seconds:.0f} s (stalled)"
        if reason:
            proc.kill()
            proc.wait()
            raise SnapshotError(f"{reason}; restic killed")
    out.seek(0)
    err.seek(0)
    result = subprocess.CompletedProcess(command, proc.returncode, out.read(), err.read())
    out.close()
    err.close()
    if result.returncode != 0:
        raise SnapshotError(f"{what}: {error_text(result)}", code=result.returncode)
    return result


# EOF
