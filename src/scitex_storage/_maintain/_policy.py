#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""The per-host maintenance policy: which rules run, on what, at which level.

WHY A POLICY FILE (2026-12-17): disks on the fleet filled "thousands of
times" while scitex-storage only alarmed. Every remediation verb already
existed (worktree reclaim, docker reclaim, images prune, runners prune,
purge) but nothing ran them on a schedule with host-specific targets. The
policy is that schedule's data: one YAML file per host, read by ``maintenance run``.

Location, first that exists:

1. ``--policy FILE``;
2. ``~/.scitex/scitex-storage/policy.<short-hostname>.yaml`` (``~/.scitex``
   may be shared between hosts through dotfiles, so the host name is part of
   the file name);
3. ``~/.scitex/scitex-storage/policy.yaml``;
4. the built-in :data:`DEFAULT_POLICY` (printed by
   ``maintenance run --print-default-policy`` so a host can start from it).

LEVELS ARE STEPPED. ``levels`` sets the free-space percentages; the worst
watched filesystem decides the level (ok > warn > critical). A rule runs when
its ``when`` is at or below the current level: ``always`` rules run every
hour, ``warn`` rules only once a filesystem is at the warn level, and so on.
"""

from __future__ import annotations

import socket
from dataclasses import dataclass, field
from pathlib import Path

import yaml

KINDS = (
    "expire",
    "worktree-reclaim",
    "docker-reclaim",
    "images-prune",
    "runners-prune",
    "stale-containers",
    "cache-prune",
)
WHEN = ("always", "warn", "critical")

DEFAULT_POLICY = """\
# scitex-storage maintain policy (per host).
# Save as ~/.scitex/scitex-storage/policy.<short-hostname>.yaml and edit.
# Every deletion goes through an audited scitex-storage verb (purge, worktree
# reclaim, docker reclaim, images prune, runners prune, cache prune) with its own guards:
# nothing held by a process, nothing with unpushed git work, no live
# database (PG_VERSION), no keys. Research data is never a target: `expire`
# refuses anything under ~/proj that is not inside a .worktrees directory.

watch: [/, /scratch]
levels:
  warn_free_percent: 15
  critical_free_percent: 5

rules:
  # Caches, TMPDIR and agent scratchpads: each glob match is one unit,
  # deleted once nothing in it changed for idle_days.
  - name: scratch-expiry
    kind: expire
    when: always
    idle_days: 7
    paths:
      - /scratch/$USER/cache-home/.cache/tmp/*
      - /scratch/$USER/cache-home/.cache/tmp/claude-*/*/*
      - ~/.cache/tmp/*
      - ~/.cache/tmp/claude-*/*/*
  - name: scratch-expiry-critical
    kind: expire
    when: critical
    idle_days: 2
    paths:
      - /scratch/$USER/cache-home/.cache/tmp/claude-*/*/*
      - ~/.cache/tmp/claude-*/*/*
  # Finished linked worktrees (clean, pushed or merged, no open PR, no
  # process inside -- including containerised agents), idle > 24 h.
  - name: worktrees
    kind: worktree-reclaim
    when: always
    min_idle: 24h
    repos: [~/proj/*]
    # Never touched: whole repositories or single worktrees, patterns allowed.
    # protect: [~/proj/raw-data*, ~/proj/app/.worktrees/live]
  # Docker: idle build cache always; dangling images and volumes at warn.
  - name: docker-build-cache
    kind: docker-reclaim
    when: always
    older_than_hours: 24
    kinds: [build-cache]
  - name: docker-dangling
    kind: docker-reclaim
    when: warn
    older_than_hours: 24
    kinds: [images, volumes]
  # Package-manager caches, by the manager's own command: off unless the owner
  # of the machine enables it here. Any of uv, npm, apptainer; pip empties its
  # whole cache. A manager that is not installed is skipped.
  # - name: package-caches
  #   kind: cache-prune
  #   when: warn
  #   managers: [uv]
  # Versioned image directories: newest 3 per directory plus any in use.
  - name: images
    kind: images-prune
    when: always
    keep: 3
    dirs: [/scratch/$USER/sac-images/*/*]
  # Abandoned test database containers: created > 7 days ago, not started in
  # the last 24 h, no live process references their published port, and no
  # client is connected (needs root to look). Removed with their unnamed
  # volumes after an audit record; `exclude: [name, ...]` keeps a container.
  - name: stale-test-containers
    kind: stale-containers
    when: always
    older_than_days: 7
    recent_hours: 24
    names: ["hubtest-pg-*", "hub-test-pg-*", "clewtest-pg-*", "*-test-pg-*"]
  # CI runner checkouts of idle runners, untouched for 2 days (needs root to
  # see every process: run this rule from a --scope system timer).
  - name: runners
    kind: runners-prune
    when: always
    idle_days: 2
    roots: [/scratch/$USER/runners]
