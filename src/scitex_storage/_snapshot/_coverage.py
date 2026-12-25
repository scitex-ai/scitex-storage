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

The totals allow a small shortfall, and a whole small folder fits into it. So
every source, and every direct child folder of a source that is there before
and after the run, must also be in the snapshot, without tolerance, and must
hold a file there if it holds one live. The verdict goes into a file and a mail
that others read, so such a folder is given by its position, not by its name.
"""

from __future__ import annotations

import math
import os
import re
from dataclasses import asdict, dataclass, field, replace
from typing import Sequence

from ._restic import Repo, SnapshotError
from ._sample import stream_nodes
from ._scope import SOURCE_ITSELF, SourceCount, walk_source

#: Default tolerated shortfall, as a fraction of the live count.
DEFAULT_COVERAGE_TOLERANCE = 0.005

#: The shortfall is always allowed to reach these (files changing mid-run).
MIN_FILE_SLACK = 10
MIN_BYTE_SLACK = 64 << 20

#: Most positions of missing folders that a verdict spells out.
MAX_POSITIONS = 5

#: What is wrong with a direct child folder, for people.
FINDING_TEXT = {
    "absent": "not in snapshot",
    "without_files": "without their files",
    "unreadable": "not readable, files unknown",
}

#: Where the names are: only on the terminal of whoever runs it there.
NAMES_HINT = "names: run `snapshot count --name-folders` there"


class CoverageError(SnapshotError):
    """The snapshot was written but does not contain what the sources hold."""


@dataclass
class PathCount:
    path: str
    files: int = 0
    bytes: int = 0
    dirs: int = 0
    present: bool = False
    #: Regular files under each direct child folder, by its listed name.
    folders: dict[str, int] = field(default_factory=dict)


def _add(count: PathCount, node: dict) -> None:
    """Count one listed node if it is ``count.path`` or lies under it."""
    path = node.get("path", "")
    if path == count.path:
        count.present = True
        return
    prefix = count.path.rstrip("/") + "/"
    if not path.startswith(prefix):
        return
    count.present = True
    folder, slash, _ = path[len(prefix) :].partition("/")
    if node.get("type") == "file":
        count.files += 1
        count.bytes += int(node.get("size") or 0)
        if slash:
            count.folders[folder] = count.folders.get(folder, 0) + 1
    elif node.get("type") == "dir":
        count.dirs += 1
        if not slash:
            count.folders.setdefault(folder, 0)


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
        for count in counts.values():
            _add(count, obj)
    return snap, counts


def _slack(expected: int, tolerance: float, floor: int) -> int:
    return max(floor, math.ceil(expected * tolerance))


def _listed_name(name: str) -> str:
    """``name`` as ``restic ls --json`` prints it: each non-UTF-8 byte is U+FFFD."""
    return re.sub("[\udc80-\udcff]", "\ufffd", name)


def _positions(names: Sequence[str], after: SourceCount) -> str:
    """Where ``names`` stand among the live folders in byte order, from 1.

    ``find SRC -mindepth 1 -maxdepth 1 -type d | LC_ALL=C sort`` lists the same
    folders in the same order (hidden, excluded and mounted ones included).
    """
    order = sorted(after.folders, key=os.fsencode)
    at = sorted(order.index(name) + 1 for name in names[:MAX_POSITIONS])
    more = ", ..." if len(names) > MAX_POSITIONS else ""
    return f"(no. {', '.join(map(str, at))}{more} by name)"


def _in_scope(before: SourceCount, after: SourceCount) -> dict[str, int]:
    """Files per direct child folder that the snapshot must hold, in byte order.

    Only a folder in scope both before and after the run: one that was created,
    removed or mounted over meanwhile may be absent from the snapshot.
    """
    out = {}
    for name in sorted(after.folders, key=os.fsencode):
        files = (before.folders.get(name), after.folders[name])
        if None not in files:
            out[name] = min(files)
    return out


def folder_findings(
    snap: PathCount, before: SourceCount, after: SourceCount
) -> dict[str, list[str]]:
    """Names of the direct child folders the snapshot is not proven to hold."""
    wanted = _in_scope(before, after)
    stored = {name: snap.folders.get(_listed_name(name)) for name in wanted}
    denied = {*before.denied, *after.denied}
    return {
        "absent": [n for n in wanted if stored[n] is None],
        "without_files": [n for n in wanted if wanted[n] and stored[n] == 0],
        "unreadable": [n for n in wanted if n in denied],
    }


def _judge_folders(
    snap: PathCount, before: SourceCount, after: SourceCount
) -> tuple[dict, list[str]]:
    """(counts, problems) for the direct child folders of one source, no names."""
    findings = folder_findings(snap, before, after)
    problems = [
        f"{len(names)} folder(s) {FINDING_TEXT[kind]} {_positions(names, after)}"
        for kind, names in findings.items()
        if names
    ]
    if problems:
        problems.append(NAMES_HINT)
    facts = {f"folders_{kind}": len(names) for kind, names in findings.items()}
    return {"folders_checked": len(_in_scope(before, after)), **facts}, problems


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
    smaller of them, minus a small slack. The source itself and its direct
    child folders have no slack.
    """
    expected_files = min(before.files, after.files)
    expected_bytes = min(before.bytes, after.bytes)
    file_floor = expected_files - _slack(expected_files, tolerance, MIN_FILE_SLACK)
    byte_floor = expected_bytes - _slack(expected_bytes, tolerance, MIN_BYTE_SLACK)
    folder_facts, folder_problems = _judge_folders(snap, before, after)
    problems = []
    if not snap.present:
        problems.append("source not in snapshot")
    if SOURCE_ITSELF in (*before.denied, *after.denied):
        problems.append("source not readable, files unknown")
    if expected_files and snap.files == 0:
        problems.append("no files in snapshot")
    if snap.present:
        problems += folder_problems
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
        **folder_facts,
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
    name_folders: bool = False,
    excludes: Sequence[str] = (),
    tolerance: float = DEFAULT_COVERAGE_TOLERANCE,
) -> dict:
    """Files, bytes and dirs per path in ``snapshot``; optionally judged vs live.

    Read-only on both sides: ``restic --no-lock ls`` and a stat-only walk.
    ``ok`` is False when a path is absent from the snapshot, or (with
    ``compare_live``) when the snapshot is short of the live tree.
    ``name_folders`` adds the names behind the folder counts (``live.folders``);
    the status file never holds them.
    """
    snap, counts = snapshot_counts(repo, snapshot, paths)
    rows = []
    for path, count in counts.items():
        row: dict = asdict(count)
        del row["folders"]
        row["ok"] = count.present
        if compare_live:
            if os.path.isdir(path):
                live = walk_source(path, excludes=excludes)
                row["live"] = judge(path, count, live, live, tolerance)
                if name_folders:
                    row["live"]["folders"] = folder_findings(count, live, live)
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
