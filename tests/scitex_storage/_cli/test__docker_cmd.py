"""Tests for the ``docker reclaim`` verb: the exit codes are the contract."""

from __future__ import annotations

from click.testing import CliRunner

from scitex_storage._cli._docker_cmd import EXIT_REFUSED, docker_group


def test_docker_reclaim_blank_reason_exits_refused():
    # Arrange
    runner = CliRunner()
    # Act
    result = runner.invoke(docker_group, ["reclaim", "--reason", " "])
    # Assert
    assert result.exit_code == EXIT_REFUSED


def test_docker_reclaim_help_names_the_audit_directory():
    # Arrange
    runner = CliRunner()
    # Act
    result = runner.invoke(docker_group, ["reclaim", "--help"])
    # Assert
    assert "docker-reclaim-logs" in result.output
