#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""``scitex-storage worktree reclaim`` -- remove finished linked git worktrees.

The CLI over :mod:`.._transfer._worktree_reclaim`. Dry-run by default: the
plan lists every candidate with the gates it fails and the ignored files that
would be rescued or lost. ``--yes`` re-checks every gate right before each
removal, rescues, removes and audits.

EXIT CODES:

  0   planned or applied (skipping a worktree is a normal outcome)
  18  refused: a repository could not be evaluated (e.g. PR state unknown)
      and nothing in it was removed
  22  at least one removal failed (see the audit record)
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import click

from ._compat import spec_command_kwargs, spec_group_kwargs

EXIT_REFUSED = 18
EXIT_REMOVAL_FAILED = 22
CONFIG_SECTION = "worktree_reclaim"
_UNITS = {"": 1, "s": 1, "m": 60, "h": 3_600, "d": 86_400}


def parse_duration(text: str) -> float:
    """``90``, ``30m``, ``2h``, ``1d`` -> seconds."""
    found = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*", str(text))
    if not found:
        raise click.BadParameter(f"not a duration: {text!r} (use e.g. 90, 30m, 2h, 1d)")
    return float(found.group(1)) * _UNITS[found.group(2)]


def load_section(config_path) -> dict:
    """The ``worktree_reclaim`` section of the storage config, or ``{}``.

    Optional: a missing file or section means the built-in defaults.
    """
    path = Path(config_path).expanduser()
    if not path.is_file():
        return {}
    import yaml

    data = yaml.safe_load(path.read_text()) or {}
    section = data.get(CONFIG_SECTION) or {}
    if not isinstance(section, dict):
        raise click.BadParameter(f"{path}: `{CONFIG_SECTION}` must be a mapping")
    return section


def _read_protect_file(path) -> list[str]:
    lines = Path(path).expanduser().read_text().splitlines()
    return [
        ln.strip() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")
    ]


@click.group(
    "worktree",
    **spec_group_kwargs(summary="Linked git worktree housekeeping."),
)
def worktree_group() -> None:
    pass


@worktree_group.command(
    "reclaim",
    **spec_command_kwargs(
        summary="Remove finished linked worktrees: gated, rescued, audited.",
        description=(
            "Candidates are the linked worktrees of each REPO (default: the "
            "repository of the current directory) under --under (default "
            "<repo>/.worktrees/) whose basename matches --match. Never the main "
            "worktree, never the one the command runs from, never a --protect'ed "
            "worktree or anything nested beneath it. A worktree is removed only "
            "when ALL hold: clean `git status`; no commit outside --remote (or "
            "its branch's PR is merged); no process using it; no open PR (gh; "
            "when GitHub cannot be asked, an answer stored by an earlier run counts "
            "up to --pr-state-max-age; without one the repo is refused unless "
            "--no-pr-check); idle for "
            "--min-idle (last commit / last reflog entry / gitdir HEAD, never the "
            "index); not locked; contains no other worktree or repository. "
            "Nested worktrees go first, so an emptied parent follows in the same "
            "run. Ignored files matching --rescue (default GITIGNORED/**, or "
            "`worktree_reclaim.rescue` in the storage config) are copied into "
            "the run's audit dir; a worktree holding any other ignored file that "
            "is not a cache is kept unless --allow-lost. With "
            "--yes every gate is checked again right before each `git worktree "
            "remove` (never --force), then `git worktree prune`. Branches are "
            "never deleted. Audit: ~/.scitex/scitex-storage/runtime/"
            "worktree-reclaim-logs/<run>/ (records.jsonl, run.json with df "
            "before/after, rescued/). Defaults to a dry-run.",
        ),
        examples=(
            ("{prog} worktree reclaim ~/proj/repo --match 'agent-*'", "plan only"),
            (
                "{prog} worktree reclaim ~/proj/* --protect keep-me --min-idle 6h --yes",
                "re-check, rescue, remove, audit",
            ),
            ("{prog} worktree reclaim . --json", "machine-readable plan"),
        ),
    ),
)
@click.argument("repos", nargs=-1, type=click.Path(file_okay=False))
@click.option(
    "--under",
    type=click.Path(),
    help="Only worktrees beneath this dir [default: <repo>/.worktrees].",
)
@click.option("--match", "match", help="Glob on the worktree basename, e.g. 'agent-*'.")
@click.option(
    "--protect",
    multiple=True,
    help="Worktree name or path to keep, with everything nested in it (repeatable).",
)
@click.option(
    "--protect-file",
    type=click.Path(dir_okay=False),
    help="File of --protect entries, one per line.",
)
@click.option(
    "--min-idle",
    default="2h",
    show_default=True,
    help="Minimum idle time (90, 30m, 2h, 1d).",
)
@click.option(
    "--remote",
    default="origin",
    show_default=True,
    help="Remote whose refs count as pushed.",
)
@click.option(
    "--rescue",
    "rescue",
    multiple=True,
    help="Glob of ignored paths to copy out before removal (repeatable; replaces the configured list).",
)
@click.option(
    "--no-pr-check",
    is_flag=True,
    help="Do not refuse a repo whose PR state cannot be read.",
)
@click.option(
    "--pr-state-max-age",
    default="1d",
    show_default=True,
    help="When GitHub cannot be asked, use an answer stored by an earlier run up "
    "to this age (0: never).",
)
@click.option(
    "--strict-holders",
    is_flag=True,
    help="Also refuse when some process could not be inspected.",
)
@click.option(
    "--allow-lost",
    is_flag=True,
    help="Also remove worktrees holding ignored files that are neither rescued "
    "nor a cache. They are deleted for good.",
)
@click.option(
    "--size-timeout",
    default=60.0,
    show_default=True,
    help="Seconds allowed for each `du` (sizes are informational).",
)
@click.option(
    "--config",
    "config_path",
    default="~/.scitex/storage/config.yaml",
    show_default=True,
    help="Storage config holding a `worktree_reclaim:` section.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Preview only (explicit spelling of the default; wins over --yes).",
)
@click.option("--yes", "-y", "confirmed", is_flag=True, help="Actually remove.")
@click.option("--json", "as_json", is_flag=True, help="Emit JSON instead of text.")
@click.pass_context
def reclaim_worktrees_cmd(
    ctx,
    repos,
    under,
    match,
    protect,
    protect_file,
    min_idle,
    remote,
    rescue,
    no_pr_check,
    pr_state_max_age,
    strict_holders,
    allow_lost,
    size_timeout,
    config_path,
    dry_run,
    confirmed,
    as_json,
) -> None:  # noqa: E501
    from .._transfer._worktree_reclaim import (
        WorktreeReclaimOptions,
        apply_worktree_reclaim,
        plan_worktree_reclaim,
    )
    from .._transfer._worktree_rescue import DEFAULT_RESCUE

    as_json = as_json or bool((ctx.find_root().obj or {}).get("as_json"))
    section = load_section(config_path)
    protected = [*section.get("protect", []), *protect]
    if protect_file:
        protected += _read_protect_file(protect_file)
    options = WorktreeReclaimOptions(
        under=under,
        match=match,
        protect=tuple(str(p) for p in protected),
        min_idle=parse_duration(min_idle),
        rescue=tuple(rescue or section.get("rescue") or DEFAULT_RESCUE),
        remote=remote,
        pr_check=not no_pr_check,
        pr_state_max_age=parse_duration(pr_state_max_age),
        strict_holders=strict_holders,
        allow_lost=allow_lost,
        size_timeout=size_timeout,
    )
    plan = plan_worktree_reclaim(list(repos) or None, options=options)
    applied = None
    if confirmed and not dry_run:
        applied = apply_worktree_reclaim(plan)
    payload = {**plan.to_dict(), "applied": applied is not None, "audit": applied}
    click.echo(
        json.dumps(payload, indent=2, default=str) if as_json else _format(payload)
    )
    if applied and applied["counts"]["failed"]:
        raise SystemExit(EXIT_REMOVAL_FAILED)
    if plan.refusals:
        raise SystemExit(EXIT_REFUSED)


