#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""``placement validate``: disposable bulk sitting on the root disk while a
larger scratch filesystem exists.

WHY (2026-12-17, scitex-compute-02 at 92% on /): the root disk held the
containerd image store, a 15 G uv cache, 80 G of agent scratchpads and the
CI runners' work trees, while /scratch existed for exactly that. Nothing
said so until / was nearly full. This check names each misplaced item so the
fix is a move, not a hunt.

Checked (each only when it resolves onto the root filesystem and the
scratch root is a different filesystem):

* caches: ``$XDG_CACHE_HOME`` or ``~/.cache``, ``$UV_CACHE_DIR`` or
  ``~/.cache/uv``, ``$PIP_CACHE_DIR`` or ``~/.cache/pip``;
* ``$TMPDIR`` (when set) and agent scratchpads (``~/.cache/tmp/claude-*``);
* virtualenvs larger than 1 GiB directly under ``~`` or
  ``~/proj/*`` (``.venv``, ``.venv-*``, ``venv*``);
* the Docker data-root and the containerd root;
* CI runner work trees (``~/actions-runner*/_work``).

Also flagged for REVIEW (never acted on): large top-level leftover copies in
the home directory -- names matching ``*.pre-*``, ``*.bak``, ``*-old``,
``*.old`` -- because a forgotten 600 G resync backup is a decision for a
human, not a cache.
"""

from __future__ import annotations

import fnmatch
import glob
import json
import os
import re
import subprocess
from pathlib import Path

from ._containers import fragile_test_dbs

#: Below this an item is not worth a move (applies to every kind).
MIN_BYTES = 1 << 30
LEFTOVER_MIN_BYTES = 10 << 30
LEFTOVER_PATTERNS = ("*.pre-*", "*.bak", "*.bak-*", "*-old", "*.old", "*.orig")


def _dev(path: str) -> int | None:
    try:
        return os.stat(path).st_dev
    except OSError:
        return None


def _du_bytes(path: str, timeout: float = 120.0) -> int | None:
    try:
        out = subprocess.run(
            ["du", "-sxb", path], capture_output=True, text=True, timeout=timeout
        )
        return int(out.stdout.split()[0])
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return None


def _docker_root() -> str | None:
    try:
        cfg = json.loads(Path("/etc/docker/daemon.json").read_text())
        return cfg.get("data-root") or "/var/lib/docker"
    except (OSError, ValueError):
        return "/var/lib/docker" if os.path.isdir("/var/lib/docker") else None


def _containerd_root() -> str | None:
    try:
        text = Path("/etc/containerd/config.toml").read_text()
        m = re.search(r'^\s*root\s*=\s*"([^"]+)"', text, re.M)
        if m:
            return m.group(1)
    except OSError:
        pass
    return "/var/lib/containerd" if os.path.isdir("/var/lib/containerd") else None


def _candidates(home: Path) -> list[tuple[str, str]]:
    env = os.environ
    cache = env.get("XDG_CACHE_HOME") or str(home / ".cache")
    items = [
        ("cache", cache),
        ("uv-cache", env.get("UV_CACHE_DIR") or f"{cache}/uv"),
        ("pip-cache", env.get("PIP_CACHE_DIR") or f"{cache}/pip"),
    ]
    if env.get("TMPDIR"):
        items.append(("tmpdir", env["TMPDIR"]))
    items += [("scratchpads", p) for p in glob.glob(f"{cache}/tmp/claude-*")]
    for pattern in (".venv", ".venv-*", "venv*"):
        items += [("venv", p) for p in glob.glob(str(home / pattern))]
        items += [("venv", p) for p in glob.glob(str(home / "proj" / "*" / pattern))]
    for name, root in (("docker", _docker_root()), ("containerd", _containerd_root())):
        if root:
            items.append((name, root))
    items += [
        ("runner-work", p) for p in glob.glob(str(home / "actions-runner*" / "_work"))
    ]
    return items


def check_placement(
    *,
    scratch: str = "/scratch",
    home: str | None = None,
    measure_sizes: bool = True,
    containers: list[dict] | None = None,
) -> dict:
    """Misplaced disposable bulk, fragile test databases and home leftovers.

    ``containers`` is a ``docker inspect`` list; ``None`` reads the live
    daemon. Read-only.
    """
    home_path = Path(home or Path.home())
    root_dev, scratch_dev = _dev("/"), _dev(scratch)
    fragile = fragile_test_dbs(containers)
    report = {
        "scratch": scratch,
        "scratch_exists": scratch_dev is not None,
        "misplaced": [],
        "fragile_test_dbs": fragile,
        "review": [],
        "level": "warn" if fragile else "ok",
    }
    if scratch_dev is None or scratch_dev == root_dev:
        report["note"] = (
            f"{scratch} missing or on the root filesystem; nothing to compare"
        )
        return report
    seen: set[str] = set()
    for kind, path in _candidates(home_path):
        real = os.path.realpath(path)
        if real in seen or not os.path.isdir(real):
            continue
        seen.add(real)
        if _dev(real) != root_dev:
            continue
        size = _du_bytes(real) if measure_sizes else None
        if size is not None and size < MIN_BYTES:
            continue
        report["misplaced"].append({"kind": kind, "path": path, "bytes": size})
    try:
        entries = sorted(home_path.iterdir())
    except OSError:
        entries = []
    for entry in entries:
        if not any(fnmatch.fnmatch(entry.name, pat) for pat in LEFTOVER_PATTERNS):
            continue
        if entry.is_symlink():
            continue
        size = _du_bytes(str(entry), timeout=600) if measure_sizes else None
        if size is None or size >= LEFTOVER_MIN_BYTES:
            report["review"].append({"path": str(entry), "bytes": size})
    if report["misplaced"]:
        report["level"] = "warn"
    return report


# EOF
