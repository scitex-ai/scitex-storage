#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""restic invocation: binary lookup, repository handle, errors, JSON parsing.

THE PASSWORD IS NEVER READ HERE. Callers pass a password FILE; it reaches
restic as ``RESTIC_PASSWORD_FILE`` and nothing in this package opens it. Any
inherited ``RESTIC_PASSWORD``/``RESTIC_PASSWORD_COMMAND``/``RESTIC_REPOSITORY``
is dropped so the file and the explicit ``-r`` are the only sources.
"""

from __future__ import annotations

import datetime
import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from typing import Callable, Sequence

#: Environment override for the restic binary (absolute path).
RESTIC_ENV = "SCITEX_STORAGE_RESTIC"

#: restic's own exit codes that carry meaning for us.
RESTIC_EXIT_INCOMPLETE = 3  # snapshot written, but some files were unreadable
RESTIC_EXIT_NO_REPO = 10
RESTIC_EXIT_LOCKED = 11
RESTIC_EXIT_BAD_PASSWORD = 12

#: How long to wait for another restic process's lock before failing.
LOCK_WAIT = "10m"

Runner = Callable[..., subprocess.CompletedProcess]


class SnapshotError(RuntimeError):
    """restic failed or a precondition did not hold. ``code`` is restic's rc."""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


class SnapshotRefused(SnapshotError):
    """A plan refused before any byte moved. The reason is the message."""


def now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def restic_binary() -> str:
    """The restic executable: ``$SCITEX_STORAGE_RESTIC`` or ``restic`` on PATH.

    Missing restic refuses loudly; there is no fallback engine.
    """
    override = os.environ.get(RESTIC_ENV)
    if override:
        if not os.access(override, os.X_OK):
            raise SnapshotError(f"${RESTIC_ENV}={override} is not executable")
        return override
    found = shutil.which("restic")
    if not found:
        raise SnapshotError(
            "restic not found on PATH. Install the static release binary "
            "(https://github.com/restic/restic/releases, verify SHA256SUMS) or "
            f"set ${RESTIC_ENV} to its absolute path."
        )
    return found


@dataclass(frozen=True)
class Repo:
    """A restic repository and how to open it.

    ``location`` is anything restic accepts (a local path, ``sftp:host:/path``).
    ``options`` are passed as ``-o KEY=VALUE`` (e.g. ``sftp.args=-i KEY``).
    ``no_lock`` opens it without restic's lock files: for READ-ONLY access to a
    mirror (read-only sftp, append-only or read-only mount) that refuses the
    lock file restic would write. Only reading verbs may use it.
    """

    location: str
    password_file: str
    options: tuple[str, ...] = ()
    no_lock: bool = False

    @property
    def is_local(self) -> bool:
        head = self.location.split("/", 1)[0]
        return ":" not in head


def restic_command(repo: Repo, args: Sequence[str]) -> list[str]:
    """``restic -r REPO [-o OPT]... [--no-lock] ARGS`` as an argv list.

    With ``repo.no_lock`` a ``--retry-lock WAIT`` pair in ``args`` is dropped:
    there is no lock to wait for, and restic refuses the two together.
    """
    command = [restic_binary(), "-r", repo.location]
    for option in repo.options:
        command += ["-o", option]
    args = list(args)
    if repo.no_lock:
        command.append("--no-lock")
        if "--retry-lock" in args:
            at = args.index("--retry-lock")
            del args[at : at + 2]
    return command + args


def _env(password_file: str) -> dict:
    env = dict(os.environ)
    for inherited in (
        "RESTIC_PASSWORD",
        "RESTIC_PASSWORD_COMMAND",
        "RESTIC_REPOSITORY",
    ):
        env.pop(inherited, None)
    env["RESTIC_PASSWORD_FILE"] = str(password_file)
    return env


#: Exit code recorded for a run that hit its time limit (as ``timeout(1)``).
TIMEOUT_CODE = 124


def run_restic(
    repo: Repo,
    args: Sequence[str],
    *,
    timeout: float | None = None,
    runner: Runner = subprocess.run,
) -> subprocess.CompletedProcess:
    """Run ``restic -r REPO [-o OPT]... ARGS`` with the password file.

    Running into ``timeout`` raises :class:`SnapshotError`, so every verb
    records it like any other failure of restic.
    """
    try:
        return runner(
            restic_command(repo, args),
            env=_env(repo.password_file),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise SnapshotError(
            f"{args[0]}: stopped after its time limit of {timeout} s",
            code=TIMEOUT_CODE,
        ) from exc


def error_text(result: subprocess.CompletedProcess) -> str:
    """restic's own error message (last lines only, never the environment)."""
    lines = [ln for ln in (result.stderr or "").splitlines() if ln.strip()]
    for line in reversed(lines):
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get("message_type") == "exit_error":
            return str(obj.get("message", "")).strip()
    return " | ".join(lines[-3:]) or f"restic exited {result.returncode}"


def checked(
    result: subprocess.CompletedProcess, what: str
) -> subprocess.CompletedProcess:
    """Raise :class:`SnapshotError` naming ``what`` unless restic exited 0."""
    if result.returncode != 0:
        raise SnapshotError(f"{what}: {error_text(result)}", code=result.returncode)
    return result


def json_lines(text: str) -> list[dict]:
    """Parse restic's line-delimited JSON, skipping progress/non-JSON lines."""
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def latest_snapshot(repo: Repo, *, runner: Runner = subprocess.run) -> dict | None:
    """The newest snapshot's JSON record, or None for an empty repository."""
    result = checked(
        run_restic(
            repo,
            ["snapshots", "--json", "--latest", "1", "--retry-lock", LOCK_WAIT],
            runner=runner,
        ),
        "snapshots",
    )
    try:
        snaps = json.loads(result.stdout or "[]") or []
    except ValueError as exc:
        raise SnapshotError(f"snapshots: unparseable output ({exc})") from exc
    if not snaps:
        return None
    return max(snaps, key=lambda s: s.get("time", ""))


# EOF