"""


#: What each kind of rule understands. Any other key is an error: a misspelt or
#: unsupported key would otherwise be dropped in silence, and a wish such as
#: "never remove these" would stand in the file without any effect.
RULE_KEYS = {
    "expire": {"idle_days", "paths"},
    "worktree-reclaim": {
        "repos",
        "protect",
        "min_idle",
        "no_pr_check",
        "pr_state_max_age",
    },
    "docker-reclaim": {"older_than_hours", "kinds"},
    "images-prune": {"keep", "dirs"},
    "runners-prune": {"idle_days", "roots"},
    "stale-containers": {"older_than_days", "recent_hours", "names", "exclude"},
    "cache-prune": {"managers", "older_than_days"},
}


@dataclass
class Rule:
    name: str
    kind: str
    when: str = "always"
    options: dict = field(default_factory=dict)


@dataclass
class Policy:
    source: str
    watch: list[str]
    warn_free_percent: float
    critical_free_percent: float
    rules: list[Rule]


def policy_candidates(explicit: str | None = None) -> list[Path]:
    if explicit:
        return [Path(explicit).expanduser()]
    base = Path("~/.scitex/scitex-storage").expanduser()
    host = socket.gethostname().split(".")[0]
    return [base / f"policy.{host}.yaml", base / "policy.yaml"]


def load_policy(explicit: str | None = None) -> Policy:
    """The first policy file that exists, else the built-in default.

    An explicit ``--policy`` that does not exist is an error, never a silent
    fallback to the default.
    """
    for path in policy_candidates(explicit):
        if path.is_file():
            return parse_policy(path.read_text(encoding="utf-8"), str(path))
    if explicit:
        raise FileNotFoundError(f"policy file not found: {explicit}")
    return parse_policy(DEFAULT_POLICY, "built-in default")


def _check_managers(managers, where: str) -> None:
    from .._transfer._cache_prune import MANAGERS

    if not isinstance(managers, list) or not managers:
        raise ValueError(f"{where}: managers must be a list, e.g. [uv]")
    unknown = sorted(set(map(str, managers)) - set(MANAGERS))
    if unknown:
        raise ValueError(
            f"{where}: unknown manager(s) {', '.join(unknown)}; "
            f"known: {', '.join(MANAGERS)}"
        )


def parse_policy(text: str, source: str) -> Policy:
    data = yaml.safe_load(text) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{source}: a policy is a mapping")
    levels = data.get("levels") or {}
    warn = float(levels.get("warn_free_percent", 15))
    crit = float(levels.get("critical_free_percent", 5))
    if not 0 <= crit <= warn <= 100:
        raise ValueError(f"{source}: need 0 <= critical <= warn <= 100 free percent")
    rules = []
    for i, raw in enumerate(data.get("rules") or []):
        if not isinstance(raw, dict):
            raise ValueError(f"{source}: rule #{i} is not a mapping")
        raw = dict(raw)
        name = str(raw.pop("name", f"rule-{i}"))
        kind = raw.pop("kind", None)
        when = raw.pop("when", "always")
        if kind not in KINDS:
            raise ValueError(f"{source}: rule {name}: kind must be one of {KINDS}")
        if when not in WHEN:
            raise ValueError(f"{source}: rule {name}: when must be one of {WHEN}")
        unknown = sorted(set(map(str, raw)) - RULE_KEYS[kind])
        if unknown:
            raise ValueError(
                f"{source}: rule {name}: unknown key(s) {', '.join(unknown)}; "
                f"{kind} understands {', '.join(sorted(RULE_KEYS[kind]))}"
            )
        for key in ("repos", "protect"):
            if not isinstance(raw.get(key, []), list):
                raise ValueError(f"{source}: rule {name}: {key} must be a list")
        if kind == "cache-prune":
            _check_managers(raw.get("managers"), f"{source}: rule {name}")
        rules.append(Rule(name=name, kind=kind, when=when, options=raw))
    watch = [str(Path(p).expanduser()) for p in (data.get("watch") or ["/"])]
    return Policy(
        source=source,
        watch=watch,
        warn_free_percent=warn,
        critical_free_percent=crit,
        rules=rules,
    )


# EOF
