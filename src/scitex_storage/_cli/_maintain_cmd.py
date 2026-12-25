#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""``scitex-storage maintenance run`` and ``scitex-storage placement validate``."""

from __future__ import annotations

import json

import click

from ._compat import spec_command_kwargs, spec_group_kwargs
from ._exits import ReasonedExit

#: maintenance run ran and at least one due rule failed (recorded in the job status).
EXIT_MAINTAIN_RULE_FAILED = 23
#: placement validate found disposable bulk on / while scratch exists.
EXIT_MISPLACED = 24


@click.group(
    "maintenance",
    **spec_group_kwargs(summary="Policy-driven storage maintenance (remediation)."),
)
def maintenance_group() -> None:
    """Storage maintenance."""


@maintenance_group.command(
    "run",
    **spec_command_kwargs(
        summary="Run the host's maintenance policy once (hourly from a timer).",
        description=(
            "Reads ~/.scitex/scitex-storage/policy.<host>.yaml (or policy.yaml, "
            "or the built-in default), measures the watched filesystems (ok / "
            "warn at 15% free / critical at 5% by default), and runs every rule "
            "due at that level: expire idle cache/TMPDIR/scratchpad units, "
            "worktree reclaim, docker reclaim, images prune, runners prune, cache prune. Each "
            "deletion goes through the owning audited verb and its guards. Each "
            "rule's outcome is a step of the `maintain` job "
            "(runtime/jobs/maintain.json) for `alarm --job-status`. Dry-run by "
            "default; --yes applies."
        ),
        examples=(
            ("{prog} maintenance run", "show what the policy would do now"),
            (
                "{prog} maintenance run --yes --json",
                "apply (what the hourly timer runs)",
            ),
            ("{prog} maintenance run --level warn", "plan as if a disk were at warn"),
            ("{prog} maintenance run --print-default-policy", "start a host policy"),
        ),
    ),
)
@click.option("--policy", "policy_path", default=None, help="Policy YAML file.")
@click.option(
    "--level",
    type=click.Choice(["ok", "warn", "critical"]),
    default=None,
    help="Act as if at this level instead of the measured one.",
)
@click.option(
    "--kinds",
    default=None,
    help="Comma-separated rule kinds to run (e.g. expire,runners-prune for a "
    "root timer; the rest from a user timer).",
)
@click.option(
    "--job",
    default="maintain",
    show_default=True,
    help="Job status name (runtime/jobs/JOB.json); give a root timer its own.",
)
@click.option("--print-default-policy", is_flag=True, help="Print the default policy.")
@click.option("--dry-run", is_flag=True, help="Preview only (wins over --yes).")
@click.option("--yes", "-y", "confirmed", is_flag=True, help="Apply the due rules.")
@click.option("--json", "as_json", is_flag=True, help="Emit JSON.")
def maintain_cmd(
    policy_path, level, kinds, job, print_default_policy, dry_run, confirmed, as_json
) -> None:
    from .._maintain import DEFAULT_POLICY, load_policy, run_policy

    if print_default_policy:
        click.echo(DEFAULT_POLICY, nl=False)
        return
    try:
        policy = load_policy(policy_path)
    except (OSError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    selected = [k.strip() for k in kinds.split(",")] if kinds else None
    report = run_policy(
        policy,
        apply=confirmed and not dry_run,
        level=level,
        kinds=selected,
        job=job,
    )
    if as_json:
        click.echo(json.dumps(report, indent=2, default=str))
    else:
        click.echo(_human(report))
    failed = [r for r in report["rules"] if r.get("ran") and not r.get("ok")]
    if failed:
        raise ReasonedExit(
            EXIT_MAINTAIN_RULE_FAILED,
            "; ".join(f"{r['name']}: {r['detail']}" for r in failed),
        )


def _human(report: dict) -> str:
    mode = "APPLIED" if report["applied"] else "DRY-RUN"
    lines = [f"maintain ({mode}) level={report['level']} policy={report['policy']}"]
    for fs in report["filesystems"]:
        lines.append(f"  {fs['path']}: {fs['free_percent']}% free [{fs['level']}]")
    for r in report["rules"]:
        if not r.get("ran"):
            lines.append(f"  - {r['name']} ({r['kind']}): not due at this level")
            continue
        state = "ok" if r["ok"] else f"FAILED: {r['detail']}"
        lines.append(f"  - {r['name']} ({r['kind']}): {state}")
        res = r.get("result") or {}
        for path in res.get("deleted", []):
            lines.append(f"      deleted {path}")
        for item in res.get("would_delete", []):
            lines.append(f"      would delete {item['path']} ({item['bytes']} B)")
        for row in res.get("removed", []) + res.get("would_remove", []):
            verb = "removed" if "rc" in row else "would remove"
            lines.append(f"      {verb} container {row['name']}")
        for call in r.get("calls", []):
            lines.append(f"      {' '.join(call['argv'][:3])} -> exit {call['exit']}")
    return "\n".join(lines)


@click.group(
    "placement",
    **spec_group_kwargs(summary="Where disposable bulk lives (root disk vs scratch)."),
)
def placement_group() -> None:
    """Placement checks."""


@placement_group.command(
    "validate",
    **spec_command_kwargs(
        summary="Flag caches, TMPDIR, venvs, docker/containerd, runner work on /.",
        description=(
            "Read-only. When SCRATCH exists on another filesystem, lists caches "
            "(~/.cache, uv, pip), $TMPDIR, agent scratchpads, virtualenvs over "
            "1 GiB, the Docker data-root, the containerd root and CI runner "
            "work trees that still sit on /, each over 1 GiB. Also lists large "
            "home leftovers (*.pre-*, *.bak, *-old) for human review, and "
            "running database containers that use --rm, tmpfs or no named "
            "volume (a daemon restart deletes their data). Exit 24 when "
            "anything is misplaced or fragile."
        ),
        examples=(
            ("{prog} placement validate", "human report"),
            ("{prog} placement validate --json --scratch /scratch", "machine report"),
        ),
    ),
)
@click.option("--scratch", default="/scratch", show_default=True)
@click.option("--no-sizes", is_flag=True, help="Skip du (faster, no size floor).")
@click.option("--json", "as_json", is_flag=True, help="Emit JSON.")
def placement_validate_cmd(scratch, no_sizes, as_json) -> None:
    from .._maintain import check_placement
    from .._maintain._containers import DockerUnavailableError

    try:
        report = check_placement(scratch=scratch, measure_sizes=not no_sizes)
    except DockerUnavailableError as exc:
        raise click.ClickException(
            f"databases at risk cannot be checked: {exc}"
        ) from exc
    if as_json:
        click.echo(json.dumps(report, indent=2))
    else:
        lines = [f"placement validate (scratch={scratch}): {report['level']}"]
        if report.get("note"):
            lines.append(f"  {report['note']}")
        for m in report["misplaced"]:
            gib = "?" if m["bytes"] is None else f"{m['bytes'] / 2**30:.1f} GiB"
            lines.append(f"  ON ROOT  {m['kind']:<12} {gib:>10}  {m['path']}")
        for f in report["fragile_test_dbs"]:
            lines.append(
                f"  FRAGILE  test-db      {f['name']}: {'; '.join(f['reasons'])}"
            )
        for r in report["review"]:
            gib = "?" if r["bytes"] is None else f"{r['bytes'] / 2**30:.1f} GiB"
            lines.append(f"  REVIEW   leftover     {gib:>10}  {r['path']}")
        click.echo("\n".join(lines))
    if report["misplaced"] or report["fragile_test_dbs"]:
        raise SystemExit(EXIT_MISPLACED)


# EOF
