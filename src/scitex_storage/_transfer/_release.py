"""Audited switch of the served release of a dataset.

A dataset that is refreshed monthly or quarterly (a local OpenAlex database,
a reference index) is built beside the release it replaces. Consumers read a
"current" symlink, so the switch is one pointer change -- and it is the step
that decides what every consumer reads from then on. ``release swap`` makes
that step explicit and leaves an audit record; nothing is deleted (removing
an old release is ``purge``'s job, with its own audit).

Two modes:

* **symlink** -- the link is flipped atomically: a temporary symlink is
  created next to it and renamed over it (``rename(2)`` replaces the link in
  one step, so a reader sees the old release or the new one, never neither).
  The parent directory is fsynced afterwards.
* **record-only** -- the switch happened elsewhere (a PostgreSQL schema or
  database rename); only the audit record is written. FROM and TO are names,
  not paths, and no filesystem guard applies to them.

Guards (symlink mode), checked at plan time and again immediately before the
flip: the link is absolute, not a top-level path or the home directory, and
is a symlink if it exists; FROM (when given) is what the link resolves to
now; TO exists, is non-empty, is not the link's current release, and lies
inside an allowed root (``roots``, default: the link's own directory).

An audit record with status ``swapping`` is written and fsynced BEFORE the
flip; if it cannot be written, the link is not touched. Every record carries
the command that undoes it.
"""

from __future__ import annotations

import getpass
import os
import re
import shlex
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from socket import gethostname

from ._durable import atomic_json, sync_directory
from ._purge import _protected, _within
from ._release_log import SCHEMA, describe_side, latest_applied, new_log_path

_DATASET = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class ReleaseRefusedError(RuntimeError):
    """A guard failed; the served release was not changed."""


@dataclass
class ReleaseSwapPlan:
    dataset: str
    reason: str
    to_ref: str
    from_ref: str | None = None
    link: str | None = None
    roots: list[str] = field(default_factory=list)
    mode: str = "symlink"
    operation: str = "swap"
    keep_previous: bool = False
    rolls_back: str | None = None
    current_target: str | None = None
    from_side: dict = field(default_factory=dict)
    to_side: dict = field(default_factory=dict)
    refusals: list[str] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        return not self.refusals

    @property
    def previous_link(self) -> str | None:
        return f"{self.link}.previous" if self.link and self.keep_previous else None

    def to_dict(self) -> dict:
        return {
            **asdict(self),
            "ready": self.ready,
            "previous_link": self.previous_link,
        }


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def plan_release_swap(
    dataset: str,
    *,
    to: str,
    reason: str,
    link: str | None = None,
    from_: str | None = None,
    roots=(),
    record_only: bool = False,
    keep_previous: bool = False,
    operation: str = "swap",
    rolls_back: str | None = None,
    measure: bool = True,
) -> ReleaseSwapPlan:
    """Inspect a swap and list every reason it must not happen. Read-only."""
    plan = ReleaseSwapPlan(
        dataset=dataset,
        reason=reason,
        to_ref=to,
        from_ref=from_,
        link=link,
        roots=[str(r) for r in roots],
        mode="record-only" if record_only else "symlink",
        operation=operation,
        keep_previous=keep_previous,
        rolls_back=rolls_back,
    )
    if not _DATASET.match(dataset or ""):
        plan.refusals.append(
            f"dataset name must be 1-128 of [A-Za-z0-9._-], starting alphanumeric: {dataset!r}"
        )
    if not reason.strip():
        plan.refusals.append("a --reason is required (it is written to the audit)")
    if not to:
        plan.refusals.append("--to is required")
        return plan
    if record_only:
        _check_record_only(plan)
    else:
        _check_symlink(plan)
    if measure and plan.ready:
        try:
            plan.from_side = describe_side(plan.from_ref)
            plan.to_side = describe_side(plan.to_ref)
        except OSError as exc:
            plan.refusals.append(f"could not measure a release: {exc}")
    return plan


def _check_record_only(plan: ReleaseSwapPlan) -> None:
    if not plan.from_ref:
        plan.refusals.append("--record-only needs --from (the release being replaced)")
    elif plan.from_ref == plan.to_ref:
        plan.refusals.append("--from and --to are the same release")
    if plan.keep_previous:
        plan.refusals.append(
            "--keep-previous needs a symlink; it has no meaning with --record-only"
        )


