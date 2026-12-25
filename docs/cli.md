# Command-line and Python reference

Flags and examples for the main `scitex-storage` commands, then the Python API.
Commands that move or delete only print a plan unless `--yes` (or `--apply` where
noted) is given. Exceptions: `reclaim-restore`, `relocate-restore` and
`document-sorter run` act at once.
`scitex-storage --help-recursive` prints the help of every command.

More pages: [content versions](content-versions.md) (`versions`),
[the browser GUI](gui-storage.md), and the
[skill pages](../src/scitex_storage/_skills/scitex-storage/SKILL.md) for `tier`,
`snapshot`, `worktree reclaim`, `release`, the safety contract and the
environment variables.

## Before you apply

| Command | What it does to your files |
|---|---|
| `purge`, `retire`, `images prune`, `cache prune`, `docker reclaim`, `runners prune`, `sweep-restorable` | Deletes for good. |
| `worktree reclaim` | Removes finished git worktrees. Ignored files are copied out only if they match the rescue list (default `GITIGNORED/**`); caches are deleted. |
| `sweep` | Packs a folder into a tar, compares the two, and deletes the folder. The tar does not hold extended attributes and ACLs. |
| `archive`, `tier`, `move` | Keep the original on the same disk for seven days. The space comes back only when you then run `sweep-restorable --yes`, with `--verify-remote` after `archive` and `tier`. |

Stop programs that write to a folder before you move it. Every move leaves a
record under `~/.scitex/scitex-storage/runtime/`, which the restore commands
read: keep that folder.

## Remote hosts

`archive`, `backup` and `tier` accept only a fixed list of host names in this
release; `scitex-storage archive --help` shows it. Give your server one of these
names as a `Host` in `~/.ssh/config`.

## CLI

```bash
scitex-storage scan [PATH ...] [--top N] [--sort size|files] [--max-depth D] [--json]
scitex-storage validate-inodes [PATH ...] [--warn-at PERCENT] [--json]
scitex-storage find-duplicates PATH [PATH ...] [--max-depth D] [--sizes-only | --group-by parent|top-level] [--json]
```

**`scan`** (stat-only, `fd`-backed — never reads file contents):

| Flag | Default | Meaning |
|---|---|---|
| `PATH ...` | `~/.scitex ~/proj` | One or more roots. Missing default roots are skipped; a missing *explicit* PATH is a hard error |
| `--top N` | 20 | How many top children to print per root |
| `--sort` | `size` | Rank children by total `size` or by inode `files` count |
| `--max-depth D` | unlimited | Cap recursion depth per child (login-node / network-path safety) |
| `--json` | off | Emit machine-readable JSON instead of the text table |

**`validate-inodes`** (one `statvfs` per path: no walk, no system program):

A filesystem can have space left and still refuse every new file, because it
has no inodes left. On a GPFS fileset, as used for project folders on many
clusters, the numbers are the quota of that project.

| Verdict | Meaning |
|---|---|
| `measured` | Numbers from a real inode table |
| `not-applicable` | btrfs and ZFS create inodes on demand; never shown as `0%` |
| `could-not-look` | Unreadable path or hanging mount; never shown as `0%` |

Exit code `0`: measured and below `--warn-at` (default 90). `1`: at or above it.
`2`: could not look. A script must treat `2` as a problem too:

```bash
scitex-storage validate-inodes /data --json || echo "inode check failed ($?)"
```

```bash
scitex-storage images prune DIRECTORY [--keep N] [--pattern GLOB] [--apply] [--json]
```

| Flag | Default | Meaning |
|---|---|---|
| `DIRECTORY` | (required) | Directory of versioned files to rotate, e.g. a SIF build dir |
| `--keep N` | 5 | Target retained count. Files any symlink in `DIRECTORY` references are kept on top of this |
| `--pattern` | `*.sif` | Glob matched against candidate filenames |
| `--apply` | off | Actually delete. Skips (never deletes) any candidate a running process still has open. Without it, prints the plan only (dry-run) |
| `--json` | off | Emit machine-readable JSON instead of the text report |

