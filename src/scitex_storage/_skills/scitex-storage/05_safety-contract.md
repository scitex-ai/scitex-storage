---
description: |
  [TOPIC] scitex-storage safety contract
  [DETAILS] Dry-run default, tally vs content delete gates, manifest and
  destination rules that every change must preserve.
tags: [scitex-storage-safety-contract]
---

# Safety contract (non-negotiable)

1. Dry-run by default; `--yes` is the only mutation gate.
2. Copy → independent read-back → manifest → retire or delete source ONLY
   on a positive verdict. "Could not check" blocks the delete as firmly as
   "check failed" (`ArchiveNotVerifiedError` leaves the source intact).
   A move stages its original for seven days by default. Copy-only mode
   (`remove_source=False`) keeps it at its original path. Explicit low-level
   `retire_source=False` remains a destructive API choice after verification.
3. Count/size read-back gates progress; independent SHA256 of both source
   and destination gates every move, even if an older caller passes
   `verify_content_too=False`. The source must still match its pre-copy
   baseline before retirement. Manifests record `verification_method=content`
   and the canonical content digest. Copy-only mode may retain the cheaper
   tally verification; that does not authorize removing the original.
   Every baseline (count/size tally and content digest) measures the SAME
   population the transport sends: `--exclude` patterns apply to it with
   rsync semantics (basename at any depth; `/`-anchored at the root). The
   remote count is BusyBox-portable (`find -print0 | tr -dc '\000' | wc -c`;
   QNAP has no GNU `find -printf`), so an unsupported primitive cannot read
   as "0 entries".
4. `checksum` defaults on (rsync `--checksum` reads every byte in flight);
   destination free-space preflight before a byte moves.
5. Manifests live at `~/.scitex/scitex-storage/runtime/archive-manifests`
   (per-machine local); refusals are written into the manifest (auditable).
6. Destinations are host aliases (`scitex-nas-01/02/03`; retired `nas*`
   aliases still accepted with rewrite notice) for the archive CLI. The GUI
   maps logical hot/warm/cool/cold tiers through `_logical_tiers.py`; never infer
   an archive host’s speed tier from its number.
7. Backup (`apply_archive(remove_source=False)`, `backup` CLI verb) copies
   and verifies exactly like archive but retains the source, recorded as
   `retained_source`. Verification is NOT relaxed: an unverified copy
   raises either way.
8. Restorable staging (operator 2026-10-24): a retired source moves aside
   atomically next to itself (`.stx-restorable/`, no extra space), recorded
   in the manifest (`staged_path`) and a central registry. Only a sweeper
   deletes it, only after its 7-day retention, only with a matching marker,
   and never outside a `.stx-restorable` directory (`sweep-restorable`,
   dry-run by default). The browser does not schedule the sweeper: expiry
   makes staging eligible, and removal still requires an explicitly applied
   sweep or a separately configured operator job.

   Retire (`retire MANIFEST [--also DIR] --yes`) is the one verb that deletes
   a retained source without staging, and only for a `backup` manifest that
   records a content-verified archive with a `content_digest`. Before any
   unlink it requires, in order: a fresh `scrub --content` of the remote copy
   (tally AND content verified), the local source re-hashing to the manifest
   digest, and every `--also` sibling holding only regular files that are
   hard links to source files. Any other verdict refuses (exit 18). The audit
   is written to the manifest (`retirement`) and a transfer log before the
   first unlink (`deleting`) and after (`retired`, with bytes freed).

Retention writes a durable pending intent before the no-overwrite rename;
process locks serialize registry updates. Sibling markers preserve the archived
content tree. Failed/partial transitions remain recoverable and are never
cleanup permission. `restore_staged(staged_path)` restores a registered,
checksum-matching original without overwriting a new occupant of its old path.

`sweep-restorable` defaults to a genuinely read-only preview, including when
`--dry-run` accompanies `--yes`. Applied passes require matching committed
marker, registry, and content checksum. Default limits are 32 records, 1 GiB,
4096 filesystem entries per tree, and 30 seconds of cooperative work; use
`--max-items`, `--max-bytes`, `--max-entries`, and `--max-seconds` explicitly to
change these. Larger trees remain retained. Cancellation is checked during
hash reads; blocking filesystem calls are an OS boundary. Old records without
content baselines are refused rather than silently licensed for deletion.

The safe rename currently requires Linux `renameat2(RENAME_NOREPLACE)`.
Unsupported systems fail before replacing data; there is no unsafe
exists-then-rename fallback.


`plan_move(source, destination, state_dir=..., transaction_id=...)` and
`apply_move(plan, timeout_s=120, deadline=None, cancel_event=None)` provide
local authorized-volume moves without hostnames. The host must authorize both
roots and the owner-specific state directory. Job records live at
`<state_dir>/<transaction_id>.json`; that runtime directory's parent holds
`restorable-registry.json`. No process-global HOME changes are needed.

