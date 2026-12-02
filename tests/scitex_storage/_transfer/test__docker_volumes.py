"""Tests for the audited ``docker-volumes prune`` engine.

Selection is a pure function over ``docker volume inspect`` records. The
end-to-end tests drive the REAL docker CLI when it is usable and skip
otherwise; they only ever remove the volume the test itself created, because
``apply_volume_prune`` removes the intersection of the approved plan and a
fresh plan, and the approved plan is narrowed to that one volume.
"""

import json
import os
import shutil
import subprocess
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from scitex_storage._transfer._docker_volumes import (
    ANONYMOUS_LABEL,
    DockerUnavailableError,
    VolumePruneRefusedError,
    apply_volume_prune,
    plan_volume_prune,
    run_docker,
    select_volumes,
)

NOW = datetime(2026, 12, 3, tzinfo=timezone.utc)
OLD = "2026-11-01T00:00:00Z"
NEW = "2026-12-02T23:00:00Z"


def _rec(name, created, anonymous=True):
    labels = {ANONYMOUS_LABEL: ""} if anonymous else {"purpose": "db"}
    return {"Name": name, "CreatedAt": created, "Labels": labels, "Mountpoint": ""}


@pytest.fixture
def home(tmp_path):
    path = tmp_path / "home"
    path.mkdir()
    previous = os.environ.get("HOME")
    os.environ["HOME"] = str(path)
    yield path
    if previous is None:
        os.environ.pop("HOME", None)
    else:
        os.environ["HOME"] = previous


def _docker_usable() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        run_docker(["info", "--format", "{{.DockerRootDir}}"])
    except DockerUnavailableError:
        return False
    return True


needs_docker = pytest.mark.skipif(
    not _docker_usable(), reason="docker CLI not usable here"
)


@pytest.fixture
def own_volume():
    """A real dangling volume carrying the daemon's anonymous label."""
    name = f"stx-test-{uuid.uuid4().hex}"
    subprocess.run(
        ["docker", "volume", "create", "--label", f"{ANONYMOUS_LABEL}=", name],
        check=True,
        capture_output=True,
    )
    yield name
    subprocess.run(["docker", "volume", "rm", "-f", name], capture_output=True)


def _exists(name: str) -> bool:
    done = subprocess.run(["docker", "volume", "inspect", name], capture_output=True)
    return done.returncode == 0


# --- selection (pure) -------------------------------------------------------


def test_select_volumes_takes_old_anonymous_volume():
    # Arrange
    records = [_rec("a" * 64, OLD)]
    # Act
    candidates, _, _ = select_volumes(records, older_than_days=7, now=NOW)
    # Assert
    assert [c.name for c in candidates] == ["a" * 64]


def test_select_volumes_never_takes_named_volume_even_when_old():
    # Arrange
    records = [_rec("hub-db", OLD, anonymous=False)]
    # Act
    candidates, named, _ = select_volumes(records, older_than_days=7, now=NOW)
    # Assert
    assert (candidates, named) == ([], ["hub-db"])


def test_select_volumes_keeps_recent_anonymous_volume():
    # Arrange
    records = [_rec("b" * 64, NEW)]
    # Act
    candidates, _, recent = select_volumes(records, older_than_days=7, now=NOW)
    # Assert
    assert (candidates, recent) == ([], 1)


def test_select_volumes_treats_unparseable_age_as_recent():
    # Arrange
    records = [_rec("c" * 64, "not-a-date")]
    # Act
    candidates, _, recent = select_volumes(records, older_than_days=7, now=NOW)
    # Assert
    assert (candidates, recent) == ([], 1)


# --- planning guards --------------------------------------------------------


def _fake_runner(volumes):
    """A docker stand-in answering ls/inspect/info from fixed records."""

    def runner(args):
        if args[0] == "info":
            return "/nonexistent-docker-root\n"
        if args[:2] == ["volume", "ls"]:
            return "\n".join(v["Name"] for v in volumes)
        if args[:2] == ["volume", "inspect"]:
            return json.dumps([v for v in volumes if v["Name"] in args[2:]])
        raise DockerUnavailableError(f"unexpected {args}")

    return runner


def test_plan_volume_prune_refuses_without_reason():
    # Arrange
    runner = _fake_runner([_rec("a" * 64, OLD)])
    # Act
    plan = plan_volume_prune(reason="  ", runner=runner, now=NOW)
    # Assert
    assert not plan.ready


def test_plan_volume_prune_refuses_when_docker_cannot_be_queried():
    # Arrange
    def broken(args):
        raise DockerUnavailableError("daemon down")

    # Act
    plan = plan_volume_prune(reason="CI leftovers", runner=broken, now=NOW)
    # Assert
    assert any("could not query docker" in r for r in plan.refusals)


def test_plan_volume_prune_honours_max_items_oldest_first():
    # Arrange
    vols = [
        _rec("x" * 64, "2026-10-02T00:00:00Z"),
        _rec("y" * 64, "2026-10-01T00:00:00Z"),
    ]
    # Act
    plan = plan_volume_prune(
        reason="CI leftovers", max_items=1, runner=_fake_runner(vols), now=NOW
    )
    # Assert
    assert [c.name for c in plan.candidates] == ["y" * 64]


def test_apply_volume_prune_refused_plan_removes_nothing(home):
    # Arrange
    plan = plan_volume_prune(
        reason="", runner=_fake_runner([_rec("a" * 64, OLD)]), now=NOW
    )
    calls = []
    inner = _fake_runner([_rec("a" * 64, OLD)])

    def recording(args):
        calls.append(args)
        return inner(args)

    # Act
    try:
        apply_volume_prune(plan, runner=recording, now=NOW)
    except VolumePruneRefusedError:
        pass
    # Assert
    assert not [c for c in calls if c[:2] == ["volume", "rm"]]


# --- real docker ------------------------------------------------------------


@needs_docker
def test_plan_volume_prune_lists_real_aged_anonymous_volume(own_volume):
    # Arrange
    later = datetime.now(timezone.utc) + timedelta(days=30)
    # Act
    plan = plan_volume_prune(reason="test", measure=False, now=later)
    # Assert
    assert own_volume in {c.name for c in plan.candidates}


@needs_docker
def test_apply_volume_prune_removes_only_the_approved_real_volume(own_volume, home):
    # Arrange
    later = datetime.now(timezone.utc) + timedelta(days=30)
    plan = plan_volume_prune(reason="test", measure=False, now=later)
    plan.candidates = [c for c in plan.candidates if c.name == own_volume]
    # Act
    audit = apply_volume_prune(plan, now=later)
    # Assert
    assert (audit["removed"], _exists(own_volume)) == ([own_volume], False)


@needs_docker
def test_apply_volume_prune_writes_audit_record(own_volume, home):
    # Arrange
    later = datetime.now(timezone.utc) + timedelta(days=30)
    plan = plan_volume_prune(reason="test", measure=False, now=later)
    plan.candidates = [c for c in plan.candidates if c.name == own_volume]
    # Act
    audit = apply_volume_prune(plan, now=later)
    # Assert
    assert json.loads(open(audit["audit_log"]).read())["status"] == "removed"
