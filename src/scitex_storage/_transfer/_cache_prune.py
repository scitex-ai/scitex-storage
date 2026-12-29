"""Audited pruning of package-manager caches, through the manager itself.

The cache of a package manager is often the largest thing on a build host that
may go, and it is in use nearly all the time. ``purge`` refuses it for that
reason, and rightly: only the manager knows which entries are still referenced
and, where it has one, how to take its lock. So this verb deletes nothing by itself. It runs
the manager's own command and adds what that command lacks: a plan, a reason,
and a record on disk of what was freed.

* The command never gets a flag that ignores locks (``uv ... --force``).
* The record is written and fsynced before the command starts. Without it,
  nothing runs.
* Sizes are measured on disk before and after, and are not taken from the
  manager's own report.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from socket import gethostname

from ._archive_transport import _manifest_dir
from ._durable import atomic_json

SCHEMA = "scitex-storage.cache-prune-log/v1"

#: What each manager's command removes, in the words a reader needs.
MANAGERS: dict[str, str] = {
    "uv": "entries nothing refers to any more; waits for uv's own lock",
    "pip": "the whole cache; pip downloads again what it needs",
    "npm": "entries nothing refers to any more, after checking the rest",
    "apptainer": "entries older than --older-than-days",
}

#: Apptainer takes no lock, so a recent entry may belong to a running build.
DEFAULT_OLDER_THAN_DAYS = 7

#: uv waits for its lock and a large cache takes long; an hour is a hang.
TIMEOUT_SECONDS = 3600


class CachePruneRefusedError(RuntimeError):
    """The prune was not started; nothing was removed."""


@dataclass
class CachePrunePlan:
    """One manager's cache: where it is, what it holds, what would run."""

    manager: str
    reason: str
    older_than_days: int
    removes: str
    cache_dir: str | None = None
    command: list[str] = field(default_factory=list)
    allocated_bytes: int = 0
    entries: int = 0
    refusals: list[str] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        return not self.refusals

    def to_dict(self) -> dict:
        return {**asdict(self), "ready": self.ready}


def cache_prune_log_dir() -> Path:
    """Where the records live (resolved per call, beside purge-logs)."""
    return _manifest_dir().parent / "cache-prune-logs"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _program(manager: str) -> list[str] | None:
    """The command that starts ``manager``, or None when it is not installed."""
    names = ("pip", "pip3") if manager == "pip" else (manager,)
    for name in names:
        found = shutil.which(name)
        if found:
            return [found]
    if manager == "pip":
        asked = subprocess.run(
            [sys.executable, "-m", "pip", "--version"], capture_output=True, check=False
        )
        if asked.returncode == 0:
            return [sys.executable, "-m", "pip"]
    return None


def is_installed(manager: str) -> bool:
    return _program(manager) is not None


def _cache_dir(manager: str, program: list[str]) -> str:
    """Ask the manager where its cache is; never guess."""
    if manager == "apptainer":
        configured = os.environ.get("APPTAINER_CACHEDIR")
        return configured or os.path.expanduser("~/.apptainer/cache")
    question = {
        "uv": ["cache", "dir"],
        "pip": ["cache", "dir"],
        "npm": ["config", "get", "cache"],
    }[manager]
    asked = subprocess.run(
        [*program, *question], capture_output=True, text=True, timeout=60, check=False
    )
    answer = asked.stdout.strip()
    if asked.returncode != 0 or not os.path.isabs(answer):
        said = (asked.stderr or asked.stdout).strip()[-300:]
        raise CachePruneRefusedError(f"{manager} did not name its cache: {said}")
    return answer


def _command(manager: str, program: list[str], days: int) -> list[str]:
    return [
        *program,
        *{
            "uv": ["cache", "prune"],
            "pip": ["cache", "purge"],
            "npm": ["cache", "verify"],
            "apptainer": ["cache", "clean", "--force", "--days", str(days)],
        }[manager],
    ]


