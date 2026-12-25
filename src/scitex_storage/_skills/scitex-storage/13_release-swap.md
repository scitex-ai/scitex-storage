---
description: |
  [TOPIC] scitex-storage release swap / rollback / list
  [DETAILS] Audited switch of a dataset's served release (a "current"
  symlink flipped atomically, or a record of a switch made elsewhere such as
  a PostgreSQL schema rename), guards, audit record, rollback.
tags: [scitex-storage-release-swap]
---

# Release swap

For datasets refreshed on a schedule (a local OpenAlex database, a reference
index): build the new release beside the old one, then switch the pointer
consumers read. The switch is the step that changes what everyone reads, so
it goes through `release swap` and leaves an audit record. Nothing is
deleted; removing an old release is `purge`'s job.

```bash
# plan (default; writes nothing)
scitex-storage release swap --dataset openalex --link /data/openalex/current \
  --from /data/openalex/2026-11 --to /data/openalex/2026-12 --reason "monthly update"
# re-check, audit, flip; also point current.previous at the outgoing release
scitex-storage release swap ... --keep-previous --yes
# a switch done elsewhere (PostgreSQL schema/database rename): record only
scitex-storage release swap --dataset openalex --record-only \
  --from openalex_2026_11 --to openalex_2026_12 --reason "schema rename" --yes
scitex-storage release rollback --dataset openalex --reason "bad release" --yes
scitex-storage release list [--dataset openalex] [--json]
```

## Guards (symlink mode; checked at plan time and again before the flip)

- `--link` is absolute, not a top-level path or the home directory (purge's
  `_protected`), and a symlink if it exists (absent = first install).
- `--from`, when given, is what the link resolves to now (default: that).
- `--to` exists, is a non-empty directory or non-empty file, is not already
  current, and resolves inside an allowed `--root` (repeatable; default the
  link's directory; `/` refused). A symlink escaping the roots is refused.
- `--dataset` matches `[A-Za-z0-9][A-Za-z0-9._-]*`; `--reason` is required.

Refusals exit 18; with `--yes` the refusal is itself audited (`refused`).

## Flip and audit

An fsynced record with status `swapping` is written BEFORE the flip; if it
cannot be written, the link is untouched. The flip creates a temporary
symlink beside the link and `rename(2)`s it over the link (a reader sees the
old or the new release, never neither), then fsyncs the directory and
verifies the link resolves to `--to`. A relative link stays relative.

Records: `~/.scitex/scitex-storage/runtime/release-logs/<UTC>-<hex>.json`,
schema `scitex-storage.release-log/v1`: `id`, `operation` (swap|rollback),
`mode` (symlink|record-only), `status` (swapped|recorded|refused|failed),
`dataset`, `reason`, `host`, `user`, `uid`, `sudo_user`, `link`, `roots`,
`link_target_before/after`, `from`/`to` (`ref`, `kind`, and for paths
`entries`, `apparent_bytes`, `allocated_bytes`, `fingerprint` = sha256 over
the sorted stat listing; no content read; `--no-measure` skips the walk),
`rolls_back`, `rollback_command`, `tool_version`, timestamps.

## Rollback

`release rollback` takes the newest `swapped`/`recorded` record for the
dataset (and `--link`) and swaps its TO back to its FROM with the same guards.
Twice returns to the start. A record-only change must be reverted where it was
made; `rollback --record-only --yes` then records it. Every record also
carries an explicit `rollback_command` that works without the log.

## Python API

```python
import scitex_storage as ss
plan = ss.plan_release_swap("openalex", to="/data/openalex/2026-12",
                            link="/data/openalex/current", reason="monthly update")
plan.refusals                       # [] when ready
audit = ss.apply_release_swap(plan) # raises ss.ReleaseRefusedError
ss.apply_release_swap(ss.plan_release_rollback("openalex", reason="bad"))
ss.list_releases("openalex")        # newest first
```

No MCP tool: the package ships no MCP server (`mcp list-tools` reports 0).
