"""Pure parsing and selection for ``docker reclaim``.

Functions here read docker's own JSON records and decide what qualifies; they
never call docker. See :mod:`._docker_reclaim` for the rules.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable

ANONYMOUS_LABEL = "com.docker.volume.anonymous"


@dataclass
class DockerCandidate:
    kind: str
    id: str
    when: str
    size_bytes: int | None = None
    detail: str = ""


_SIZE_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([kKMGTP]?)B\s*\*?\s*$")

_SIZE_MULT = {"": 1, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9, "T": 1e12, "P": 1e15}

_TIME_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})(?:\.\d+)?\s*(Z|[+-]\d{2}:?\d{2})?"
)


def parse_docker_size(value: str | None) -> int | None:
    """Docker's human size (decimal units, e.g. ``2.42GB``, ``4.096kB``) -> bytes."""
    if not value:
        return None
    match = _SIZE_RE.match(value)
    if not match:
        return None
    return int(float(match.group(1)) * _SIZE_MULT[match.group(2)])


def parse_docker_time(value: str | None) -> datetime | None:
    """RFC 3339 or ``docker system df`` style time -> aware datetime, else None."""
    if not value:
        return None
    match = _TIME_RE.match(value.strip())
    if not match:
        return None
    date, clock, zone = match.groups()
    if zone in (None, "Z"):
        zone = "+00:00"
    elif ":" not in zone:
        zone = zone[:3] + ":" + zone[3:]
    try:
        return datetime.fromisoformat(f"{date}T{clock}{zone}")
    except ValueError:
        return None


def select_build_cache(
    records: Iterable[dict], *, cutoff: datetime
) -> tuple[list[DockerCandidate], int]:
    """Build-cache records from ``docker system df -v`` that are idle and old."""
    chosen: list[DockerCandidate] = []
    recent = 0
    for rec in records:
        if str(rec.get("InUse", "")).lower() == "true":
            recent += 1
            continue
        when = rec.get("LastUsedAt") or rec.get("CreatedAt") or ""
        stamp = parse_docker_time(when)
        if stamp is None or stamp > cutoff:
            recent += 1
            continue
        # A shared record's bytes also belong to an image layer, so pruning
        # it frees nothing; count it, but not toward the estimate.
        shared = str(rec.get("Shared", "")).lower() == "true"
        chosen.append(
            DockerCandidate(
                kind="build-cache",
                id=rec.get("ID", ""),
                when=when,
                size_bytes=0 if shared else parse_docker_size(rec.get("Size")),
                detail=("[shared] " if shared else "")
                + (rec.get("Description") or "")[:120],
            )
        )
    return chosen, recent


def select_images(
    records: Iterable[dict], *, in_use: set[str], cutoff: datetime
) -> tuple[list[DockerCandidate], list[str], int]:
    """Dangling images (``docker image inspect``) no container uses, old enough."""
    chosen: list[DockerCandidate] = []
    kept_in_use: list[str] = []
    recent = 0
    for rec in records:
        image_id = rec.get("Id", "")
        if image_id in in_use:
            kept_in_use.append(image_id)
            continue
        stamp = parse_docker_time(rec.get("Created"))
        if stamp is None or stamp > cutoff:
            recent += 1
            continue
        size = rec.get("Size")
        chosen.append(
            DockerCandidate(
                kind="images",
                id=image_id,
                when=rec.get("Created", ""),
                size_bytes=int(size) if isinstance(size, (int, float)) else None,
            )
        )
    return chosen, sorted(kept_in_use), recent


def select_volumes(
    records: Iterable[dict], *, sizes: dict[str, int | None], cutoff: datetime
) -> tuple[list[DockerCandidate], list[str], int]:
    """Dangling volumes (``docker volume inspect``), anonymous and old enough."""
    chosen: list[DockerCandidate] = []
    named: list[str] = []
    recent = 0
    for rec in records:
        if ANONYMOUS_LABEL not in (rec.get("Labels") or {}):
            named.append(rec["Name"])
            continue
        stamp = parse_docker_time(rec.get("CreatedAt"))
        if stamp is None or stamp > cutoff:
            recent += 1
            continue
        chosen.append(
            DockerCandidate(
                kind="volumes",
                id=rec["Name"],
                when=rec.get("CreatedAt", ""),
                size_bytes=sizes.get(rec["Name"]),
            )
        )
    return chosen, sorted(named), recent


# EOF
