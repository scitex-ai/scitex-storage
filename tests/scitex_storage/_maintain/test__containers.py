"""Test-DB container rules on `docker inspect`-shaped records (the daemon's
own JSON format, written out as data; no daemon is called), plus the port
reference scan against the real /proc."""

import subprocess
import sys

from scitex_storage._maintain._containers import (
    fragile_test_dbs,
    host_ports,
    port_referenced,
)


def _record(*, auto_remove=False, mounts=(), image="postgres:16", running=True):
    return {
        "Name": "/hubtest-pg-x",
        "Config": {"Image": image},
        "State": {"Running": running, "Status": "running" if running else "exited"},
        "HostConfig": {"AutoRemove": auto_remove},
        "Mounts": list(mounts),
        "NetworkSettings": {"Ports": {"5432/tcp": [{"HostPort": "33571"}]}},
    }


ANON = {"Type": "volume", "Name": "a" * 64}
NAMED = {"Type": "volume", "Name": "hubtest-pg-x-data"}


def test_rm_container_is_fragile():
    # Arrange
    record = _record(auto_remove=True, mounts=[NAMED])
    # Act
    rows = fragile_test_dbs([record])
    # Assert
    assert "started with --rm" in rows[0]["reasons"][0]


def test_anonymous_volume_only_is_fragile():
    # Arrange
    record = _record(mounts=[ANON])
    # Act
    rows = fragile_test_dbs([record])
    # Assert
    assert rows[0]["reasons"] == ["no named volume"]


def test_named_volume_db_is_not_fragile():
    # Arrange
    record = _record(mounts=[NAMED])
    # Act
    rows = fragile_test_dbs([record])
    # Assert
    assert rows == []


def test_non_database_container_is_ignored():
    # Arrange
    record = _record(image="nginx:1", mounts=[])
    # Act
    rows = fragile_test_dbs([record])
    # Assert
    assert rows == []


def test_host_ports_reads_published_bindings():
    # Arrange
    record = _record()
    # Act
    ports = host_ports(record)
    # Assert
    assert ports == ["33571"]


def test_port_referenced_finds_a_live_process_naming_the_port():
    # Arrange: a real child whose argv names port 47123
    child = subprocess.Popen(
        [sys.executable, "-c", "import time, sys; time.sleep(60)", "--port", "47123"]
    )
    try:
        # Act
        users = port_referenced("47123")
    finally:
        child.kill()
        child.wait()
    # Assert
    assert any(f"pid {child.pid} " in u for u in users)
