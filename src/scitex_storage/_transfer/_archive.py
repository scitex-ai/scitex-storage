#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Move-not-delete tiering: archive a directory to nas/nas2, with a manifest + restore.

The MVP verb behind ``scitex-storage archive`` / ``restore``. Built on
scitex-ssh's ``sync_dir`` rsync-over-ssh primitive (per scitex-ssh's own
design: it stays transport-only and policy-free — copy-verify-then-remove
tiering logic belongs here, not in the transport layer).

Design constraints:

* **Copy-verify-then-remove, never delete-then-copy.** :func:`apply_archive`
  only removes the local source after ``sync_dir`` reports success; a
  failed sync leaves the source completely untouched and raises loud.
* **The remote parent must exist before rsync does.** On a destination
  that's never held archived data before, ``~/scitex-storage-archive/...``
  simply doesn't exist yet — rsync then fails with "errors selecting
  input/output files (code 3)". :func:`apply_archive` runs
  ``mkdir -p`` on the remote parent via ``exec_remote`` before ``sync_dir``.
  Deliberately NOT ``rsync --mkpath`` (added in rsync 3.2.3; a real nas2
  target still runs 3.0.7, where ``--mkpath`` is a hard unknown-option
  error) — ``mkdir -p`` works on any rsync version. Found + verified by
  scitex-ssh smoke-testing a real archive against real nas/nas2, not a
  hypothetical (2026-07-11).
* **Never wrap a leading ``~`` in shell quotes.** Every remote path this
  module builds a shell command from (the ``mkdir -p`` above, ``rm -rf``
  in :func:`apply_restore`) goes through :func:`_quote_remote_path`, which
  leaves a leading ``~/`` unquoted and only quotes the rest — a bare
  ``shlex.quote(path)`` turns ``~`` into a literal character (tilde-
  expansion only applies to an unquoted leading ``~``), silently creating
  a directory named ``~`` instead of resolving ``$HOME``. Also found by
  scitex-ssh's real-nas2 smoke test: the stray ``~`` directory was sitting
  in the remote home directory after the naive-quoting version "succeeded"
  (2026-07-11).
* **Trailing slash controls "contents of" vs "the directory itself".**
  rsync's classic gotcha: a source arg with NO trailing slash copies the
  source directory itself into the destination (nesting one level:
  ``dest/<source-basename>/...``); WITH a trailing slash it copies the
  source's *contents* directly into the destination. Both
  :func:`apply_archive` (push) and :func:`apply_restore` (pull) want
  "contents of," so the copy SIDE (``local`` for push, ``remote_path`` for
  pull) always gets a trailing slash appended before being handed to
  ``sync_dir`` -- otherwise a restore lands two directories deep
  (``source/<remote-basename>/<source-basename>/...``) with byte-correct
  but wrongly-placed data, easy to miss if only checksums are checked.
  scitex-ssh's own docstring is explicit that trailing-slash semantics are
  the caller's to control; this is that layer. Found by scitex-ssh
  smoke-testing a real archive+restore round-trip and diffing the actual
  file paths, not just checksums (2026-07-11).
* **Manifest before delete.** The manifest is written *before* the local
  source is removed, so a crash between "sync succeeded" and "manifest
  written" fails safe (source still present; re-running `archive` is a
  cheap no-op rsync).
* **Restore never destroys the archive by default.** :func:`apply_restore`
  pulls the data back to its original local path; the remote copy is only
  removed if the caller explicitly opts in via ``delete_remote=True``.
* **Aliases, not addresses.** ``destination`` is one of the ``~/.ssh/config``
  aliases ``nas`` / ``nas2`` — scitex-ssh already handles mux discipline per
  alias; this module never opens its own ssh connections.