The engine publishes a private verified copy with no-replace rename, then
stages the original. `get_move_status(id, state_dir=...)` reads the receipt;
completed replay is historical/idempotent, while other existing phases require
explicit recovery. Exceptions carry `.manifest`; `destination_published=True`
means the verified destination survives cancellation/failure. Do not report a
failed, cancelled, or still-cancelling transaction as a successful move. The
rsync process group is killed/reaped on cancellation; hashing cooperates
between reads. Nothing automatically resumes, schedules cleanup, or rewrites
project location metadata.


A MOVE-created record carries `verification_target` and
`deletion_policy=verified-copy`. Before expired source cleanup, the completed
move receipt must still match and the destination must independently re-hash to
the original baseline. A missing, altered, unreachable, or unverified copy
retains the original (`SweepReport.deferred`). Cleanup bytes/entries/time limits
apply to both copies. The host may provide a bounded remote
`target_verifier(target, *, deadline, cancelled, max_bytes, max_entries)`; only
literal True before the deadline admits deletion. No provider means defer;
never substitute an old successful receipt for current destination evidence.

Direct `stage_for_retention` without a target is manual quarantine, not proof of
a backup. Its deletion additionally requires `allow_manual_delete=True` or
`--allow-manual-quarantine`; ordinary `--yes` and TTL alone are insufficient.
Older records without this policy/copy proof remain deferred for explicit
investigation, even when the manual opt-in is supplied.

9. Relocate (`relocate PLAN.yaml --root DIR`) is all-or-nothing. The plan is
   simulated in order on a virtual index before any mutation. Any CONFLICT
   (different content at a destination, or a file where a folder is needed)
   refuses the whole plan, and nothing changes. Identical-content files dedupe.
   Junk, drops and duplicates are moved under `<archive-root>/<run-id>/` with
   their relative paths, never unlinked. Every operation is recorded in order at
   `~/.scitex/scitex-storage/runtime/relocate-manifests/<run-id>.json`, and the
   manifest is written even when a run fails partway. `relocate-restore` replays
   it backwards and refuses to overwrite. Links are relative directory symlinks
   only; file and absolute links are refused.

10. Purge (`purge PATH --confirm PATH --reason TEXT --yes`) deletes a tree that
    has no copy and needs none. It is the only verb that does, so it carries no
    content check and instead refuses: `/`, top-level paths, mount points,
    symlinks, non-canonical paths, the home directory and its ancestors; any
    mount at or under PATH or bind mount whose source is inside it, in every
    readable mount namespace; any process holding PATH as cwd, root, exe, open
    file or mapping; and any process or mount table it could not inspect (run
    as root to measure "unused"). The walk never crosses filesystems. `--yes`
    re-plans, writes an fsynced audit to `runtime/purge-logs/` before the first
    unlink (no audit, no delete), then records `free_bytes_before`/`after` and
    `bytes_freed`. Prefer `reclaim`, `move` or `backup` + `retire` whenever a
    copy or a rollback window is worth keeping.

11. Tier moves every unit through `apply_archive` and writes its pointer only
    after a content-verified, staged move; the run log precedes the first
    mutation. A tiered restore re-verifies the digest before removing the
    pointer. `sweep-restorable --verify-remote` deletes only when a bounded
    remote re-hash matches. Details: [10_tier.md](10_tier.md).

12. Worktree reclaim (`worktree reclaim REPO --yes`) removes a linked git
    worktree only through `git worktree remove` without `--force`, so git itself
    refuses tracked changes and untracked files. Ignored files are the one thing
    git deletes silently, so the plan lists them, files matching the rescue list
    are copied into the run's audit dir first (symlinks as symlinks), and the
    rest are shown as lost. Every gate is evaluated again right before each
    removal, an fsynced `intent` record precedes the rescue and the removal, and
    branches are never deleted. Details: [12_worktree-reclaim.md](12_worktree-reclaim.md).

13. Docker state (`docker reclaim --reason TEXT --yes`) is never unlinked as a
    tree: the daemon owns its metadata, so removal goes through the docker CLI.
    Images must be dangling, older than `--older-than-hours`, and referenced by
    no container in any state; they are removed with `docker image rm` without
    `--force`. Volumes must be dangling, carry the daemon's own
    `com.docker.volume.anonymous` label, and be that old; named volumes are
    listed, never removed. Build cache is pruned by the daemon with
    `--filter until=<N>`, which skips records in use. An unknown age is never
    old. `--yes` re-plans, removes only images and volumes present in both
    plans, and writes an fsynced audit to `runtime/docker-reclaim-logs/` before
    the first removal.

Applied archive, backup, and restore attempts record a private JSON log in
`~/.scitex/scitex-storage/runtime/transfer-logs/`. Each retry has its own
record with time, endpoints, stage, and outcome. Checksummed copy and
restore evidence still resides in the archive manifest. Dry runs leave
the log directory untouched.
