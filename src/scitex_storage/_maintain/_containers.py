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
  within ``recent_hours``, whose published host port no live process
  references (no agent or test runner pointing at it) and which has no client
  connected is removed together with its unnamed volumes -- after an audit
  record is written. Named volumes stay: somebody chose to keep that data.
  Names under ``exclude`` are never touched.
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


class DockerUnavailableError(RuntimeError):
    """Docker is installed but did not answer: the containers are unknown."""


def _answer(result: subprocess.CompletedProcess, what: str) -> str:
    """stdout, or raise. A container that ended meanwhile is no failure."""
    lines = [ln for ln in result.stderr.splitlines() if ln.strip()]
    gone = lines and all("no such" in ln.lower() for ln in lines)
    if result.returncode != 0 and not gone:
        detail = " | ".join(lines[-3:]) or f"exit {result.returncode}"
        raise DockerUnavailableError(f"docker {what} failed: {detail}")
    return result.stdout


def list_containers() -> list[dict]:
    """``docker inspect`` of every container (running or not).

    Empty without a docker program. Raises :class:`DockerUnavailableError`
    when docker is there and does not answer.
    """
    if not shutil.which("docker"):
        return []
    ids = _answer(_docker("ps", "-aq", "--no-trunc"), "ps").split()
    if not ids:
        return []
    out = _answer(_docker("inspect", *ids, timeout=120), "inspect")
    try:
        return json.loads(out or "[]")
    except ValueError as exc:
        raise DockerUnavailableError(f"docker inspect: no JSON ({exc})") from exc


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


def service_ports(info: dict) -> set[int]:
    """TCP ports the container serves, inside its own network."""
    exposed = (info.get("Config") or {}).get("ExposedPorts") or {}
    published = (info.get("NetworkSettings") or {}).get("Ports") or {}
    return {
        int(key.split("/")[0])
        for key in [*exposed, *published]
        if key.endswith("/tcp") and key.split("/")[0].isdigit()
    }


def connected_clients(info: dict, proc: Path = Path("/proc")) -> int | None:
    """Open TCP connections to a running container's service ports.

    Read from the container's own network namespace (``/proc/<pid>/net``), so
    clients on a Docker network count as well as those on the published port.
    ``None``: could not look, which is never the same as "no client".
    """
    state = info.get("State") or {}
    if not state.get("Running"):
        return 0
    ports, count = service_ports(info), 0
    if not ports or not state.get("Pid"):
        return None
    for table in ("tcp", "tcp6"):
        path = proc / str(state["Pid"]) / "net" / table
        try:
            lines = path.read_text().splitlines()[1:]
        except FileNotFoundError:
            if table == "tcp6":
                continue  # IPv6 is off
            return None
        except OSError:
            return None
        for line in lines:
            fields = line.split()
            # local address "HEXIP:HEXPORT", state 01 = ESTABLISHED
            if fields[3] == "01" and int(fields[1].rsplit(":", 1)[1], 16) in ports:
                count += 1
    return count


def stale_candidates(rule, *, now=None, proc: Path = Path("/proc")) -> dict:
    """Which matching containers are stale, and why the others are kept."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    patterns = rule.options.get("names", [])
    excluded = rule.options.get("exclude", [])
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
        if any(fnmatch.fnmatch(name, p) for p in excluded):
            kept.append({**row, "why": "excluded by the rule"})
            continue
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
        clients = connected_clients(info, proc)
        if clients is None:
            kept.append({**row, "why": "could not look for connected clients"})
            continue
        if clients:
            kept.append({**row, "why": f"{clients} client connection(s)"})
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
    """Plan, and with ``apply`` remove, stale test containers and their unnamed volumes."""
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
        # -v removes the container's unnamed volumes and leaves the named ones.
        rm = _docker("rm", "-f", "-v", row["id"])
        outcome = {
            "phase": "outcome",
            "rule": rule.name,
            "id": row["id"],
            "name": row["name"],
            "rc": rm.returncode,
            "err": rm.stderr.strip()[:300],
            "kept_volumes": [v for v in row["volumes"] if not _ANON.match(v)],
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