```bash
$ scitex-storage images prune ~/images
scitex-storage images prune  /home/user/images
==============================================
1 referenced (always kept), 4 newest kept, 2 to remove

  WOULD REMOVE:
        1.3 GB  tools-2026-0512.sif
        1.3 GB  tools-2026-0513.sif

  2.6 GB reclaimable
  (dry-run — pass --apply to actually delete)
```

```bash
scitex-storage sweep DIRECTORY --threshold-files N [--min-age-hours H] [--apply --confirm NAME ...] [--min-remaining-seconds S] [--json]
```

| Flag | Default | Meaning |
|---|---|---|
| `DIRECTORY` | (required) | Directory whose immediate children are sweep candidates |
| `--threshold-files N` | (required, no default) | Minimum file count to qualify as a candidate |
| `--min-age-hours` | 24 | Exclude a candidate if its newest file is younger than this |
| `--apply` | off | Actually tar + remove. Requires `--confirm` |
| `--confirm NAME` | — | Explicit per-directory consent (repeatable). Never a blanket apply |
| `--min-remaining-seconds` | 300 | Stop before starting a candidate if less SLURM walltime remains |
| `--json` | off | Emit machine-readable JSON instead of the text report |

`--apply` **refuses to run outside a SLURM allocation** (`$SLURM_JOB_ID` must
be set) — tarring reads file content and the cleanup is a heavy metadata
op, both unwelcome on a login node. Submit via `sbatch` or
`srun --overlap --jobid=<held-allocation>`.

`sweep --apply` reads the tar back and compares every entry with the folder
(name, type, link target, size, mode, owner, time and SHA-256) before it deletes
the folder. A difference, a change in the folder meanwhile, an unreadable file, a
socket or a device keeps the folder and leaves no tar. `tar -xpf NAME.tar`
unpacks it.

> **What `sweep --apply` does not keep:** extended attributes and ACLs. Up to
> 0.16.0 it also lost links to folders and empty folders, and compared nothing.

The tar is written beside the folder, so the filesystem needs that much free
space. `sweep` checks this and refuses otherwise.

```bash
$ scitex-storage sweep /data/project/runs --threshold-files 5000
scitex-storage sweep  /data/project/runs
========================================
threshold >= 5,000 files, min age 24h  (1 candidate(s), 0 skipped as too fresh)

  CANDIDATES (dry-run):
        18,204  old-run-42  (~18,203 inodes reclaimable)

  18,203 inodes reclaimable
  (dry-run — pass --apply --confirm NAME [--confirm NAME ...] to sweep)
```

```bash
scitex-storage sweep-status DIRECTORY [--json]
```

Read-only: lists directories already swept (a sibling `<name>.tar` exists).

```bash
scitex-storage archive SOURCE --to HOST [--remote-path PATH] [--exclude PATTERN ...] [--checksum/--no-checksum] [--yes|-y] [--dry-run] [--json]
scitex-storage restore SOURCE [--delete-remote] [--overwrite] [--yes|-y] [--dry-run] [--json]
```

