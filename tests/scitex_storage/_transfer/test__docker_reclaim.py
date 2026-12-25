"""Tests for the audited ``docker reclaim`` engine.

Selection and parsing are pure functions over docker's own JSON. Planning and
apply guards use a stand-in runner that answers like the docker CLI. The
end-to-end tests drive the REAL docker CLI when it is usable and skip
otherwise; they only ever remove the volume the test itself created, because
``apply_docker_reclaim`` removes the intersection of the approved plan and a
fresh plan, and the approved plan is narrowed to that one volume.
"""

import json
import os
import shutil
import subprocess
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from scitex_storage._transfer import _docker_access
from scitex_storage._transfer._docker_reclaim import (
    ANONYMOUS_LABEL,
    DockerReclaimRefusedError,
    DockerUnavailableError,
    apply_docker_reclaim,
    parse_docker_size,
    parse_docker_time,
    plan_docker_reclaim,
    run_docker,
    select_build_cache,
    select_images,
    select_volumes,
    storage_roots,
)

NOW = datetime(2026, 12, 13, tzinfo=timezone.utc)
CUTOFF = NOW - timedelta(hours=24)
OLD = "2026-12-01T00:00:00Z"
NEW = "2026-12-12T23:00:00Z"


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


# --- parsing ----------------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("2.423GB", 2_423_000_000),
        ("4.096kB", 4_096),
        ("248B", 248),
        ("3.61GB*", 3_610_000_000),
        ("N/A", None),
        ("", None),
    ],
)
def test_parse_docker_size_reads_decimal_units(text, expected):
    # Arrange
    value = text
    # Act
    got = parse_docker_size(value)
    # Assert
    assert got == expected


@pytest.mark.parametrize(
    "text,expected",
    [
        (
            "2026-12-03 00:58:57.845229758 +0000 UTC",
            datetime(2026, 12, 3, 0, 58, 57, tzinfo=timezone.utc),
        ),
        (
            "2026-12-11T08:22:14Z",
            datetime(2026, 12, 11, 8, 22, 14, tzinfo=timezone.utc),
        ),
        (
            "2026-12-08 14:24:39 +0900 JST",
            datetime(2026, 12, 8, 5, 24, 39, tzinfo=timezone.utc),
        ),
    ],
)
def test_parse_docker_time_reads_docker_formats(text, expected):
    # Arrange
    value = text
    # Act
    got = parse_docker_time(value)
    # Assert
    assert got == expected


def test_parse_docker_time_returns_none_for_garbage():
    # Arrange
    value = "not-a-date"
    # Act
    got = parse_docker_time(value)
    # Assert
    assert got is None


def test_storage_roots_adds_containerd_root_for_containerd_image_store(tmp_path):
    # Arrange
    status = '[["driver-type","io.containerd.snapshotter.v1"]]'
    # Act
    roots = storage_roots("/scratch/docker", status, str(tmp_path))
    # Assert
    assert roots == ["/scratch/docker", str(tmp_path)]


def test_storage_roots_is_docker_root_only_for_classic_driver(tmp_path):
    # Arrange
    status = '[["Backing Filesystem","extfs"]]'
    # Act
    roots = storage_roots("/var/lib/docker", status, str(tmp_path))
    # Assert
    assert roots == ["/var/lib/docker"]


# --- selection (pure) -------------------------------------------------------


def test_select_build_cache_takes_idle_old_record():
    # Arrange
    recs = [
        {
            "ID": "a",
            "InUse": "false",
            "LastUsedAt": "2026-12-01 00:00:00 +0000 UTC",
            "Size": "1GB",
        }
    ]
    # Act
    chosen, _ = select_build_cache(recs, cutoff=CUTOFF)
    # Assert
    assert [(c.id, c.size_bytes) for c in chosen] == [("a", 1_000_000_000)]


def test_select_build_cache_never_takes_record_in_use():
    # Arrange
    recs = [{"ID": "a", "InUse": "true", "LastUsedAt": "2026-12-01 00:00:00 +0000 UTC"}]
    # Act
    chosen, kept = select_build_cache(recs, cutoff=CUTOFF)
    # Assert
    assert (chosen, kept) == ([], 1)


