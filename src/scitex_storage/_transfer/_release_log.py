"""Audit records for dataset release swaps, and the cheap facts they carry.

A served dataset (a local OpenAlex database, a reference index) is replaced
by building the new release beside the old one and switching a "current"
pointer. The switch is the moment that changes what every consumer reads, so
it is the step that must leave a record: who, where, when, from what, to
what, why, and how to undo it.

One JSON file per event under
``~/.scitex/scitex-storage/runtime/release-logs/``, schema
``scitex-storage.release-log/v1``. The file name (``<UTC>-<hex>``) is the
event id; ``release rollback`` and ``release list`` read these files back.

Facts recorded about each side are deliberately cheap: a stat-only walk
(entries, apparent and allocated bytes) and a fingerprint over the sorted
``(relative path, size, mtime_ns)`` listing. No file content is read, so the
record costs the same on a 400 GB release as on a fixture; the fingerprint
still changes when a file is added, removed, resized or rewritten.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import uuid
from datetime import datetime, timezone
from pathlib import Path

from ._archive_transport import _manifest_dir

SCHEMA = "scitex-storage.release-log/v1"

#: Statuses that mean "the served release changed (or was recorded as
#: changed)". Only these count as the release a rollback returns from.
APPLIED = ("swapped", "recorded")


def release_log_dir() -> Path:
    """Where release audit records live (resolved per call, like manifests)."""
    return _manifest_dir().parent / "release-logs"


def new_log_path() -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    return release_log_dir() / f"{stamp}-{uuid.uuid4().hex[:12]}.json"


def describe_side(ref: str | None) -> dict:
    """Facts about one side of a swap: a path that exists is measured; anything
    else (a database or schema name, a release id) is recorded verbatim."""
    if ref is None:
        return {"ref": None, "kind": "none"}
    if not os.path.isabs(ref) or not os.path.lexists(ref):
        return {"ref": ref, "kind": "id"}
    resolved = Path(ref).resolve()
    info = os.lstat(resolved)
    if stat.S_ISDIR(info.st_mode):
        return {
            "ref": ref,
            "resolved": str(resolved),
            "kind": "directory",
            **measure_tree(resolved),
        }
    return {
        "ref": ref,
        "resolved": str(resolved),
        "kind": "file",
        "entries": 1,
        "apparent_bytes": info.st_size,
        "allocated_bytes": info.st_blocks * 512,
        "fingerprint": _digest([("", info.st_size, info.st_mtime_ns)]),
    }


def measure_tree(root: Path) -> dict:
    """Stat-only walk that never follows symlinks or crosses filesystems."""
    device = os.lstat(root).st_dev
    rows: list[tuple[str, int, int]] = []
    apparent = allocated = 0
    stack = [root]
    while stack:
        current = stack.pop()
        info = os.lstat(current)
        apparent += info.st_size
        allocated += info.st_blocks * 512
        if current != root:
            rows.append(
                (str(current.relative_to(root)), info.st_size, info.st_mtime_ns)
            )
        if stat.S_ISDIR(info.st_mode) and info.st_dev == device:
            with os.scandir(current) as entries:
                stack.extend(Path(e.path) for e in entries)
    return {
        "entries": len(rows),
        "apparent_bytes": apparent,
        "allocated_bytes": allocated,
        "fingerprint": _digest(rows),
    }


def _digest(rows: list[tuple[str, int, int]]) -> str:
    digest = hashlib.sha256()
    for path, size, mtime in sorted(rows):
        digest.update(f"{path}\0{size}\0{mtime}\n".encode("utf-8", "surrogateescape"))
    return "sha256-listing:" + digest.hexdigest()


def list_releases(dataset: str | None = None) -> list[dict]:
    """Every readable record, newest first, optionally for one dataset."""
    directory = release_log_dir()
    if not directory.is_dir():
        return []
    records = []
    for path in sorted(directory.glob("*.json"), reverse=True):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if record.get("schema") != SCHEMA:
            continue
        if dataset is not None and record.get("dataset") != dataset:
            continue
        record.setdefault("id", path.stem)
        records.append(record)
    return records


def latest_applied(dataset: str, link: str | None = None) -> dict | None:
    """The most recent swap, rollback or record that changed ``dataset``."""
    for record in list_releases(dataset):
        if record.get("status") not in APPLIED:
            continue
        if link is not None and record.get("link") != link:
            continue
        return record
    return None


# EOF