| Flag | Default | Meaning |
|---|---|---|
| `SOURCE` | (required) | Directory to archive / the original path to restore to |
| `--to` | (required, `archive` only) | One of the [fixed host names](#remote-hosts) |
| `--remote-path` | `~/scitex-storage-archive/<machine>/<UTC time>/<path of SOURCE>` | Explicit remote path override. A place that holds other data is refused |
| `--exclude PATTERN` | — | Glob to exclude from the sync (repeatable) |
| `--checksum` / `--no-checksum` | on | Let rsync compare every byte during the copy. The SHA-256 check of both sides after the copy always runs for `archive` |
| `--delete-remote` | off | `restore` only: remove the remote copy, once the restored data has the content the manifest records |
| `--overwrite` | off | `restore` only: restore over data at the original path. Refused without it |
| `--yes`, `-y` | off | Actually sync/pull + mutate. Canonical mutating-verb flag (`archive`/`restore` are in the ecosystem's hardcoded mutating-verb list, unlike `images prune`/`sweep`'s `--apply`) |
| `--dry-run` | — | Explicit spelling of the default (no side effects either way) |
| `--json` | off | Emit machine-readable JSON instead of the text report |

Applied archive, backup, and restore attempts write a private JSON record
under `~/.scitex/scitex-storage/runtime/transfer-logs/`. A record identifies
the failed stage and rsync exit code when available. Retries have separate
records, and dry runs leave this directory untouched.

`archive` copies, compares SHA-256 on both sides, and only then sets `SOURCE`
aside in `.stx-restorable/` on the same disk for seven days. A failed sync
leaves `SOURCE` completely untouched and no manifest is written. The space
comes back only through `sweep-restorable --verify-remote --yes`, which hashes
the remote copy again first; without `--verify-remote` it keeps the original. The
manifest (`~/.scitex/scitex-storage/runtime/archive-manifests/`) is what
`restore` reads back — it never needs `SOURCE` to still exist.

```bash
scitex-storage tier ROOT --to HOST [--remote-root PATH] [--cold-after-days N] [--min-size SIZE] [--exclude PATTERN ...] [--target-used-percent P] [--max-bytes SIZE] [--max-items N] [--json] [--yes]
scitex-storage sweep-restorable --verify-remote [--max-seconds S] [--yes]
```

**`tier`** keeps a hot volume below a fill level.

| Flag | Default | Meaning |
|---|---|---|
| `ROOT` | (required) | Directory on the hot volume to tier from |
| `--to` | (required) | Colder host; same fixed list as `archive --to` |
| `--remote-root` | `~/scitex-storage-archive` | Each unit goes to its absolute path under `<root>/<machine>/<UTC time>` |
| `--cold-after-days` | 90 | Cold when every file's atime AND mtime is older than this |
| `--min-size` | `100M` | Smallest unit worth moving (binary units: `500M`, `1.5G`, `2TiB`) |
| `--exclude PATTERN` | — | rsync-style pattern relative to `ROOT` that never moves (repeatable) |
| `--target-used-percent` | — | Stop selecting once ROOT's filesystem is projected at or below this |
| `--max-bytes`, `--max-items` | — | Cap one run |
| `--yes`, `-y` | off | Move the units. Without it, print the plan only |

A unit is a regular file or the largest directory subtree that can move
whole. Coldest go first, then largest. The walk never crosses filesystems
or follows symlinks. It skips `.stx-restorable`, existing pointers,
`--exclude` matches, hard-linked files and anything a visible process holds
open or has mounted. A subtree that holds any of these is descended rather
than moved whole.

`--yes` re-checks each unit and moves it with `archive`. That step copies
it, verifies SHA256 on both sides, writes a manifest and stages the original
for seven days. Only then does tier write the pointer `<path>.stx-tiered.json`
(schema `scitex-storage/tier-pointer/v1`). The pointer records the original
path, destination, remote path, size, file count, content digest, manifest
and staged paths, `tiered_at` and tool version. `restore <path> --yes`
brings a tiered unit back. It refuses an occupied path, verifies the digest,
and then removes the pointer. Each run writes
`runtime/tier-logs/<run_id>.json` before the first move and updates it after
every unit. Exit code 21 means a unit failed; its source is intact and it
has no pointer.

The space returns when `sweep-restorable --verify-remote --yes` deletes
expired staging whose remote copy still re-hashes to the recorded digest.
`examples/systemd/scitex-storage-tier.{service,timer}` run both steps daily,
configured by `tier.env.example`.

**`find-duplicates`** (`fclones`-backed — DOES read file contents to hash them; a separate, explicitly opt-in verb, never run implicitly by `scan`):

| Flag | Default | Meaning |
|---|---|---|
| `PATH ...` | *(required)* | One or more roots to search for exact duplicates |
| `--max-depth D` | unlimited | Cap recursion depth (login-node / network-path safety) |
| `--sizes-only` | off | Compare sizes only: no contents read, no `fclones`. Equal size does not prove equal content |
| `--group-by` | off | `parent` or `top-level`: also show in which folders the copies are |
| `--json` | off | Emit machine-readable JSON instead of the text report |

With several roots the report also shows how much of each root exists under the
others. A report is an observation, not permission to delete: it names no copy
as the one to keep. If any file could not be read, the command fails with exit
code 1 instead of reporting a clean result. Details:
[reclaim checks and duplicate reports](../src/scitex_storage/_skills/scitex-storage/14_reclaim-duplicates.md).

```bash
scitex-storage reclaim PATH [PATH ...] [--archive-root DIR] [--yes] [--json]
scitex-storage reclaim --status
scitex-storage reclaim-restore RUN_ID
```

**`reclaim`** moves folders or files aside; `reclaim-restore` puts them back.

- Without `--archive-root` they go to `.old/<run-id>/` beside the source. This
  is a rename: it tidies up but frees neither space nor inodes.
- With `--archive-root` on another filesystem the data is copied, the SHA-256 of
  every entry is compared, and only then is the source removed. A failed,
  incomplete or different copy is discarded and the source stays.
- What the other filesystem cannot hold (modes, owners, links, exact times on
  exFAT) is kept in the record and put back by `reclaim-restore`.
- A stopped copy starts again from zero. Hard links between two selected
  folders are copied twice.
- The whole run is refused before its first move if a source is unreadable,
  paths overlap, a name is taken, or space is short.

> **Stop programs that write to these paths first.** The checks do not protect
> against another program changing them at the same time.

> **Archives made with 0.16.0 or earlier** on another filesystem were not
> compared by content. Update, and read the
> [0.17.0 notes](../CHANGELOG.md).

```bash
scitex-storage relocate PLAN.yaml --root DIR [--archive-root PATH] [--verbose] [--yes] [--json]
scitex-storage relocate-restore RUN_ID
```

**`relocate`** reorganizes a folder by a YAML plan. Later moves see earlier ones.

```yaml
moves:
  - {from: old/setup, to: docs/setup}
  - {from: old, to: archive/old}
drop: [logs]
links:
  - {path: latest, target: docs/setup}   # links to folders only
```

An identical file at the destination counts as a duplicate, and the source copy
is archived. Different content is a conflict: the whole plan is refused and
nothing changes. Junk (such as `.tmp` and `.bak` files), drops and duplicates
move to `<root>/.old/relocate/<run-id>/`; nothing is deleted.

> **A run is not all-or-nothing.** If an operation fails halfway, the finished
> ones stay in place and are written to an incomplete manifest. Read it and look
> at the folder before `relocate-restore`, which reverses only recorded
> operations and never overwrites. After a crash or power loss the manifest
> itself may be missing.

```bash
scitex-storage move SOURCE DESTINATION [--timeout S] [--max-entries N] [--state-dir DIR] [--yes] [--json]
scitex-storage sweep-restorable [--verify-remote] [--allow-manual-quarantine] [--max-seconds S] [--max-bytes SIZE] [--yes]
```

**`move`** copies to a new local path, compares source and copy by content, and
sets the original aside in `.stx-restorable/` for seven days. Stop anything that
writes to `SOURCE` first: a source that changes fails the check.

**`sweep-restorable`** deletes originals whose seven days are over, and only if
the copy still has the recorded content. A missing or unreachable copy keeps the
original.

> `--allow-manual-quarantine` also deletes originals that were set aside by hand
> and have no verified copy. That may be the last copy.

```bash
scitex-storage release swap --dataset D --to NEW [--from OLD] --link CURRENT [--root DIR ...] [--keep-previous] [--record-only] [--no-measure] --reason TEXT [--dry-run] [--yes] [--json]
scitex-storage release rollback --dataset D [--link CURRENT] [--root DIR ...] [--record-only] --reason TEXT [--yes] [--json]
scitex-storage release list [--dataset D] [--limit N] [--json]
```

| Flag | Default | Meaning |
|---|---|---|
| `--dataset` | (required) | Dataset name, e.g. `openalex` |
| `--to` | (required) | New release: absolute path (symlink mode) or a name (`--record-only`) |
| `--from` | what `--link` points at | Release being replaced; must match the link, else refused |
| `--link` | (required unless `--record-only`) | The "current" symlink consumers read; flipped by an atomic rename |
| `--root DIR` | the link's directory | Allowed root for `--to` (repeatable) |
| `--keep-previous` | off | Also point `<link>.previous` at the outgoing release |
| `--record-only` | off | The switch happened elsewhere (PostgreSQL schema/database rename); only write the audit |
| `--yes` | off | Re-check, write the audit record (`runtime/release-logs/`), then switch. Without it: plan only, nothing written |

Refusals (missing or empty `--to`, `--to` outside the roots, link moved
since `--from`, link not a symlink) exit 18. Each record carries who, host,
when, both sides with sizes and a stat-only fingerprint, the reason and the
rollback command. `release rollback` undoes the newest applied change.

Other top-level commands (ecosystem-standard, per every scitex-* CLI):
`list-python-apis` (introspect the Python API), `mcp list-tools`
(no MCP server shipped yet — reports zero tools), `--help-recursive`.

## Python API

```python
import scitex_storage as ss

result = ss.scan("~/data")              # read-only, stat-only walk
result.total_size                        # bytes across all children
result.total_files                       # inodes across all children
result.by_size()[0]                      # biggest child (ChildUsage)
result.by_file_count()[0]                # child with the most inodes

for r in ss.scan_roots(["~/data", "~/proj"]):
    print(r.root, r.total_size, r.total_files)

plan = ss.plan_prune("~/images", keep=5)
plan.remove                              # candidates that would be deleted
plan.reclaimable_bytes                   # bytes those candidates hold

result = ss.apply_prune(plan)            # never touches referenced or open files
result.removed                           # candidates actually unlinked
result.skipped_in_use                    # candidates skipped: [(candidate, pids), ...]
result.reclaimed_bytes                   # bytes actually freed

sweep_plan = ss.plan_sweep("/data/project/runs", threshold_files=5000)
sweep_plan.candidates                    # inode-hog children, old enough to be safe
sweep_plan.skipped_fresh                 # met the threshold but too recently touched

sweep_result = ss.apply_sweep(sweep_plan, confirm_names=["old-run-42"])  # SLURM-only
sweep_result.swept                       # [SweptCandidate(tar_path, member_count, ...), ...]
sweep_result.reclaimed_inodes

ss.sweep_status("/data/project/runs")    # what's already swept

archive_plan = ss.plan_archive("~/proj/old-experiment", host)  # host: a name from `archive --help`
archive_plan.remote_path                 # default: mirrors the source path
manifest = ss.apply_archive(archive_plan)  # acts now: sync, verify, manifest, set source aside

restore_plan = ss.plan_restore("~/proj/old-experiment")  # reads the manifest back
ss.apply_restore(restore_plan)           # pulls it back; keeps the remote copy by default

# Separate, explicitly opt-in -- reads file contents to hash them.
groups = ss.find_duplicates(["~/proj/old-scan"])
for group in groups:
    print(len(group), "identical files:", group)
```

`apply_*` functions act at once; only `plan_*` functions are dry runs.
`find_duplicates(roots, timeout_s=60)` stops the hashing process and raises
`TimeoutError`; a partial result is never returned. Local verified moves
(`plan_move`, `apply_move`, `get_move_status`) are described in the
[quickstart page](sphinx/quickstart.rst), cancelling and recovery included.