def test_select_images_never_takes_image_used_by_a_container():
    # Arrange
    recs = [{"Id": "sha256:used", "Created": OLD, "Size": 10}]
    # Act
    chosen, in_use, _ = select_images(recs, in_use={"sha256:used"}, cutoff=CUTOFF)
    # Assert
    assert (chosen, in_use) == ([], ["sha256:used"])


def test_select_images_keeps_recent_image():
    # Arrange
    recs = [{"Id": "sha256:new", "Created": NEW, "Size": 10}]
    # Act
    chosen, _, recent = select_images(recs, in_use=set(), cutoff=CUTOFF)
    # Assert
    assert (chosen, recent) == ([], 1)


def test_select_volumes_never_takes_named_volume_even_when_old():
    # Arrange
    recs = [{"Name": "hub-db", "CreatedAt": OLD, "Labels": {"purpose": "db"}}]
    # Act
    chosen, named, _ = select_volumes(recs, sizes={}, cutoff=CUTOFF)
    # Assert
    assert (chosen, named) == ([], ["hub-db"])


def test_select_volumes_takes_old_anonymous_volume_with_size():
    # Arrange
    recs = [{"Name": "v" * 64, "CreatedAt": OLD, "Labels": {ANONYMOUS_LABEL: ""}}]
    # Act
    chosen, _, _ = select_volumes(recs, sizes={"v" * 64: 5}, cutoff=CUTOFF)
    # Assert
    assert [(c.id, c.size_bytes) for c in chosen] == [("v" * 64, 5)]


# --- planning and apply with a stand-in docker ------------------------------


def _fake_docker(images=(), volumes=(), containers=(), cache=(), calls=None):
    """A docker stand-in answering like the CLI from fixed records."""

    def runner(args):
        if calls is not None:
            calls.append(list(args))
        if args[0] == "info":
            return "/nonexistent-docker-root\n"
        if args[:2] == ["system", "df"]:
            return json.dumps({"BuildCache": list(cache), "Volumes": []})
        if args[0] == "images":
            return "\n".join(i["Id"] for i in images)
        if args[0] == "ps":
            return "\n".join(c["Id"] for c in containers)
        if args[:2] == ["image", "inspect"]:
            return json.dumps([i for i in images if i["Id"] in args[2:]])
        if args[:2] == ["container", "inspect"]:
            return json.dumps([c for c in containers if c["Id"] in args[2:]])
        if args[:2] == ["volume", "ls"]:
            return "\n".join(v["Name"] for v in volumes)
        if args[:2] == ["volume", "inspect"]:
            return json.dumps([v for v in volumes if v["Name"] in args[2:]])
        if args[1:2] == ["rm"] or args[:2] == ["builder", "prune"]:
            return "Total:\t0B\n"
        raise DockerUnavailableError(f"unexpected {args}")

    return runner


def test_plan_docker_reclaim_refuses_without_reason():
    # Arrange
    runner = _fake_docker()
    # Act
    plan = plan_docker_reclaim(reason=" ", runner=runner, now=NOW)
    # Assert
    assert not plan.ready


def test_plan_docker_reclaim_refuses_threshold_below_one_hour():
    # Arrange
    runner = _fake_docker()
    # Act
    plan = plan_docker_reclaim(
        reason="CI", older_than_hours=0.5, runner=runner, now=NOW
    )
    # Assert
    assert not plan.ready


def test_plan_docker_reclaim_refuses_when_docker_cannot_be_queried():
    # Arrange
    def broken(args):
        raise DockerUnavailableError("daemon down")

    # Act
    plan = plan_docker_reclaim(reason="CI", runner=broken, now=NOW)
    # Assert
    assert any("could not query docker" in r for r in plan.refusals)


def test_plan_docker_reclaim_excludes_image_of_stopped_container():
    # Arrange
    runner = _fake_docker(
        images=[{"Id": "sha256:x", "Created": OLD, "Size": 1}],
        containers=[{"Id": "c1", "Image": "sha256:x"}],
    )
    # Act
    plan = plan_docker_reclaim(reason="CI", kinds=["images"], runner=runner, now=NOW)
    # Assert
    assert (plan.of("images"), plan.kept_in_use_images) == ([], ["sha256:x"])


