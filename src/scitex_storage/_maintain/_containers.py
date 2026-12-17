#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Long-lived test database containers: reclaim the abandoned, flag the fragile.

WHY (scitex-compute-02, 2026-12-17): agents start throwaway Postgres
containers for tests (``hubtest-pg-*``) and never stop them -- 36 were still
running, some for three weeks, plus several created and never started. When
the containerd store was moved, the daemon restart removed every container
started with ``--rm``, and one test database that an agent was still using
(``clewtest-pg-sentence``) was lost. Two rules follow:

* ``stale-containers`` (a maintain rule): a container whose name matches
  the rule's patterns, created more than ``older_than_days`` ago, not started
  within ``recent_hours``, and whose published host port no live process
  references (no agent or test runner pointing at it) is removed together
  with its volumes -- after an audit record is written.
* :func:`fragile_test_dbs` (placement validate): a RUNNING database container
  that runs with ``--rm`` (AutoRemove), keeps data on tmpfs, or has no named
  volume, is flagged, because a daemon restart deletes its data.
"""

from __future__ import annotations

import datetime
import fnmatch
import json
import os
import re
import shutil
import socket
import subprocess
from pathlib import Path

DB_IMAGE = re.compile(r"(postgres|mysql|mariadb|mongo|redis)", re.I)
_ANON = re.compile(r"^[0-9a-f]{64}$")
_SKIP_COMMS = ("docker-proxy", "containerd-shim", "dockerd", "containerd")


def _docker(*args: str, timeout: float = 60) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=timeout
    )


def list_containers() -> list[dict]:
    """``docker inspect`` of every container (running or not)."""
    if not shutil.which("docker"):
        return []
    ids = _docker("ps", "-aq", "--no-trunc").stdout.split()
    if not ids:
        return []
    out = _docker("inspect", *ids, timeout=120)
    try:
        return json.loads(out.stdout or "[]")
    except ValueError:
        return []


def _time(stamp: str | None) -> datetime.datetime | None:
    if not stamp or stamp.startswith("0001-"):
        return None
    stamp = re.sub(r"(\.\d{6})\d+", r"\1", stamp).replace("Z", "+00:00")
    try:
        return datetime.datetime.fromisoformat(stamp)
    except ValueError:
        return None


def host_ports(info: dict) -> list[str]:
    ports = (info.get("NetworkSettings") or {}).get("Ports") or {}
    out = []
    for bindings in ports.values():
        for b in bindings or []:
            if b.get("HostPort"):
                out.append(str(b["HostPort"]))
    return sorted(set(out))


def volume_names(info: dict) -> list[str]:
    return [
        m["Name"]
        for m in info.get("Mounts") or []
        if m.get("Type") == "volume" and m.get("Name")
    ]


def port_referenced(port: str, proc: Path = Path("/proc")) -> list[str]:
    """Processes (other than docker plumbing) whose argv or env names ``port``."""
    pattern = re.compile(rf"(?<![0-9]){re.escape(port)}(?![0-9])".encode())
    hits = []
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            comm = (entry / "comm").read_text().strip()
        except OSError:
            continue
        if comm.startswith(_SKIP_COMMS):
            continue
        for name in ("cmdline", "environ"):
            try:
                data = (entry / name).read_bytes()
            except OSError:
                continue
            if pattern.search(data):
                hits.append(f"pid {entry.name} ({comm})")
                break
    return hits


def stale_candidates(rule, *, now=None, proc: Path = Path("/proc")) -> dict:
    """Which matching containers are stale, and why the others are kept."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    patterns = rule.options.get("names", [])
    older = float(rule.options.get("older_than_days", 7))
    recent = float(rule.options.get("recent_hours", 24))
    stale, kept = [], []
    for info in list_containers():
        name = (info.get("Name") or "").lstrip("/")
        if not any(fnmatch.fnmatch(name, p) for p in patterns):
            continue
        created = _time(info.get("Created"))
        started = _time((info.get("State") or {}).get("StartedAt"))
        row = {
            "id": info.get("Id", "")[:12],
            "name": name,
            "status": (info.get("State") or {}).get("Status"),
            "created": info.get("Created"),
            "ports": host_ports(info),
            "volumes": volume_names(info),
        }
        if created is None or (now - created).days < older:
            kept.append({**row, "why": f"created < {older:g} days ago"})
            continue
        if started and (now - started).total_seconds() < recent * 3600:
            kept.append({**row, "why": f"started < {recent:g} h ago"})
            continue
        users = [u for p in row["ports"] for u in port_referenced(p, proc)]
        if users:
            kept.append({**row, "why": f"port in use by {', '.join(users[:3])}"})
            continue
        stale.append(row)
    return {"stale": stale, "kept": kept}


def _log_dir() -> Path:
    return Path("~/.scitex/scitex-storage/runtime/container-reclaim-logs").expanduser()


def _audit(record: dict) -> None:
    path = _log_dir() / f"{datetime.date.today():%Y%m%d}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "schema": "scitex-storage.container-reclaim-log/v1",
        "host": socket.gethostname(),
        "at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        **record,
    }
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def run_stale_containers(rule, *, apply: bool, proc: Path = Path("/proc")) -> dict:
    """Plan, and with ``apply`` remove, stale test containers and their volumes."""
    plan = stale_candidates(rule, proc=proc)
    result = {
        "would_remove" if not apply else "removed": [],
        "kept": plan["kept"],
        "errors": [],
    }
    for row in plan["stale"]:
        if not apply:
            result["would_remove"].append(row)
            continue
        _audit({"phase": "intent", "rule": rule.name, **row})
        rm = _docker("rm", "-f", "-v", row["id"])
        vols = []
        if rm.returncode == 0:
            for vol in row["volumes"]:
                vr = _docker("volume", "rm", vol)
                vols.append(
                    {"volume": vol, "rc": vr.returncode, "err": vr.stderr.strip()[:200]}
                )
        outcome = {
            "phase": "outcome",
            "rule": rule.name,
            "id": row["id"],
            "name": row["name"],
            "rc": rm.returncode,
            "err": rm.stderr.strip()[:300],
            "volumes": vols,
        }
        _audit(outcome)
        (result["removed"] if rm.returncode == 0 else result["errors"]).append(outcome)
    return result


def fragile_test_dbs(containers: list[dict] | None = None) -> list[dict]:
    """Running database containers whose data a daemon restart would destroy."""
    out = []
    for info in list_containers() if containers is None else containers:
        state = info.get("State") or {}
        image = (info.get("Config") or {}).get("Image", "")
        if not state.get("Running") or not DB_IMAGE.search(image):
            continue
        host = info.get("HostConfig") or {}
        reasons = []
        if host.get("AutoRemove"):
            reasons.append("started with --rm (removed on daemon restart)")
        if host.get("Tmpfs") or any(
            m.get("Type") == "tmpfs" for m in info.get("Mounts") or []
        ):
            reasons.append("data on tmpfs")
        named = [v for v in volume_names(info) if not _ANON.match(v)]
        binds = [m for m in info.get("Mounts") or [] if m.get("Type") == "bind"]
        if not named and not binds:
            reasons.append("no named volume")
        if reasons:
            out.append(
                {
                    "name": (info.get("Name") or "").lstrip("/"),
                    "image": image,
                    "reasons": reasons,
                }
            )
    return out


# EOF
