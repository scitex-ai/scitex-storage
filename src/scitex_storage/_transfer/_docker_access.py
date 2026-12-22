"""Docker CLI access and free-space measurement for ``docker reclaim``."""

from __future__ import annotations

import json
import os
import subprocess
import time
from typing import Callable, Iterable

#: Where containerd keeps image content and snapshots when Docker runs with
#: the containerd image store. Images and build cache then live HERE, not
#: under the Docker root -- often on another filesystem -- so free space is
#: measured on both.
CONTAINERD_ROOT = "/var/lib/containerd"

CONTAINERD_SNAPSHOTTER = "io.containerd.snapshotter.v1"

#: ``runner(args) -> stdout``; raises ``DockerUnavailableError`` on failure.
Runner = Callable[[list[str]], str]


class DockerUnavailableError(RuntimeError):
    """The docker CLI could not be run or answered with an error."""


def run_docker(args: list[str]) -> str:
    """Run the docker CLI and return stdout; any failure is unavailability."""
    try:
        done = subprocess.run(
            ["docker", *args], capture_output=True, text=True, timeout=1_800
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DockerUnavailableError(f"docker {args[0]}: {exc}") from exc
    if done.returncode != 0:
        raise DockerUnavailableError(
            f"docker {' '.join(args[:3])}: exit {done.returncode}: "
            f"{done.stderr.strip()}"
        )
    return done.stdout


def _inspect(runner: Runner, noun: str, ids: list[str], chunk: int = 200) -> list:
    out: list = []
    for start in range(0, len(ids), chunk):
        out.extend(json.loads(runner([noun, "inspect", *ids[start : start + chunk]])))
    return out


def _in_use_images(runner: Runner) -> set[str]:
    """Image ids referenced by any container, in any state."""
    ids = runner(["ps", "-a", "-q", "--no-trunc"]).split()
    return {c.get("Image", "") for c in _inspect(runner, "container", ids)} - {""}


def storage_roots(
    docker_root: str | None,
    driver_status: str,
    containerd_root: str = CONTAINERD_ROOT,
) -> list[str]:
    """Directories whose filesystems hold Docker's reclaimable bytes.

    The Docker root always; the containerd root too when the daemon uses the
    containerd image store (``DriverStatus`` names the containerd snapshotter).
    """
    roots = [docker_root] if docker_root else []
    if CONTAINERD_SNAPSHOTTER in (driver_status or "") and os.path.isdir(
        containerd_root
    ):
        roots.append(containerd_root)
    return roots


def free_bytes_by_root(roots: Iterable[str]) -> dict[str, int]:
    """Free bytes per root, one entry per distinct filesystem."""
    seen: set[int] = set()
    out: dict[str, int] = {}
    for root in roots:
        try:
            device = os.stat(root).st_dev
            stats = os.statvfs(root)
        except OSError:
            continue
        if device in seen:
            continue
        seen.add(device)
        out[root] = stats.f_bavail * stats.f_frsize
    return out


def _freed(before: dict[str, int], after: dict[str, int]) -> int | None:
    common = set(before) & set(after)
    return sum(after[r] - before[r] for r in common) if common else None


#: ``docker system df`` errors that say nothing about the next attempt.
_PASSING_DF_ERRORS = ("already running", "no such file or directory")


def _system_df(runner: Runner, attempts: int = 6, wait: float = 5.0) -> str:
    """``docker system df -v`` JSON, tried again when the answer is "not now".

    The daemon runs one disk-usage computation at a time and answers a second
    caller with "a disk usage operation is already running". It also gives up
    when a running container deletes a file while its layer is being measured
    ("lstat ...: no such file or directory"), which on a busy host is common.
    Both are reasons to ask again, not to refuse.
    """
    for attempt in range(attempts):
        try:
            return runner(["system", "df", "-v", "--format", "{{json .}}"])
        except DockerUnavailableError as exc:
            passing = any(text in str(exc) for text in _PASSING_DF_ERRORS)
            if not passing or attempt == attempts - 1:
                raise
            time.sleep(wait)
    raise DockerUnavailableError("docker system df: no attempt made")


# EOF