"""

from __future__ import annotations

import os
import posixpath
import re
import shutil
import time
from pathlib import Path

from scitex_ssh import SSHResult, exec_remote, sync_dir

from .._measure._scan import (
    MissingSystemDependencyError as MissingSystemDependencyError,
)
from .._measure._scan import _measure_dir
from .._measure._space import remote_free_bytes
from .._tiers import tier_of_destination
from ._archive_records import (
    SOURCE_KIND_DIRECTORY as SOURCE_KIND_DIRECTORY,
)
from ._archive_records import SOURCE_KIND_FILE as SOURCE_KIND_FILE
from ._archive_records import ArchiveManifest as ArchiveManifest
from ._archive_records import ArchivePlan as ArchivePlan
from ._archive_records import (
    _source_manifest,
    _source_tally,
    _unit_digest,
)
from ._archive_records import iter_manifests as iter_manifests
from ._archive_records import keep_earlier_record
from ._archive_records import remote_tree_digest as remote_tree_digest
from ._archive_transport import (
    _UNSAFE_REMOTE_PATHS,
    DESTINATIONS,
    _as_dir_contents,
    _default_remote_path,
    _manifest_path,
    _quote_remote_path,
    _validate_remote_path,
    _rsync_binary,
    manifest_sidecar_remote_path,
    resolve_destination,
    write_manifest_sidecar,
)
from ._archive_transport import DEFAULT_REMOTE_ROOT as DEFAULT_REMOTE_ROOT
from ._archive_transport import _manifest_dir as _manifest_dir
from ._audit import logged_transfer, transfer_stage
from ._content_verify import verify_content
from ._durable import atomic_json
from ._remote_digest import REMOTE_DIGEST_CMD, parse_remote_manifest
from ._restore import RestorePlan as RestorePlan
from ._restore import apply_restore as apply_restore
from ._restore import plan_restore as plan_restore
from ._same_place import refuse_same_place
from ._sweep import InsufficientSpaceError, check_space
from ._verify import (
    REMOTE_TALLY_CMD,
    RemoteTally,
    parse_remote_tally,
    verify_transfer,
)


class ArchiveNotVerifiedError(RuntimeError):
    """The destination could not be confirmed, so the source was NOT removed.

    Its own class so a caller can distinguish "the copy is there but
    unconfirmed" -- recoverable, retryable, nothing lost -- from a transport
    failure mid-push. Both leave the source intact; only one means the data
    already reached the destination.
    """


class ArchivePlaceTakenError(FileExistsError):
    """The remote place already holds data this archive would replace.

    Raised before a byte is sent: neither the source nor the data at the
    place was touched.
    """


def _unfinished_copy_of(entry: str, ours: dict) -> str | None:
    """The source entry that ``entry`` is a half-written rsync copy of, if any.

    rsync writes ``name`` as ``.name.XXXXXX`` beside its target (a name that
    starts with a dot gets no second one) and leaves that file when it is
    killed hard. A name alone proves nothing, so this only words a refusal.
    """
    folder, name = posixpath.split(entry)
    match = re.fullmatch(r"(\..+)\.[A-Za-z0-9]{6}", name)
    if match is None:
        return None
    for original in (match[1][1:], match[1]):
        if posixpath.join(folder, original) in ours:
            return posixpath.join(folder, original)
    return None


def _refuse_taken_place(plan: ArchivePlan, baseline, exclude, runner) -> None:
    """Refuse a remote place that holds anything the source does not hold.

    Entries identical to the source are what an interrupted run leaves
    behind; sending over them again loses nothing. An answer that cannot be
    read refuses as well.
    """
    place = _quote_remote_path(plan.remote_path)
    probe = exec_remote(
        plan.destination,
        f"if [ -e {place} ] || [ -L {place} ]; then "
        f"{REMOTE_DIGEST_CMD.format(path=place)}; fi",
        runner=runner,
    )
    if probe.success and not probe.stdout.strip():
        return
    present = parse_remote_manifest(probe.stdout, probe_succeeded=probe.success)
    where = f"{plan.destination}:{plan.remote_path}"
    if not present.usable or present.unreadable:
        raise RuntimeError(
            f"refusing to archive to {where}: could not read what is already "
            f"there (exit {probe.returncode}) {probe.stderr.strip()} -- source "
            f"left untouched."
        )
    ours = (baseline or _source_manifest(plan, exclude)).digests
    other = sorted(k for k, v in present.digests.items() if ours.get(k) != v)
    unfinished = {k: _unfinished_copy_of(k, ours) for k in other if k not in ours}
    if other and all(unfinished.get(k) for k in other):
        left = "\n".join(
            f"  {plan.remote_path.rstrip('/')}/{k}  (of {unfinished[k]})" for k in other
        )
        raise ArchivePlaceTakenError(
            f"refusing to archive to {where}: it holds what looks like an "
            f"unfinished copy, left when an earlier run was killed:\n{left}\n"
            f"Nothing was sent or deleted. If you did not put it there yourself, "
            f"remove it by hand on {plan.destination} and run the same command "
            f"again; it goes on with the files that are complete."
        )
    if other:
        raise ArchivePlaceTakenError(
            f"refusing to archive to {where}: it already holds {len(other)} "
            f"entries that the source does not hold with the same content, for "
            f"example {other[0]!r} -- nothing was sent and the source is "
            f"untouched. Choose another place with --remote-path."
        )


def plan_archive(
    source: str | Path,
    destination: str,
    remote_path: str | None = None,
    *,
    allow_file: bool = False,
) -> ArchivePlan:
    """Compute (never execute) an archive plan for ``source`` -> ``destination``.

    Read-only: measures ``source`` with the same walk as ``scan``;
    never touches the network. Fail-loud on a missing / non-directory
    ``source``, unrecognised ``destination``, or ambiguous relative remote path.
    Remote paths must start with / or ~/ so transfer and probes share a root.

    Deliberately does NOT require ``rsync``: planning is genuinely
    transport-free, and the ``runner`` seam on :func:`apply_archive` means a
    caller may legitimately plan here and transport by other means. The
    binary is required by the code that actually invokes it (see
    :func:`_rsync_binary`'s call sites) and, for the CLI's benefit, checked
    up-front in ``_cli/_archive_cmd.py`` so the DEFAULT dry-run cannot
    promise a run that could not start.

    ``allow_file=True`` also accepts a single REGULAR file (never a symlink).
    It is opt-in so the ``archive`` CLI keeps its directory-only contract;
    ``tier`` uses it to move large cold files one at a time.
    """
    # Rewrite a retired alias BEFORE validating, so the plan carries the name
    # that will actually be dialled. The ArchivePlan's `destination` ends up in
    # the manifest, which is what `restore` reads months later -- recording the
    # dead name there would produce a manifest that cannot be restored from.
    destination, _notice = resolve_destination(destination)
    if destination not in DESTINATIONS:
        raise ValueError(
            f"destination must be one of {DESTINATIONS}, got {destination!r}"
        )
    source = Path(source).expanduser()
    if not source.exists():
        raise FileNotFoundError(f"path does not exist: {source}")
    is_file = allow_file and source.is_file() and not source.is_symlink()
    if not source.is_dir() and not is_file:
        raise NotADirectoryError(f"not a directory: {source}")
    source = source.resolve()

    remote = _validate_remote_path(remote_path or _default_remote_path(source))
    if is_file:
        size, file_count = source.lstat().st_size, 1
    else:
        size, file_count, _newest_mtime, _err = _measure_dir(source)

    return ArchivePlan(
        source=source,
        destination=destination,
        remote_path=remote,
        size_bytes=size,
        file_count=file_count,
        manifest_path=_manifest_path(source),
        source_kind=SOURCE_KIND_FILE if is_file else SOURCE_KIND_DIRECTORY,
    )


@logged_transfer("archive")
def apply_archive(
    plan: ArchivePlan,
    *,
    checksum: bool = True,
    exclude: tuple[str, ...] = (),
    verify_content_too: bool = False,
    remove_source: bool = True,
    retire_source: bool = True,
    retention_days: float = 7.0,
    runner=None,
) -> ArchiveManifest:
    """Execute an archive plan: push, READ THE DESTINATION BACK, write the
    manifest, and remove the source ONLY on a positive verification.

    ``remove_source=False`` is BACKUP mode: the destination is copied and
    verified exactly the same way, the manifest records ``retained_source``
    and the source is left in place. Verification is NOT relaxed -- a
    failed read-back raises either way, because an unverified copy is not
    a backup either.

    ``retire_source=True`` (with the default ``remove_source=True``) is the
    safe-move mode: after a positive verification the source is moved aside
    into restorable staging (same filesystem, atomic rename) instead of
    being deleted, and a sweeper deletes it once ``retention_days``
    (default 7) expire. The manifest records ``staged_path``.

    Every move requires independent SHA256 manifests for source and remote
    destination in addition to rsync's checksum and the count/size read-back.
    The source must still match its pre-copy baseline immediately before it
    is retired. Unreadable, changed, or mismatching content refuses the move.
    ``verify_content_too`` controls optional copy-only verification; setting it
    False cannot disable the mandatory move gate. Copy-only callers use
    ``remove_source=False`` and leave the original untouched.

    Requires ``rsync`` ONLY when ``runner is None`` — i.e. only when this
    call will really shell out. An injected ``runner`` IS the transport, so
    demanding a binary it will never invoke would make the seam
    environment-dependent and fail honest callers for no reason.
    """
    _validate_remote_path(plan.remote_path)
    # A move always uses an independent content baseline, even when an older
    # caller explicitly passes the former opt-in flag as False.
    is_file = plan.source_kind == SOURCE_KIND_FILE
    if is_file:
        # A single file has nothing to exclude; passing patterns on would only
        # let a basename pattern drop the one entry from the transfer.
        exclude = ()
    baseline = (
        _source_manifest(plan, exclude) if remove_source or verify_content_too else None
    )
    if baseline is not None and (not baseline.usable or baseline.unreadable):
        refusal = ArchiveManifest(
            source=str(plan.source),
            destination=plan.destination,
            remote_path=plan.remote_path,
            size_bytes=plan.size_bytes,
            file_count=plan.file_count,
            checksummed=checksum,
            archived_at=time.time(),
            verified="could-not-look",
            verification_method="content",
            verification_evidence="Source cannot be fully hashed; left intact.",
            source_kind=plan.source_kind,
        )
        keep_earlier_record(plan.manifest_path, plan.remote_path)
        atomic_json(plan.manifest_path, refusal.to_dict())
        raise ArchiveNotVerifiedError(refusal.verification_evidence)
    source_identity = plan.source.stat().st_dev, plan.source.stat().st_ino
    if runner is None:
        _rsync_binary()
    _refuse_taken_place(plan, baseline, exclude, runner)
    remote_parent = posixpath.dirname(plan.remote_path)
    # A file is pushed INTO remote_path, so that directory itself must exist;
    # a directory's contents are pushed to remote_path, which rsync creates.
    remote_dir = plan.remote_path if is_file else remote_parent
    if remote_dir and remote_dir not in _UNSAFE_REMOTE_PATHS:
        mkdir_result = exec_remote(
            plan.destination,
            f"mkdir -p -- {_quote_remote_path(remote_dir)}",
            runner=runner,
        )
        if not mkdir_result.success:
            raise RuntimeError(
                f"failed to create remote parent directory "
                f"{plan.destination}:{remote_dir} "
                f"(exit {mkdir_result.returncode}) -- source left untouched.\n"
                f"--- stdout ---\n{mkdir_result.stdout}\n"
                f"--- stderr ---\n{mkdir_result.stderr}"
            )

    # FREE-SPACE PREFLIGHT, before a single byte moves. Two-sided: we
    # already know the artifact size (plan.size_bytes), and this asks the
    # DESTINATION what it actually has. An estimate with no destination
    # probe passes on a full disk; a destination probe with no estimate
    # cannot say whether what is free is enough. Neither half is optional.
    #
    # "The NAS is roomy" is a capability claim, and a capability claim is
    # a measurement -- so it is asked, not assumed.
    available = remote_free_bytes(
        plan.destination,
        _quote_remote_path(remote_parent or plan.remote_path),
        runner=runner,
    )
    space = check_space(plan.size_bytes, available)
    if space.ok is False:
        raise InsufficientSpaceError(
            f"refusing to archive to {plan.destination}:{plan.remote_path} -- "
            f"{space.detail}\nSource left completely untouched. Free space on "
            f"the destination, or choose another one."
        )
    # space.ok is None means the probe could not answer. That is NOT
    # treated as a refusal: unlike sweep (which writes into the very
    # filesystem it is relieving, so an unmeasured destination is the
    # defect), archive writes to a REMOTE host and leaves the source
    # intact until the post-transfer read-back passes. A failed df on an
    # otherwise healthy destination should not block a migration that
    # will still be verified before anything is deleted. It is recorded
    # in the manifest so the gap is visible rather than silent.

    made = exec_remote(
        plan.destination,
        f"mkdir -p -- {_quote_remote_path(plan.remote_path)}",
        runner=runner,
    )
    if not made.success:
        raise RuntimeError(
            f"failed to create {plan.destination}:{plan.remote_path} "
            f"(exit {made.returncode}) -- source left untouched. {made.stderr}"
        )
    refuse_same_place(
        plan.destination,
        plan.remote_path,
        plan.source.parent if is_file else plan.source,
        whole_tree=not is_file,
        runner=runner,
    )

    transfer_stage("rsync")
    extra_opts: tuple[str, ...] = ("--checksum",) if checksum else ()
    result: SSHResult = sync_dir(
        plan.destination,
        str(plan.source) if is_file else _as_dir_contents(str(plan.source)),
        _as_dir_contents(plan.remote_path) if is_file else plan.remote_path,
        direction="push",
        exclude=exclude,
        extra_opts=extra_opts,
        runner=runner,
    )
    if not result.success:
        transfer_stage("rsync", exit_code=result.returncode)
        raise RuntimeError(
            f"archive sync to {plan.destination}:{plan.remote_path} failed "
            f"(exit {result.returncode}) -- source left untouched.\n"
            f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"
        )

    # READ THE DESTINATION BACK before removing anything. rsync's exit code
    # says the transfer it attempted succeeded; it does not say the
    # destination now holds what the source held. Those are different
    # claims, and only the second one licenses an irreversible delete.
    #
    # The baseline is measured with `local_tally`, NOT `plan.file_count`:
    # the latter comes from the inode model, which deliberately excludes
    # symlinks-to-directories, while `rsync -a` writes them. Comparing
    # against it would fail a perfectly good archive -- the 2026-07-23
    # to_nas false alarm exactly.
    transfer_stage("verification")
    expected = _source_tally(plan, exclude)
    probe = exec_remote(
        plan.destination,
        REMOTE_TALLY_CMD.format(path=_quote_remote_path(plan.remote_path)),
        runner=runner,
    )
    observed = (
        parse_remote_tally(probe.stdout)
        if probe.success
        else RemoteTally(
            entry_count=None,
            size_bytes=None,
            detail=f"remote tally exited {probe.returncode}: {probe.stderr.strip()}",
        )
    )
    verdict = verify_transfer(
        expected_count=expected.entry_count,
        expected_bytes=expected.size_bytes,
        observed=observed,
    )
    method = "tally"
    content_digest = ""

    # The second instrument is mandatory whenever the original will move or
    # be removed. Count-and-size remains a progress check, never a move gate.
    if (remove_source or verify_content_too) and verdict.may_remove_source:
        digest_probe = exec_remote(
            plan.destination,
            REMOTE_DIGEST_CMD.format(path=_quote_remote_path(plan.remote_path)),
            runner=runner,
        )
        source_manifest = baseline
        content_verdict = verify_content(
            source_manifest,
            parse_remote_manifest(
                digest_probe.stdout, probe_succeeded=digest_probe.success
            ),
        )
        # The STRICTER verdict wins, and it replaces rather than supplements:
        # a caller reading `verified` must see the answer from the gate that
        # actually decided, not from the weaker one that happened to run first.
        verdict = content_verdict
        method = "content"
        # The source was hashed anyway: keep its canonical digest as the
        # scrub baseline at zero marginal cost.
        content_digest = _unit_digest(plan, source_manifest)
        unchanged = verify_content(source_manifest, _source_manifest(plan, exclude))
        if not unchanged.may_remove_source:
            verdict = unchanged

    manifest = ArchiveManifest(
        source=str(plan.source),
        destination=plan.destination,
        remote_path=plan.remote_path,
        size_bytes=plan.size_bytes,
        file_count=plan.file_count,
        checksummed=checksum,
        archived_at=time.time(),
        verified=verdict.verdict,
        verification_evidence=verdict.evidence,
        # STATED, not implied. This call site is the only thing that knows
        # which check produced the verdict, so it is the only place that can
        # record it honestly. If a content-verified path is ever added here,
        # it sets "content" -- and a reviewer who forgets will leave "tally"
        # on a stronger check rather than the reverse, which is the safe
        # direction for a field that gates an irreversible delete.
        verification_method=method,
        sidecar_path=manifest_sidecar_remote_path(plan.remote_path),
        destination_tier=tier_of_destination(plan.destination),
        content_digest=content_digest,
        retained_source=not remove_source,
        source_kind=plan.source_kind,
    )
    transfer_stage("manifest")
    plan.manifest_path.parent.mkdir(parents=True, exist_ok=True)
    keep_earlier_record(plan.manifest_path, plan.remote_path)
    atomic_json(plan.manifest_path, manifest.to_dict())

    if verdict.may_remove_source:
        # Manifest REPLICA next to the archived tree, so the map travels
        # with the data. Best-effort by contract (see write_manifest_sidecar):
        # a replica failure is recorded on the manifest and the local file
        # rewritten, but it never blocks a verified delete.
        sidecar = write_manifest_sidecar(
            plan.destination,
            plan.remote_path,
            plan.manifest_path,
            runner=runner,
        )
        manifest.sidecar_written = sidecar.written
        manifest.sidecar_detail = sidecar.detail
        atomic_json(plan.manifest_path, manifest.to_dict())

    if not verdict.may_remove_source:
        raise ArchiveNotVerifiedError(
            f"archive to {plan.destination}:{plan.remote_path} was NOT verified "
            f"({verdict.verdict}) -- SOURCE LEFT INTACT at {plan.source}.\n"
            f"{verdict.evidence}\n"
            f"The data is on the destination and the manifest is written, so "
            f"nothing is lost: re-run to retry, or inspect the destination and "
            f"remove the source by hand once you have accounted for the "
            f"difference. This verb will not delete an original it could not "
            f"confirm."
        )

    if remove_source:
        transfer_stage("source_retirement")
        current = _source_manifest(plan, exclude)
        identity = plan.source.stat().st_dev, plan.source.stat().st_ino
        if (
            identity != source_identity
            or not verify_content(baseline, current).may_remove_source
        ):
            manifest.verified = "mismatch"
            manifest.verification_evidence = (
                "Source changed during archive; source left intact."
            )
            atomic_json(plan.manifest_path, manifest.to_dict())
            raise ArchiveNotVerifiedError(manifest.verification_evidence)
        if retire_source:
            from ._retention import stage_for_retention

            staged = stage_for_retention(
                plan.source,
                retention_days=retention_days,
                expected_digest=content_digest,
                verification_target={
                    "kind": "remote",
                    "host": plan.destination,
                    "path": plan.remote_path,
                    "manifest_path": str(plan.manifest_path),
                    "content_digest": content_digest,
                },
            )
            manifest.retained_source = True
            manifest.staged_path = staged.staged_path
            atomic_json(plan.manifest_path, manifest.to_dict())
        elif is_file:
            os.unlink(plan.source)
        else:
            whole = _source_manifest(plan, ())
            if not verify_content(baseline, whole).may_remove_source:
                raise ArchiveNotVerifiedError(
                    f"{plan.source} holds entries that `exclude` kept out of the "
                    f"copy; source left intact."
                )
            shutil.rmtree(plan.source)
    return manifest


# EOF