def test_apply_docker_reclaim_refused_plan_removes_nothing(home):
    # Arrange
    calls = []
    runner = _fake_docker(
        images=[{"Id": "sha256:x", "Created": OLD, "Size": 1}], calls=calls
    )
    plan = plan_docker_reclaim(reason="", runner=runner, now=NOW)
    # Act
    try:
        apply_docker_reclaim(plan, runner=runner, now=NOW)
    except DockerReclaimRefusedError:
        pass
    # Assert
    assert not [c for c in calls if c[1:2] == ["rm"] or c[:2] == ["builder", "prune"]]


def test_apply_docker_reclaim_skips_object_that_became_used_after_plan(home):
    # Arrange
    images = [{"Id": "sha256:x", "Created": OLD, "Size": 1}]
    plan = plan_docker_reclaim(
        reason="CI", kinds=["images"], runner=_fake_docker(images=images), now=NOW
    )
    calls = []
    later = _fake_docker(
        images=images, containers=[{"Id": "c1", "Image": "sha256:x"}], calls=calls
    )
    # Act
    audit = apply_docker_reclaim(plan, runner=later, now=NOW)
    # Assert
    assert (
        audit["removed"]["images"],
        [c for c in calls if c[:2] == ["image", "rm"]],
    ) == ([], [])


def test_apply_docker_reclaim_prunes_cache_with_age_filter(home):
    # Arrange
    cache = [
        {
            "ID": "a",
            "InUse": "false",
            "LastUsedAt": "2026-12-01 00:00:00 +0000 UTC",
            "Size": "1GB",
        }
    ]
    calls = []
    runner = _fake_docker(cache=cache, calls=calls)
    plan = plan_docker_reclaim(
        reason="CI", older_than_hours=48, kinds=["build-cache"], runner=runner, now=NOW
    )
    # Act
    apply_docker_reclaim(plan, runner=runner, now=NOW)
    # Assert
    assert ["builder", "prune", "--force", "--filter", "until=2880m"] in calls


def test_apply_docker_reclaim_writes_audit_before_and_after(home):
    # Arrange
    vols = [{"Name": "v" * 64, "CreatedAt": OLD, "Labels": {ANONYMOUS_LABEL: ""}}]
    runner = _fake_docker(volumes=vols)
    plan = plan_docker_reclaim(reason="CI", kinds=["volumes"], runner=runner, now=NOW)
    # Act
    audit = apply_docker_reclaim(plan, runner=runner, now=NOW)
    # Assert
    record = json.loads(open(audit["audit_log"]).read())
    assert (record["status"], record["removed"]["volumes"]) == ("removed", ["v" * 64])


# --- real docker ------------------------------------------------------------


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
    name = f"stx-test-{uuid.uuid4().hex}"
    subprocess.run(
        ["docker", "volume", "create", "--label", f"{ANONYMOUS_LABEL}=", name],
        check=True,
        capture_output=True,
    )
    yield name
    subprocess.run(["docker", "volume", "rm", "-f", name], capture_output=True)


def _volume_exists(name: str) -> bool:
    done = subprocess.run(["docker", "volume", "inspect", name], capture_output=True)
    return done.returncode == 0


@needs_docker
def test_apply_docker_reclaim_removes_only_the_approved_real_volume(own_volume, home):
    # Arrange
    later = datetime.now(timezone.utc) + timedelta(days=30)
    plan = plan_docker_reclaim(reason="test", kinds=["volumes"], now=later)
    plan.candidates = [c for c in plan.candidates if c.id == own_volume]
    # Act
    audit = apply_docker_reclaim(plan, now=later)
    # Assert
    assert (audit["removed"]["volumes"], _volume_exists(own_volume)) == (
        [own_volume],
        False,
    )


def test_system_df_waits_out_a_concurrent_disk_usage_run():
    # Arrange
    answers = [DockerUnavailableError("a disk usage operation is already running")]

    def runner(args):
        if answers:
            raise answers.pop()
        return "{}"

    # Act
    out = _docker_access._system_df(runner, wait=0)
    # Assert
    assert out == "{}"


def test_system_df_asks_again_when_a_container_deleted_a_file_meanwhile():
    # Arrange
    answers = [
        DockerUnavailableError(
            "docker system df -v: exit 1: snapshotter.Usage failed for ab12: "
            "lstat /snapshots/7/fs/tmp/x: no such file or directory"
        )
    ]

    def runner(args):
        if answers:
            raise answers.pop()
        return "{}"

    # Act
    out = _docker_access._system_df(runner, wait=0)
    # Assert
    assert out == "{}"
