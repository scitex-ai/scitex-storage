"""No answer from Docker is not "no containers"."""

import os

import pytest

from scitex_storage._maintain._containers import fragile_test_dbs, list_containers


@pytest.fixture
def docker(tmp_path):
    """Put a stand-in ``docker`` with the given shell body first in PATH."""
    previous = os.environ["PATH"]

    def install(body):
        programs = tmp_path / "programs"
        programs.mkdir()
        (programs / "docker").write_text(f"#!/bin/sh\n{body}\n")
        (programs / "docker").chmod(0o755)
        os.environ["PATH"] = f"{programs}{os.pathsep}{previous}"

    yield install
    os.environ["PATH"] = previous


DENIED = "echo 'permission denied while trying to connect' >&2; exit 1"


def test_listing_raises_when_docker_refuses(docker):
    # Arrange
    docker(DENIED)
    # Act
    # Assert
    with pytest.raises(RuntimeError, match="permission denied"):
        list_containers()


def test_database_check_raises_when_docker_refuses(docker):
    # Arrange
    docker(DENIED)
    # Act
    # Assert
    with pytest.raises(RuntimeError, match="permission denied"):
        fragile_test_dbs()


def test_listing_raises_when_inspect_fails(docker):
    # Arrange
    docker(f"[ \"$1\" = ps ] && {{ echo abc; exit 0; }}\n{DENIED}")
    # Act
    # Assert
    with pytest.raises(RuntimeError, match="permission denied"):
        list_containers()


def test_a_container_that_ended_meanwhile_is_left_out(docker):
    # Arrange
    docker(
        "[ \"$1\" = ps ] && { echo abc def; exit 0; }\n"
        "echo '[{\"Name\": \"/abc\"}]'; echo 'Error: No such object: def' >&2; exit 1"
    )
    # Act
    found = list_containers()
    # Assert
    assert found == [{"Name": "/abc"}]


def test_no_containers_is_an_empty_list(docker):
    # Arrange
    docker("exit 0")
    # Act
    found = list_containers()
    # Assert
    assert found == []
