"""Remove finished linked git worktrees, gated, rescued and audited.

Agents and people leave linked worktrees behind (``<repo>/.worktrees/<name>``),
each a full checkout plus build artefacts. Removing them by hand is where work
gets lost, so a worktree is removed only when EVERY gate holds:

1. ``git status --porcelain`` is empty (no tracked change, no untracked file);
2. no commit outside the remote (``rev-list HEAD --not --remotes=<remote>``
   is 0), or the branch's PR is merged (the branch itself is never deleted,
   so its commits stay reachable);
3. no process has its cwd, root, executable, an open file or a mapping inside
   it, or names it in its search path (``PYTHONPATH``, ...) or arguments (the holder scan ``purge`` uses);
4. the branch has no OPEN PR. When GitHub cannot be asked, an answer stored by an
   earlier run is used up to ``pr_state_max_age``; without one the repository is
   refused unless the caller disables the PR check;
5. it has been idle for ``min_idle`` seconds: max(last commit, last entry of
   its reflog, mtime of its gitdir ``HEAD``) -- never the index, which ``git
   status`` rewrites, nor the reflog's mtime, which ``git gc`` rewrites;
6. it is not locked;
7. it contains no other worktree or repository. Candidates are processed
   deepest first, so a parent emptied of its children is eligible in the same
   run;
8. it holds no ignored file outside the rescue list, other than caches
   (``allow_lost`` overrides): git never saw such a file, so it may be the only
   copy.

Every gate is checked again immediately before each removal. Ignored files
matching the rescue list are copied into the run's audit directory first,
because ``git worktree remove`` deletes ignored files silently. Removal is
``git worktree remove`` without ``--force``, then ``git worktree prune``.
Branches are never deleted. One JSONL record per decision is appended and
fsynced; for a worktree that is acted on, an ``intent`` record is written
before anything is copied or removed, then an ``outcome`` record.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import shutil
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from socket import gethostname

from ._archive_transport import _manifest_dir
from ._durable import atomic_json
from ._purge import _find_holders, _within
from ._worktree_git import (
    GitQueryError,
    PrState,
    WorktreeInfo,
    du_kb,
    git,
    ignored_entries,
    last_activity,
    list_worktrees,
    status_lines,
    unpushed_count,
)
from ._worktree_pr_states import DEFAULT_MAX_AGE, pr_state
from ._worktree_rescue import DEFAULT_RESCUE, inventory, rescue

SCHEMA = "scitex-storage.worktree-reclaim-log/v1"
DEFAULT_MIN_IDLE = 7_200  # 2 h
PR_CACHE_SECONDS = 60


def worktree_reclaim_log_dir() -> Path:
    """Root of the per-run audit directories (resolved per call)."""
    return _manifest_dir().parent / "worktree-reclaim-logs"


def _real(path) -> str:
    return os.path.realpath(str(path))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class WorktreeReclaimOptions:
    under: str | None = None  # None: <main>/.worktrees
    match: str | None = None
    protect: tuple[str, ...] = ()
    min_idle: float = DEFAULT_MIN_IDLE
    rescue: tuple[str, ...] = DEFAULT_RESCUE
    remote: str = "origin"
    pr_check: bool = True
    pr_state_max_age: float = DEFAULT_MAX_AGE  # of a stored answer; 0: never use one
    strict_holders: bool = False
    allow_lost: bool = False  # remove even when ignored files that are no cache go
    size_timeout: float = 60.0


@dataclass
class WorktreeVerdict:
    repo: str
    path: str
    branch: str | None
    head: str | None
    reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    rescue: list[str] = field(default_factory=list)
    rescue_bytes: int = 0
    lost: list[str] = field(default_factory=list)
    size_kb: int | None = None

    @property
    def eligible(self) -> bool:
        return not self.reasons

    def to_dict(self) -> dict:
        return {**asdict(self), "eligible": self.eligible}


@dataclass
class WorktreeReclaimPlan:
    repos: list[str]
    options: WorktreeReclaimOptions
    worktrees: list[WorktreeVerdict] = field(default_factory=list)
    refusals: dict[str, str] = field(default_factory=dict)  # repo -> why

    @property
    def eligible(self) -> list[WorktreeVerdict]:
        return [w for w in self.worktrees if w.eligible]

    def to_dict(self) -> dict:
        return {
            "repos": self.repos,
            "options": asdict(self.options),
            "refusals": self.refusals,
            "worktrees": [w.to_dict() for w in self.worktrees],
            "eligible": len(self.eligible),
            "eligible_size_kb": sum(w.size_kb or 0 for w in self.eligible),
        }


class _Context:
    """Live state one evaluation needs; rebuilt before every removal."""

    def __init__(self, opts, pr_lookup, proc, now, cwd):
        self.opts, self.proc, self.cwd = opts, proc, cwd
        self.now = now
        self.pr_lookup = pr_lookup or (
            lambda main: pr_state(main, opts.pr_state_max_age)
        )
        self._prs: dict[str, tuple[float, PrState]] = {}

    def prs(self, main: str) -> PrState:
        cached = self._prs.get(main)
        if cached is None or time.monotonic() - cached[0] > PR_CACHE_SECONDS:
            cached = (time.monotonic(), self.pr_lookup(Path(main)))
            self._prs[main] = cached
        return cached[1]

    def clock(self) -> float:
        return self.now if self.now is not None else time.time()


def _protected_roots(entries: list[WorktreeInfo], protect) -> list[str]:
    roots = []
    for item in protect:
        if "/" in item:
            roots.append(_real(Path(item).expanduser()))
        else:
            roots += [_real(e.path) for e in entries if Path(e.path).name == item]
    return roots


def _selected(main: str, entries, opts: WorktreeReclaimOptions) -> list[WorktreeInfo]:
    under = _real(Path(opts.under).expanduser()) if opts.under else _real(Path(main) / ".worktrees")
    chosen = []
    for e in entries:
        if (
            e.main
            or e.bare
            or not _within(_real(e.path), under)
            or _real(e.path) == under
        ):
            continue
        if opts.match and not fnmatch.fnmatch(Path(e.path).name, opts.match):
            continue
        chosen.append(e)
    return chosen


def _evaluate(main, info, all_paths, protected, ctx, removed_first=frozenset()):
    """Every gate for one worktree, against live state. Read-only."""
    opts, path = ctx.opts, _real(info.path)
    v = WorktreeVerdict(repo=main, path=info.path, branch=info.branch, head=info.head)
    if info.prunable is not None or not os.path.isdir(info.path):
        v.reasons.append("missing on disk (prunable; `git worktree prune` clears it)")
        return v
    if info.locked is not None:
        v.reasons.append(f"locked{': ' + info.locked if info.locked else ''}")
    if any(_within(path, root) for root in protected):
        v.reasons.append("protected")
    if ctx.cwd and _within(ctx.cwd, path):
        v.reasons.append("contains the current working directory")
    prs = ctx.prs(main)
    if prs.open is None and opts.pr_check:
        v.reasons.append(
            f"PR state unknown ({prs.error}); repo refused (--no-pr-check overrides)"
        )
    if prs.stored_age is not None and opts.pr_check:
        v.notes.append(f"open PRs as of {prs.stored_age / 3600:.1f} h ago (stored answer)")
    nested = [
        p
        for p in all_paths
        if p != path and _within(p, path) and p not in removed_first
    ]
    v.reasons += [f"contains worktree {p}" for p in sorted(nested)]
    if v.reasons:
        return v  # cheap gates failed; skip the costly ones
    try:
        dirty = status_lines(info.path)
        ahead = unpushed_count(info.path, opts.remote)
        active = last_activity(info.path)
    except (GitQueryError, OSError) as exc:
        v.reasons.append(f"could not read git state: {exc}")
        return v
    if dirty:
        v.reasons.append(
            f"uncommitted changes ({len(dirty)} entr{'y' if len(dirty) == 1 else 'ies'})"
        )
    if ahead:
        if info.branch and info.branch in prs.merged:
            v.notes.append(
                f"{ahead} commit(s) not on {opts.remote}, but the PR for {info.branch} is merged"
            )
        else:
            v.reasons.append(f"{ahead} commit(s) not on {opts.remote}")
    if opts.pr_check and info.branch and prs.open and info.branch in prs.open:
        v.reasons.append(f"open PR for {info.branch}")
    idle = ctx.clock() - active
    if idle < opts.min_idle:
        v.reasons.append(
            f"active {max(idle, 0) / 60:.0f} min ago (min-idle {opts.min_idle / 60:.0f} min)"
        )
    if v.reasons:
        return v
    holders, uninspectable = _find_holders(Path(path), ctx.proc)
    v.reasons += [f"in use by {h}" for h in holders]
    if uninspectable:
        msg = f"{uninspectable} process(es) could not be inspected"
        (v.reasons if opts.strict_holders else v.notes).append(msg)
    if v.reasons:
        return v
    try:
        inv = inventory(
            Path(path), ignored_entries(info.path), opts.rescue, skip=removed_first
        )
    except (GitQueryError, OSError) as exc:
        v.reasons.append(f"could not list ignored files: {exc}")
        return v
    v.reasons += [f"contains a git repository in ignored {d}/" for d in inv.nested_git]
    if inv.data and not opts.allow_lost:
        v.reasons.append(
            f"holds {len(inv.data)} ignored file(s) that may exist only here, e.g. "
            f"{sorted(inv.data)[0]} (--rescue copies, --allow-lost discards them)"
        )
    v.rescue, v.lost = inv.rescue, inv.lost_summary()
    v.rescue_bytes = sum(_lsize(Path(path) / r) for r in inv.rescue)
    return v


def _lsize(path: Path) -> int:
    try:
        return os.lstat(path).st_size
    except OSError:
        return 0


def _repo_state(repo):
    entries = list_worktrees(repo)
    return str(entries[0].path), entries


def plan_worktree_reclaim(
    repos=None,
    *,
    options: WorktreeReclaimOptions | None = None,
    pr_lookup=None,
    proc: Path = Path("/proc"),
    now: float | None = None,
    cwd: str | None = None,
) -> WorktreeReclaimPlan:
    """Evaluate every candidate worktree, deepest first. Changes nothing.

    ``pr_lookup(main_worktree) -> PrState`` defaults to querying gh; callers
    (and tests) may supply PR state directly.
    """
    opts = options or WorktreeReclaimOptions()
    ctx = _Context(opts, pr_lookup, proc, now, _cwd(cwd))
    repos = [str(Path(r).expanduser()) for r in (repos or [os.getcwd()])]
    plan = WorktreeReclaimPlan(repos=repos, options=opts)
    states, all_paths = [], set()
    for repo in repos:
        try:
            main, entries = _repo_state(repo)
        except (GitQueryError, OSError) as exc:
            plan.refusals[repo] = str(exc)
            continue
        all_paths |= {_real(e.path) for e in entries}
        states.append((main, entries))
    candidates = []
    for main, entries in states:
        protected = _protected_roots(entries, opts.protect)
        candidates += [(main, e, protected) for e in _selected(main, entries, opts)]
        prs = ctx.prs(main)
        if prs.open is None and opts.pr_check:
            plan.refusals[main] = f"PR state unknown: {prs.error}"
    removed_first: set[str] = set()
    for main, info, protected in _deepest_first(candidates):
        verdict = _evaluate(
            main, info, all_paths, protected, ctx, frozenset(removed_first)
        )
        if os.path.isdir(info.path):
            verdict.size_kb = du_kb(info.path, opts.size_timeout)
        if verdict.eligible:
            removed_first.add(_real(info.path))
        plan.worktrees.append(verdict)
    return plan


def _deepest_first(candidates):
    return sorted(
        candidates, key=lambda c: (-len(Path(_real(c[1].path)).parts), c[1].path)
    )


def _cwd(given):
    if given:
        return _real(given)
    try:
        return _real(os.getcwd())
    except OSError:
        return None


def _df(paths) -> list[dict]:
    seen, out = set(), []
    for p in paths:
        try:
            st = os.stat(p)
            usage = shutil.disk_usage(p)
        except OSError:
            continue
        if st.st_dev in seen:
            continue
        seen.add(st.st_dev)
        out.append(
            {"path": p, "total": usage.total, "used": usage.used, "free": usage.free}
        )
    return out


def _append(log: Path, record: dict) -> None:
    with open(log, "a", encoding="utf-8") as stream:
        stream.write(json.dumps({"schema": SCHEMA, "ts": _now(), **record}) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def _record(v: WorktreeVerdict, **extra) -> dict:
    return {
        "repo": v.repo,
        "path": v.path,
        "branch": v.branch,
        "head": v.head,
        "size_kb": v.size_kb,
        **extra,
    }


def apply_worktree_reclaim(
    plan: WorktreeReclaimPlan,
    *,
    pr_lookup=None,
    proc: Path = Path("/proc"),
    now: float | None = None,
    cwd: str | None = None,
) -> dict:
    """Re-verify, rescue, remove and audit every eligible worktree of ``plan``."""
    opts = plan.options
    ctx = _Context(opts, pr_lookup, proc, now, _cwd(cwd))
    run_dir = worktree_reclaim_log_dir() / (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        + f"-{uuid.uuid4().hex[:8]}"
    )
    run_dir.mkdir(parents=True, exist_ok=True)
    log = run_dir / "records.jsonl"
    mains = sorted({w.repo for w in plan.worktrees})
    run = {
        "schema": SCHEMA,
        "operation": "worktree-reclaim",
        "host": gethostname(),
        "uid": os.getuid(),
        "started_at": _now(),
        "plan": plan.to_dict(),
        "df_before": _df(mains),
    }
    atomic_json(run_dir / "run.json", run)
    counts = {"removed": 0, "skipped": 0, "failed": 0}
    results = []
    for planned in plan.worktrees:
        result = _act(planned, plan, ctx, log, run_dir)
        counts[result["result"]] += 1
        results.append(result)
    for main in mains:
        git(main, "worktree", "prune", check=False)
    run.update(finished_at=_now(), df_after=_df(mains), counts=counts, records=str(log))
    run["freed_bytes"] = sum(
        a["free"] - b["free"]
        for b in run["df_before"]
        for a in run["df_after"]
        if a["path"] == b["path"]
    )
    atomic_json(run_dir / "run.json", run)
    return {**run, "log_dir": str(run_dir), "results": results}


def _rescue_folder(run_dir: Path, main: str, worktree: str) -> Path:
    """One folder per worktree: names repeat, the full path does not."""
    mark = hashlib.sha256(os.fsencode(worktree)).hexdigest()[:12]
    return run_dir / "rescued" / Path(main).name / f"{Path(worktree).name}-{mark}"


def _act(planned: WorktreeVerdict, plan, ctx, log: Path, run_dir: Path) -> dict:
    if not planned.eligible:
        record = _record(
            planned,
            phase="outcome",
            result="skipped",
            reason="; ".join(planned.reasons),
        )
        _append(log, record)
        return record
    try:
        main, entries = _repo_state(planned.repo)
    except (GitQueryError, OSError) as exc:
        record = _record(
            planned, phase="outcome", result="skipped", reason=f"re-check failed: {exc}"
        )
        _append(log, record)
        return record
    info = next((e for e in entries if _real(e.path) == _real(planned.path)), None)
    if info is None:
        record = _record(
            planned, phase="outcome", result="skipped", reason="no longer a worktree"
        )
        _append(log, record)
        return record
    all_paths = {_real(e.path) for e in entries}
    for repo in plan.repos:
        try:
            all_paths |= {_real(e.path) for e in list_worktrees(repo)}
        except (GitQueryError, OSError):
            pass
    fresh = _evaluate(
        main, info, all_paths, _protected_roots(entries, ctx.opts.protect), ctx
    )
    fresh.size_kb = planned.size_kb
    if not fresh.eligible:
        reason = "re-check: " + "; ".join(fresh.reasons)
        record = _record(fresh, phase="outcome", result="skipped", reason=reason)
        _append(log, record)
        return record
    dest = _rescue_folder(run_dir, main, info.path)
    _append(
        log,
        _record(
            fresh, phase="intent", action="remove", rescue=fresh.rescue, lost=fresh.lost
        ),
    )
    try:
        copied = rescue(Path(info.path), fresh.rescue, dest)
    except OSError as exc:
        record = _record(
            fresh,
            phase="outcome",
            result="failed",
            reason=f"rescue failed: {exc}",
            rescued=[],
        )
        _append(log, record)
        return record
    done = git(main, "worktree", "remove", info.path, check=False)
    record = _record(
        fresh,
        phase="outcome",
        result="removed" if done.returncode == 0 else "failed",
        reason="all gates held"
        if done.returncode == 0
        else "git worktree remove refused",
        rescued=copied,
        rescued_to=str(dest) if copied else None,
        lost=fresh.lost,
        stderr=done.stderr.strip(),
    )
    _append(log, record)
    return record


# EOF
