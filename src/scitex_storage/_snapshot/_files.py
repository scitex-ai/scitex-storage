#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Is every single file of a directory in the snapshot, readable and equal?

``create`` compares counts and allows a small shortfall; ``restore-test`` proves
a sample. Neither is enough before originals are deleted. This check streams the
directory back out of the repository (``restic dump --archive tar``), so every
stored byte is read and decrypted, hashes each file, and compares it with the
file on disk. Nothing is written except the list.

A file on disk is ``verified`` only when the stored content has the same sha256.
The list says what was true when it was made: whoever deletes a file must first
see that it still has the listed ``sha256``.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from ._restic import (
    LOCK_WAIT,
    Repo,
    SnapshotError,
    SnapshotRefused,
    restic_command,
)
from ._restic import _env as restic_env
from ._restore import _sha256, list_nodes
from ._status import run_log

#: Why a file is not verified.
NOT_IN_SNAPSHOT = "not in the snapshot"
CONTENT_DIFFERS = "content differs from the snapshot"
NOT_REGULAR = "not a regular file"
UNREADABLE = "cannot be read on disk"
#: Stored, but there is no original to compare with (already deleted).
NOT_ON_DISK = "not on disk"


@dataclass
class FilesReport:
    snapshot: str
    path: str
    rows: list[dict] = field(default_factory=list)

    @property
    def verified(self) -> int:
        return sum(r["verified"] for r in self.rows)

    @property
    def on_disk(self) -> int:
        return sum(r["reason"] != NOT_ON_DISK for r in self.rows)

    @property
    def ok(self) -> bool:
        """Every entry on disk is verified, and there is at least one."""
        return self.on_disk > 0 and self.verified == self.on_disk

    def summary(self) -> str:
        reasons: dict[str, int] = {}
        for row in self.rows:
            if not row["verified"]:
                reasons[row["reason"]] = reasons.get(row["reason"], 0) + 1
        rest = "".join(f"; {n} {reason}" for reason, n in sorted(reasons.items()))
        return f"{self.verified}/{self.on_disk} files on disk verified{rest}"


def _hash_stream(stream) -> str:
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1 << 20), b""):
        digest.update(block)
    return digest.hexdigest()


def stored_hashes(repo: Repo, snapshot: str, path: str) -> dict[str, str]:
    """``{absolute path: sha256}`` of every regular file under ``path``, read back."""
    args = ["dump", "--archive", "tar", "--retry-lock", LOCK_WAIT, snapshot, path]
    out: dict[str, str] = {}
    with tempfile.TemporaryFile() as errors:
        proc = subprocess.Popen(
            restic_command(repo, args),
            env=restic_env(repo.password_file),
            stdout=subprocess.PIPE,
            stderr=errors,
        )
        broken = None
        try:
            with tarfile.open(fileobj=proc.stdout, mode="r|") as archive:
                for member in archive:
                    if member.isreg():
                        name = "/" + member.name.lstrip("/")
                        out[name] = _hash_stream(archive.extractfile(member))
        except tarfile.TarError as exc:
            broken = exc
        finally:
            if broken is not None:
                proc.kill()
            proc.stdout.close()
            code = proc.wait()
        errors.seek(0)
        message = errors.read().decode(errors="replace").strip()[-300:]
    if code != 0 or broken is not None:
        raise SnapshotError(f"dump {path}: {message or broken}", code=code)
    return out


def _live_entries(root: Path) -> list[Path]:
    """Everything below ``root`` that is not a directory (links are not followed)."""

    def stop(error: OSError):
        raise SnapshotError(f"cannot list {error.filename}: {error.strerror}")

    out = []
    for dirpath, dirnames, filenames in os.walk(root, onerror=stop):
        here = Path(dirpath)
        out += [here / d for d in dirnames if (here / d).is_symlink()]
        out += [here / name for name in filenames]
    return sorted(out)


def _judge(path: Path, stored: dict[str, str]) -> dict:
    row = {"path": str(path), "sha256": None, "size": None, "verified": False}
    if path.is_symlink() or not path.is_file():
        return {**row, "reason": NOT_REGULAR}
    try:
        row["size"] = path.stat().st_size
        row["sha256"] = _sha256(path)
    except OSError:
        return {**row, "reason": UNREADABLE}
    kept = stored.get(str(path))
    if kept is None:
        return {**row, "reason": NOT_IN_SNAPSHOT}
    if kept != row["sha256"]:
        return {**row, "reason": CONTENT_DIFFERS}
    return {**row, "verified": True, "reason": ""}


def validate_files(repo: Repo, path: str | Path, *, snapshot: str = "latest") -> FilesReport:
    """Read every file under ``path`` back from ``snapshot`` and compare it."""
    root = Path(path)
    if not root.is_absolute() or not root.is_dir() or root.resolve() != root:
        raise SnapshotRefused(
            f"{path} must be the absolute path of an existing directory, without links"
        )
    snap, nodes = list_nodes(repo, snapshot)
    snapshot_id = str(snap.get("id") or "")
    if not snapshot_id:
        raise SnapshotError(f"no snapshot {snapshot} in {repo.location}")
    listed = {
        n["path"]
        for n in nodes
        if n.get("type") == "file" and Path(n["path"]).is_relative_to(root)
    }
    stored = stored_hashes(repo, snapshot_id, str(root)) if listed else {}
    unread = listed - stored.keys()
    if unread:
        raise SnapshotError(
            f"{len(unread)} listed files did not come back, e.g. {min(unread)}"
        )
    live = _live_entries(root)
    rows = [_judge(entry, stored) for entry in live]
    names = {str(entry) for entry in live}
    rows += [
        {"path": p, "sha256": h, "size": None, "verified": False, "reason": NOT_ON_DISK}
        for p, h in sorted(stored.items())
        if p not in names
    ]
    report = FilesReport(snapshot_id[:8], str(root), rows)
    run_log(
        "snapshot-validate-files",
        {
            "repo": repo.location,
            "snapshot": report.snapshot,
            "path": report.path,
            "status": "completed" if report.ok else "failed",
            "summary": report.summary(),
        },
    )
    return report


def write_list(report: FilesReport, target: str | Path) -> Path:
    """One JSON object per line, readable by the owner only; replaces atomically."""
    target = Path(target)
    handle, draft = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            for row in report.rows:
                facts = {"snapshot": report.snapshot, **row}
                stream.write(json.dumps(facts, ensure_ascii=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(draft, target)
    except BaseException:
        Path(draft).unlink(missing_ok=True)
        raise
    return target


# EOF