def _measure(root: str) -> tuple[int, int]:
    """(allocated bytes, entries). A file with many names counts once.

    Entries that vanish are skipped: other jobs use the cache meanwhile.
    """
    total, entries = 0, 0
    seen: set[tuple[int, int]] = set()
    for parent, folders, files in os.walk(root):
        for name in folders + files:
            try:
                info = os.lstat(os.path.join(parent, name))
            except FileNotFoundError:
                continue
            entries += 1
            if info.st_nlink > 1:
                if (info.st_dev, info.st_ino) in seen:
                    continue
                seen.add((info.st_dev, info.st_ino))
            total += info.st_blocks * 512
    return total, entries


def _free_bytes(path: str) -> int:
    stats = os.statvfs(path)
    return stats.f_bavail * stats.f_frsize


def plan_cache_prune(
    manager: str, *, reason: str, older_than_days: int = DEFAULT_OLDER_THAN_DAYS
) -> CachePrunePlan:
    """Read-only: find the cache, measure it, name the command."""
    if manager not in MANAGERS:
        raise ValueError(f"unknown manager {manager!r}; known: {', '.join(MANAGERS)}")
    if older_than_days < 1:
        raise ValueError("older_than_days must be 1 or more")
    plan = CachePrunePlan(manager, reason, older_than_days, MANAGERS[manager])
    if not reason.strip():
        plan.refusals.append("a reason is required")
    program = _program(manager)
    if program is None:
        plan.refusals.append(f"{manager} is not installed")
        return plan
    try:
        plan.cache_dir = _cache_dir(manager, program)
    except (CachePruneRefusedError, OSError, subprocess.TimeoutExpired) as exc:
        plan.refusals.append(str(exc))
        return plan
    plan.command = _command(manager, program, older_than_days)
    if os.path.isdir(plan.cache_dir):
        plan.allocated_bytes, plan.entries = _measure(plan.cache_dir)
    return plan


def apply_cache_prune(plan: CachePrunePlan) -> dict:
    """Plan again, record, run the manager's command, record what it freed."""
    fresh = plan_cache_prune(
        plan.manager, reason=plan.reason, older_than_days=plan.older_than_days
    )
    if not fresh.ready:
        raise CachePruneRefusedError(
            "; ".join(fresh.refusals) + " -- nothing was removed."
        )
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    log_path = cache_prune_log_dir() / f"{stamp}-{uuid.uuid4().hex[:12]}.json"
    audit = {
        "schema": SCHEMA,
        "operation": "cache-prune",
        "host": gethostname(),
        "uid": os.getuid(),
        "sudo_user": os.environ.get("SUDO_USER"),
        "agent": os.environ.get("SCITEX_CARDS_AGENT_ID"),
        "audit_log": str(log_path),
        **fresh.to_dict(),
        "started_at": _now(),
    }
    if not os.path.isdir(fresh.cache_dir):
        return {**audit, "status": "nothing-to-do", "bytes_freed": 0, "audit_log": None}
    audit.update(status="pruning", free_bytes_before=_free_bytes(fresh.cache_dir))
    try:
        atomic_json(log_path, audit)
    except OSError as exc:
        raise CachePruneRefusedError(
            f"could not write the audit record {log_path}: {exc} -- nothing was removed."
        ) from exc
    started = time.monotonic()
    try:
        done = subprocess.run(
            fresh.command,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
            stdin=subprocess.DEVNULL,
            check=False,
        )
        code, said = done.returncode, (done.stderr or done.stdout).strip()[-1000:]
    except (OSError, subprocess.TimeoutExpired) as exc:
        code, said = None, f"{type(exc).__name__}: {exc}"
    here = fresh.cache_dir if os.path.isdir(fresh.cache_dir) else None
    after, entries_after = _measure(here) if here else (0, 0)
    audit.update(
        status="pruned" if code == 0 else "failed",
        exit_code=code,
        output=said,
        allocated_bytes_after=after,
        entries_after=entries_after,
        bytes_freed=fresh.allocated_bytes - after,
        free_bytes_after=_free_bytes(here or os.path.dirname(fresh.cache_dir)),
        seconds=round(time.monotonic() - started, 1),
        finished_at=_now(),
    )
    atomic_json(log_path, audit)
    return audit


# EOF
