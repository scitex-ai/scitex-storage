"""Audited removal of orphaned ANONYMOUS Docker volumes.

A container started from an image that declares ``VOLUME`` gets an anonymous
volume unless the caller passes ``--rm``. CI jobs and test fixtures leave
these behind by the thousand; on one dev host 1,600 of them held 600 GB. They
are not trees ``purge`` may touch: their directories belong to the Docker
daemon, and unlinking them behind its back corrupts its metadata. Removal must
go through ``docker volume rm``.

What qualifies, all three required:

* Docker reports the volume as dangling (no container, running or stopped,
  references it);
* Docker itself labelled it ``com.docker.volume.anonymous`` -- the daemon's
  own declaration that nobody named it. NAMED volumes are never candidates,
  whatever their age: a name is how a compose stack or an operator finds its
  data again (a database, a fixture cache), so a dangling named volume is a
  decision for a person;
* it was created at least ``older_than_days`` ago, so a volume made by a job
  that is starting right now is left alone.

``apply_volume_prune`` plans again, writes and fsyncs an audit record BEFORE
the first removal, removes each volume with ``docker volume rm`` (which itself
refuses a volume that became attached in the meantime), and records free space
of the Docker root before and after. Nothing can be restored.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from socket import gethostname
from typing import Callable, Iterable

from ._archive_transport import _manifest_dir
from ._durable import atomic_json

SCHEMA = "scitex-storage.docker-volume-prune-log/v1"
ANONYMOUS_LABEL = "com.docker.volume.anonymous"

#: ``runner(args) -> stdout``; raises ``DockerUnavailableError`` on failure.
Runner = Callable[[list[str]], str]


class DockerUnavailableError(RuntimeError):
    """The docker CLI could not be run or answered with an error."""


class VolumePruneRefusedError(RuntimeError):
    """A guard failed; no volume was removed."""


@dataclass
class VolumeCandidate:
    name: str
    created_at: str
    mountpoint: str
    size_bytes: int | None = None


@dataclass
class VolumePrunePlan:
    reason: str
    older_than_days: float
    docker_root: str | None = None
    candidates: list[VolumeCandidate] = field(default_factory=list)
    kept_named: list[str] = field(default_factory=list)
    kept_recent: int = 0
    unmeasured: int = 0
    refusals: list[str] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        return not self.refusals

    @property
    def measured_bytes(self) -> int:
        return sum(c.size_bytes or 0 for c in self.candidates)

    def to_dict(self) -> dict:
        return {
            **asdict(self),
            "ready": self.ready,
            "candidate_count": len(self.candidates),
            "measured_bytes": self.measured_bytes,
        }


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def docker_volume_prune_log_dir() -> Path:
    """Where docker-volume prune audit records live (beside purge-logs)."""
    return _manifest_dir().parent / "docker-volume-prune-logs"


def run_docker(args: list[str]) -> str:
    """Run the docker CLI and return stdout; any failure is unavailability."""
    try:
        done = subprocess.run(
            ["docker", *args], capture_output=True, text=True, timeout=600
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DockerUnavailableError(f"docker {args[0]}: {exc}") from exc
    if done.returncode != 0:
        raise DockerUnavailableError(
            f"docker {' '.join(args[:3])}: exit {done.returncode}: {done.stderr.strip()}"
        )
    return done.stdout


def _parse_created(value: str) -> datetime | None:
    # Docker prints RFC 3339, e.g. 2026-11-28T15:07:04Z or with an offset.
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def select_volumes(
    records: Iterable[dict], *, older_than_days: float, now: datetime
) -> tuple[list[VolumeCandidate], list[str], int]:
    """Split inspected dangling volumes into (candidates, named, too_recent).

    A record whose creation time cannot be parsed is treated as recent:
    an unknown age never licenses removal.
    """
    cutoff = now - timedelta(days=older_than_days)
    candidates: list[VolumeCandidate] = []
    named: list[str] = []
    recent = 0
    for rec in records:
        labels = rec.get("Labels") or {}
        if ANONYMOUS_LABEL not in labels:
            named.append(rec["Name"])
            continue
        created = _parse_created(rec.get("CreatedAt", ""))
        if created is None or created > cutoff:
            recent += 1
            continue
        candidates.append(
            VolumeCandidate(
                name=rec["Name"],
                created_at=rec["CreatedAt"],
                mountpoint=rec.get("Mountpoint", ""),
            )
        )
    return candidates, sorted(named), recent


def _tree_bytes(root: str) -> int | None:
    """Allocated bytes under ``root`` without crossing filesystems; None if unreadable."""
    try:
        device = os.lstat(root).st_dev
    except OSError:
        return None
    total = 0
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    st = entry.stat(follow_symlinks=False)
                    if st.st_dev != device:
                        continue
                    total += st.st_blocks * 512
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
        except PermissionError:
            return None
        except FileNotFoundError:
            continue
    return total


def _inspect(runner: Runner, names: list[str], chunk: int = 200) -> list[dict]:
    records: list[dict] = []
    for start in range(0, len(names), chunk):
        records.extend(
            json.loads(runner(["volume", "inspect", *names[start : start + chunk]]))
        )
    return records


def plan_volume_prune(
    *,
    reason: str,
    older_than_days: float = 7.0,
    max_items: int | None = None,
    measure: bool = True,
    runner: Runner = run_docker,
    now: datetime | None = None,
) -> VolumePrunePlan:
    """Read-only: which dangling anonymous volumes would be removed."""
    plan = VolumePrunePlan(reason=reason.strip(), older_than_days=older_than_days)
    if not plan.reason:
        plan.refusals.append("a --reason is required (it is written to the audit)")
    if older_than_days < 1:
        plan.refusals.append("--older-than-days must be at least 1")
    try:
        plan.docker_root = (
            runner(["info", "--format", "{{.DockerRootDir}}"]).strip() or None
        )
        names = runner(["volume", "ls", "-q", "--filter", "dangling=true"]).split()
        records = _inspect(runner, names) if names else []
    except (DockerUnavailableError, json.JSONDecodeError) as exc:
        plan.refusals.append(f"could not query docker: {exc}")
        return plan
    candidates, plan.kept_named, plan.kept_recent = select_volumes(
        records,
        older_than_days=older_than_days,
        now=now or datetime.now(timezone.utc),
    )
    candidates.sort(key=lambda c: c.created_at)
    if max_items is not None:
        candidates = candidates[:max_items]
    if measure:
        for c in candidates:
            c.size_bytes = _tree_bytes(c.mountpoint) if c.mountpoint else None
    plan.unmeasured = sum(1 for c in candidates if c.size_bytes is None)
    plan.candidates = candidates
    return plan


def _free_bytes(path: str | None) -> int | None:
    if not path:
        return None
    try:
        stats = os.statvfs(path)
    except OSError:
        return None
    return stats.f_bavail * stats.f_frsize


def apply_volume_prune(
    plan: VolumePrunePlan,
    *,
    runner: Runner = run_docker,
    now: datetime | None = None,
) -> dict:
    """Re-plan, write the audit, ``docker volume rm`` each candidate, record bytes freed.

    Only volumes that are candidates in BOTH the given plan and the fresh one
    are removed, so a volume that gained a container or a name since the
    dry-run is left alone.
    """
    log_path = docker_volume_prune_log_dir() / (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        + f"-{uuid.uuid4().hex[:12]}.json"
    )
    fresh = plan_volume_prune(
        reason=plan.reason,
        older_than_days=plan.older_than_days,
        measure=False,
        runner=runner,
        now=now,
    )
    approved = {c.name for c in plan.candidates}
    targets = [c for c in fresh.candidates if c.name in approved]
    sizes = {c.name: c.size_bytes for c in plan.candidates}
    audit = {
        "schema": SCHEMA,
        "operation": "docker-volume-prune",
        "host": gethostname(),
        "uid": os.getuid(),
        "sudo_user": os.environ.get("SUDO_USER"),
        "reason": plan.reason,
        "older_than_days": plan.older_than_days,
        "docker_root": fresh.docker_root,
        "targets": [{**asdict(c), "size_bytes": sizes.get(c.name)} for c in targets],
        "started_at": _now(),
    }
    if not fresh.ready:
        audit.update(status="refused", refusals=fresh.refusals, finished_at=_now())
        _try_write(log_path, audit)
        raise VolumePruneRefusedError(
            "; ".join(fresh.refusals) + " -- nothing was removed."
        )

    audit.update(status="removing", free_bytes_before=_free_bytes(fresh.docker_root))
    try:
        atomic_json(log_path, audit)
    except OSError as exc:
        raise VolumePruneRefusedError(
            f"could not write the audit record {log_path}: {exc} -- nothing was removed."
        ) from exc

    started = time.monotonic()
    removed: list[str] = []
    failed: dict[str, str] = {}
    for c in targets:
        try:
            runner(["volume", "rm", c.name])
            removed.append(c.name)
        except DockerUnavailableError as exc:
            failed[c.name] = str(exc)
    after = _free_bytes(fresh.docker_root)
    before = audit["free_bytes_before"]
    audit.update(
        status="removed" if not failed else "partial",
        removed=removed,
        failed=failed,
        free_bytes_after=after,
        bytes_freed=(after - before)
        if after is not None and before is not None
        else None,
        seconds=round(time.monotonic() - started, 1),
        finished_at=_now(),
        audit_log=str(log_path),
    )
    atomic_json(log_path, audit)
    return audit


def _try_write(path: Path, value: dict) -> None:
    try:
        atomic_json(path, value)
    except OSError:
        pass


# EOF
