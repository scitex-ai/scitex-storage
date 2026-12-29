---
description: |
  [TOPIC] scitex-storage worktree reclaim
  [DETAILS] Removing finished linked git worktrees: candidate selection,
  the seven gates, nested ordering, rescue of ignored files, audit layout,
  config section, Python API.
tags: [scitex-storage-worktree-reclaim]
---

# Worktree reclaim

`scitex-storage worktree reclaim [REPO ...]` removes linked git worktrees that
are finished. Dry-run by default; `--yes` acts; `--json` for machine output.

## Candidates

- The linked worktrees of each REPO (`git worktree list --porcelain`); REPO
  defaults to the repository of the current directory.
- Limited to `--under DIR` (default `<main worktree>/.worktrees/`) and to
  basenames matching `--match GLOB` (e.g. `agent-*`).
- Never the main worktree, never one holding the current directory.
- `--protect NAME|PATH` (repeatable), `--protect-file FILE` (one per line, `#`
  comments) and the config `protect:` list keep a worktree and everything
  nested beneath it.

## Gates (all must hold; each failure is reported per worktree)

1. `git status --porcelain` is empty.
2. `git rev-list --count HEAD --not --remotes=<remote>` is 0, or the branch has
   a merged PR. The branch is never deleted, so its commits stay reachable.
3. No process has its cwd, root, executable, an open file or a mapping in it,
   or names it in `PYTHONPATH`, `PATH`, ... or in its start arguments (the `purge` holder scan). Processes that cannot be inspected (other users'
   processes, when not root) are a note; `--strict-holders` makes them a
   refusal.
4. No open PR for the branch (`gh pr list`). Every answer is stored with its
   time. When gh cannot answer (a timer without a sign-in), the stored one counts
   up to `--pr-state-max-age` (default 1 day; merged PRs are never taken from
   it). Without one the whole repository is refused (exit 18) unless
   `--no-pr-check`. `worktree store-pr-states ~/proj/*`, run once a day from a
   signed-in session, keeps the timer supplied.
5. Idle for `--min-idle` (default `2h`): max(last commit time, newest
   reflog entry, mtime of the gitdir `HEAD`). The index is never used, because
   `git status` rewrites it, nor the reflog's mtime, because `git gc` does.
6. Not locked (`git worktree lock`).
7. Contains no other worktree, and no `.git` inside an ignored directory.
   Candidates run deepest first, so a parent whose children are removed in the
   same run becomes eligible.
8. Holds no ignored file outside the rescue list, other than caches
   (`__pycache__`, `.venv`, `node_modules`, ...): such a file may be the only
   copy. `--allow-lost` overrides; the scheduled `maintenance run` never does.

With `--yes`, every gate is evaluated again right before each removal (PR
state is re-read when older than 60 s).

## Rescue

`git worktree remove` deletes ignored files silently. The plan walks every
ignored entry (git reports a wholly ignored directory as one `dir/` entry; its
contents are matched too). Files matching the rescue list are copied to
`<run>/rescued/<repo>/<worktree>-<mark of its full path>/...` before removal, symlinks as symlinks
(dangling ones included). The rest are listed under `lost` with file counts;
unless they are caches, they keep the worktree (gate 8).

Rescue list priority: `--rescue GLOB` (repeatable) > config `rescue:` >
default `GITIGNORED/**`. `**` spans directories; a pattern without `/` matches
a basename at any depth.

## Removal and audit

`git -C <main> worktree remove <path>` (never `--force`). `git worktree
prune` is not run: it would also drop the git state of worktrees on a disk that
is away. Branches are untouched.

Each run writes `~/.scitex/scitex-storage/runtime/worktree-reclaim-logs/<UTC>-<id>/`:

- `records.jsonl`: one fsynced line per decision (`ts, repo, path, branch, head,
  size_kb, phase, result, reason, rescued, lost, stderr`). An acted-on worktree
  gets an `intent` line before anything is copied or removed, then an `outcome`
  line (`removed` or `failed`). A skipped one gets one `outcome` line.
- `run.json`: host, options, the plan, `df_before`, `df_after`, counts,
  `freed_bytes`.
- `rescued/`: the rescued files.

Sizes come from `du -xsk` with `--size-timeout` (default 60 s); a timeout gives
`size_kb: null` and blocks nothing. A dry run writes nothing.

Exit codes: 0 planned/applied; 18 a repository was refused; 22 a removal failed.

## Config

`~/.scitex/storage/config.yaml` (or `--config PATH`), optional:

```yaml
worktree_reclaim:
  rescue: ["GITIGNORED/**", "*.ipynb"]
  protect: [keep-forever]
```

## Python API

```python
from scitex_storage import (
    WorktreeReclaimOptions, plan_worktree_reclaim, apply_worktree_reclaim,
)
from scitex_storage._transfer._worktree_git import PrState

plan = plan_worktree_reclaim(["~/proj/repo"], options=WorktreeReclaimOptions(match="agent-*"))
summary = apply_worktree_reclaim(plan)  # re-checks, rescues, removes, audits
```

`pr_lookup=lambda main_worktree: PrState(open=..., merged=...)` supplies PR
state directly instead of querying gh (used by the tests).

## Keep a repository or a worktree out of the scheduled clean-up

In the policy rule (`~/.scitex/scitex-storage/policy.<host>.yaml`):

```yaml
  - name: worktrees
    kind: worktree-reclaim
    repos: [~/proj/*]
    protect: [~/proj/raw-data*, ~/proj/app/.worktrees/live]
```

A key the rule does not know is an error. For one worktree, its owner can also run
`git worktree lock PATH`; every run respects that, also one started by hand.
An agent that is idle for longer than `min_idle` but may be resumed looks unused:
lock its worktree.
