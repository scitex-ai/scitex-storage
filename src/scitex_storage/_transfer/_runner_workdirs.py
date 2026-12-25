"""Scheduled, audited cleanup of CI runners' stale ``_work/<repo>`` checkouts.

A self-hosted Actions runner keeps every repository it ever built under
``<runner>/_work/<repo>``: the checkout plus whatever the job left there
(virtualenvs, build trees, caches). Nothing removes them, and a host that
joins a busy CI pool fills its disk within hours (measured 2026-12-02 on
scitex-compute-01: 101 GiB free to 55 GiB in one hour). They are pure
regenerable state: the next job checks the repository out again.

What is removed, all of these required:

* the directory is a direct child of a runner's ``_work`` whose name does not
  start with ``_`` (``_temp``, ``_tool``, ``_actions`` and ``_diag`` belong to
  the runner itself);
* nothing in it was modified for at least ``idle_days``, measured again just
  before it is removed (a job that starts meanwhile checks out first);
* :func:`~._purge.apply_purge` accepts it: no process holds anything in it
  (cwd, root, exe, fd, mapping), nothing is mounted from it, and its own
  fsynced audit record is written BEFORE the first unlink.

In a checkout that is too recent for that, the virtual environment a finished
job left behind (``.venv``) goes alone, once nothing in it was modified for
``env_idle_minutes``: the next job builds its own. A pool that tests every
package daily never has a stale checkout, yet each keeps an environment of up
to 7 GB (measured 2026-12-23 on scitex-compute-01: 51 of them, 133 GB, disk
100% full, jobs failing with "No space left on device").

A runner that is running a job is NOT skipped. It runs one job at a time, in
one checkout, and that checkout is recent and held; its other checkouts are as
unused as those of an idle runner. Skipping busy runners whole meant that a
pool that is always busy was never cleaned: on scitex-compute-02 all five
runners were busy at most hourly runs for a day (2026-12-22) and almost
nothing was removed, on a disk 97% full with 129 GB in checkouts last used
one to three days before.

A run summary goes to ``runtime/runner-prune-logs/``. Every per-directory
deletion is in ``runtime/purge-logs/`` like any other purge.
"""

from __future__ import annotations

import os
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from socket import gethostname

from ._archive_transport import _manifest_dir
from ._durable import atomic_json
from ._purge import PurgeRefusedError, _find_holders, _within, apply_purge, plan_purge

SCHEMA = "scitex-storage.runner-prune-log/v1"
WORKER_NAMES = ("Runner.Worker",)
#: What a job builds inside its checkout and the next job builds again.
ENV_NAME = ".venv"
DEFAULT_ENV_IDLE_MINUTES = 60.0


@dataclass
class WorkdirCandidate:
    path: str
    idle_days: float


@dataclass
class RunnerState:
    work_dir: str
    busy: list[str] = field(default_factory=list)
    candidates: list[WorkdirCandidate] = field(default_factory=list)
    #: Left-over environments in checkouts that stay.
    environments: list[WorkdirCandidate] = field(default_factory=list)
    kept_recent: int = 0


@dataclass
class RunnerPrunePlan:
    roots: list[str]
    idle_days: float
    env_idle_minutes: float = DEFAULT_ENV_IDLE_MINUTES
    runners: list[RunnerState] = field(default_factory=list)
    uninspectable_processes: int = 0
    refusals: list[str] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        return not self.refusals

    def to_dict(self) -> dict:
        return {
            **asdict(self),
            "ready": self.ready,
            "candidate_count": sum(len(r.candidates) for r in self.runners),
            "environment_count": sum(len(r.environments) for r in self.runners),
            "busy_runners": sum(1 for r in self.runners if r.busy),
        }


def runner_prune_log_dir() -> Path:
    return _manifest_dir().parent / "runner-prune-logs"


def find_work_dirs(roots: list[str]) -> list[Path]:
    """Every runner ``_work`` directory at ROOT or one level below it (resolved, unique)."""
    found: dict[str, Path] = {}
    for root in roots:
        base = Path(root)
        candidates = [base / "_work"]
        try:
            candidates += [child / "_work" for child in sorted(base.iterdir())]
        except OSError:
            pass
        for work in candidates:
            if work.is_dir():
                real = work.resolve()
                found.setdefault(str(real), real)
    return list(found.values())


def _newest_mtime(root: Path) -> float:
    """Newest mtime of any entry under ``root``, never crossing filesystems."""
    device = os.lstat(root).st_dev
    newest = os.lstat(root).st_mtime
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    newest = max(newest, st.st_mtime)
                    if entry.is_dir(follow_symlinks=False) and st.st_dev == device:
                        stack.append(Path(entry.path))
        except OSError:
            continue
    return newest


def _environments(checkout: Path) -> list[Path]:
    """``.venv`` folders of ``_work/<repo>`` and ``_work/<repo>/<repo>``."""
    try:
        inner = [c for c in sorted(checkout.iterdir()) if not c.is_symlink()]
    except OSError:
        inner = []
    found = [folder / ENV_NAME for folder in (checkout, *inner)]
    return [env for env in found if env.is_dir() and not env.is_symlink()]


