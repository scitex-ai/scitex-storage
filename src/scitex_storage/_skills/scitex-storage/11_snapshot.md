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
(`_restic`, `_status`, `_scope`, `_create`, `_coverage`, `_maintain`,
`_restore`); CLI:
`_cli/_snapshot_*`. restic is a hard runtime dependency (static release
binary, SHA256SUMS verified; `$SCITEX_STORAGE_RESTIC` overrides PATH). There
is no fallback engine.

## Verbs

All take `--repo R --password-file PW [--status-file S] [--json]` on the group.
Writes preview by default; `--yes` applies; `--dry-run` wins.

| Verb | Does | Refuses |
|---|---|---|
| `init [--chunker-from R0] [--require-mount M]` | create a repository | existing repo; repo not on mounted M |
| `create SRC... [--exclude P] [--tag T] [--require-mount M] [--min-file-ratio 0.5] [--coverage-tolerance 0.005]` | `restic backup` scoped by mountinfo (see Scoping), then the coverage check | missing/empty/nested source; fewer files than ratio x previous snapshot; repo not on mounted M |
| `count [PATH...] [--snapshot ID] [--compare-live] [--name-folders] [--exclude P]` | files/bytes/dirs per path from `restic ls` (no restore); `--compare-live` judges against a live stat-only count | |
| `copy --to R2 [--to-password-file] [--to-option]` | `restic copy`, then `check` R2 | (restic errors) |
| `prune [--keep-last 3 --keep-daily 14 --keep-weekly 8 --keep-monthly 12] [--min-keep 3]` | `forget --dry-run` plan, then `forget --prune` | removing the newest snapshot; leaving < min-keep |
| `validate [--read-data-subset 10%]` | `restic check` | |
| `validate-files DIR [--snapshot ID] [--out LIST]` | read EVERY file of DIR back, sha256 against the disk; LIST has one JSON line per file with `verified` | a relative path, or one through a link |
| `restore-test --scratch DIR [--sample 200] [--seed N] --yes` | restore a random tenant + sample, sha256 vs unchanged live files, `git fsck` restored repos; removes only its own marked scratch dir | |
| `restore [SNAP] --target DIR [--include P] --yes` | restore with `--verify` | non-empty target (never overwrites) |
| `status [--json]` / `mark-failed --detail TEXT [--stage unit]` / `mark-succeeded --detail TEXT [--stage unit]` | read / mark failure for systemd `OnFailure=` / mark success as the unit's last `ExecStart=` | |

Exit codes: 40 refused, 41 restic failed, 42 restore test failed, 43 snapshot
incomplete (restic rc 3, or any `error` line restic reports: unreadable or
skipped items), 44 coverage failed (the snapshot is short of the live sources,
`count` found a path absent/short, or `validate-files` a file not verified). `--include` paths are
snapshot-internal (as `restic ls` prints them, i.e. absolute source paths).

`snapshot --no-lock VERB` opens the repository without restic's lock files, for
read-only access to a mirror (e.g. an offsite copy behind read-only sftp,
`sftp-server -R`), so a restore test can prove the copy with a key that cannot
write. Reading verbs only (`restore-test`, `restore`, `validate`, `status`,
`count`);
`init`, `create`, `copy` and `prune` refuse it (exit 2).

## Scoping and coverage

restic's `--one-file-system` compares every entry's `st_dev` with the source
root's. On overlayfs whose layers are on different filesystems (`xino` off),
directories report the overlay's `st_dev` and files the layer's, so the flag
drops EVERY file and restic still exits 0 (prod, 2026-12-05: 31,266 dirs, 0 of
133,988 files). So `create`:

- excludes every mount point strictly below a source, read from
  `/proc/self/mountinfo` (always);
- keeps `--one-file-system` as a second guard unless a source is STACKED (an
  entry outside those mounts and the excludes has another `st_dev` than the
  root); the flag is per restic run, so one stacked source turns it off for the
  run, and the mount excludes still bound every source;
- after the backup, lists the snapshot (`restic --no-lock ls --json --long
  --recursive ID`, unfiltered, because a path filter lists only dirs in restic
  0.19) and compares regular files and bytes per source with a live stat-only
  walk (same mount and user excludes) taken before and after the run. Short
  by more than `max(tolerance x live, 10 files / 64 MiB)` of the smaller live
  count -> exit 44, failed `create` stage. The per-source numbers are in
  `stages.create.coverage`, so `status` and the alarm show them;
- requires, without tolerance, every source and every direct child folder of a
  source that is there both before and after the run, and at least one file in
  each that holds files live. Excluded folders, mount points and folders
  created or removed during the run are not required. A missing folder fails the
  same way. The text gives its position, never its name: `1 folder(s) not in
  snapshot (no. 2 by name)` is line 2 of `find SRC -mindepth 1 -maxdepth 1
  -type d | LC_ALL=C sort`. A folder this user may not read is reported too, not
  taken for empty. `count --name-folders SRC` (with the `--exclude` options of
  `create`) prints the names on the terminal. `count --compare-live` applies the same rule to the
  tree as it is now, so a folder made after the snapshot counts as missing.

## Before deleting originals

`create` allows a small shortfall and `restore-test` proves a sample, so neither
allows a deletion. Run `validate-files DIR --out LIST`: it exits 0 only when every
file on disk is stored with the same sha256. Delete only paths with
`"verified": true` whose sha256 on disk is still the listed one. Keep such originals
in a repository without `prune`, and check the second copy with the same command.
A file name that is not UTF-8 stops the check for the whole directory (rename it first).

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
  which is not coverage. Scoping tests mount real tmpfs/overlayfs via root or
  `sudo -n`; CI sets `SCITEX_STORAGE_TESTS_REQUIRE_MOUNTS=1` so they cannot
  skip there.
