---
description: |
  [TOPIC] scitex-storage snapshot: generational encrypted backups (restic)
  [DETAILS] Repositories, refusals before bytes, copy to a second host,
  retention, restore test, status file and the alarm dead-man's switch.
tags: [scitex-storage-snapshot]
---

# Snapshot (restic)

`backup` keeps one verified mirror. `snapshot` keeps generations: each run is
a restic snapshot (deduplicated, always encrypted), aged out by a stated
policy and proven by a restore test. Engine: `scitex_storage._snapshot`
(`_restic`, `_status`, `_create`, `_maintain`, `_restore`); CLI:
`_cli/_snapshot_*`. restic is a hard runtime dependency (static release
binary, SHA256SUMS verified; `$SCITEX_STORAGE_RESTIC` overrides PATH). There
is no fallback engine.

## Verbs

All take `--repo R --password-file PW [--status-file S] [--json]` on the group.
Writes preview by default; `--yes` applies; `--dry-run` wins.

| Verb | Does | Refuses |
|---|---|---|
| `init [--chunker-from R0] [--require-mount M]` | create a repository | existing repo; repo not on mounted M |
| `create SRC... [--exclude P] [--tag T] [--require-mount M] [--min-file-ratio 0.5]` | `restic backup --one-file-system` | missing/empty source; fewer files than ratio x previous snapshot; repo not on mounted M |
| `copy --to R2 [--to-password-file] [--to-option]` | `restic copy`, then `check` R2 | (restic errors) |
| `prune [--keep-last 3 --keep-daily 14 --keep-weekly 8 --keep-monthly 12] [--min-keep 3]` | `forget --dry-run` plan, then `forget --prune` | removing the newest snapshot; leaving < min-keep |
| `validate [--read-data-subset 10%]` | `restic check` | |
| `restore-test --scratch DIR [--sample 200] [--seed N] --yes` | restore a random tenant + sample, sha256 vs unchanged live files, `git fsck` restored repos; removes only its own marked scratch dir | |
| `restore [SNAP] --target DIR [--include P] --yes` | restore with `--verify` | non-empty target (never overwrites) |
| `status [--json]` / `mark-failed --detail TEXT [--stage unit]` / `mark-succeeded --detail TEXT [--stage unit]` | read / mark failure for systemd `OnFailure=` / mark success as the unit's last `ExecStart=` | |

Exit codes: 40 refused, 41 restic failed, 42 restore test failed, 43 snapshot
incomplete (restic rc 3: unreadable files). `--include` paths are
snapshot-internal (as `restic ls` prints them, i.e. absolute source paths).

`snapshot --no-lock VERB` opens the repository without restic's lock files, for
read-only access to a mirror (e.g. an offsite copy behind read-only sftp,
`sftp-server -R`), so a restore test can prove the copy with a key that cannot
write. Reading verbs only (`restore-test`, `restore`, `validate`, `status`);
`init`, `create`, `copy` and `prune` refuse it (exit 2).

## Status file and alarm

Each applied stage writes `{ok, at, detail, via, ...}` under `stages.<name>` of
the status file (0644, no secrets). `via` is `systemd` inside a unit (systemd
sets `INVOCATION_ID`) and `cli` for a run by hand. `last_success_at` advances
only on a successful `create`; `last_failure_at`/`last_error` are the most
recent failure (history -- the current state is `stages`). `alarm
--snapshot-status S [--snapshot-max-age-hours 26]
[--restore-test-max-age-days 8]` turns it into one alarm row
(`snapshot:<path>`): missing/unreadable or never succeeded -> CRITICAL; last
success older than H -> WARN, 2H -> CRITICAL; any failed stage -> CRITICAL
(a `unit` failure is cleared by `mark-succeeded` or by a later successful
`create` run by systemd -- a manual `create` does NOT clear it, because it
proves the backup runs, not the timer); stale copy or restore test -> WARN.
The backup user therefore needs no mail credential.

Unit shape: `OnFailure=` runs `mark-failed --detail %n`; the LAST `ExecStart=`
is `mark-succeeded --detail <unit>`, so every finished run leaves a truthful
`unit` verdict.

## Rules

- The password is a FILE. It reaches restic as `RESTIC_PASSWORD_FILE`; inherited
  `RESTIC_PASSWORD*`/`RESTIC_REPOSITORY` are dropped. Never put it on argv.
- Losing the password loses every snapshot: escrow it before the first run.
- A local repository on a separate disk should always pass `--require-mount`.
- Tests use real restic on tmp repos (no mocks); without restic they skip,
  which is not coverage.
