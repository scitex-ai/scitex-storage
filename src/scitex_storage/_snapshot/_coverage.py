#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Does a snapshot contain what it should? Counts from ``restic ls``, no restore.

On 2026-12-05 a nightly snapshot of a 133,988-file source held 31,266
directories and 0 files, and the run reported success (see ``_scope``). A
summary line from restic cannot catch that: restic counted what it chose to
read. This module reads the written snapshot back, as a listing only
(``restic --no-lock ls --json --long --recursive ID``, unfiltered, because
``ls`` with a path filter lists directories only in restic 0.19), and
aggregates regular files and bytes per path prefix. :func:`judge` compares
those counts with a live count and decides.
"""

from __future__ import annotations

import math
import os
from dataclasses import asdict, dataclass, replace
from typing import Sequence

from ._restic import Repo, SnapshotError
from ._sample import stream_nodes
from ._scope import SourceCount, walk_source

#: Default tolerated shortfall, as a fraction of the live count.
DEFAULT_COVERAGE_TOLERANCE = 0.005

#: The shortfall is always allowed to reach these (files changing mid-run).
MIN_FILE_SLACK = 10
MIN_BYTE_SLACK = 64 << 20


class CoverageError(SnapshotError):
    """The snapshot was written but does not contain what the sources hold."""


@dataclass
class PathCount:
    path: str
    files: int = 0
    bytes: int = 0
    dirs: int = 0
    present: bool = False


def _owner(path: str, prefixes: list[str]) -> str | None:
    """The longest prefix that ``path`` equals or lies under."""
    best = None
    for prefix in prefixes:
        if path == prefix or path.startswith(prefix.rstrip("/") + "/"):
            if best is None or len(prefix) > len(best):
                best = prefix
    return best


def snapshot_counts(
    repo: Repo, snapshot: str, paths: Sequence[str] = ()
) -> tuple[dict, dict[str, PathCount]]:
    """(snapshot record, counts per path) from one streaming ``restic ls``.

    ``paths`` default to the snapshot's own source paths. Opens the repository
    without restic's locks: this only reads.
    """
    reader = replace(repo, no_lock=True)
    wanted = [p.rstrip("/") or "/" for p in paths]
    counts: dict[str, PathCount] = {p: PathCount(p) for p in wanted}
    snap: dict = {}
    for obj in stream_nodes(reader, snapshot, extra=("--long", "--recursive")):
        kind = obj.get("struct_type") or obj.get("message_type")
        if kind == "snapshot":
            snap = obj
            if not wanted:
                wanted = [p.rstrip("/") or "/" for p in obj.get("paths", [])]
                counts = {p: PathCount(p) for p in wanted}
            continue
        if kind != "node":
            continue
        path = obj.get("path", "")
        owner = _owner(path, wanted)
        if owner is None:
            continue
        count = counts[owner]
        count.present = True
        if path == owner:
            continue
        if obj.get("type") == "file":
            count.files += 1
            count.bytes += int(obj.get("size") or 0)
        elif obj.get("type") == "dir":
            count.dirs += 1
    return snap, counts


def _slack(expected: int, tolerance: float, floor: int) -> int:
    return max(floor, math.ceil(expected * tolerance))


def judge(
    source: str,
    snap: PathCount,
    before: SourceCount,
    after: SourceCount,
    tolerance: float = DEFAULT_COVERAGE_TOLERANCE,
) -> dict:
    """One source's coverage verdict as a JSON-ready dict.

    The live count is taken before and after the backup; files that came or
    went during the run make the two differ, so the snapshot is held to the
    smaller of them, minus a small slack.
    """
    expected_files = min(before.files, after.files)
    expected_bytes = min(before.bytes, after.bytes)
    file_floor = expected_files - _slack(expected_files, tolerance, MIN_FILE_SLACK)
    byte_floor = expected_bytes - _slack(expected_bytes, tolerance, MIN_BYTE_SLACK)
    problems = []
    if expected_files and snap.files == 0:
        problems.append("no files in snapshot")
    if snap.files < file_floor:
        problems.append(f"files {snap.files} < {file_floor}")
    if snap.bytes < byte_floor:
        problems.append(f"bytes {snap.bytes} < {byte_floor}")
    return {
        "source": source,
        "ok": not problems,
        "problems": problems,
        "snapshot_files": snap.files,
        "snapshot_bytes": snap.bytes,
        "snapshot_dirs": snap.dirs,
        "live_files_before": before.files,
        "live_files_after": after.files,
        "live_bytes_before": before.bytes,
        "live_bytes_after": after.bytes,
        "tolerance": tolerance,
    }


def coverage_report(
    repo: Repo,
    snapshot: str = "latest",
    paths: Sequence[str] = (),
    *,
    compare_live: bool = False,
    excludes: Sequence[str] = (),
    tolerance: float = DEFAULT_COVERAGE_TOLERANCE,
) -> dict:
    """Files, bytes and dirs per path in ``snapshot``; optionally judged vs live.

    Read-only on both sides: ``restic --no-lock ls`` and a stat-only walk.
    ``ok`` is False when a path is absent from the snapshot, or (with
    ``compare_live``) when the snapshot is short of the live tree.
    """
    snap, counts = snapshot_counts(repo, snapshot, paths)
    rows = []
    for path, count in counts.items():
        row: dict = asdict(count)
        row["ok"] = count.present
        if compare_live:
            if os.path.isdir(path):
                live = walk_source(path, excludes=excludes)
                row["live"] = judge(path, count, live, live, tolerance)
            else:
                row["live"] = {"ok": False, "problems": ["not a live directory"]}
            row["ok"] = row["ok"] and row["live"]["ok"]
        rows.append(row)
    return {
        "snapshot": snap.get("short_id") or snapshot,
        "snapshot_time": snap.get("time"),
        "ok": all(r["ok"] for r in rows),
        "paths": rows,
    }


def summarize(verdicts: Sequence[dict]) -> str:
    """One line per source, the failing ones first, for status and alarm."""
    ordered = sorted(verdicts, key=lambda v: v["ok"])
    parts = []
    for v in ordered:
        mark = "ok" if v["ok"] else "MISSING " + ", ".join(v["problems"])
        parts.append(
            f"{v['source']}: snapshot {v['snapshot_files']} files/"
            f"{v['snapshot_bytes']} B vs live "
            f"{min(v['live_files_before'], v['live_files_after'])} files/"
            f"{min(v['live_bytes_before'], v['live_bytes_after'])} B ({mark})"
        )
    return "; ".join(parts)


# EOF
