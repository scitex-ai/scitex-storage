# Changelog

All notable changes to `scitex-storage` are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.18.0] - 2026-12-25

### Added

- `snapshot count --name-folders`: names the folders that a failed `create` gives only as a count
  and a position in the status file and the alarm. Only the terminal shows the names.

### Fixed

- *A backup that passed before can now fail with exit 44.* `snapshot create` and `snapshot count
  --compare-live` fail when a source, or a direct child folder of a source, is missing from the
  snapshot, is there without its files, or may not be read. Before, a folder of up to 10 files (or
  0.5 % of a large source) fitted into the tolerance, and `count` took a folder it may not read for
  an empty one. Folders that are excluded, are mount points, or came or went during the run do not
  count. What to do: run `snapshot count --name-folders SRC` on that machine, with the same
  `--exclude` options as `create`. Then give the backup user the right to read the folder, or
  exclude it on purpose with `--exclude`, and run `create` again. The snapshot itself was written
  and stays.
- `snapshot count`: a path given together with a path inside it counts all its files.
- `snapshot restore-test`: removing its scratch folder leaves the mode of folders alone that a
  restored link leads to.

## [0.17.2] - 2026-12-25

### Fixed

- *`archive`, `backup` and `tier`* never write over data that is already at the remote place: when it
  holds anything the source does not hold with the same content, nothing is sent. A second archive
  of the same path replaced the first one before. The default place now has the machine name and
  the UTC time in it (`~/scitex-storage-archive/<machine>/<time>/<path>`); `restore` still finds
  archives at the old place. Each run of `backup` therefore makes a full copy; for regular backups
  use `snapshot`. `archive` and `backup` print the place before they start, with the command that
  goes on there after an interruption (`--remote-path <place>`). A half-written file that a killed
  rsync left there (`.name.XXXXXX`) is named in the refusal, to be removed by hand; it is never
  removed or skipped by its name.
- *`archive`, `backup` and `retire`* refuse when the remote place is the source itself or lies inside
  it (the command runs on the storage host, or the host mounts the folder). The copy was compared with itself and
  called verified, and `retire` then deleted the only data.
- *`restore --delete-remote`* compares the restored data with the content recorded in the manifest
  before the remote copy goes. A damaged local file with the same size and time was kept, and the
  good copy deleted. An archive without recorded content is restored but never deleted.
- *`restore`* refuses when there is data at the original path. The archive replaced newer files
  without a word before. *`restore --overwrite`* restores over them, compared by content.
- *`worktree reclaim`* gives every worktree its own folder for rescued files (name plus a mark made
  from its full path), and a rescued file is never written over another one. The files of two
  worktrees with the same folder name shared one place, and one set was lost.
- *`images prune`* (also run by `maintain`) keeps a build that a link in any folder above it, or in a
  neighbouring folder, points to. Only links inside the pruned folder counted before, so the image
  behind `containers/<name>.sif` could be deleted.
- *`purge --yes`* refuses when `--confirm` does not repeat the path. The plan is made again before the
  deletion, and the second plan had lost this refusal.
- *`release swap`* writes a relative link that is right when the folder of the link is itself reached
  through a link, and puts the old target back when the check after the change fails.
- *`relocate`* gives a dropped folder a place of its own in the archive (`<run>~2/...`) when junk from
  inside it was archived first. The run stopped half-way there, without a conflict in the preview.
- *`worktree reclaim`* no longer runs `git worktree prune`. It removed the git state of worktrees on a
  disk that was not mounted.
- *`sweep-restorable`* keeps the record of staged data whose staging folder is not there (a disk that is
  not mounted) and names it as deferred. The record was dropped, and the data could not be restored.
- *`sweep-restorable`* counts only entries it works on towards its limit of 32. Entries that had to
  wait used the limit up, and expired ones behind them were never deleted.
- *A named pipe in a tree* counts as unreadable, here and on the storage host, so `move`, `archive` and
  the other verbs that compare content refuse the tree. They waited for ever.
- *Listing a snapshot* goes on when restic writes many warnings. Both programs waited for each other.
- *`placement validate`* and the rule for old containers fail when Docker is installed and does not
  answer. This was reported as "no containers", so no database looked at risk.
- *A snapshot verb that runs into its time limit* (create, copy, verify, prune) records a failure in
  the status file. The status of the last good run stayed.
- *Saving a file in the browser* keeps its permissions. The file became readable for its owner only,
  and a script lost its executable bit.
- *`move`* carries hard links, extended attributes and ACLs to the new place. They were lost without a
  word. A target that cannot hold them (NFS, exFAT) stops the move with that reason, and the original
  stays.
- *`purge`* also sees a bind mount of the folder when the file system itself is mounted from a subfolder.
- *`restore`* brings back the folder it was asked for. `a--b` and `a/b` shared one record, and the record
  of the first was lost. A second archive of one path keeps the record of the first beside its own.

### Changed

- All tests of a release run on GitHub's machines, with the same programs as before (rsync, fd,
  fclones, uv, npm, apptainer, a headless browser). The package is still built on our own machines,
  and only after every test passed.

## [0.17.1] - 2026-12-25

### Added

- *`snapshot prune --max-age-days N`* removes snapshots older than N days, whatever the counts
  keep: the counts go by the snapshots that exist and promise no age. It is refused when the newest
  snapshot itself is that old (the backups stopped).
- *`snapshot prune --group-by host`* counts all snapshots of a host together. By default restic also
  separates them by the list of folders, so after a folder was added the last snapshots of the old
  list stayed for ever.
- *`examples/systemd/`* holds the units and settings of the snapshot service.

## [0.17.0] - 2026-12-24

**`sweep` and `reclaim` could lose data, up to and including 0.16.0. Please update.**

- *`sweep --apply`* deleted a folder after packing it into a tar that left out links to
  folders, empty folders and sockets, and the permissions and times of folders. A file
  added or changed while the tar was written was lost as well. Tars made earlier cannot be
  completed from what they hold.
- *`reclaim` to another filesystem* (`--archive-root` on another disk) deleted the
  original without comparing the content of the copy. From 0.7.2 on it compared the number of
  entries and the total size; before that, nothing. `reclaim-restore` back across
  filesystems compared nothing. A copy damaged on the way was therefore not noticed.
- *`reclaim` of two files with the same name in one run* and one `--archive-root`: the
  second replaced the first in the archive, and the first was lost. This happened within
  one filesystem as well.

Any other reclaim within one filesystem, which is the default, is a rename and was not
affected. This update does not check archives made earlier. Where the original still
exists elsewhere, `verify-content SRC DST` compares the two.

### Added

