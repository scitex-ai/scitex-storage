"""Audited reclaim of disposable Docker state.

Three kinds: build cache, dangling images, anonymous volumes.

CI jobs and test fixtures leave three kinds of Docker state behind: BuildKit
cache records, dangling (untagged) images from rebuilt tags, and anonymous
volumes from containers started without ``--rm``. None of them can be removed
by ``purge``: the daemon owns their directories and metadata, and unlinking
them behind its back corrupts it. Removal therefore goes through the docker
CLI, one object at a time, under the same plan -> audit -> act discipline as
``purge``.

What qualifies (all conditions per kind; an unparseable age is never old):

* **build cache** -- a BuildKit record that is not in use and was last used at
  least ``older_than_hours`` ago. Removed by ``docker builder prune --force
  --filter until=<N>h``: BuildKit itself skips records in use, and the same
  age cut-off is applied by the daemon, not re-implemented here.
* **images** -- an image Docker reports as dangling, created at least
  ``older_than_hours`` ago, and referenced by NO container in any state
  (running, stopped, created). Removed by ``docker image rm`` without
  ``--force``, which refuses an image a container started using meanwhile.
* **volumes** -- a volume Docker reports as dangling (no container references
  it), carrying the daemon's own ``com.docker.volume.anonymous`` label, and
  created at least ``older_than_hours`` ago. NAMED volumes are only listed:
  a name is how a compose stack or a person finds its data again. Removed by
  ``docker volume rm``, which refuses a volume that became attached.

``apply_docker_reclaim`` plans again, removes only images and volumes present
in BOTH the approved plan and the fresh one, writes and fsyncs an audit record
BEFORE the first removal, and records free space before and after on
every filesystem that holds Docker data: the Docker root, and the containerd
root when the daemon uses the containerd image store (images and build cache
then live there). Nothing can be restored.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from socket import gethostname
from typing import Callable, Iterable

from ._archive_transport import _manifest_dir
from ._docker_access import (
    CONTAINERD_ROOT,
    CONTAINERD_SNAPSHOTTER,
    DockerUnavailableError,
    Runner,
    _freed,
    _in_use_images,
    _inspect,
    _system_df,
    free_bytes_by_root,
    run_docker,
    storage_roots,
)
from ._docker_select import (
    ANONYMOUS_LABEL,
    DockerCandidate,
    parse_docker_size,
    parse_docker_time,
    select_build_cache,
    select_images,
    select_volumes,
)
from ._durable import atomic_json

SCHEMA = "scitex-storage.docker-reclaim-log/v1"
KINDS = ("build-cache", "images", "volumes")
MIN_OLDER_THAN_HOURS = 1.0


class DockerReclaimRefusedError(RuntimeError):
    """A guard failed; nothing was removed."""


@dataclass
class DockerReclaimPlan:
    reason: str
    older_than_hours: float
    kinds: tuple[str, ...] = KINDS
    docker_root: str | None = None
    storage_roots: list[str] = field(default_factory=list)
    candidates: list[DockerCandidate] = field(default_factory=list)
    kept_named_volumes: list[str] = field(default_factory=list)
    kept_in_use_images: list[str] = field(default_factory=list)
    kept_recent: dict[str, int] = field(default_factory=dict)
    refusals: list[str] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        return not self.refusals

    def of(self, kind: str) -> list[DockerCandidate]:
        return [c for c in self.candidates if c.kind == kind]

    def estimated_bytes(self, kind: str | None = None) -> int:
        pool = self.candidates if kind is None else self.of(kind)
        return sum(c.size_bytes or 0 for c in pool)

    def to_dict(self) -> dict:
        return {
            **asdict(self),
            "kinds": list(self.kinds),
            "ready": self.ready,
            "counts": {k: len(self.of(k)) for k in self.kinds},
            "estimated_bytes": {k: self.estimated_bytes(k) for k in self.kinds},
            "estimated_bytes_total": self.estimated_bytes(),
        }


def docker_reclaim_log_dir() -> Path:
    """Where docker-reclaim audit records live (beside purge-logs)."""
    return _manifest_dir().parent / "docker-reclaim-logs"


def plan_docker_reclaim(
    *,
    reason: str,
    older_than_hours: float = 24.0,
    kinds: Iterable[str] = KINDS,
    runner: Runner = run_docker,
    now: datetime | None = None,
) -> DockerReclaimPlan:
    """Read-only: what ``apply_docker_reclaim`` would remove."""
    kinds = tuple(k for k in KINDS if k in set(kinds))
    plan = DockerReclaimPlan(
        reason=reason.strip(), older_than_hours=older_than_hours, kinds=kinds
    )
    if not plan.reason:
        plan.refusals.append("a --reason is required (it is written to the audit)")
    if older_than_hours < MIN_OLDER_THAN_HOURS:
        plan.refusals.append(
            f"--older-than-hours must be at least {MIN_OLDER_THAN_HOURS:g}"
        )
    if not kinds:
        plan.refusals.append(f"no kind selected (choose from {', '.join(KINDS)})")
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(hours=older_than_hours)
    try:
        plan.docker_root = (
            runner(["info", "--format", "{{.DockerRootDir}}"]).strip() or None
        )
        driver_status = runner(["info", "--format", "{{json .DriverStatus}}"])
        plan.storage_roots = storage_roots(plan.docker_root, driver_status)
        usage = json.loads(_system_df(runner))
        if "build-cache" in kinds:
            chosen, recent = select_build_cache(
                usage.get("BuildCache") or [], cutoff=cutoff
            )
            plan.candidates += chosen
            plan.kept_recent["build-cache"] = recent
        if "images" in kinds:
            ids = runner(
                ["images", "-q", "--no-trunc", "--filter", "dangling=true"]
            ).split()
            records = _inspect(runner, "image", sorted(set(ids))) if ids else []
            chosen, plan.kept_in_use_images, recent = select_images(
                records, in_use=_in_use_images(runner), cutoff=cutoff
            )
            plan.candidates += chosen
            plan.kept_recent["images"] = recent
        if "volumes" in kinds:
            names = runner(["volume", "ls", "-q", "--filter", "dangling=true"]).split()
            records = _inspect(runner, "volume", names) if names else []
            sizes = {
                v.get("Name", ""): parse_docker_size(v.get("Size"))
                for v in usage.get("Volumes") or []
            }
            chosen, plan.kept_named_volumes, recent = select_volumes(
                records, sizes=sizes, cutoff=cutoff
            )
            plan.candidates += chosen
            plan.kept_recent["volumes"] = recent
    except (DockerUnavailableError, json.JSONDecodeError, KeyError) as exc:
        plan.refusals.append(f"could not query docker: {exc}")
    return plan


def _hours_filter(hours: float) -> str:
    # Docker's duration parser takes Go durations; whole minutes are enough.
    return f"until={int(round(hours * 60))}m"


def apply_docker_reclaim(
    plan: DockerReclaimPlan,
    *,
    runner: Runner = run_docker,
    now: datetime | None = None,
) -> dict:
    """Re-plan, write the audit, remove kind by kind, record bytes freed.

    Images and volumes are removed only when they are candidates in BOTH the
    approved plan and a fresh one, so an object that gained a container, a
    name or a tag since the dry-run is left alone. Build cache is pruned by
    the daemon with the same age cut-off; BuildKit skips records in use.
    """
    log_path = docker_reclaim_log_dir() / (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        + f"-{uuid.uuid4().hex[:12]}.json"
    )
    fresh = plan_docker_reclaim(
        reason=plan.reason,
        older_than_hours=plan.older_than_hours,
        kinds=plan.kinds,
        runner=runner,
        now=now,
    )
    approved = {(c.kind, c.id) for c in plan.candidates}
    targets = [c for c in fresh.candidates if (c.kind, c.id) in approved]
    prune_cache = "build-cache" in plan.kinds and bool(plan.of("build-cache"))
    audit = {
        "schema": SCHEMA,
        "operation": "docker-reclaim",
        "host": gethostname(),
        "uid": os.getuid(),
        "sudo_user": os.environ.get("SUDO_USER"),
        "reason": plan.reason,
        "older_than_hours": plan.older_than_hours,
        "kinds": list(plan.kinds),
        "docker_root": fresh.docker_root,
        "targets": [asdict(c) for c in targets if c.kind != "build-cache"],
        "build_cache_records_planned": len(plan.of("build-cache")),
        "build_cache_estimated_bytes": plan.estimated_bytes("build-cache"),
        "started_at": datetime.now(timezone.utc).isoformat(),
    }
    if not fresh.ready:
        audit.update(
            status="refused",
            refusals=fresh.refusals,
            finished_at=datetime.now(timezone.utc).isoformat(),
        )
        _try_write(log_path, audit)
        raise DockerReclaimRefusedError(
            "; ".join(fresh.refusals) + " -- nothing was removed."
        )

    roots = fresh.storage_roots
    before = free_bytes_by_root(roots)
    audit.update(status="removing", storage_roots=roots, free_bytes_before=before)
    try:
        atomic_json(log_path, audit)
    except OSError as exc:
        raise DockerReclaimRefusedError(
            f"could not write the audit record {log_path}: {exc} "
            "-- nothing was removed."
        ) from exc

    started = time.monotonic()
    removed: dict[str, list[str]] = {k: [] for k in plan.kinds}
    failed: dict[str, str] = {}
    freed_by_kind: dict[str, int | None] = {}
    build_cache_output = None

    def _step(kind: str, action: Callable[[], None]) -> None:
        start = free_bytes_by_root(roots)
        action()
        freed_by_kind[kind] = _freed(start, free_bytes_by_root(roots))

    def _remove(kind: str, noun: str) -> None:
        for c in (t for t in targets if t.kind == kind):
            try:
                runner([noun, "rm", c.id])
                removed[kind].append(c.id)
            except DockerUnavailableError as exc:
                failed[f"{kind}:{c.id}"] = str(exc)

    def _prune_cache() -> None:
        nonlocal build_cache_output
        try:
            out = runner(
                [
                    "builder",
                    "prune",
                    "--force",
                    "--filter",
                    _hours_filter(plan.older_than_hours),
                ]
            )
            build_cache_output = out.strip().splitlines()[-3:]
            removed["build-cache"].append("builder prune")
        except DockerUnavailableError as exc:
            failed["build-cache"] = str(exc)

    # Images before build cache: an image's layers can pin cache records.
    if "images" in plan.kinds:
        _step("images", lambda: _remove("images", "image"))
    if "volumes" in plan.kinds:
        _step("volumes", lambda: _remove("volumes", "volume"))
    if prune_cache:
        _step("build-cache", _prune_cache)

    after = free_bytes_by_root(roots)
    audit.update(
        status="removed" if not failed else "partial",
        removed=removed,
        failed=failed,
        build_cache_output=build_cache_output,
        free_bytes_after=after,
        bytes_freed=_freed(before, after),
        bytes_freed_by_kind=freed_by_kind,
        seconds=round(time.monotonic() - started, 1),
        finished_at=datetime.now(timezone.utc).isoformat(),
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

__all__ = [
    "ANONYMOUS_LABEL",
    "CONTAINERD_ROOT",
    "CONTAINERD_SNAPSHOTTER",
    "KINDS",
    "DockerCandidate",
    "DockerReclaimPlan",
    "DockerReclaimRefusedError",
    "DockerUnavailableError",
    "Runner",
    "apply_docker_reclaim",
    "free_bytes_by_root",
    "parse_docker_size",
    "parse_docker_time",
    "plan_docker_reclaim",
    "run_docker",
    "select_build_cache",
    "select_images",
    "select_volumes",
    "storage_roots",
]