@worktree_group.command(
    "store-pr-states",
    **spec_command_kwargs(
        summary="Ask GitHub for open PRs and store the answers for later runs.",
        description=(
            "For each REPO, stores the branches with an open PR and the time of "
            "the answer. A `worktree reclaim` that cannot ask GitHub, such as a "
            "timer without a sign-in, then uses them up to --pr-state-max-age. "
            "Run it from a session that is signed in to gh. Only branch names "
            "are stored. `worktree reclaim` stores its answers too.",
        ),
        examples=(("{prog} worktree store-pr-states ~/proj/*", "one answer per repository"),),
    ),
)
@click.argument("repos", nargs=-1, required=True, type=click.Path())
@click.option("--json", "as_json", is_flag=True, help="Emit JSON instead of text.")
@click.pass_context
def store_pr_states_cmd(ctx, repos, as_json) -> None:
    from .._transfer._worktree_git import gh_pr_state
    from .._transfer._worktree_pr_states import store_pr_state

    as_json = as_json or bool((ctx.find_root().obj or {}).get("as_json"))
    rows = []
    for repo in repos:
        path = Path(repo).expanduser()
        if not (path / ".git").exists():
            continue  # `~/proj/*` also names plain folders
        state = gh_pr_state(path)
        if state.open is not None:
            store_pr_state(path, state)
        n = None if state.open is None else len(state.open)
        rows.append({"repo": str(path), "open": n, "error": state.error})
    failed = [r for r in rows if r["open"] is None]
    if as_json:
        click.echo(json.dumps({"repos": rows, "failed": len(failed)}, indent=2))
    else:
        for r in failed:
            click.echo(f"  NOT STORED {r['repo']}: {r['error']}")
        click.echo(f"  stored: {len(rows) - len(failed)} of {len(rows)} repositories")
    if failed:
        raise SystemExit(EXIT_REFUSED)


def _format(p: dict) -> str:
    gib = 1024**2  # size_kb -> GiB
    lines = ["scitex-storage worktree reclaim"]
    lines += [f"  REFUSED {repo}: {why}" for repo, why in p["refusals"].items()]
    for w in p["worktrees"]:
        size = f"{w['size_kb'] / gib:.2f} GiB" if w["size_kb"] is not None else "size ?"
        mark = "REMOVE" if w["eligible"] else "skip  "
        lines.append(f"  {mark} {w['path']}  [{w['branch'] or 'detached'}]  {size}")
        lines += [f"           - {r}" for r in w["reasons"]]
        lines += [f"           note: {n}" for n in w["notes"]]
        if w["rescue"]:
            lines.append(
                f"           rescue: {len(w['rescue'])} file(s), {w['rescue_bytes']:,} bytes"
            )
        lines += [
            f"           lost (ignored, not rescued): {item}" for item in w["lost"]
        ]
    lines.append(
        f"  eligible: {p['eligible']}  ({p['eligible_size_kb'] / gib:.2f} GiB)"
    )
    audit = p["audit"]
    if audit is None:
        lines.append("  (dry-run -- pass --yes to re-check, rescue, remove and audit)")
    else:
        c = audit["counts"]
        lines.append(
            f"  removed {c['removed']}, skipped {c['skipped']}, failed {c['failed']}; "
            f"freed {audit['freed_bytes'] / 1024**3:.2f} GiB; audit {audit['log_dir']}"
        )
    return "\n".join(lines)


# EOF
