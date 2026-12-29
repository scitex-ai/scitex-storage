#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pick what a restore test restores, in bounded memory.

Measured 2026-12-04 on a prod repository of 983,709 files: reading all of
``restic ls --json`` into a list held 8.6 GB, and restoring a random sample
through one long ``--include-file`` crawled for over an hour. This module
streams the listing once, keeps a reservoir sample of files (O(sample)
memory) and a per-tenant file count (O(tenants)), and picks a tenant small
enough to restore whole. Sampled files are then fetched one by one with
``restic dump``, which reads only that file's blobs.
"""

from __future__ import annotations

import json
import random
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

from ._restic import LOCK_WAIT, Repo, SnapshotError, restic_command
from ._restic import _env as restic_env

#: A tenant is restored whole only if it holds at most this many files.
DEFAULT_MAX_TENANT_FILES = 20_000

#: A single sampled file must come back within this many seconds.
DUMP_TIMEOUT = 900.0


def stream_nodes(
    repo: Repo,
    snapshot: str = "latest",
    *,
    paths: tuple[str, ...] = (),
    extra: tuple[str, ...] = (),
) -> Iterator[dict]:
    """Yield the snapshot record and then each node of ``restic ls --json``.

    ``paths`` limits the listing to those directories (recursively).
    ``extra`` are further ``ls`` flags (e.g. ``--long``).
    Memory stays O(1) per node; the process is reaped and its exit checked.
    """
    args = ["ls", "--json", "--retry-lock", LOCK_WAIT]
    if paths:
        args += ["--recursive"]
    args += [flag for flag in extra if flag not in args]
    command = restic_command(repo, [*args, snapshot, *paths])
    # stderr goes to a file: a pipe nobody reads fills up, and both sides wait.
    with tempfile.TemporaryFile() as errors:
        proc = subprocess.Popen(
            command,
            env=restic_env(repo.password_file),
            stdout=subprocess.PIPE,
            stderr=errors,
            text=True,
        )
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    yield json.loads(line)
                except ValueError:
                    continue
        finally:
            proc.stdout.close()
            if proc.wait() != 0:
                errors.seek(0)
                message = errors.read().decode(errors="replace").strip()[-300:]
                raise SnapshotError(f"ls: {message}", code=proc.returncode)


@dataclass
class SnapshotSample:
    snapshot: dict = field(default_factory=dict)
    files_seen: int = 0
    sample: list[dict] = field(default_factory=list)
    tenant_files: dict[str, int] = field(default_factory=dict)

    def pick_tenant(self, rng: random.Random, max_files: int) -> str | None:
        """A random tenant with 1..max_files files, or None."""
        eligible = sorted(t for t, n in self.tenant_files.items() if 0 < n <= max_files)
        return rng.choice(eligible) if eligible else None


def sample_snapshot(
    repo: Repo, *, sample: int, rng: random.Random, snapshot: str = "latest"
) -> SnapshotSample:
    """One streaming pass: reservoir-sample files and count files per tenant.

    A tenant is an immediate child directory of one of the snapshot's paths.
    """
    out = SnapshotSample()
    roots: set[str] = set()
    for obj in stream_nodes(repo, snapshot):
        kind = obj.get("struct_type") or obj.get("message_type")
        if kind == "snapshot":
            out.snapshot = obj
            roots = {p.rstrip("/") for p in obj.get("paths", [])}
            continue
        if kind != "node":
            continue
        path = obj.get("path", "")
        parent = str(Path(path).parent)
        if obj.get("type") == "dir" and parent in roots:
            out.tenant_files.setdefault(path, 0)
            continue
        if obj.get("type") != "file":
            continue
        tenant = _tenant_of(path, roots)
        if tenant is not None:
            out.tenant_files[tenant] = out.tenant_files.get(tenant, 0) + 1
        out.files_seen += 1
        if len(out.sample) < sample:
            out.sample.append(obj)
        else:
            j = rng.randrange(out.files_seen)
            if j < sample:
                out.sample[j] = obj
    return out


def _tenant_of(path: str, roots: set[str]) -> str | None:
    for root in roots:
        prefix = root + "/"
        if path.startswith(prefix):
            first = path[len(prefix) :].split("/", 1)[0]
            return prefix + first if "/" in path[len(prefix) :] else None
    return None


def tenant_nodes(repo: Repo, tenant: str, snapshot: str = "latest") -> list[dict]:
    """File nodes under ``tenant`` (bounded by the tenant cap chosen earlier)."""
    return [
        obj
        for obj in stream_nodes(repo, snapshot, paths=(tenant,))
        if (obj.get("struct_type") or obj.get("message_type")) == "node"
        and obj.get("type") == "file"
        and obj.get("path", "").startswith(tenant + "/")
    ]


def dump_file(
    repo: Repo,
    path: str,
    target: Path,
    snapshot: str = "latest",
    timeout: float | None = None,
) -> None:
    """Write one file from the snapshot to ``target`` with ``restic dump``."""
    target.parent.mkdir(parents=True, exist_ok=True)
    command = restic_command(repo, ["dump", "--retry-lock", LOCK_WAIT, snapshot, path])
    try:
        with open(target, "wb") as stream:
            proc = subprocess.run(
                command,
                env=restic_env(repo.password_file),
                stdout=stream,
                stderr=subprocess.PIPE,
                text=False,
                timeout=DUMP_TIMEOUT if timeout is None else timeout,
                check=False,
            )
    except subprocess.TimeoutExpired as exc:
        target.unlink(missing_ok=True)
        raise SnapshotError(
            f"dump {path}: no result within {exc.timeout:.0f} s; restic killed"
        ) from exc
    if proc.returncode != 0:
        target.unlink(missing_ok=True)
        message = (proc.stderr or b"").decode(errors="replace").strip()[-300:]
        raise SnapshotError(f"dump {path}: {message}", code=proc.returncode)


# EOF
