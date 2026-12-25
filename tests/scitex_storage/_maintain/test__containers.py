"""Test-DB container rules on `docker inspect`-shaped records (the daemon's
own JSON format, written out as data; no daemon is called), plus the port
reference scan against the real /proc."""

import os
import socket
import subprocess
import sys

import pytest

from scitex_storage._maintain._containers import (
    connected_clients,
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


@pytest.fixture
def served():
    """A real listening socket and the record of a container that serves it.

    The "container" is this test process: its network namespace is read the
    same way as a container's.
    """
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        yield server, {
            "Config": {"ExposedPorts": {f"{port}/tcp": {}}},
            "State": {"Running": True, "Pid": os.getpid()},
        }


def test_connected_clients_counts_an_open_connection(served):
    # Arrange
    server, record = served
    with socket.create_connection(server.getsockname()):
        # Act
        clients = connected_clients(record)
    # Assert
    assert clients == 1


def test_connected_clients_is_zero_when_nobody_is_connected(served):
    # Arrange
    _server, record = served
    # Act
    clients = connected_clients(record)
    # Assert
    assert clients == 0


def test_connected_clients_is_unknown_when_the_process_cannot_be_read(served, tmp_path):
    # Arrange: an empty process table
    _server, record = served
    # Act
    clients = connected_clients(record, proc=tmp_path)
    # Assert
    assert clients is None


def test_connected_clients_is_zero_for_a_stopped_container():
    # Arrange
    record = _record(running=False)
    # Act
    clients = connected_clients(record)
    # Assert
    assert clients == 0