def _workers_by_work_dir(proc: Path) -> dict[str, list[str]]:
    """Map each runner's resolved ``_work`` to its live Runner.Worker processes."""
    out: dict[str, list[str]] = {}
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            name = (entry / "comm").read_text().strip()
            if name not in WORKER_NAMES:
                continue
            exe = os.readlink(entry / "exe").removesuffix(" (deleted)")
        except OSError:
            continue
        # <runner>/bin/Runner.Worker -> <runner>/_work (which may be a symlink).
        work = Path(exe).parent.parent / "_work"
        try:
            key = str(work.resolve())
        except OSError:
            continue
        out.setdefault(key, []).append(f"pid {entry.name} ({name})")
    return out


def plan_runner_prune(
    roots: list[str],
    *,
    idle_days: float = 3.0,
    env_idle_minutes: float = DEFAULT_ENV_IDLE_MINUTES,
    proc: Path = Path("/proc"),
    now: float | None = None,
) -> RunnerPrunePlan:
    """Read-only: per runner, whether it is busy, and what is stale in it."""
    plan = RunnerPrunePlan(
        roots=[str(r) for r in roots],
        idle_days=idle_days,
        env_idle_minutes=env_idle_minutes,
    )
    if idle_days < 1:
        plan.refusals.append("--idle-days must be at least 1")
    if env_idle_minutes < 10:
        plan.refusals.append("--env-idle-minutes must be at least 10")
    if plan.refusals:
        return plan
    work_dirs = find_work_dirs(plan.roots)
    if not work_dirs:
        plan.refusals.append(f"no runner _work directory under {', '.join(plan.roots)}")
        return plan
    now = time.time() if now is None else now
    workers = _workers_by_work_dir(proc)
    for work in work_dirs:
        state = RunnerState(work_dir=str(work))
        state.busy.extend(workers.get(str(work), []))
        holders, blocked = _find_holders(work, proc)
        state.busy.extend(holders)
        plan.uninspectable_processes = max(plan.uninspectable_processes, blocked)
        for child in sorted(work.iterdir()):
            if child.name.startswith("_") or child.is_symlink() or not child.is_dir():
                continue
            idle = (now - _newest_mtime(child)) / 86_400
            if idle >= idle_days:
                state.candidates.append(WorkdirCandidate(str(child), round(idle, 1)))
                continue
            state.kept_recent += 1
            for env in _environments(child):
                idle = (now - _newest_mtime(env)) / 86_400
                if idle * 1_440 >= env_idle_minutes:
                    state.environments.append(
                        WorkdirCandidate(str(env), round(idle, 2))
                    )
        plan.runners.append(state)
    if plan.uninspectable_processes:
        plan.refusals.append(
            f"could not inspect {plan.uninspectable_processes} process(es); run as root so "
            "'checkout not in use' is measured, not assumed"
        )
    return plan


def apply_runner_prune(
    plan: RunnerPrunePlan, *, proc: Path = Path("/proc"), now: float | None = None
) -> dict:
    """Purge stale checkouts, re-checking age and use of each just before it goes."""
    log_path = runner_prune_log_dir() / (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        + f"-{uuid.uuid4().hex[:12]}.json"
    )
    log = {
        "schema": SCHEMA,
        "host": gethostname(),
        "uid": os.getuid(),
        "roots": plan.roots,
        "idle_days": plan.idle_days,
        "env_idle_minutes": plan.env_idle_minutes,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "purged": [],
        "refused": [],
        "busy_runners": [],
        "bytes_freed": 0,
    }
    if not plan.ready:
        log.update(status="refused", refusals=plan.refusals)
        atomic_json(log_path, log)
        return {**log, "log_path": str(log_path)}
    approved = {c.path for r in plan.runners for c in (*r.candidates, *r.environments)}
    fresh = plan_runner_prune(
        plan.roots,
        idle_days=plan.idle_days,
        env_idle_minutes=plan.env_idle_minutes,
        proc=proc,
        now=now,
    )
    for runner in fresh.runners:
        if runner.busy:
            log["busy_runners"].append(
                {"work_dir": runner.work_dir, "busy": runner.busy}
            )
        for cand, limit_days, what in (
            *((c, plan.idle_days, "checkout") for c in runner.candidates),
            *(
                (c, plan.env_idle_minutes / 1_440, "left-over environment")
                for c in runner.environments
            ),
        ):
            if cand.path not in approved:
                continue
            # Earlier purges in this loop take minutes; a job may have started.
            clock = time.time() if now is None else now
            if (clock - _newest_mtime(Path(cand.path))) / 86_400 < limit_days:
                log["refused"].append(
                    {"path": cand.path, "reason": "modified since it was planned"}
                )
                continue
            reason = (
                f"stale CI runner {what}, unmodified for {cand.idle_days} days "
                f"(>= {limit_days:.3g}); the next job makes it again"
            )
            purge = plan_purge(cand.path, reason=reason, confirm=cand.path, proc=proc)
            try:
                audit = apply_purge(purge, proc=proc)
            except PurgeRefusedError as exc:
                log["refused"].append({"path": cand.path, "reason": str(exc)})
                continue
            log["purged"].append(
                {
                    "path": cand.path,
                    "bytes_freed": audit["bytes_freed"],
                    "audit_log": audit["audit_log"],
                }
            )
            log["bytes_freed"] += audit["bytes_freed"]
    log.update(status="done", finished_at=datetime.now(timezone.utc).isoformat())
    atomic_json(log_path, log)
    return {**log, "log_path": str(log_path)}


# EOF