- `cache prune uv|pip|npm|apptainer --reason TEXT [--yes]`: runs the package manager's own
  cache pruning, which knows what is in use, and records the size and the free space
  before and after. A maintenance rule `cache-prune` does the same on a schedule or
  from `alarm --maintain`. It is off: the built-in policy holds it only as a commented
  example, for the owner of the machine to enable (#193).

- Add read-only parent/top-level folder grouping for duplicate reports in Python,
  CLI and the scoped GUI, with cooperative metadata deadlines and logical paths.

### Fixed

- `sweep --apply` packs everything in the folder: files, hard links, links (never
  followed), empty folders, and the mode, owner and time of each entry. It then reads the
  tar back, compares it with the folder by SHA-256, and deletes the folder only when both
  are equal and nothing changed meanwhile. Otherwise it keeps the folder, removes the tar
  and says why in one sentence. A socket, a device or an unreadable file refuses the
  sweep. Extended attributes and ACLs are not kept.

- `stream_sweep_to_remote(remove_source=True)` keeps the folder when anything in it changed
  since the transfer began, and refuses a folder holding a socket or device, which `tar`
  skips without an error.

- `apply_archive(exclude=..., retire_source=False)` refuses to delete a source holding
  entries that `exclude` kept out of the copy. The command line always keeps the original
  for seven days and was not affected.

- `images prune` refuses a file that was written again, or that a link in the folder
  points to, since the plan was made.

- `worktree reclaim` compares each rescued file with its copy before the worktree goes.

- `reclaim` to another filesystem removes the source only after the content of every
  entry matches by SHA-256 on both sides. It compared the number of entries and bytes,
  so a copy of the right size with wrong bytes was enough to delete the original. The
  copy is flushed first, appears under its final name only when it is complete, and
  the source must not have changed meanwhile. `reclaim-restore` does the same (#180).

- `reclaim` to a filesystem without modes, links or exact times (exFAT) moves the data
  and records in the manifest what the filesystem does not hold; `reclaim-restore`
  puts it back and reports what it was not allowed to set (#180).

- `reclaim` refuses, before it moves anything: two sources with one destination, an
  occupied destination, nested sources, a source holding another mounted filesystem
  or its own run records, and a reused run ID.

- Reject duplicate-engine inspection warnings even with a zero exit code; retain
  explicit errors rather than presenting unreadable trees as clean reports.

- Strengthen native iframe touch, unavailable-engine and project-refusal tests
  while preserving geometry, authorization, test limits and all existing cases.

- Refuse incomplete or malformed duplicate-engine report structures instead
  of reporting a clean scan when the required groups/files arrays are absent.

- Report duplicate-engine, malformed JSON and disappearing-file inspection
  failures as readable CLI stderr errors, preserving nonzero exit and empty
  stdout rather than presenting partial results as a successful scan.

- Preflight all reclaim-restore entries before moving any, including missing
  archives and colliding/occupied destinations; publish same-filesystem
  restores with an atomic no-overwrite rename.

- Refuse reclaim run IDs that escape archive/manifest roots, including legacy
  caller-created plans; refuse restore when a manifest records another run ID.

- Refuse ambiguous relative remote archive/backup paths before transport or
  verification; require an explicit absolute path or `~/path`.

- Render the Usage parent without duplicating the folder scan performed by
  its separately loaded sunburst; show deferred details instead of a premature
  zero-byte total. Preserve chart scope checks and existing scan deadlines.

- Preserve files and symlinks named by a directory-only backup exclude;
  count and content baselines now distinguish real directories as rsync does.

## [0.16.0] - 2026-12-24

### Added

- `alarm --mail-from critical`: a warning stays in the output and is not sent. A critical
  level is sent, and so is its recovery. The default is `warn`, as before.

### Changed

- A failed maintenance job is a warning. It becomes critical when it has failed without a
  success in between for twice `--job-max-age-hours` (52 h by default). It was critical at
  once and was mailed like a full disk. Failed backups stay critical at once.

## [0.15.2] - 2026-12-24

### Fixed

- **A folder that a process uses only by name counts as in use.** A service started with
  `PYTHONPATH=<worktree>/src` keeps no open file and no working directory there, so
  `worktree reclaim` removed a worktree from under two running services. The holder check
  of every deleting command now also reads the search-path variables (`PYTHONPATH`,
  `PATH`, `VIRTUAL_ENV`, `NODE_PATH`, ...) and the start arguments of each process. Only
  the variable's name and the matching folder are reported, no other content of the
  environment.

## [0.15.1] - 2026-12-24

### Added

- Policy rule `worktree-reclaim` takes a `protect` list: whole repositories or single
  worktrees that a clean-up never touches, patterns allowed.

### Changed

- An unknown key in a policy rule is an error. It was ignored in silence, so a rule
  could look as if it protected something and did not.

## [0.15.0] - 2026-12-24

### Added

- **A clean-up timer without a GitHub sign-in no longer refuses every repository.**
  `worktree reclaim` stores which branches have an open PR whenever it can ask GitHub;
  a run that cannot ask uses that answer up to `--pr-state-max-age` (default 1 day,
  policy key `pr_state_max_age`, 0: never). `worktree store-pr-states REPO...` only
  stores the answers. Merged PRs are never taken from a stored answer.

## [0.14.1] - 2026-12-24

### Fixed

- The alarm for a failed `maintenance run` names the rule and its reason instead of
  "exit 23". When a worktree clean-up is refused for every repository, it also says how
  many worktrees were not checked and how much space they take.

## [0.14.0] - 2026-12-24

### Added

- **`snapshot validate-files DIR --out LIST`** reads every file of a directory back
  from the snapshot, compares its sha256 with the file on disk, and writes one line
  per file with `verified` true or false. It is meant for the moment before originals
  are deleted: `create` compares counts and `restore-test` proves a sample.

### Fixed

- The fd/fclones test suite can no longer be skipped silently, in CI or before a
  release: the pinned shared workflow now always runs it.

## [0.13.3] - 2026-12-23

### Fixed

- **`runners prune` also removes the `.venv` a finished CI job left behind** in a
  checkout that is still recent, once it is untouched for `--env-idle-minutes`
  (60). A pool that tests every package daily has no stale checkout, but each
  keeps an environment of up to 7 GB; on one host 133 GB of them filled the disk.

## [0.13.2] - 2026-12-23

### Fixed

- **`maintenance run`: a refused Docker cleanup is a failed rule.** It was
  counted as "ok", so a timer that had no access to Docker removed nothing for
  five days without a word. The rule now fails with the reason, and
  `alarm --job-status` raises it.
- **`docker reclaim` asks again when a container deletes a file meanwhile.**
  `docker system df` fails when a file vanishes while it measures a running
  container, so on a busy host the cleanup was often refused.
- **`stale-containers` keeps a database that is in use, and named volumes.** A
  container with a connected client is kept, also when the client comes over a
  Docker network; when the connections cannot be read, the container is kept.
  Only its unnamed volumes are removed with it. New option `exclude`.

## [0.13.1] - 2026-12-23

### Fixed

- **`runners prune` cleans a runner that is running a job.** It skipped such a
  runner whole, so a pool that was always busy was never cleaned: on one host
  hourly runs removed almost nothing for a day, on a disk 97% full with 129 GB
  in checkouts last used one to three days before. Now only checkouts that are recent or in use are
  kept. Each one is measured again just before it is removed, so a job that
  starts meanwhile keeps its checkout. In the run log, `skipped_busy` is now
  `busy_runners`.

## [0.13.0] - 2026-12-23

- **`maintenance run`: a worktree reclaim that refused every repository is a
  failed rule.** Under a timer without a GitHub login, `gh` could not tell the
  PR state, so all repositories were refused on every run; the rule removed
  nothing and still reported "ok" while the disk filled. It now fails with the
  reason, so `alarm --job-status` raises it. A run where only some repositories
  are refused stays "ok".
- **`worktree reclaim`: `git gc` no longer makes every worktree look active.**
  Idle time was read from the modification time of each worktree's reflog file,
  which `git gc` rewrites. In a busy repository no worktree was ever idle for a
  day. The time of the newest entry inside the reflog is used instead.
- **`worktree reclaim`: the open-PR check asks about the right repository.**
  Where `gh` is a bash wrapper and `BASH_ENV` names a file that changes the
  directory, `gh` answered for another repository, so a worktree with an open
  PR could pass the check. `gh` now runs without the variables that redirect it.
- **`worktree reclaim` keeps a worktree that holds ignored data (behaviour change).**
  Ignored files outside the rescue list were listed and then deleted, also by the
  hourly `maintenance run`; a release archive that git ignores could be the only
  copy. Such a worktree is now refused unless every such file is a cache
  (`__pycache__`, `.venv`, `node_modules`, ...). `--rescue` copies the files out;
  `--allow-lost` discards them. The scheduled rule never passes `--allow-lost`.

## [0.12.0] - 2026-12-17

- **New `maintenance run`: storage that remediates, not only alarms.** Disks filled
  over and over while scitex-storage only alarmed. `maintenance run` reads a per-host
  policy (`~/.scitex/scitex-storage/policy.<host>.yaml`, else `policy.yaml`,
  else a built-in default shown by `--print-default-policy`) and runs the
  rules due at the measured level (ok / warn at 15% free / critical at 5%):
  `expire` (cache, TMPDIR and scratchpad units idle for N days, deleted via
  `purge`), `worktree-reclaim`, `docker-reclaim`, `images-prune` and
  `runners-prune`. It never touches `~/proj` research trees, git repositories,
  live database directories (`PG_VERSION`) or key material. Each rule is a
  step of the `maintain` job for `alarm --job-status`. It is dry-run by
  default and `--yes` applies.
- **`stale-containers` rule** (in the default policy for `*-test-pg-*` names)
  removes a test-database container, together with its volumes, after
  writing an audit record (`runtime/container-reclaim-logs/`). It acts only
  when the container was created more than 7 days ago, was not started in
  the last 24 h, and no live process references its published port.
  `placement validate` also flags running database containers that use
  `--rm`, tmpfs or no named volume, because a daemon restart deleted one
  that was still in use on 2026-12-17.
- **`alarm --maintain [--maintain-kinds ...]`** runs the policy as soon as a
  disk reaches warn or critical.
- **New `placement validate`** flags caches, `$TMPDIR`, agent scratchpads,
  venvs, the Docker data-root, the containerd root and runner work trees
  that sit on `/` while `/scratch` exists, each over 1 GiB. It also lists
  large home leftovers (`*.pre-*`, `*.bak`, `*-old`) for human review.
  Exit 24 when anything is misplaced.
- **Fix (P1): `worktree reclaim` and `purge` could treat a live
  containerised agent's directory as unused.** The holder scan compared
  `/proc/<pid>/cwd` as a path, and a process in another mount namespace
  reports a path such as `/work/repo` that never matches the host path. Two
  live agent worktrees were removed on 2026-12-06. A process's cwd and root
  are now also compared by (device, inode) up their ancestor chain.
- **`timers install` runs every job through `job run`**, so each timer's
  outcome is recorded for the alarm. New jobs: `maintenance`, `placement-validate`.
- **`tier --retention-days N`.** A tiered original stays staged in
  `.stx-restorable/` on the SAME filesystem until its retention expires, so
  with the fixed 7-day window tiering a full volume freed nothing for a week
  (found 2026-12-02 dog-fooding on a /scratch at 96%). The window is now an
  option (default 7, minimum 0). Deletion still requires
  `sweep-restorable --verify-remote`, which re-hashes the remote copy first.
- **New `runners prune` verb.** Self-hosted CI runners keep every checkout
  under `_work/<repo>` forever. A host that joined the CI pool on 2026-12-02
  went from 101 GiB to 55 GiB free in an hour, and in total ~1.3 TB of stale
  checkouts were found across two hosts. The verb skips any runner that is
  busy (a Runner.Worker process, or any holder under `_work`). For idle
  runners it deletes `_work/<repo>` dirs untouched for `--idle-days`, through
  `purge`, so each deletion is re-checked and audited first.
- **New `timers install|list|remove`.** Renders and enables systemd timers for
  scitex-storage jobs from the CLI, instead of hand-copying
  `examples/systemd` units, which left hosts drifting and new hosts
  uncovered. Units are marked, and an unmarked unit is never overwritten.

## [0.11.1] - 2026-12-17

- **Fix: `sweep-restorable --max-bytes` rejected size suffixes.** `tier`
  accepted `2TiB` while `sweep-restorable` accepted only plain integers, so
  the nightly tier unit's sweep step failed with "not a valid integer range"
  on scitex-nas-03 for 20 nights in a row and expired staging was never freed.
  Both verbs now share one size type (`500M`, `1.5G`, `4TiB`, plain bytes).
- **`sweep-restorable --yes` exits 22 when a deletion errors**, so a timer can
  tell a failed pass from a clean one (it used to exit 0 regardless).
- **New `job run`: a scheduled step that fails now pages.** `scitex-storage job
  run --job NAME --step STEP -- VERB ARGS...` runs the verb in-process and
  records its outcome -- usage errors included, which a verb cannot report
  about itself -- in `~/.scitex/scitex-storage/runtime/jobs/NAME.json`,
  passing the verb's exit code through.
- **`alarm --job-status FILE`** judges that file as `--snapshot-status` judges a
  backup: a failed step is CRITICAL, no run within `--job-max-age-hours`
  (default 26) is WARN and twice that CRITICAL, a missing file is WARN. The
  example tier unit now wraps both steps in `job run`.

## [0.11.0] - 2026-12-14

- **Fix: `purge` of a regular file failed and removed nothing.** `apply_purge`
  called `shutil.rmtree`, which raises `NotADirectoryError` on a file; the
  audit went `deleting` -> `failed`. A regular file is now unlinked under the
  same guards (confirm path, symlink refusal, holders, mounts, protected
  paths), and the audit records `type` (`file`/`directory`), `size` and
  `inode`. Devices, sockets and fifos are refused. New opt-in
  `--with-sidecars` (`with_sidecars=True`) also removes an SQLite database's
  `<db>-wal` and `<db>-shm` when they are regular files nobody holds; by
  default only the named file is removed.
- **New `release swap` / `release rollback` / `release list`: audited switch
  of a dataset's served release.** A dataset refreshed monthly or quarterly
  (e.g. a local OpenAlex database) is built beside the release it replaces;
  switching the "current" pointer is the step that changes what every consumer
  reads, and it had no record.
  - `release swap --dataset D --link CURRENT --to NEW [--from OLD]` flips the
    symlink atomically (temporary symlink renamed over it, directory fsynced,
    result verified); a relative link stays relative. `--keep-previous` also
    points `<link>.previous` at the outgoing release. Nothing is deleted.
  - `--record-only` records a switch performed elsewhere (PostgreSQL schema or
    database rename); FROM and TO are names.
  - Refuses (exit 18) a missing or empty target, a target already current, a
    target resolving outside the allowed `--root`s (default: the link's
    directory), a link that moved since `--from`, a link that is not a
    symlink, and top-level/home link paths.
  - Dry-run by default and writes nothing; `--yes` re-plans and writes an
    fsynced record to `runtime/release-logs/` (schema
    `scitex-storage.release-log/v1`) before the flip: who, host, when, both
    sides with entries, bytes and a stat-only listing fingerprint, the reason,
    and the rollback command. Refusals under `--yes` are recorded too.
  - `release rollback` swaps back to the release before the newest applied
    change; `release list` shows the records. Python API:
    `plan_release_swap`, `plan_release_rollback`, `apply_release_swap`,
    `list_releases`, `ReleaseSwapPlan`, `ReleaseRefusedError`.

## [0.10.0] - 2026-12-13

- **New `docker reclaim` verb: audited reclaim of disposable Docker state.**
  CI jobs and test fixtures leave build cache, dangling images and anonymous
  volumes behind (measured 2026-12-13 on one host: 50 GB build cache, 5
  dangling images of ~3.9 GB, 59 anonymous dangling volumes of ~5 GB).
  `purge` cannot touch them because the daemon owns their metadata.
  - Build cache: idle records last used at least `--older-than-hours` ago
    (default 24), pruned by the daemon with `docker builder prune --filter
    until=`. Records shared with image layers are counted but not estimated.
  - Images: dangling, that old, and referenced by no container in any state;
    `docker image rm` without `--force`.
  - Volumes: dangling, labelled `com.docker.volume.anonymous`, that old;
    `docker volume rm`. Named volumes are listed, never removed.
  - Dry-run by default; `--yes` re-plans, removes only objects present in
    both plans, writes an fsynced audit record to `runtime/docker-reclaim-logs/`
    before the first removal, and records free space before and after, per
    kind, on every filesystem holding Docker data: the Docker root and, when
    the daemon uses the containerd image store, `/var/lib/containerd` (where
    images and build cache then live; on the measured host that is the root
    filesystem while the Docker root is on `/scratch`). Exit 18 = refused, 19 = partial. `--kind` restricts
    the run. Supersedes the unmerged `docker-volumes prune` proposal (#194).

## [0.9.0] - 2026-12-06

- **Fix: `snapshot create` stored no files from an overlayfs source and
  reported success.** restic's `--one-file-system` compares each entry's
  `st_dev` with the source root's. On overlayfs whose layers sit on different
  filesystems (`xino` off), directories report the overlay's `st_dev` and
  regular files the layer's, so restic skipped every file silently and exited
  0. Measured on a host whose root is overlayfs: a snapshot of
  `/opt/scitex/data/users` held 31,266 directories and 0 of 133,988 files.
  - Scoping now comes from `/proc/self/mountinfo`: every mount point strictly
    below a source is passed to restic as an explicit `--exclude`, always.
  - `--one-file-system` is kept as a second guard unless a source is stacked
    (an entry outside those mounts has another `st_dev` than the source root).
    The flag is per restic run, so a stacked source turns it off for that run;
    the mount excludes still bound every source. The plan reports
    `stacked_sources` and `mount_excludes`.
  - The live file count (`count_tree`, the plan's empty/shrunken checks) uses
    the same scoping and counts regular files only, as restic's `type: file`.
  - Nested sources (one inside another) are refused.
- **`create` fails loudly when a snapshot lacks files.**
  - Exit 43 and a failed `create` stage when restic exits 3 **or** reports any
    `error` line (unreadable or skipped item), even with exit 0; the first
    items are kept in the status file (`errors`).
  - New coverage check after every backup: the written snapshot is listed
    with `restic --no-lock ls --json --long --recursive ID` (unfiltered; no
    restore) and its regular files and bytes per source are compared with a
    live stat-only count taken before and after the run. A shortfall beyond
    `max(--coverage-tolerance x live, 10 files / 64 MiB)` (default tolerance
    0.005) exits **44**, records a failed `create` stage (so the alarm goes
    CRITICAL) and does not advance `last_success_at`. Per-source numbers are
    stored under `stages.create.coverage`; `snapshot status` prints the last
    `create` verdict.
- **New verb `snapshot count [PATH...] [--snapshot ID] [--compare-live]`.**
  Answers "does this snapshot contain X" with files, bytes and directories
  per path from `restic ls`, without a restore. `--compare-live` judges each
  path against the live tree as `create` does. Reading verb: works with
  `--no-lock`. Exit 44 when a path is absent or short.
- Python API: `walk_source`, `SourceCount`, `snapshot_counts`,
  `coverage_report`, `CoverageError`, `DEFAULT_COVERAGE_TOLERANCE`.
- Tests mount real tmpfs and a split-layer overlayfs (root or `sudo -n`); the
  CI snapshot job sets `SCITEX_STORAGE_TESTS_REQUIRE_MOUNTS=1`.

## [0.8.2] - 2026-12-05

- **New `snapshot --no-lock`: read a repository without restic's lock
  files.** Verifying an offsite copy with least privilege means a key that
  can only read (read-only sftp, `sftp-server -R`), and restic's restore and
  check refuse such a repository because they write a lock file. `--no-lock`
  is a group option for the reading verbs (`restore-test`, `restore`,
  `validate`, `status`); `init`, `create`, `copy` and `prune` refuse it.
  - `Repo(no_lock=True)` in the Python API; one helper, `restic_command`,
    now builds every restic argv (it adds restic's `--no-lock` and drops the
    `--retry-lock` pair, which restic refuses alongside it).

## [0.8.1] - 2026-12-04

- **Fix: a `unit` failure in the snapshot status file stayed for ever.**
  Only `mark-failed` (systemd `OnFailure=`) wrote the `unit` stage, so a later
  good run left `unit: ok:false` and `last_error` pointing at an old failure.
  The alarm hid it by comparing times, which also let a manual `create` hide
  a broken timer.
  - New verb `snapshot mark-succeeded --detail TEXT [--stage unit]`, meant
    as the unit's last `ExecStart=`; every finished run now leaves a truthful
    `unit` verdict.
  - Every stage verdict records `via`: `systemd` (systemd's `INVOCATION_ID`
    is set) or `cli` (a run by hand).
  - Alarm: a `unit` failure is cleared by `mark-succeeded` or a later
    successful `create` run by systemd; a manual `create` no longer clears it
    (the reason says so). Verdicts without `via` (older files) count as
    scheduled, as before.

## [0.8.0] - 2026-12-04

- **New verb `worktree reclaim [REPO ...]`: remove finished linked git
  worktrees, gated, rescued and audited.** On 2026-12-04 a cleanup of agent
  worktrees on a compute host freed 43 GB through an ad-hoc script, because
  no verb covered it. Dry-run by default; `--yes` acts; `--json`.
  - Candidates: linked worktrees under `--under` (default
    `<repo>/.worktrees/`) matching `--match`; never the main worktree or the
    one holding the cwd; `--protect`/`--protect-file`/config `protect:` keep a
    worktree and everything nested in it.
  - Gates, all required and re-checked right before each removal: clean
    status; no commit outside `--remote` (or the branch's PR is merged); no
    process using it (the `purge` holder scan); no open PR (unknown PR state
    refuses the repo unless `--no-pr-check`); idle for `--min-idle` (default
    2h, measured from the last commit and the gitdir `logs/HEAD`/`HEAD`, never
    the index, which `git status` rewrites); not locked; no nested worktree or
    repository. Nested worktrees go first, so an emptied parent follows in the
    same run.
  - Ignored files, which `git worktree remove` deletes silently, are listed;
    those matching `--rescue` (default `GITIGNORED/**`, or config `rescue:`)
    are copied into the audit dir first, symlinks as symlinks. The rest are
    reported as lost.
  - `git worktree remove` without `--force`, then `git worktree prune`;
    branches are never deleted. Audit under
    `runtime/worktree-reclaim-logs/<run>/`: fsynced `records.jsonl` (intent
    before acting, then outcome), `run.json` with df before/after, `rescued/`.
  - Python API: `plan_worktree_reclaim`, `apply_worktree_reclaim`,
    `WorktreeReclaimOptions`; PR state can be supplied with `pr_lookup`.

## [0.7.4] - 2026-12-04

- **`snapshot restore-test` fails loudly instead of hanging.** On
  2026-12-04 a prod `restic restore` of one directory sat for 3 h with every
  thread waiting, so the test never reported and the alarm stayed quiet.
  Restores now run under a watchdog: under 1 MiB read+written within
  `--stall-minutes` (default 10), or past the wall-clock timeout (default
  4 h, or `--timeout`), kills restic and records the restore test as FAILED
  with the reason, which `alarm --snapshot-status` turns into CRITICAL.
  Each sampled-file `restic dump` is bounded at 900 s.

## [0.7.3] - 2026-12-04

- **`snapshot restore-test` runs in bounded memory and minutes on large
  repositories.** On a prod repository with 983,709 files it held 8.6 GB
  (every node of `restic ls` in a list) and restored a random sample through
  one long `--include-file` for over an hour. Now:
  - one streaming pass keeps a reservoir sample and per-tenant file counts;
  - the tenant restored whole is picked among tenants with at most
    `max_tenant_files` files (default 20,000), and is listed alone;
  - sampled files are fetched one by one with `restic dump`.

## [0.7.2] - 2026-12-04

- **`reclaim` keeps sparse files sparse across filesystems.** The
  cross-filesystem branch used `shutil.move`, which copies byte by byte, so
  sparse files landed fully allocated. On 2026-12-04 a reclaim from
  scitex-compute-04 `/` to `/scratch` freed 31 GiB on `/` but wrote
  610 GiB to `/scratch` (64 GiB sparse capacity fixtures) and filled it to
  100%. Now it copies with `cp -a --sparse=always`, checks that the copy has
  the same entry count and apparent bytes as the source, and only then removes
  the source.
- **`reclaim` refuses the whole run up front** when the destination cannot
  hold every cross-filesystem entry at its apparent size. Previously only one
  entry at a time was checked, so a run could fill a disk one admissible entry
  at a time.
- **The reclaim manifest is written after every move**, so a run that stops
  partway can still be undone with `reclaim-restore`. Before, a stopped run
  left archived trees with no record.

## [0.7.1] - 2026-12-04

- **`alarm --flag-percent`** sets the percent-used WARN line (default 85,
  space and inodes). The GiB floors still decide on volumes of 1 TiB or more.
- First published release of the `snapshot` verbs. **0.7.0 was tagged but not
  published** (no PyPI upload, no GitHub release; the tag stays as it is). Its release integration job failed because a repeat-suppression
  test inherited the runner's own `/` usage (86%, over the 85% rule), so an
  "ok" run read as WARN. The test now pins `--flag-percent 100` for its OK
  runs.

## [0.7.0] - 2026-12-04

- **New `snapshot` verb group: generational, encrypted, incremental backups
  (restic).** `snapshot init|create|copy|prune|validate|restore-test|restore|
  status|mark-failed`. Writes (and the restore test) preview by default (`--yes` applies,
  `--dry-run` wins). `create` refuses before any byte moves when a source is
  missing or empty, holds fewer files than `--min-file-ratio` (0.5) of the
  previous snapshot, or the repository is not on `--require-mount`. `prune`
  plans with `forget --dry-run` and refuses removing the newest snapshot or
  keeping fewer than `--min-keep`. `restore-test` restores a random tenant
  directory plus a sample, compares sha256 with unchanged live files and runs
  `git fsck` on restored repositories, then removes only its own marked scratch
  directory. `restore` never writes into a non-empty target. The password is
  only ever a file (`RESTIC_PASSWORD_FILE`). Each stage records a verdict in a
  world-readable status file. Exit codes 40-43.
- **`alarm --snapshot-status FILE`** (repeatable) judges that status file as a
  dead-man's switch: missing or never-succeeded is CRITICAL, no successful
  snapshot within `--snapshot-max-age-hours` (26) is WARN and twice that
  CRITICAL, any failed stage is CRITICAL, a stale second copy or restore test
  (`--restore-test-max-age-days`, 8) is WARN. Rows reuse the per-filesystem
  memory, repeat window and recovery mail.

## [0.6.21] - 2026-11-27

- **New `tier` verb: keep a hot volume below a fill level.** `scitex-storage
  tier ROOT --to HOST` selects regular files and whole directory subtrees
  whose newest atime and mtime are older than `--cold-after-days` and that
  are at least `--min-size`. Coldest go first, then largest. It stops once
  `--target-used-percent` is projected and honours `--max-bytes` and
  `--max-items`. The walk never crosses filesystems or follows symlinks. It
  skips restorable staging, pointers, `--exclude` matches, hard-linked files
  and anything held open or mounted on. Dry-run by default. With `--yes` each
  unit is re-checked and then moved by `apply_archive`, which verifies
  content and stages the original for 7 days. Only after that does tier
  write a pointer `<path>.stx-tiered.json` (schema
  `scitex-storage/tier-pointer/v1`). A run log in `runtime/tier-logs/` is
  written before the first move and after every unit. Exit 21 means a unit
  failed; it keeps its source and gets no pointer. Python API:
  `plan_tier` / `apply_tier` / `restore_tiered` in `_transfer._tier`.
- **`restore` works on tiered paths.** When a pointer exists, `restore PATH
  --yes` refuses an occupied path and pulls the data back. It requires the
  restored content to reproduce the manifest digest (`apply_restore(...,
  verify_content=True)`, new `RestoreNotVerifiedError`), and only then
  removes the pointer or, with `--delete-remote`, the remote copy.
- **Single-file archives.** `plan_archive(..., allow_file=True)` archives one
  regular file as the only entry of the remote directory `remote_path`. The
  manifest records `source_kind: file`, and `content_digest` is the file's
  sha256. Scrub, restore and retention staging understand it. The `archive`
  CLI stays directory-only.
- **`sweep-restorable --verify-remote`.** It supplies a bounded remote target
  verifier. The verifier re-hashes the remote copy over ssh within the
  remaining `--max-seconds`, and expired originals of verified archive and
  tier moves are deleted only when the digest still matches. Before this,
  the CLI had no remote verifier, so those originals were deferred forever
  and the space was never returned.
- **Daily timer example.** `examples/systemd/scitex-storage-tier.{service,timer}`
  and `tier.env.example` first sweep verified expired staging and then tier.
  They run with `Nice=10` and the idle I/O class, and read their arguments
  from `~/.scitex/scitex-storage/tier.env`.
- **README CLI flag reference moved to `docs/cli.md`.** The README keeps a
  one-line usage per verb and links there.

## [0.6.20] - 2026-11-27

- **Fixed a racy transfer-audit test that stopped the v0.6.19 release.** The
  two `_transfer/test__audit.py` tests wrote their records to the runner's
  real `~/.scitex` transfer-logs and each read back every record there. Under
  xdist, one test's reader unlinked a file that the other had just listed,
  which raised FileNotFoundError on py3.11. Each test now gets its own HOME, so
  no state is shared and nothing is written into the real home directory.

## [0.6.19] - 2026-11-27

- **Release pipeline: the release gate runs the same suites as `ci.yml`.**
  The v0.6.18 tag passed the new apptainer pin set, and then failed in every
  test leg. The reused `ci-cpu.sif` has no rsync or fclones, so the backup,
  move, archive-integrity, versions and duplicate-scan tests failed there. The
  same commit was green in `ci.yml`. The release workflow now calls the org
  `pytest-matrix` and the pinned `fd-fclones-integration` workflows, which
  `ci.yml` already uses, on the tagged commit. Build and publish still run in
  the SIF and still re-verify the tagged source. The SIF-only
  `.github/ci/run-in-sif.sh` is removed. 0.6.19 ships the 0.6.17 content
  unchanged otherwise.

## [0.6.18] - 2026-11-27

- **Release pipeline: accept a set of qualified apptainer pins.** The v0.6.17
  tag never reached PyPI: every test leg failed at "Apptainer entrypoint bytes
  differ from the qualified release pin". The runner pool's distro apptainer is
  not upgraded in lockstep (compute-01/02 run 1.5.5, compute-03 runs 1.5.3), so
  one pin could match only some runners. `SCITEX_CI_APPTAINER_SHA256` may now be
  a whitespace-separated set of exact SHA256 pins. A mismatch reports the
  observed digest. 0.6.18 ships the 0.6.17 content unchanged otherwise.

## [0.6.17] - 2026-11-27

- **BREAKING: the `alarm` email rail mails the ops inbox, not the operator.**
  Operator policy (2026-11-27): system alarms go From `no-reply@scitex.ai` To
  `dev@scitex.ai`. The rail used to run the operator's personal notification
  helper (`send.sh`), whose sender `agent@` and recipient `ywatanabe@` are
  fixed, so every storage alarm landed in a personal inbox. It now sends by
  direct SMTP as a scitex-notification profile (`--email-profile` /
  `$SCITEX_STORAGE_ALARM_EMAIL_PROFILE`, default `ops`), configured on the host
  through `SCITEX_NOTIFICATION_PROFILE_OPS_*`. An unconfigured profile fails the
  rail by name and never reroutes. `--email-command`,
  `$SCITEX_STORAGE_ALARM_EMAIL_COMMAND`, `email_command_notifier`,
  `DEFAULT_EMAIL_COMMAND` and `EMAIL_COMMAND_ENV` are removed; use
  `email_notifier` / `DEFAULT_EMAIL_PROFILE` / `EMAIL_PROFILE_ENV`. A
  re-delivery of the same alarm text within 24 h is not mailed twice. The
  subject names the host. `--check-notify` reports From/To/server and whether a
  password is present, never the password itself.
  The SMTP password stays encrypted at rest: with
  `$SCITEX_STORAGE_ALARM_EMAIL_PASSWORD_GPG` (and optionally
  `$SCITEX_STORAGE_ALARM_EMAIL_GNUPGHOME`) the rail runs `gpg --batch
  --decrypt` at send time into memory only. A key that is missing or needs a
  passphrase fails the rail by name. No plaintext copy is ever written.

- **`alarm` suppresses repeats per filesystem.** The state file now keeps,
  per filesystem, the level last mailed and when it was mailed. The same level
  is mailed at most once per `--repeat-hours` (default 6) for one filesystem,
  so a volume flapping around a floor no longer mails on every gather.
  WARN -> CRITICAL is never held back by a recent WARN mail. ok is mailed only
  as a recovery from an announced WARN/CRITICAL, never ok -> ok or
  unknown -> ok. A second filesystem going WARN while another stays WARN, and
  one filesystem recovering while another stays WARN, are now mailed; the
  fleet-level rule could not see either. A refused push is no longer recorded
  as told, so the next gather retries it. JSON output gains `changes` and
  `suppressed`. A state file written by an older version has no per-filesystem
  memory, so a filesystem that is alarming at upgrade time is announced once.

- **New `purge` verb: audited deletion of a tree that needs no copy.** Every
  deleting verb either proves a copy first (`retire`) or stages the original
  for seven days (`move`, `sweep-restorable`), so a leftover from a finished
  migration (a superseded containerd root, a stale cache) had no audited way
  out and fell back to raw `rm -rf`. `scitex-storage purge PATH --confirm PATH
  --reason TEXT` is dry-run by default. It refuses `/`, top-level paths, mount
  points, symlinks and the home directory; any mount at or under PATH or bind
  mount from inside it (all readable mount namespaces); any process holding
  PATH as cwd, root, exe, open file or mapping; and any process it could not
  inspect. `--yes` plans again, writes an fsynced audit record to
  `~/.scitex/scitex-storage/runtime/purge-logs/` before the first unlink, and
  records free space before and after. Refusals exit 18.

- **New `move` verb: a verified local move with a 7-day rollback copy.** The
  verified-move engine (`_transfer._move`: rsync into a private temporary,
  independent content digests of copy and source, no-replace publish, source
  staged as restorable) was reachable only from the web host. Moving a
  database data directory off a session scratch path had no verb and fell back
  to `cp -a`. `scitex-storage move SRC DST` is dry-run by default; `--yes`
  applies; `--timeout`, `--max-entries` and `--state-dir` expose the engine's
  limits; refusals and failed moves exit 19 with the receipt attached.

- **`alarm` can watch a large mount, and can be delivered when the fleet
  database is the thing that broke (#181).** On 2026-11-25 scitex-nas-03's
  `/volume1` filled and stopped the fleet Postgres; `alarm` could not see that
  mount, its percent rule is permanently WARN on an 11.9 TB volume, and its
  only rail wrote to that same database.
  - `--path P` (repeatable), with a separate state file per path set.
  - `--warn-free-gib` / `--crit-free-gib` (alias `--critical-free-gib`);
    thresholds now flow into the pure `evaluate_row` / `evaluate_snapshot`
    as a `Thresholds` value.
  - Volumes >= 1 TiB (`LARGE_VOLUME_BYTES`) are judged by the absolute
    floors; the 85%-used rule no longer raises WARN on them by itself.
  - Fixed: a local gather never recorded `avail_bytes`, so the absolute floors
    could never fire from `alarm` — they compared against `None`.
  - `--notify cards,email`: ordered rails with a LOUD fallback (`detail`
    starts `FALLBACK via email` and names the failed rail; JSON `rail`,
    `rail_errors`). Each rail is time-bounded so a hung database connect
    cannot hold the alarm. The email rail runs the scoped operator helper and
    never handles a credential. `--check-notify` validates rails without
    sending.
  - `examples/systemd/` timer units and an env example.

- Clear the previous sunburst tooltip when navigating between hierarchy levels.
- Capture the verified root after native navigation in browser regression tests,
  retaining the required screenshot and all boundary assertions.

- Key the legacy GUI command's once-per-shell warning to the actual parent
  process, rather than a stale or caller-supplied `PPID` environment value.

- Render a single-child Usage ring as a complete annulus using two SVG arcs per circle; preserve its empty center, ring bounds, partial sectors and native drill-down.

- Paint the Usage parent disk after colored arcs so near-edge native touch compatibility clicks keep the center target inside sandboxed phone iframes. Radius and ring geometry are unchanged.
- Give manifest inspection a real JSON/human format choice while preserving JSON
  by default; human metadata uses scitex-logging and never claims content checks.
- Name pointer creation `versions create-pointer`, keeping the old spelling as
  an argument-preserving compatibility alias with unchanged confirmation gates.
- Declare actual storage actions alarm/backup/scrub through the existing leaf
  vocabulary SPI, without adding output flags or changing their behavior.

- Regress Usage scope boundaries with registered SDK providers: reject encoded/foreign selectors, ignore free-form root overrides, preserve project narrowing, and avoid descent through escaping directory symlinks. No backend authorization policy changes.

- Make the entire Usage sunburst center disk a parent control, with `..`, mouse/touch and Enter/Space support. Disable it at the loaded scoped root and safely refuse malformed hash restoration without ancestor requests.
- Preserve fresh Move draft edits when calculating examples through native GET
  form association. Calculate works with incomplete Move fields; explicit Plan
  retains required fields and is independent of server-side example errors.
  Apply remains a separate POST form; no controller or persisted state is added.

- Add a separate, editable example cost calculator for logical tiers: explicit
  illustrative size/rates and Decimal day/week/30-day estimates. Seed fixtures
  cite the 2026-11-02 landing-page pricing snapshot; Hot remains nonnumeric until
  entered. Configured rates, availability, scope and storage operations are
  unchanged; no account or rate persistence is added.

## [0.6.16] - 2026-11-02

### Added

- Verified local file/directory moves through `plan_move` / `apply_move`: rsync
  writes a private destination, independent SHA256 checks compare source/copy/
  source, and atomic no-overwrite publication precedes seven-day recoverable
  source retirement. Durable per-user transaction receipts support idempotent
  completed replays and explicit recovery for interrupted transactions.
- Public `restore_staged` with checksum verification and collision refusal;
  locked, crash-recoverable quarantine registration and bounded explicit cleanup.
  Expired move originals require a valid completed receipt and a fresh matching
  destination checksum. Missing, corrupt or unreachable copies retain the
  original. Remote archive cleanup needs a bounded host verifier; manual
  quarantine deletion has a separate explicit opt-in. No sweeper is enabled.
- Logical hot/warm/cool/cold GUI bindings through authorized host volumes,
  configurable currency/rate estimates for day/week/30-day periods, and clear
  unavailable states for missing tiers or unconfigured prices.
- Experimental local `VersionStore` and `versions` CLI: bounded native FastCDC
  (`fastcdc==1.7.0`) chunks, immutable SHA256 objects, streaming manifests,
  measured reuse, verified no-overwrite checkout and ordinary Git pointer files.
  Defaults are 512 KiB minimum, 2 MiB average scale and 8 MiB maximum chunks.
  Sources stay in place. This release provides no remote object transport,
  Git LFS service, automatic Git filters, garbage collection or production-scale
  qualification; cloning a pointer repository does not fetch its payload store.

### Changed

- Storage opens in request-local All Projects without changing the host's saved
  project. Explicit project selection constrains read views. SDK >=0.3.17 owns
  the header/picker; displayed logical home paths do not rebind physical roots.
- Organize tabs are Usage, Move and Duplicates. Remove the obsolete Backup GUI
  while retaining the independent public backup CLI/Python operation.
- Archive source retirement requires independent SHA256 even when rsync's
  checksum flag is disabled; copy-only operation remains available. Moves keep
  originals recoverable for at least seven days rather than deleting them
  immediately after copying.
- Optional keyword-only `find_duplicates(..., timeout_s=...)` bounds the actual
  hashing subprocess and kills/reaps it on timeout. The GUI passes 60 seconds;
  existing CLI/library calls remain unbounded unless explicitly configured.
  Reports state the full group count and label the first-50 display subset.

### Fixed

- Authorize both move endpoints and project writes; refuse registered project
  root relocation, missing storage capabilities and incomplete root catalogs.
  View-only projects return 403; malformed tier configuration returns 503.
- Keep transaction state inside the canonical authenticated user home, reject
  child-symlink escapes and source/destination overlap with the state directory,
  and keep planning/dry runs free of filesystem writes.
- Acknowledge live transfer descendants as well as the group leader before
  reporting cancellation or cleaning private transfer files. Unverifiable
  termination retains the existing `cancelling` recovery state within the
  bounded shutdown budget; recorded phases never imply a worker is live.
- Use shared versioned SDK header assets without a leaf border override. Keep
  the sandboxed, text-safe usage chart responsive with a 480px drawing cap.

## [0.6.15] - 2026-11-01

### Security

- Treat filesystem/volume names as text in sunburst tooltips and breadcrumbs;
  opening the chart directly must not execute HTML from a crafted filename.

### Fixed

- Embed the existing authorized, read-only usage sunburst in the Usage tab;
  retain the full-page link and sandbox its inline JavaScript.
- Prevent a multiline project-scope template comment from appearing on screen.
- Use square storage panels and document the implemented GUI instead of the
  obsolete first-scaffold description.
- Describe retention expiry accurately: the browser does not schedule deletion;
  removal requires an explicitly applied sweeper. Keep notice/form panels square.

## [0.6.14] - 2026-10-25

### Added

- restorable staging is dry-run by default (`sweep_restorable()` removes
  nothing unless asked), matching the CLI and the safety contract.

### Changed

- Per-folder breakdown section removed from the Usage tab: the sunburst
  resolves all of it; the volume picker stays as the sunburst-root picker.
- Apply-form checkboxes use the shared SDK `.stx-checkbox-label` /
  `.stx-checkbox` primitive (were unstyled natives).
- Picker include requires a configured provider URL, not just the tag
  library (the SDK tag fails loud without one).

### Fixed

- Docs drift (quick-start move-vs-backup definition, retire/sweep verbs,
  Python API retire + sweep entries, GUI engine + shared-element notes).

## [0.6.13] - 2026-10-24

### Added

- Interactive usage sunburst (`usage-sunburst/` route): zoomable,
  bookmarkable folder breakdown replacing both static doughnuts; project
  scope shows only the selected project's bytes and hides volume cards.
- Browser move-apply (`move-apply/`): explicit confirm checkbox, optional
  content re-hash, project scope enforces edit rights, transport
  pre-flight, bounded run; result card names the verification.
- Restorable safe move: `apply_archive(retire_source=True)` stages the
  verified source aside (atomic same-filesystem rename) instead of
  deleting; `sweep-restorable` CLI verb deletes expired staging after the
  7-day retention; manifests record `staged_path`; `--retire-source` flag
  on `archive`.
- Duplicates tab as an app: unavailable state shows the would-scan roots
  and what the report holds instead of only a command.

### Changed

- Zero margins on the largest div: app content fills the pane edge to
  edge (live dock clearance kept).
- No-project scope notice names the hub-mounted requirement where no
  header picker exists.
- Archive report names staged restorable sources instead of reading as a
  backup retain or a delete.

### Fixed

- Docs drift (7 fixes, all evidenced by the code): Backup named as the
  4th real organize tab (template header comment, skills 02/06/07);
  README module tree matched to the post-#72 `_transfer`/`_measure`
  layout with the full 20-verb CLI list; package scope docstring names
  `backup` + `scrub`; install skill names `fclones`; CLI `--help`
  header states verified tiering as shipped (not planned).
- Sphinx docs build is zero-warning (was 1 docutils ERROR + 2 warnings);
  quickstart example verified runnable.

## [0.6.12] - 2026-10-20

### Added

- Backup: copy-verified second copies with the source retained
  (`apply_archive(remove_source=False)`, `backup` CLI verb, real Backup
  tab with planner + recorded list).
- Project scope is header-driven (in-tab toggle removed); Move/Backup
  planning double-confines the source.
- Plan-move button adopts the SDK `.stx-button` primitive (theme-paired).

## [0.6.11] - 2026-10-20

### Changed

- Tabs converged on the shared SDK `stx-content-tabs` primitive
  (scitex-sdk>=0.3.9, underline-only selected); leaf variant deleted.

## [0.6.10] - 2026-10-20

### Fixed

- Usage pane side margins 16px → 8px (CCT4926; top 12px, bottom dock+16px
  stay). Shipped live via hub collectstatic the same night.

## [0.6.9] - 2026-10-20

### Added

- Project-scoped disk filter on organize tabs: in-tab `?scope=all|project`
  control (All-projects default); Usage scans the project dir, Duplicates
  narrows roots, Move planning double-confines the source (PR #148).

### Changed

- SDK floor 0.3.8 → 0.3.9 (underline-only tabs; consumed surface unchanged).

## [0.6.8] - 2026-10-20

### Fixed

- Usage pane fills the pane: top padding 20px → 12px, sides 24px → 16px
  (bottom stays dock + 16px) (PR #146).

## [0.6.7] - 2026-10-20

### Fixed

- Usage pane bottom reserve tightened (dock + 32px air → + 16px);
  the 76px dead band is now 60px (PR #144).

## [0.6.6] - 2026-10-20

### Added

- Cold scrub: `scrub_manifest` re-verifies an archived tree against its
  manifest (tally always, per-file re-hash when a `content_digest`
  baseline exists; read-only, exit 0/16/17) plus a `scrub` CLI verb.
  Manifests record `content_digest` when the content gate runs (PR #141).

## [0.6.5] - 2026-10-20

### Added

- Canonical destination-tier facts (`_tiers.py`, one owner for the
  NAS-unit mapping); manifests record `destination_tier` (PR #139).

## [0.6.4] - 2026-10-20

### Added

- Manifest sidecar replica: `apply_archive` ships the manifest next to
  the archived tree (`<remote>.scitex-archive-manifest.json`, outside the
  verified tree) via scp and reads it back byte-for-byte, so the map
  travels with the data. Replica failure is recorded (`sidecar_*`) and
  shouted in the CLI report, never blocks a verified delete (PR #137).

## [0.6.3] - 2026-10-20

### Added

- Battery-included skill docs in canonical
  `src/scitex_storage/_skills/scitex-storage/` (index + numbered leaves),
  shipped in the wheel; new `skills {list,get,install}` CLI group (PR #135).

### Changed

- GUI Move plan display names the delete gate (count-and-size read-back
  by default, `--verify-content` for the independent re-hash) (PR #135).

## [0.6.2] - 2026-10-20

### Changed

- Storage GUI adopts the shared SDK `.stx-layout-fill` utility
  (scitex-sdk>=0.3.8, linked by the leaf itself): organize roots carry the
  shared class and the leaf `.stx-storage` width rule is dropped (PR #133).
- SDK floor raised 0.3.1 -> 0.3.8 (dev + gui extras).
- Battery-included agent skill doc `skills/scitex-storage/SKILL.md`,
  shipped in the wheel (PR #133).

## [0.6.1] - 2026-10-19

### Fixed

- Storage GUI uses the full hub pane width: dropped the 960px cap on
  `.stx-storage` (left ~40% of a 1571px pane as dead gutter; siblings
  Scholar/Writer fill the pane) and laid the per-volume Usage cards out
  in a responsive auto-fit grid (PR #131).
- SDK AppHeader primitive mounted plus authed project picker (Writer
  precedent), replacing the hand-written header (PR #131).
- Guarded the function-local `django.template` import in
  `_project_picker_available` (PS-233; one unguarded site poisoned all
  20 django sites) (PR #131).

## [0.6.0] - 2026-10-18

### Added

- Leaf Django resolves project scope via `scitex_sdk` host capabilities
  only (SDK capability scope resolution, PR #124).
- Fleet views: `fleet-status --gather` wired to the three GUI snapshots
  (PR #127).
- Shared SSoT header row adopted in Storage templates (PR #128).

### Fixed

- Fleet visualizations promo removed from Usage (operator: unneeded)
  (PR #126).
- Release workflow hardening: runs-on fallback, pinned checkout, native
  SIF execution (PR #123).

## [0.5.5] - 2026-10-08

Vendored shell completion as drop-in module (contract v1, PR #119):
stdlib+click only, in-process script generation, atomic+idempotent
drop-in write, never touches rc files.

## [0.5.4] - 2026-10-03

### Fixed

- Preserve staged Python dependencies in real standalone and logging test
  subprocesses so the SIF release suite can exercise their existing assertions.

## [0.5.3] - 2026-10-03

### Fixed

- Make the installed console commands available to SIF release tests by
  adding the install target's `bin` directory to `PATH`.

## [0.5.2] - 2026-10-03

### Fixed

- Require the project's edit permission before file uploads, directory creation,
  deletion and moves. Read and download access retain the existing view policy.
- Return HTTP 507 with the `quota_exceeded` error code when a native filesystem
  operation raises `EDQUOT`, while preserving disk-full and other I/O errors.
- Honor configured logging levels while keeping server diagnostics on stderr
  and the startup banner on stdout.

## [0.4.0] - 2026-08-11

Two new capabilities and one correction, all circling the same question: **what
does a check actually let you conclude?**

### Added

- **`scitex-storage verify-content SOURCE DESTINATION` — compare by sha256 and
  say whether the source may be deleted.** The existing read-back
  (`verify_transfer`) compares an entry COUNT and a byte TOTAL. Both are
  PROXIES, and the module says so about itself — bytes exist to catch *"the
  right number of files, all truncated"*. Count and size cannot see a file of
  exactly the right length whose contents are wrong, a write truncated and then
  padded back to length, bit rot at the destination, or two files whose
  contents were swapped. Every one of those passes the tally and then licenses
  deleting the only remaining copy.
  - **Tally gates progress; content gates deletion.** Both, not either. Hashing
    9.1 TB twice is absurd as a routine progress check, and skipping it before
    an irreversible delete is how data goes missing. Both return the same
    `TransferVerdict`, so `may_remove_source` stays the single decision point
    and no caller learns a new type.
  - **The claim is proved by a test, not by this paragraph.** Two
    deliberately-split tests assert that on a same-length/wrong-bytes pair the
    tally returns `may_remove_source=True` and the content check returns
    `False`. If the first ever fails because the tally also catches it, the
    second has stopped being evidence and the suite says so.
  - Exit codes `0` / `14` / `15`. `1` and `2` stay reserved because they
    already mean generic-failure and usage-error everywhere, so a missing verb
    would impersonate a verdict — which happened for real on 2026-07-28.
    `find-recipe` owns 10/11, `survey` owns 12/13; a test asserts no overlap.
  - **14 and 15 are both refusals and are NOT interchangeable.** 14 is *"I
    looked and it is wrong"*; 15 is *"I could not look"*. Collapsing them would
    report a permission error — a fixable problem — as a corrupt copy.
  - Symlinks digest their TARGET STRING. Following would double-count a file
    already in the tree, could escape it entirely, and would turn a broken
    symlink — legitimate content to migrate — into a read error poisoning the
    verdict for the whole run.
  - The denominator prints on a PASS, not only on a failure: `"verified"` alone
    cannot tell a reader whether 200,000 entries were compared or none.
  - It NEVER deletes anything. Deletion is a separate run, started by a human
    who has read the numbers.

- **`scitex-storage alarm` — a storage alarm that PUSHES, because a dashboard
  is for a reader who is already looking.** On 2026-08-09 `scitex-compute-04`
  reached **364 MB free on a 393 GB volume** and nothing reported it. It
  surfaced only because a routine `head` inside an unrelated five-minute cron
  on another agent happened to write and died with `ENOSPC` — the detection
  mechanism was *"an agent happens to run a command that writes"*. The next
  occurrence corrupts a database mid-transaction rather than killing a text
  filter, and that host carries the fleet's agent state DB.
  - **The measurement layer already existed and needed nothing.** `_observe`
    gathers the fleet, `HostStorage` carries space and inode percentages with
    a three-state verdict, `FLAG_PERCENT` already decides what renders red.
    The gap was that `write_fleet_snapshot` renders HTML and stops. So this is
    one layer — decide, render a sentence, deliver it — not a new monitor.
  - **`FLAG_PERCENT` is reused, never redefined.** Two thresholds for one
    concept drift apart, and then the dashboard and the alarm disagree about
    whether the fleet is healthy.
  - **Absolute floors (20 GiB warn / 5 GiB critical) sit alongside the
    percentage**, because a percentage cannot answer *how long have I got*.
    Free space on that volume fell ~2 GB per five minutes; a floor stated in
    bytes is directly comparable against an observed fill rate.
  - **Inodes get both threshold families.** The original request was
    bytes-only, and a byte-only alarm is blind to the exhaustion that fails
    writes while `df` still shows free space.
  - **`UNKNOWN` is a level, not a silence.** An unmeasurable filesystem *and*
    an empty gather both report `UNKNOWN`, never `OK`, counted apart from
    healthy rows — but neither pages on its own, because alarming on a
    transient unreachable host trains the reader to ignore the channel, which
    is the original defect arriving later wearing a different hat.
  - **Dispatch is not delivery.** `PushResult.delivered` is three-valued, and
    the default operator-DM rail returns *unknown* on success rather than
    *true*: the store hands back a stored row, which proves the message was
    written, not read.
  - **Sustained blindness is announced once.** `ok → unknown → unknown → …`
    would otherwise be silent forever, and a filesystem nobody can read is not
    healthy — it is unmonitored, which is this feature's own defect in a
    narrower form. It gets its own sentence ("no reading from X for N
    gathers … only unread"), never a capacity claim, because *"we cannot see
    it"* and *"it is full"* call for different actions from different people.
  - Found in review by `scitex-db`, who also reported the original incident.

### Changed

- **`ArchiveManifest` now records WHICH check licensed the delete, as data.**
  `apply_archive` wrote `verified: "verified"` and then called
  `shutil.rmtree(plan.source)`. That says a check passed and says NOTHING about
  what the check could see — and what it could see is the tally, which CI now
  proves is fooled by same-length wrong-content. The manifest recorded a
  stronger claim than the code had earned.
  - New field `verification_method: "tally" | "content" | "unknown"`.
  - **This is prose-versus-data, and it is the third instance in this repo:** a
    docstring asserting a verification the body did not perform (fixed
    2026-07-28 — and the docstring is *why* that gap survived, because the next
    reader budgets trust against it); a module docstring naming `fclones` while
    the data correctly excluded it, so a `grep` "confirmed" an already-fixed
    bug; and this. The fix is always the same — **put the claim in a field a
    consumer reads, not in a sentence a human might.**
  - **Old manifests read back as `"unknown"`, not `"tally"`.** They *were*
    tally-verified, but that is an inference about them rather than something
    they recorded, and back-filling it would manufacture evidence for a claim
    the artefact never made.
  - The CALL SITE sets it, not the dataclass: only the code that ran the check
    knows which check ran. A future content path that someone forgets to update
    leaves the manifest UNDER-claiming, which is the safe direction for a field
    gating an irreversible delete.
  - Still open: `archive`'s destination is remote and content hashing is local
    only, so `archive --delete-source` remains tally-gated. Tracked as
    `storage-archive-deletes-on-a-tally-gated-check-20260811`. Until it closes,
    a local destination (a USB-attached disk) can be gated on content today
    with `verify-content`.

### Security

- **`cla.yml` names the one secret instead of `secrets: inherit`, and the job
  moved off the credential-bearing runner pool.** `issue_comment` and
  `pull_request_target` are unauthenticated triggers on a public repo, and the
  org workflow's `runs_on` DEFAULTS to a persistent pool whose `$HOME` holds
  the live fleet credential — 17 of 17 consumers inherited it silently. This
  repo now passes `["ubuntu-latest"]`; a hosted VM is destroyed after the run.
  - The pin also moved (`main@2026-07-23` → `main@2026-08-05`), because both
    facilities exist only at the newer SHA. **Pinning protects against surprise
    upstream change and equally withholds upstream fixes** — a cost that comes
    due silently.
  - Naming the secret is DEFENCE IN DEPTH, not the closure of a live hole: a
    secret never named in a step's `env:`/`with:` is not injected into that
    step, and the third-party action is SHA-pinned. An earlier version of this
    entry overstated it; the correction is on PR #59.

## [0.3.1] - 2026-07-29

Three defects that shipped in 0.3.0. Two are the same class — a probe that
could not see reported a confident answer instead of refusing — and the
third is its cousin: a declaration that was correct in prose and wrong in
the data a program actually reads.

### Fixed

- **`fclones` was declared as an apt package, and it is not one.** The
  system-deps federation is apt-shaped by construction (`SystemDepSpec`
  carries `package`, `purpose`, `provider`, `apt_repo`, and `apt_repo`
  means "an extra apt *source* is needed first", not "this does not come
  from apt"). `fclones` ships via cargo and GitHub releases; Debian and
  Ubuntu have no such package. The declaration carried a prose caveat
  saying exactly this, prominently, three times in the module — and when
  scitex-storage was first installed into a fleet image layer, the
  aggregator fed `fclones` to `apt-get install` anyway, because **a
  consumer reads the list, not the prose around it.**
  - **The blast radius is the instructive part:** apt aborts the *entire*
    transaction on one unknown name, so biber, chktex, latexmk and every
    texlive package silently did not install either. The build then failed
    four lines later on `pdflatex: not found` — an error pointing at a
    layer nobody had changed. One wrong entry took down twenty right ones
    and disguised itself as someone else's problem.
  - The requirement **moves rather than disappears**: `NON_APT_REQUIREMENTS`
    carries the binary, its purpose and its install method as data.
    Deleting the declaration outright would have bought a working build by
    making the aggregate lie by omission — trading a loud failure for a
    silent gap, which is the worse deal.
  - A stopgap, not a design. Until the spec can express a channel, every
    leaf with a non-apt tool faces the same forced choice between
    detonating an apt transaction and misdeclaring its dependencies.

- **`survey` called a tree MOVABLE when it read ZERO files — the wrong
  answer in the direction that loses data.** The coverage signal returned
  `movable` whenever the walk completed without error, on the evidence
  "the walk read every entry it encountered (0 files)". A count of zero
  over an empty denominator is not a clean result; it is no result wearing
  a clean result's clothes. **An unmounted mount point is a readable,
  error-free, empty directory** — so is a tree whose contents live on a NAS
  that is not currently attached. Both produce exactly that state, and the
  classifier said "safe to move" *precisely when the data was invisible
  rather than absent*. For a package that manages three NAS units and whose
  consumer is a cleanup sweep, this is the one wrong answer that costs
  something irreversible. Now returns `could-not-look` with evidence naming
  the ambiguity and the next step (confirm the filesystem is mounted),
  because a refusal that does not say what to check is a dead end.
  Verified by mutation: removing the guard makes the test fail with
  `assert 'movable' == 'could-not-look'`.

- **One stale sibling dependency disabled every CLI verb.** Measured in
  production by scitex-hpc inside the real solver image on a Spartan
  compute node: the image baked `scitex_ssh` 1.0.1 while this package
  requires `>=1.2.0`, so `sync_dir` was missing. `_cli/__init__.py`
  imported the archive verb eagerly, which pulled `_archive`, which
  imported `sync_dir` at module scope — and `survey` and `find-recipe`,
  **neither of which uses SSH**, died before argparse ever saw the
  subcommand. Verbs now load on demand from a registry.
  - It exited **1**. This package's exit codes exist so a broken verb
    cannot impersonate an answer (`find-recipe` owns 10/11, `survey` owns
    12/13, disjoint), and the failure arrived from *upstream* of the code
    that owns that contract, falling through to the shell's generic 1. A
    verb that cannot import now exits **20** — reserved for VERB
    UNAVAILABLE, outside every verdict range, because "the tool is broken"
    and "the answer is unknown" are different facts.
  - `--help` and completion answer from the registry **without importing
    anything**, so the CLI can still say what exists at exactly the moment
    its dependencies are broken.

- **The `find-recipe` help examples shipped un-runnable in 0.3.0** —
  `find-recipe/path/to/...` and `find-recipeENV`, both missing a space, so
  copy-pasting either fails. The `regenerable` → `find-recipe` rename was
  applied as a substitution that consumed the trailing space. The rename
  *was* verified — against the JSON keys and the exit codes, the half a
  machine reads. Nothing checked the half a human copies, which is where a
  new consumer starts. Now pinned by parsing the rendered help the way a
  shell would.

### Added

- **`__pycache__` holding at least one `.pyc` is a `cache`.** Replacing
  the consumer's directory-NAME list with structural detection was right,
  but it lost this case — a real regression they reported rather than
  worked around. Admitted on a distinction that keeps it from being a
  slippery slope: **a name a tool MANDATES is not a name a human CHOSE.**
  `venv`/`mamba`/`pylibs`/`rsandbox` are arbitrary labels for one kind of
  tree, which is exactly why a name list matched almost nothing; CPython
  writes `__pycache__` by language specification, so it is a protocol
  constant that happens to be spelled as a directory. The name alone is
  still never enough — content must corroborate, so a directory a human
  named `__pycache__` and filled with real data is not cleared.
- **A test pinning the `.cache` / `.pip` / `.hf` carve-out as a decision**,
  not an oversight. Measured 2026-07-28: `~/.cache/uv` writes
  `CACHEDIR.TAG` and is already caught; `~/.cache/pip` and
  `~/.cache/huggingface` do not. Those paths are redirectable via
  `XDG_CACHE_HOME` / `PIP_CACHE_DIR` / `HF_HOME`, so the name is a guess
  about a directory rather than a fact about it. They stay
  `not-regenerable` and are kept — under-reclaiming knowingly, because a
  rule that cannot be fooled is worth more than one that catches more.
  The sample was taken in a container rather than on the Spartan capsule
  trees that decide the payoff, so the `CACHEDIR.TAG` findings are treated
  as local-only; only the `__pycache__` rule rests on a specification that
  generalises.

## [0.3.0] - 2026-07-28

### The movability classifier — Layer 1, complete

Eight mechanical signals, each encoding a specific way the 2026-07-22
ywata-note-win incident's reasoning went wrong. That night five reclaim
candidates were proposed and all five were withdrawn under measurement,
while the real 681 GB sat in a directory nobody could read. These are
those corrections as code rather than as a checklist someone remembers.

- **S1 coldness** pairs `mtime` **with** `atime`. A READER LEAVES NO
  MTIME: a corpus read daily is byte-identical to an abandoned one under
  an mtime-only probe. A 187 GiB proposal was withdrawn when atime showed
  the tree had been read 11 hours earlier.
- **S2 open-handle check** (`/proc/<pid>/fd` **and** `maps`, so an mmap'd
  file counts as a holder) — the only signal that answers "is anything
  standing on this RIGHT NOW". It **requires a positive control** and
  returns `could-not-look` without one: an empty `/proc` scan and a blind
  one are indistinguishable, and the blind one produces the answer you
  were hoping for. Its verdict states its own coverage limit — other
  users, other namespaces and remote clients are not enumerated.
- **S3 destination reality** — the path must appear in `/proc/mounts` and
  its fsid must differ from the source's. `/mnt/nas2` was a bare
  directory on the dying root filesystem; writing "to the NAS" would have
  poured data onto the disk being relieved while every signal reported
  success.
- **S4 two-sided free-space preflight** — an estimate with no destination
  probe passes on a full disk; a destination probe with no estimate
  cannot say whether what is free is *enough*.
- **S5 accounting audit** — `sum(measured)` vs `df`. IF MEASURED <<
  REPORTED, SUSPECT SCOPE BEFORE PRECISION. It **refuses** rather than
  warns while a residual is unexplained, because the failure being
  prevented is continuing to reason confidently inside a scope that does
  not contain the answer, and a warning is what a confident reasoner
  walks past. An allowance requires a *written* reason.
- **S6 timestamp clustering** — N items sharing a timestamp are ONE
  event, not N facts. 37 overlays "written 0.3d ago" was a single hook
  push.
- **S7 duplicate detection** as a signal — the only class that frees
  space at zero risk and zero loss. It never returns `not-movable`: a
  duplicate is not a holder, and treating one as an obstacle would block
  the safest reclaim there is.
- **S8 permission-stub detection** — a `du` result equal to a
  directory's own size with no readable children is a *could-not-look*,
  not an empty directory. That is exactly how the 681 GB hid.

`combine()` is deliberately **not a vote**: any `could-not-look` poisons
the verdict, and one "something is standing on this" outranks any number
of agreements. A `Signal` refuses to exist without evidence.

### Regenerability — a separate axis from movability

"Can this move?" and "does deleting this lose anything?" are different
questions. `_regenerable` answers the second, **structurally**: detection
keys on `pyvenv.cfg`, `conda-meta`, `renv/library`, `site-packages` and
top-level `*.dist-info/` — never on a directory's name. Eight distinct
environment directory names were observed in one real project
(`rsandbox`, `mamba`, `pylibs`, `myenv`, `mmroot`, `mm_root`, `venv`,
`renv`), and one directory named `renv` turned out to be a full conda
prefix. A name-based rule under-matches and leaves the quota unmoved,
which is the failure that *looks* like success.

- A tree counts as regenerable **only if the recipe that rebuilds it
  still exists**. A `site-packages` with no spec above it is the only
  copy, not a cache. The validator refuses to construct that verdict
  without naming the spec file.
- **`cache`** is a third class, added after real capsule trees showed the
  largest consumers were neither environments nor non-environments. A
  CACHE IS REGENERABLE WITH NO SPEC, BECAUSE THE RECIPE IS THE NETWORK.
  Granted only by a marker the *writing tool* chose — `CACHEDIR.TAG`, or
  a conda root holding only `pkgs/` — never by absence of evidence.
- `extra_spec_paths` lets a caller **name** a recipe an ancestor walk
  cannot reach (a sibling corpus). Only *discovery* is relaxed: each
  named path is verified on disk, a directory does not count, the first
  *existing* candidate wins, a discovered recipe still beats a supplied
  one, and the verdict records which it was.
- `could-not-look` now carries a `reason` — `not-a-directory` / `absent`
  / `unreadable`. A file is routine and skippable; an ABSENT path means
  the caller's inventory is stale. A deletion sweep must treat those
  oppositely.

### `find-recipe` — the detector, reachable

New `scitex-storage find-recipe PATH [--stop-at DIR] [--spec PATH ...]
[--json]`. A Python API is not a capability for a bash caller in another
container; this verb is the contract across that boundary.

Fixed JSON shape (every key present, `null` where inapplicable), and
**declared exit codes that a missing binary cannot forge**: `0`
regenerable/cache, `10` not-regenerable, `11` could-not-look. `1` and `2`
already mean generic-failure and usage-error everywhere, so spending them
on domain meanings lets "not installed" impersonate a verdict — measured
the day this shipped. The lazy reading (`if cmd; then rm; fi`) is also
the safe one, since a cache is disposable by definition.

The verb never deletes anything. Whether something *may* be deleted is a
policy decision for the caller, who knows what the record consists of.

### Safer moves

- **`archive` reads the destination back before removing the original.**
  Its docstring had promised "push, verify, write manifest, THEN remove
  source" while the body verified nothing — rsync's exit code says the
  transfer it attempted succeeded, not that the destination holds what
  the source held. A mismatch *or* an unanswerable probe raises
  `ArchiveNotVerifiedError`, leaves the source intact, and records the
  verdict in the manifest so a refusal is auditable.
  The baseline is measured with the **same semantics on both sides** — a
  count drawn from the inode model excludes symlinks-to-directories that
  `rsync -a` writes, which produced a 20,492-member false alarm once.
  A *surplus* is disqualifying too: looking better than expected means
  the baseline is wrong.
- **`archive` and `reclaim` now measure the destination before moving
  data.** A real `df -Pk` probe over ssh (POSIX-portable, because the NAS
  units run BusyBox), returning `None` rather than `0` when unparseable —
  zero is a measurement meaning "full". "The NAS is roomy" is a
  capability claim, and a capability claim is a measurement.
- **`sweep` refuses rather than filling the disk it was called to
  relieve**, and its help now says so: it writes the tar beside the
  source, so it needs free space to free space, and is unusable on a
  filesystem already out of room — which is exactly when someone reaches
  for a cleanup tool. The help names what to use instead.

### Fleet observation

- Multi-host `observe` via scitex-dev's host registry (no second host
  list), with a `redundancy` model that ships **no default policy** — the
  caller supplies the classes and RPO/RTO, and `assess_all` raises rather
  than inventing a standard and then reporting compliance against it.
- Live-run fixes the unit tests could not catch, because both were
  written from the same GNU output the code assumed: macOS `df -Pi`
  emits nine columns against GNU's six (every Mac filesystem reported
  "inodes unavailable"), and `df` exits non-zero when *any one* mount is
  unreadable, so a single stale share made two whole hosts report
  could-not-look. Partial success is success.
- The GUI's bare-Django fallback is loud instead of silent.

## [Unreleased]

- New `scitex-storage reclaim PATH...` / `reclaim-restore RUN_ID` — move a
  path **aside into a reversible archive instead of deleting it**. This is
  the operator's archive-instead-of-delete rule as a mechanism: because a
  wrong call costs a `reclaim-restore` rather than lost data, a cleanup
  decision is allowed to be *rough*, which is what lets it ship before its
  classifier is perfect.

  By default the archive is an adjacent `.old/<timestamp>/` beside each
  source — same filesystem, so the move is an instant atomic rename. That
  tidies a tree but does **not** free the source filesystem's inodes/space
  (the files are merely relocated). Pass `--archive-root` at a *different*
  filesystem to actually reclaim inodes/space; that move is a verified
  copy-then-delete, not atomic, and is checked before the source is removed.
  One mechanism, two jobs — the caller states the destination, because "free
  this filesystem" and "tidy this directory" are different intents.

  `reclaim --status` reports every run and the **restore rate** — the
  fraction of runs later pulled back out — which is the honest accuracy
  metric for whatever chose the paths, measured rather than guessed. No
  data reports as `n/a`, never a reassuring `0%`. Deleting archived data is
  a separate, later step; this verb never unlinks anything. Local-only, no
  `rsync`/network/`fd`, so it is testable end-to-end over real temp dirs.
  Defaults to a dry-run.

- `archive` / `restore` now **declare and check `rsync`**, the transport they
  were always built on. Both delegate to scitex-ssh's `sync_dir` — "a thin,
  policy-free wrapper over `rsync -a`" — so the local `rsync` binary is as
  hard a runtime dependency of `archive` as `fd` is of `scan`. It was
  declared nowhere and is absent from the container this package ships to,
  so `archive` could not run there and failed with a raw traceback from
  inside a *sibling package*, naming a binary our own docs never mentioned.

  Now: declared in `_system_deps.py` (an ordinary apt package, unlike
  `fclones`) so the fleet-wide `scitex-dev ecosystem system-deps` aggregator
  sees it, and a missing binary raises `MissingSystemDependencyError` with
  install instructions — the same contract `scan` gives a missing `fd`.

  The check runs **before planning**, so the DEFAULT dry-run cannot promise a
  run whose transport could not start: "WOULD ARCHIVE 500 GB" on a box with
  no rsync is a confident claim about something never checked, discovered
  only at `--yes`. The library stays honest in the other direction — an
  injected `runner` *is* the transport, so `apply_archive`/`apply_restore`
  require the binary only when `runner is None`, and `plan_archive` never
  does.

  Worth recording why it was missed: nothing in this package spawns rsync.
  `_archive.py` calls `sync_dir()`, an ordinary function from an ordinary
  declared dependency, and the subprocess happens one package away. The PyPI
  dependency is the *adapter*; the binary it adapts needed declaring too. No
  import gate can catch that — `import scitex_ssh` resolves right up until
  the binary underneath is missing. Found by dogfooding, not by any check we
  own.

- New `scitex-storage validate-inodes [PATH ...]` — reports how close the mount
  backing each path is to **inode exhaustion**, which fails every write
  while `df` still shows free space (a Spartan project measured 96%
  inodes at 70% disk). Deliberately the cheapest thing in the package:
  one `statvfs` per path, so it is O(1) rather than O(files) — walking a
  multi-million-file tree to count inodes is self-defeating when
  metadata operations are already slow. It needs **no system binaries**
  (unlike `scan`, which needs `fd`) and **no login shell**, so it works
  from a bare job step, a cron line, or a container, i.e. when the
  richer tooling cannot run.

  Verdicts are three-state and never conflated: `measured`,
  `not-applicable` (btrfs/ZFS allocate inodes dynamically and report
  `f_files=0` — reported as such, *never* as a reassuring `0%`), and
  `could-not-look` (unreadable path, wedged mount). Exit codes carry the
  same distinction for unattended callers: `0` measured and under
  threshold, `1` at/over `--warn-at` (default 90%), `2` could not look.
  `2` is separate from `0` on purpose — a monitor that cannot tell
  "healthy" from "never read it" reports healthy for filesystems it
  never looked at.

  On a GPFS **independent fileset** (how HPC per-project directories are
  usually carved out) `statvfs` reports the *project's own quota*, so on
  those paths this answers the question that actually kills jobs — with
  no `mmlsquota` and no module load. Verified against Spartan's
  `check_project_usage` to within 3 inodes, and against `df -i`.

- `scan`'s directory walk now delegates to `fd` instead of Python
  `os.walk`, for multi-terabyte-scale performance. `fd` is a new
  **system** (non-PyPI) runtime dependency of `scan` only — see the
  README's "System dependencies" section — declared to the
  `scitex_dev.system_deps` federation. Missing the binary raises
  `MissingSystemDependencyError` with install instructions; there is no
  silent slow-path fallback. `scan`'s public API and read-only,
  stat-only contract are unchanged.
- New `scitex-storage find-duplicates PATH [PATH ...]` — a separate,
  explicitly opt-in verb that finds exact-duplicate files via `fclones`
  (a new system dependency of this verb only). Deliberately NOT part of
  `scan`: finding exact duplicates requires reading file contents, which
  would break `scan`'s "always safe on a nearly-full disk / network
  mount" guarantee.

## [0.2.0] - 2026-07-12

- `scitex-storage archive SOURCE --to nas|nas2 [--remote-path PATH] [--exclude PATTERN ...] [--checksum/--no-checksum] [--yes|-y] [--dry-run]`
  — move-not-delete tiering to nas/nas2 over ssh, built on scitex-ssh's
  `sync_dir` (rsync-over-ssh). Copy-verify-then-remove: pushes SOURCE,
  verifies the sync (checksummed by default), writes a manifest under
  `~/.scitex/scitex-storage/runtime/archive-manifests/`, and ONLY THEN
  removes the local copy. A failed sync leaves SOURCE completely untouched
  and no manifest is written. Defaults to a dry-run; `--yes`/`-y` is
  required to actually sync + remove (canonical mutating-verb flags per
  the ecosystem convention, unlike `images prune`/`sweep`'s `--apply` —
  `archive`/`restore` are audit-cli's hardcoded mutating-verb list, those
  two aren't). Creates the remote parent directory (`mkdir -p` via
  `exec_remote`, not `rsync --mkpath` — the latter needs rsync 3.2.3+,
  and a real destination still runs 3.0.7) before the sync, since a
  destination that's never held archived data has no
  `~/scitex-storage-archive/...` tree yet — the common first-use case,
  found by scitex-ssh smoke-testing a real archive against real nas2.
  Every shell command built from a remote path (the `mkdir -p` above,
  `rm -rf` for `restore --delete-remote`) leaves a leading `~` unquoted —
  a naive `shlex.quote()` of the whole path turns `~` into a literal
  character (tilde-expansion only applies unquoted), silently creating a
  directory named `~` instead of resolving `$HOME` — also found by
  scitex-ssh's real-nas2 smoke test. Both `archive` (push) and `restore`
  (pull) add a trailing `/` to the copy source so rsync copies its
  *contents* directly into the destination rather than nesting the source
  one level deeper as a subdirectory — without it, a restored tree landed
  two directories deep with byte-correct but wrongly-placed data, caught
  by scitex-ssh diffing actual restored file paths, not just checksums.
- `scitex-storage restore SOURCE [--delete-remote] [--yes|-y] [--dry-run]`
  — reads the manifest `archive` wrote for SOURCE and pulls the data back.
  The remote copy is kept by default; `--delete-remote` removes it after a
  verified restore. Defaults to a dry-run.
- `scitex-storage sweep DIRECTORY --threshold-files N [--min-age-hours H] [--apply --confirm NAME ...]`
  — tar an inode-hog directory in place (many small files -> one tar, one
  inode). Candidates are immediate children of DIRECTORY at or above
  `--threshold-files`, excluding anything whose newest file is younger than
  `--min-age-hours` (default 24h — protects a directory still in active
  use). `--apply` requires an explicit `--confirm NAME` per directory,
  never a blanket "sweep everything the plan found". Compute-node-only:
  refuses to run unless `$SLURM_JOB_ID` is set. Checks remaining SLURM
  walltime before starting each candidate and stops rather than risking a
  kill mid-tar. Defaults to a dry-run.
- `scitex-storage sweep-status DIRECTORY` — read-only listing of directories
  already swept (a sibling `<name>.tar` exists).
- `scan`'s `ChildUsage` gained a `newest_mtime` field (max file mtime in the
  subtree) — computed in the same walk as size/file-count, no extra
  traversal; used by `sweep`'s freshness exclusion and now also exposed in
  `scan --json` output.

- `scitex-storage images prune DIRECTORY [--keep N] [--pattern GLOB] [--apply]`
  — rotate a directory of versioned files (e.g. dated SIF builds), keeping
  the newest N plus every file any symlink in the directory currently
  references (those are never removed regardless of N). Before unlinking,
  also checks `/proc` for any process with the candidate open and skips it
  (loudly, never raises) — a second guard for a file that dropped out of
  the symlink target mid-swap but is still open by a running process.
  Defaults to a dry-run; `--apply` is required to actually delete.

## [0.1.0]

- Initial bootstrap: `scitex-storage scan [PATH ...]` MVP — a read-only,
  stat-only walk reporting the biggest space and inode (file-count)
  consumers per top-level child of a root (defaults to `~/.scitex` and
  `~/proj`). Never follows symlinked directories, never reads file
  contents, never mutates anything.