def _check_symlink(plan: ReleaseSwapPlan) -> None:
    if not plan.link:
        plan.refusals.append("--link is required unless --record-only")
        return
    link = Path(plan.link)
    if not link.is_absolute():
        plan.refusals.append(f"--link must be absolute: {link}")
        return
    if not link.parent.is_dir():
        plan.refusals.append(f"the link's directory does not exist: {link.parent}")
        return
    blocked = _protected(link)
    if blocked:
        plan.refusals.append(blocked)
        return
    if os.path.lexists(link) and not link.is_symlink():
        plan.refusals.append(f"--link exists and is not a symlink: {link}")
        return
    previous = Path(f"{link}.previous")
    if plan.keep_previous and os.path.lexists(previous) and not previous.is_symlink():
        plan.refusals.append(f"{previous} exists and is not a symlink")

    if not plan.roots:
        plan.roots = [str(link.parent.resolve())]
    roots = []
    for root in plan.roots:
        resolved = Path(root).resolve()
        if not Path(root).is_absolute() or not resolved.is_dir():
            plan.refusals.append(
                f"allowed root must be an existing absolute directory: {root}"
            )
        elif resolved == Path("/"):
            plan.refusals.append("refusing / as an allowed root")
        else:
            roots.append(str(resolved))
    plan.roots = roots or plan.roots

    current = None
    if link.is_symlink():
        plan.current_target = os.readlink(link)
        current = link.resolve()
        if plan.from_ref is None:
            plan.from_ref = str(current)
        elif Path(plan.from_ref).resolve() != current:
            plan.refusals.append(
                f"the link points at {current}, not --from {plan.from_ref} "
                "(changed since you looked?)"
            )
    elif plan.from_ref is not None:
        plan.refusals.append(f"--from given but {link} does not exist")
    _check_target(plan, current, roots)


def _check_target(
    plan: ReleaseSwapPlan, current: Path | None, roots: list[str]
) -> None:
    target = Path(plan.to_ref)
    if not target.is_absolute():
        plan.refusals.append(f"--to must be absolute in symlink mode: {target}")
        return
    if not target.exists():
        plan.refusals.append(f"the new release does not exist: {target}")
        return
    resolved = target.resolve()
    if resolved.is_dir():
        with os.scandir(resolved) as entries:
            if next(entries, None) is None:
                plan.refusals.append(
                    f"the new release is an empty directory: {resolved}"
                )
    elif resolved.is_file():
        if resolved.stat().st_size == 0:
            plan.refusals.append(f"the new release is an empty file: {resolved}")
    else:
        plan.refusals.append(
            f"the new release is neither a directory nor a file: {resolved}"
        )
    if current is not None and resolved == current:
        plan.refusals.append(f"the link already points at {resolved}")
    if str(resolved) in roots:
        plan.refusals.append(f"the new release is an allowed root itself: {resolved}")
    elif not any(_within(str(resolved), root) for root in roots):
        plan.refusals.append(
            f"the new release {resolved} is outside the allowed roots ({', '.join(roots)})"
        )


def rollback_command(plan: ReleaseSwapPlan, event_id: str) -> str | None:
    """The command that undoes ``plan`` once applied, or None (nothing before it)."""
    if not plan.from_ref:
        return None
    words = ["scitex-storage", "release", "swap", "--dataset", plan.dataset]
    if plan.mode == "record-only":
        words += ["--record-only"]
        if plan.link:
            words += ["--link", plan.link]
    else:
        words += ["--link", plan.link]
        for root in plan.roots:
            words += ["--root", root]
    words += ["--from", plan.to_ref, "--to", plan.from_ref]
    words += ["--reason", f"rollback of {event_id}", "--yes"]
    return shlex.join(words)


def plan_release_rollback(
    dataset: str,
    *,
    reason: str,
    link: str | None = None,
    roots=(),
    record_only: bool = False,
    measure: bool = True,
) -> ReleaseSwapPlan:
    """Plan the swap back to the release before the most recent applied change."""
    last = latest_applied(dataset, link)
    if last is None:
        plan = ReleaseSwapPlan(dataset=dataset, reason=reason, to_ref="", link=link)
        plan.operation = "rollback"
        plan.refusals.append(f"no applied release change is recorded for {dataset!r}")
        return plan
    previous = (last.get("from") or {}).get("ref")
    if not previous:
        plan = ReleaseSwapPlan(dataset=dataset, reason=reason, to_ref="", link=link)
        plan.operation, plan.rolls_back = "rollback", last["id"]
        plan.refusals.append(
            f"{last['id']} installed the first release; there is none before it"
        )
        return plan
    last_record_only = last.get("mode") == "record-only"
    plan = plan_release_swap(
        dataset,
        to=previous,
        from_=last["to"]["ref"],
        link=last.get("link"),
        roots=roots or last.get("roots") or (),
        reason=reason,
        record_only=last_record_only,
        operation="rollback",
        rolls_back=last["id"],
        measure=measure,
    )
    if last_record_only and not record_only:
        plan.refusals.append(
            f"{last['id']} was performed outside this tool (record-only); revert it "
            "there, then run rollback again with --record-only to record that"
        )
    if record_only and not last_record_only:
        plan.refusals.append(
            f"{last['id']} was a symlink flip; rollback performs it -- drop --record-only"
        )
    return plan


