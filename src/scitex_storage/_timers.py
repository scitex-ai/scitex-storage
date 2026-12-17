"""Install scitex-storage verbs as systemd timers, from the CLI.

Hosts used to get their timers by copying the files in ``examples/systemd``
and editing them by hand, so each host drifted: different venv paths,
different arguments, and a host that joined later (compute-01, 2026-12-02)
got none of the cleanup. ``timers install`` renders one ``.service`` and one
``.timer`` per job from the verb and its arguments, pointing at THIS
interpreter's ``scitex-storage``, writes them, and enables the timer.

Scope:

* ``--scope user`` writes ``~/.config/systemd/user`` units (no root). This
  suits ``alarm``, which only needs statvfs and the user's mail profile.
* ``--scope system`` writes ``/etc/systemd/system`` units that run as root.
  ``runners prune`` needs this: it must inspect every process to know that a
  runner is idle, and it refuses when it cannot.

Every unit carries a marker line so ``timers list`` and ``timers remove``
touch only units this command wrote. Dry-run by default.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

MARKER = "# managed-by: scitex-storage timers"
PREFIX = "scitex-storage-"

#: verb name accepted by `timers install` -> CLI words after `scitex-storage`.
JOBS: dict[str, tuple[str, ...]] = {
    "alarm": ("alarm",),
    "runners-prune": ("runners", "prune"),
    "sweep-restorable": ("sweep-restorable",),
    "tier": ("tier",),
    "docker-reclaim": ("docker", "reclaim"),
    "maintenance": ("maintenance", "run"),
    "placement-validate": ("placement", "validate"),
}

#: Jobs that only read: no ``--yes`` is appended.
READ_ONLY_JOBS = {"alarm", "placement-validate"}

_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
_EVERY = re.compile(r"^[0-9]+(s|min|h|d)$")


@dataclass
class TimerPlan:
    job: str
    name: str
    scope: str
    every: str
    args: list[str]
    executable: str
    unit_dir: str
    env_file: str | None = None
    service_text: str = ""
    timer_text: str = ""
    refusals: list[str] = field(default_factory=list)

    @property
    def unit(self) -> str:
        return f"{PREFIX}{self.name}"

    @property
    def ready(self) -> bool:
        return not self.refusals


def default_executable() -> str:
    """The ``scitex-storage`` entry point next to the running interpreter."""
    candidate = Path(sys.executable).parent / "scitex-storage"
    return str(
        candidate if candidate.exists() else shutil.which("scitex-storage") or candidate
    )


def unit_dir_for(scope: str) -> Path:
    if scope == "system":
        return Path("/etc/systemd/system")
    return (
        Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
        / "systemd"
        / "user"
    )


def log_dir() -> Path:
    return Path("~/.scitex/scitex-storage/logs").expanduser()


def plan_timer(
    job: str,
    *,
    name: str | None = None,
    args: list[str],
    every: str,
    scope: str = "user",
    executable: str | None = None,
    unit_dir: Path | None = None,
    env_file: str | None = None,
) -> TimerPlan:
    name = name or job
    plan = TimerPlan(
        job=job,
        name=name,
        scope=scope,
        every=every,
        args=list(args),
        executable=executable or default_executable(),
        unit_dir=str(unit_dir or unit_dir_for(scope)),
        env_file=env_file,
    )
    if job not in JOBS:
        plan.refusals.append(
            f"unknown job {job!r}; choose one of {', '.join(sorted(JOBS))}"
        )
    if not _NAME.match(name):
        plan.refusals.append(f"name {name!r} must be lowercase letters, digits and '-'")
    if not _EVERY.match(every):
        plan.refusals.append(f"--every {every!r} must look like 30min, 1h, 6h or 1d")
    if scope not in ("user", "system"):
        plan.refusals.append(f"--scope must be user or system, not {scope!r}")
    if env_file is not None and not os.path.isabs(env_file):
        plan.refusals.append(
            "--env-file must be an absolute path (systemd does not expand ~)"
        )
    if any("\n" in a for a in args):
        plan.refusals.append("arguments may not contain newlines")
    if not plan.ready:
        return plan
    # Every job runs through `job run`, so its outcome (usage errors included)
    # lands in runtime/jobs/<name>.json for `alarm --job-status`: a timer that
    # fails every night must page, not fail silently (scitex-nas-03, 20/20).
    words = [plan.executable, "job", "run", "--job", name, "--step", job, "--"]
    words += [*JOBS[job], *plan.args]
    if job not in READ_ONLY_JOBS:
        words.append("--yes")
    words.append("--json")
    log = log_dir() / f"{name}.log"
    plan.service_text = "\n".join(
        [
            MARKER,
            "[Unit]",
            f"Description=scitex-storage {' '.join(JOBS[job])} ({name})",
            "Documentation=https://github.com/scitex-ai/scitex-storage",
            "After=network-online.target",
            "",
            "[Service]",
            "Type=oneshot",
            *([f"EnvironmentFile={env_file}"] if env_file else []),
            f"ExecStart={' '.join(shlex.quote(w) for w in words)}",
            f"StandardOutput=append:{log}",
            f"StandardError=append:{log}",
            "Nice=10",
            "IOSchedulingClass=idle",
            "TimeoutStartSec=6h",
            "",
        ]
    )
    plan.timer_text = "\n".join(
        [
            MARKER,
            "[Unit]",
            f"Description=Every {every}: scitex-storage {' '.join(JOBS[job])} ({name})",
            "",
            "[Timer]",
            "OnBootSec=5min",
            f"OnUnitActiveSec={every}",
            "RandomizedDelaySec=2min",
            "Persistent=true",
            "",
            "[Install]",
            "WantedBy=timers.target",
            "",
        ]
    )
    return plan


def _systemctl(scope: str, *args: str) -> subprocess.CompletedProcess:
    cmd = ["systemctl", *(["--user"] if scope == "user" else []), *args]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=60)


def apply_timer(plan: TimerPlan, *, enable: bool = True) -> dict:
    """Write the two units (refusing to overwrite a unit we did not write) and enable."""
    if not plan.ready:
        raise ValueError("; ".join(plan.refusals))
    unit_dir = Path(plan.unit_dir)
    unit_dir.mkdir(parents=True, exist_ok=True)
    log_dir().mkdir(parents=True, exist_ok=True)
    written = []
    for suffix, text in ((".service", plan.service_text), (".timer", plan.timer_text)):
        path = unit_dir / f"{plan.unit}{suffix}"
        if path.exists() and MARKER not in path.read_text():
            raise FileExistsError(
                f"{path} exists and was not written by `timers install`; not touching it"
            )
        path.write_text(text)
        written.append(str(path))
    result = {"written": written, "enabled": False, "systemctl": None}
    if enable:
        reload_ = _systemctl(plan.scope, "daemon-reload")
        start = _systemctl(plan.scope, "enable", "--now", f"{plan.unit}.timer")
        result["enabled"] = reload_.returncode == 0 and start.returncode == 0
        result["systemctl"] = (reload_.stderr + start.stderr).strip() or None
    return result


def list_timers(scope: str = "user", unit_dir: Path | None = None) -> list[dict]:
    """Units in ``unit_dir`` that carry this command's marker."""
    base = unit_dir or unit_dir_for(scope)
    out = []
    for path in sorted(base.glob(f"{PREFIX}*.timer")):
        try:
            text = path.read_text()
        except OSError:
            continue
        if MARKER in text:
            service = path.with_suffix(".service")
            exec_line = (
                next(
                    (
                        l
                        for l in service.read_text().splitlines()
                        if l.startswith("ExecStart=")
                    ),
                    "",
                )
                if service.exists()
                else ""
            )
            out.append(
                {
                    "unit": path.stem,
                    "timer": str(path),
                    "exec": exec_line[len("ExecStart=") :],
                }
            )
    return out


def remove_timer(
    name: str, scope: str = "user", unit_dir: Path | None = None
) -> list[str]:
    """Disable and delete one managed timer pair; refuses unmanaged units."""
    base = unit_dir or unit_dir_for(scope)
    unit = f"{PREFIX}{name}"
    paths = [base / f"{unit}.timer", base / f"{unit}.service"]
    for path in paths:
        if path.exists() and MARKER not in path.read_text():
            raise FileExistsError(
                f"{path} was not written by `timers install`; not touching it"
            )
    _systemctl(scope, "disable", "--now", f"{unit}.timer")
    removed = []
    for path in paths:
        if path.exists():
            path.unlink()
            removed.append(str(path))
    _systemctl(scope, "daemon-reload")
    return removed


# EOF
