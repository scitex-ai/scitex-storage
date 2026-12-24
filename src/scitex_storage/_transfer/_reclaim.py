#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Reversible local reclaim: move a path aside instead of deleting it.

The mechanism behind ``scitex-storage reclaim``. It implements the
operator's archive-instead-of-delete rule — 「アーカイブというディレクトリ
を一時的に作ってそちらに紛らわしいものは入れておく」 — as a plain, local,
**reversible move**: ``reclaim PATH`` relocates PATH into an archive
directory and records exactly where it came from, so it can be moved back.

WHY THIS EXISTS, and why reversibility is the whole design rather than a
nicety: a cleanup tool that DELETES needs a near-perfect classifier, because
a wrong call is unrecoverable — so the classifier becomes load-bearing, has
to be certain, and therefore never ships. A tool that MOVES-ASIDE needs only
a rough call, because a wrong one costs a move back. So the classifier can be
80% right and still safe, and 80% right ships. Reversibility is what lets
the hard part (deciding what is disposable) be rough, and this module is that
reversibility, kept deliberately separate from any classifier. What gets
pulled back out of the archive is the classifier's error rate, measured
rather than guessed (see :func:`restore_reclaim` and the ``restored`` flag).

DESTINATION IS A PARAMETER, and it is the one real decision here:

