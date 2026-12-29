#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""``scitex-storage job run`` -- run one scheduled step and RECORD its outcome.

A step that cannot even parse its arguments never reaches its own code, so
it cannot report itself: that is how the nightly sweep on scitex-nas-03
failed 20 nights in a row without the alarm noticing. ``job run`` invokes
the verb in-process and records the verdict -- usage error, non-zero exit,
crash, or success -- into a job status file that ``alarm --job-status``
judges. The step's own exit code is passed through unchanged.
"""

from __future__ import annotations

import traceback

import click

from .._alarm._job_status import default_job_status_path, record_job_step
from ._compat import spec_command_kwargs, spec_group_kwargs


@click.group(
    "job",
    **spec_group_kwargs(
        summary="Run scheduled steps and record their outcome for the alarm."
    ),
)
def job_group() -> None:
    """Scheduled-step bookkeeping."""


@job_group.command(
    "run",
    context_settings={"ignore_unknown_options": True, "allow_interspersed_args": False},
    **spec_command_kwargs(
        summary="Run one scitex-storage verb and record ok/failed for the alarm.",
        description=(
            "Runs `scitex-storage ARGS...` in-process and records the outcome "
            "(usage errors included) under --step in the job status file, "
            "then exits with the verb's own exit code. Point "
            "`alarm --job-status FILE` at the file: a failed step is WARN, "
            "CRITICAL if it keeps failing."
        ),
        examples=(
            (
                "{prog} job run --job tier --step sweep -- sweep-restorable "
                "--verify-remote --yes --max-bytes 4TiB",
                "nightly sweep, outcome recorded in runtime/jobs/tier.json",
            ),
        ),
    ),
)
@click.option("--job", "job", required=True, help="Job name (e.g. tier, maintain).")
@click.option("--step", "step", required=True, help="Step name within the job.")
@click.option(
    "--status-file",
    type=click.Path(dir_okay=False),
    default=None,
    help="Job status file (default: ~/.scitex/scitex-storage/runtime/jobs/JOB.json).",
)
@click.argument("argv", nargs=-1, type=click.UNPROCESSED, required=True)
def job_run_cmd(job: str, step: str, status_file: str | None, argv) -> None:
    from . import main  # imported on use: the root group imports this module lazily

    path = status_file or default_job_status_path(job)
    code, detail = _invoke(main, list(argv))
    try:
        record_job_step(path, job, step, code == 0, detail, exit_code=code)
    except OSError as exc:  # a full disk must not hide the step's own outcome
        click.echo(f"job run: could not record status in {path}: {exc}", err=True)
    if code:
        raise SystemExit(code)


def _invoke(group, argv: list[str]) -> tuple[int, str]:
    """Run ``group`` on ``argv``; return (exit code, short detail)."""
    try:
        rv = group.main(args=argv, prog_name="scitex-storage", standalone_mode=False)
    except click.exceptions.Exit as exc:
        return exc.exit_code, f"exit {exc.exit_code}"
    except click.ClickException as exc:
        exc.show()
        return exc.exit_code, f"usage: {exc.format_message()}"
    except click.exceptions.Abort:
        return 1, "aborted"
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
        reason = getattr(exc, "reason", None)
        return code, f"exit {code}: {reason}" if reason else f"exit {code}"
    except Exception as exc:  # noqa: BLE001 -- recorded, then reported as a failure
        traceback.print_exc()
        return 1, f"{type(exc).__name__}: {exc}"
    code = rv if isinstance(rv, int) else 0
    return code, "ok" if code == 0 else f"exit {code}"


# EOF
