"""Unit tests for the ``scitex-storage docker-volumes prune`` CLI command.

Registration and guards that hold on every host; the removing path is covered
against the real docker CLI in ``_transfer/test__docker_volumes.py``.
"""

import os

import pytest
from click.testing import CliRunner

from scitex_storage._cli import main


@pytest.fixture(autouse=True)
def home(tmp_path):
    """Keep any audit record inside the test's own tree."""
    path = tmp_path / "home"
    path.mkdir()
    previous = os.environ.get("HOME")
    os.environ["HOME"] = str(path)
    yield path
    if previous is None:
        os.environ.pop("HOME", None)
    else:
        os.environ["HOME"] = previous


def test_cli_docker_volumes_is_a_registered_verb():
    # Arrange
    runner = CliRunner()
    # Act
    result = runner.invoke(main, ["docker-volumes", "prune", "--help"])
    # Assert
    assert "anonymous" in result.output.lower()


def test_cli_docker_volumes_prune_requires_reason():
    # Arrange
    runner = CliRunner()
    # Act
    result = runner.invoke(main, ["docker-volumes", "prune"])
    # Assert
    assert result.exit_code == 2


def test_cli_docker_volumes_prune_refuses_blank_reason_with_exit_18():
    # Arrange
    runner = CliRunner()
    # Act
    result = runner.invoke(
        main, ["docker-volumes", "prune", "--reason", " ", "--no-measure"]
    )
    # Assert
    assert result.exit_code == 18