def apply_release_swap(plan: ReleaseSwapPlan) -> dict:
    """Re-plan, write the audit, switch (or only record), and verify."""
    fresh = plan_release_swap(
        plan.dataset,
        to=plan.to_ref,
        from_=plan.from_ref,
        link=plan.link,
        roots=plan.roots,
        reason=plan.reason,
        record_only=plan.mode == "record-only",
        keep_previous=plan.keep_previous,
        operation=plan.operation,
        rolls_back=plan.rolls_back,
    )
    fresh.refusals = list(dict.fromkeys(plan.refusals + fresh.refusals))
    log_path = new_log_path()
    audit = _audit_head(fresh, log_path)
    if not fresh.ready:
        audit.update(status="refused", refusals=fresh.refusals, finished_at=_now())
        _try_write(log_path, audit)
        raise ReleaseRefusedError(
            "; ".join(fresh.refusals) + " -- the served release was not changed."
        )
    if fresh.mode == "record-only":
        audit.update(status="recorded", finished_at=_now())
        atomic_json(log_path, audit)
        return audit

    audit["status"] = "swapping"
    try:
        atomic_json(log_path, audit)
    except OSError as exc:
        raise ReleaseRefusedError(
            f"could not write the audit record {log_path}: {exc} -- the link was not touched."
        ) from exc
    try:
        _flip(fresh, audit)
    except BaseException as exc:
        audit.update(
            status="failed",
            error=f"{type(exc).__name__}: {exc}",
            link_target_after=_readlink(fresh.link),
            finished_at=_now(),
        )
        _try_write(log_path, audit)
        raise
    atomic_json(log_path, audit)
    return audit


def _audit_head(plan: ReleaseSwapPlan, log_path: Path) -> dict:
    from .. import __version__

    return {
        "schema": SCHEMA,
        "id": log_path.stem,
        "operation": plan.operation,
        "mode": plan.mode,
        "dataset": plan.dataset,
        "reason": plan.reason,
        "host": gethostname(),
        "user": getpass.getuser(),
        "uid": os.getuid(),
        "sudo_user": os.environ.get("SUDO_USER"),
        "link": plan.link,
        "roots": plan.roots,
        "link_target_before": plan.current_target,
        "from": plan.from_side or {"ref": plan.from_ref},
        "to": plan.to_side or {"ref": plan.to_ref},
        "keep_previous": plan.keep_previous,
        "rolls_back": plan.rolls_back,
        "rollback_command": rollback_command(plan, log_path.stem),
        "tool_version": __version__,
        "started_at": _now(),
        "audit_log": str(log_path),
    }


def _flip(plan: ReleaseSwapPlan, audit: dict) -> None:
    link = Path(plan.link)
    target = Path(plan.to_ref).resolve()
    # Keep the link's style: a relative link stays relative (it survives the
    # tree being moved or mounted elsewhere), a new or absolute one is absolute.
    relative = plan.current_target is not None and not os.path.isabs(
        plan.current_target
    )
    # The folder of the link may itself be reached through a link: the system
    # reads a relative target from where the folder really is.
    folder = link.parent.resolve()
    value = os.path.relpath(target, folder) if relative else str(target)
    if plan.previous_link and plan.current_target is not None:
        _replace_symlink(Path(plan.previous_link), plan.current_target)
        audit["previous_link"] = plan.previous_link
    _replace_symlink(link, value)
    sync_directory(link.parent)
    after = link.resolve()
    audit["link_target_after"] = os.readlink(link)
    if after != target:
        if plan.current_target is None:
            link.unlink()
        else:
            _replace_symlink(link, plan.current_target)
        sync_directory(link.parent)
        raise ReleaseRefusedError(
            f"after the flip {link} resolved to {after}, not {target}; "
            f"the link was put back"
        )
    audit.update(status="swapped", finished_at=_now())


def _replace_symlink(link: Path, value: str) -> None:
    temporary = link.parent / f".{link.name}.release-{uuid.uuid4().hex[:12]}"
    os.symlink(value, temporary)
    try:
        os.replace(temporary, link)
    finally:
        if os.path.lexists(temporary):
            temporary.unlink()


def _readlink(link: str | None) -> str | None:
    try:
        return os.readlink(link) if link else None
    except OSError:
        return None


def _try_write(path: Path, value: dict) -> None:
    try:
        atomic_json(path, value)
    except OSError:
        pass


# EOF