* DEFAULT — an adjacent ``.old/<timestamp>/`` beside each source (the
  constitution's "archive superseded files to ``.old/<timestamp>/`` instead
  of deleting"). Same filesystem, so the move is an atomic ``os.rename``:
  instant regardless of size; a successful rename publishes the new name
  atomically. This serves the
  *migration/reorg* use — move the ambiguous mass aside, test the new shape
  on a clean slate — but note it does NOT reduce the source filesystem's
  inode or space usage: the files are still there, just relocated.
* OVERRIDE (``archive_root``) — any directory, including one on a DIFFERENT
  filesystem with headroom. That IS inode/space relief (the files leave the
  full filesystem), at the cost of atomicity: a cross-filesystem move is a
  copy followed by a delete. The copy is flushed and every entry hashed on
  both sides before the source is removed (:mod:`._reclaim_copy`). It is
  not resumable: a stopped copy is discarded and the source stays.

So one mechanism serves both jobs; WHERE you point it decides which. The
verb never guesses the destination — the caller states it, because "free
this filesystem" and "tidy this directory" are different intents that must
not be conflated (a lesson this package learned the hard way elsewhere).

NOT in scope here, deliberately: the *classifier* (which paths are
disposable) is a separate, advisory concern — this module moves exactly the
paths it is handed, nothing inferred. And DELETE is a separate, later verb
against things that have already sat archived and unmissed; this module only
ever relocates user data, rather than providing archive deletion. A
cross-filesystem move does unlink source entries whose copy was verified. The
archive is the safety buffer
between "moved aside" and "gone", and collapsing the two would remove the
only thing that makes a rough decision safe.
"""

from __future__ import annotations

import json
import os
import stat
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ._reclaim_copy import apply_metadata, copy_verified, publish, remove_source
from ._reclaim_runs import _claim_run, _require_unused_run, _validate_record_location
from ._sweep import InsufficientSpaceError, check_space, free_bytes

#: Where reclaim manifests live. Resolved per-call (not a module constant) so
#: a test can sandbox it via ``$HOME`` — matching ``_archive.py``'s pattern.
_MANIFEST_SUBDIR = "~/.scitex/scitex-storage/runtime/reclaim-manifests"

#: The adjacent-archive directory name (the constitution's ``.old``).
_ADJACENT_ARCHIVE_DIRNAME = ".old"


def _validate_run_id(run_id: str) -> None:
    """Keep a caller-supplied run identifier inside its archive/manifest root."""
    if (
        not isinstance(run_id, str)
        or not run_id
        or run_id in {".", ".."}
        or any(character in run_id for character in ("/", "\\", "\x00"))
    ):
        raise ValueError("run_id must be one non-empty filename component, not . or ..")


def _manifest_dir() -> Path:
    return Path(_MANIFEST_SUBDIR).expanduser()


@dataclass
class ReclaimEntry:
    """One path moved by a reclaim run: where it was, where it went."""

    original: str  # absolute source path, as it was before the move
    archived: str  # absolute path it now lives at inside the archive
    size_bytes: int
    file_count: int
    #: What the archive's filesystem could not hold (modes, owners, times,
    #: links, attributes), per relative path; put back on restore.
    metadata: dict[str, dict] = field(default_factory=dict)


@dataclass
class ReclaimPlan:
    """What a reclaim run WOULD move — computed, never executed."""

    run_id: str
    archive_root: str | None  # None => adjacent `.old/<run_id>/` per source
    entries: list[ReclaimEntry] = field(default_factory=list)

    @property
    def total_size(self) -> int:
        return sum(e.size_bytes for e in self.entries)

    @property
    def total_files(self) -> int:
        return sum(e.file_count for e in self.entries)


@dataclass
class ReclaimManifest:
    """Persisted record of a completed reclaim run — the source of truth for
    restore, and the substrate for the restore-rate accuracy metric."""

    run_id: str
    reclaimed_at: float
    archive_root: str | None
    entries: list[ReclaimEntry]
    restored: bool = False  # flipped true by restore_reclaim (the metric)
    #: Metadata a restore was not allowed to put back (often: owners).
    not_restored: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        return d

    @classmethod
    def from_dict(cls, data: dict) -> ReclaimManifest:
        _validate_run_id(data["run_id"])
        entries = [ReclaimEntry(**e) for e in data.get("entries", [])]
        return cls(
            run_id=data["run_id"],
            reclaimed_at=data["reclaimed_at"],
            archive_root=data.get("archive_root"),
            entries=entries,
            restored=data.get("restored", False),
            not_restored=data.get("not_restored", []),
        )


def _measure(path: Path) -> tuple[int, int]:
    """Return (total_size_bytes, file_count) for ``path``.

    A file counts as itself; a directory is walked (stat-only, symlinks never
    followed — a symlink is one inode, its target is not ours to count). Kept
    local and dependency-free: reclaim must work where ``fd`` is absent, and
    a reclaim target is being moved, not scanned at scale. Inspection errors
    propagate: a missing or inaccessible entry cannot become a partial plan.
    """

    def walk_error(error: OSError) -> None:
        raise error

    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or stat.S_ISREG(info.st_mode):
        return info.st_size, 1
    total = 0
    count = 0
    for root, dirs, files in os.walk(path, onerror=walk_error):
        # Do not descend into symlinked dirs (os.walk already won't unless
        # followlinks=True, which we never pass) and count them as leaves.
        for name in files:
            fp = Path(root) / name
            total += fp.lstat().st_size
            count += 1
        for name in dirs:
            dp = Path(root) / name
            if stat.S_ISLNK(dp.lstat().st_mode):
                count += 1  # a symlinked dir is one inode, not a descent
    return total, count


def _archive_destination(source: Path, run_id: str, archive_root: str | None) -> Path:
    """Compute the archive path a ``source`` would move to.

    ``archive_root=None`` => adjacent ``<source.parent>/.old/<run_id>/<name>``
    (same filesystem, atomic). Otherwise ``<archive_root>/<run_id>/<name>``.
    The ``run_id`` layer groups one invocation's moves and prevents two
    sources with the same basename from colliding across runs.
    """
    _validate_run_id(run_id)
    if archive_root is None:
        base = source.parent / _ADJACENT_ARCHIVE_DIRNAME / run_id
    else:
        base = Path(archive_root).expanduser() / run_id
    return base / source.name


def _validate_destinations(entries: list[ReclaimEntry]) -> None:
    """Reject ambiguous or occupied archive names before any source moves."""
    from ._reclaim_paths import _validate_path_boundaries

    seen = set()
    for entry in entries:
        destination = Path(entry.archived)
        identity = destination.resolve()
        if identity in seen:
            raise ValueError(f"Reclaim destinations collide: {destination}")
        seen.add(identity)
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(f"Reclaim destination is occupied: {destination}")
    _validate_path_boundaries(entries)


def plan_reclaim(
    paths: list[str | Path],
    *,
    run_id: str,
    archive_root: str | None = None,
) -> ReclaimPlan:
    """Compute (never execute) a reclaim plan for ``paths``.

    Read-only: stats each source, resolves where it would go, touches
    nothing. Fail-loud on a missing source or a source that is itself the
    archive area — a bad path is never silently skipped. ``run_id`` is
    supplied by the caller (a timestamp, typically) so the value is explicit
    and testable rather than wall-clock-dependent inside here. It must be
    a single non-empty filename component, without path separators.
    Nested sources/destinations and archives inside selected source trees are
    refused before moving anything. Parent aliases resolve; final links remain
    distinct entries. These are preflight checks, not concurrent-path protection.
    Any source inspection failure aborts planning before a plan is returned;
    successful plans contain measured values, never unknown-as-zero placeholders.
    """
    _validate_run_id(run_id)
    _require_unused_run(_manifest_path(run_id))
    plan = ReclaimPlan(run_id=run_id, archive_root=archive_root)
    for raw in paths:
        source = Path(raw).expanduser()
        if not source.exists() and not source.is_symlink():
            raise FileNotFoundError(f"path does not exist: {source}")
        source = source.resolve() if not source.is_symlink() else source.absolute()
        if source.name == _ADJACENT_ARCHIVE_DIRNAME:
            raise ValueError(
                f"refusing to reclaim the archive directory itself: {source}"
            )
        dest = _archive_destination(source, run_id, archive_root)
        size, count = _measure(source)
        plan.entries.append(
            ReclaimEntry(
                original=str(source),
                archived=str(dest),
                size_bytes=size,
                file_count=count,
            )
        )
    _validate_destinations(plan.entries)
    _validate_record_location(_manifest_path(run_id), plan.entries)
    return plan


def _same_filesystem(a: Path, b: Path) -> bool:
    """True when ``a`` and the nearest existing ancestor of ``b`` share a
    device.

    Used only to decide whether a move can be an atomic ``os.rename``; the
    destination usually does not exist yet, so its device is taken from the
    closest ancestor that does. A False result (or an un-stattable path)
    routes through the verified copy path, which is always correct, only slower.
    """
    try:
        dev_a = os.lstat(a).st_dev
    except OSError:
        return False
    probe = b
    while not probe.exists():
        if probe.parent == probe:
            return False
        probe = probe.parent
    try:
        return dev_a == probe.stat().st_dev
    except OSError:
        return False


def _move_one(entry: ReclaimEntry, record) -> None:
    """Move a single source to its archive destination, reversibly.

    Same filesystem -> atomic no-overwrite rename. Cross filesystem -> copy,
    compare the content, record, remove. ``record`` saves the entry in the
    manifest; across filesystems that happens BEFORE the source goes, so that
    no crash can leave an archived tree without a record of where it came from.
    """
    src = Path(entry.original)
    dst = Path(entry.archived)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if _same_filesystem(src, dst.parent):
        publish(src, dst)
        record()
        return

    # This is the branch that RELIEVES a full filesystem, so it measures the
    # filesystem it depends on (card sweep-writes-tar-to-source-filesystem-
    # 20260722). A destination that fills mid-copy loses nothing, but it is a
    # bad place to discover the problem.
    needed = _tree_size(src)
    verdict = check_space(needed, free_bytes(dst.parent))
    if verdict.ok is False:
        raise InsufficientSpaceError(
            f"refusing to move {src} to {dst} -- {verdict.detail}\n"
            f"Source untouched. Point --archive-root at a filesystem with "
            f"room, or free space on this one."
        )
    # ok is None (size or destination not measurable) proceeds: the copy fails
    # loudly on what it cannot read or write, and the source stays.
    copy = copy_verified(src, dst)
    entry.metadata = copy.metadata
    record()
    remove_source(copy)


def _tree_size(path: Path) -> int | None:
    """Bytes held by ``path``, or None when it cannot be measured.

    None rather than 0: zero is a measurement ("nothing to move"), while
    an unreadable or incomplete tree is an unanswered question. Symlinks are
    measured as links without following their targets. This is an estimate,
    not a transfer verification or a guarantee against later filesystem changes.
    """

    def walk_error(error: OSError) -> None:
        raise error

    try:
        info = path.lstat()
        if stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
            return info.st_size
        if not stat.S_ISDIR(info.st_mode):
            return None
        total = 0
        for root, dirs, files in os.walk(path, followlinks=False, onerror=walk_error):
            for name in files:
                total += os.lstat(os.path.join(root, name)).st_size
            for name in dirs:
                info = os.lstat(os.path.join(root, name))
                if stat.S_ISLNK(info.st_mode):
                    total += info.st_size
        return total
    except OSError:
        return None


def apply_reclaim(plan: ReclaimPlan) -> ReclaimManifest:
    """Execute a reclaim plan, recording every move in the manifest.

    All destination names are checked before any move, including old plans, and
    so is the space on the destination. The manifest grows with EVERY move: a
    run that stops partway (a refusal, a crash) still leaves an exact
    original->archived record, so ``reclaim-restore <run_id>`` can undo what did
    move (2026-12-04: a stopped run left archived trees with no record). A
    separate started record keeps the whole plan; completed or started run IDs
    cannot be reused. This does not resume a run.
    """
    _validate_run_id(plan.run_id)
    _require_unused_run(_manifest_path(plan.run_id))
    _validate_destinations(plan.entries)
    _validate_record_location(_manifest_path(plan.run_id), plan.entries)
    _preflight_run(plan)
    with _claim_run(_manifest_path(plan.run_id), plan):
        _validate_destinations(plan.entries)
        manifest = ReclaimManifest(
            run_id=plan.run_id,
            reclaimed_at=_now(),
            archive_root=plan.archive_root,
            entries=[],
        )

        for entry in plan.entries:

            def record(moved=entry) -> None:
                manifest.entries.append(moved)
                _write_manifest(manifest)

            _move_one(entry, record)
        _write_manifest(manifest)
    return manifest


def _preflight_run(plan: ReclaimPlan) -> None:
    """Refuse the WHOLE run before the first byte when the destination
    cannot hold every cross-filesystem entry at its APPARENT size.

    Per-entry checks alone let a run fill a disk one admissible entry at a
    time. Apparent size is the worst case: holes are kept by the copy, but a
    tree that is not actually sparse needs every byte.
    """
    needed: dict[str, int] = {}
    for entry in plan.entries:
        src, dst = Path(entry.original), Path(entry.archived)
        probe = dst.parent
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        if _same_filesystem(src, probe):
            continue
        size = _tree_size(src)
        if size is None:
            continue
        key = str(probe)
        needed[key] = needed.get(key, 0) + size
    for probe, total in needed.items():
        verdict = check_space(total, free_bytes(probe))
        if verdict.ok is False:
            raise InsufficientSpaceError(
                f"refusing the whole reclaim run -- the destination under {probe} "
                f"cannot hold every entry at its apparent size: {verdict.detail}\n"
                "Nothing was moved."
            )


def _now() -> float:
    import time

    return time.time()


def _manifest_path(run_id: str) -> Path:
    _validate_run_id(run_id)
    return _manifest_dir() / f"{run_id}.json"


def _write_manifest(manifest: ReclaimManifest) -> None:
    from ._durable import atomic_json

    path = _manifest_path(manifest.run_id)
    atomic_json(path, manifest.to_dict())


def load_manifest(run_id: str) -> ReclaimManifest:
    """Load a run's manifest. Raises FileNotFoundError if the run is unknown."""
    path = _manifest_path(run_id)
    if not path.exists():
        raise FileNotFoundError(
            f"no reclaim manifest for run {run_id!r} at {path} "
            "-- was anything reclaimed under this run id?"
        )
    manifest = ReclaimManifest.from_dict(json.loads(path.read_text()))
    if manifest.run_id != run_id:
        raise ValueError("reclaim manifest run_id does not match the requested run_id")
    return manifest


def list_manifests() -> list[ReclaimManifest]:
    """Every recorded reclaim run, newest first. The restore-rate substrate."""
    d = _manifest_dir()
    if not d.is_dir():
        return []
    out: list[ReclaimManifest] = []
    for p in d.glob("*.json"):
        try:
            out.append(ReclaimManifest.from_dict(json.loads(p.read_text())))
        except (OSError, ValueError, KeyError):
            continue
    return sorted(out, key=lambda m: m.reclaimed_at, reverse=True)


def restore_reclaim(run_id: str) -> ReclaimManifest:
    """Move a run's archived entries back to their original locations.

    This is the reversal the whole design turns on, and the measurement: it
    flips the manifest's ``restored`` flag, so the fraction of runs restored
    is the classifier's error rate, recorded rather than estimated (see
    :func:`restore_rate`). Fail-loud if an original path is now occupied — a
    restore must never overwrite something that took the vacated spot.
    All recorded destinations and archived entries are preflighted before
    the first move. Same-filesystem publication also refuses a racing
    occupant. This is not an atomic transaction across the entire run.
    """
    manifest = load_manifest(run_id)
    entries = [
        ReclaimEntry(entry.archived, entry.original, entry.size_bytes, entry.file_count)
        for entry in manifest.entries
    ]
    _validate_destinations(entries)
    seen_archives = set()
    for entry in entries:
        src = Path(entry.original)
        if not src.exists() and not src.is_symlink():
            raise FileNotFoundError(
                f"archived copy missing, cannot restore: {src} "
                "(was it deleted or moved out of the archive?)"
            )
        # Preserve distinct final symlinks even when they share a target.
        identity = src.parent.resolve() / src.name
        if identity in seen_archives:
            raise ValueError(f"Archive is referenced more than once: {src}")
        seen_archives.add(identity)
    for entry, recorded in zip(entries, manifest.entries, strict=True):
        src = Path(entry.original)
        dst = Path(entry.archived)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if _same_filesystem(src, dst.parent):
            publish(src, dst)
            refused = apply_metadata(dst, recorded.metadata)
        else:
            copy = copy_verified(src, dst, recorded=recorded.metadata)
            refused = apply_metadata(dst, copy.metadata)
            remove_source(copy)
        manifest.not_restored.extend(f"{dst}: {line}" for line in refused)
    manifest.restored = True
    _write_manifest(manifest)
    return manifest


def restore_rate() -> float | None:
    """Fraction of recorded reclaim runs that were later restored.

    THE accuracy metric for whatever decided what to reclaim: a high rate
    means the decisions were wrong often and got pulled back; a low rate
    means the archived things really were disposable. ``None`` when nothing
    has been reclaimed yet (no denominator — reported as "no data", never as
    a reassuring 0.0, matching this package's could-not-look discipline).
    """
    manifests = list_manifests()
    if not manifests:
        return None
    restored = sum(1 for m in manifests if m.restored)
    return restored / len(manifests)


# EOF
