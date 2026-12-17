"""Registration test for the `scitex-storage timers` CLI group."""

from click.testing import CliRunner

from scitex_storage._cli import main


def test_cli_timers_group_is_registered():
    # Arrange
    runner = CliRunner()
    # Act
    result = runner.invoke(main, ["timers", "--help"])
    # Assert
    assert result.exit_code == 0


def test_cli_timers_list_loads():
    # Arrange
    runner = CliRunner()
    # Act
    result = runner.invoke(main, ["timers", "list", "--help"])
    # Assert
    assert result.exit_code == 0


def test_cli_timers_remove_loads():
    # Arrange
    runner = CliRunner()
    # Act
    result = runner.invoke(main, ["timers", "remove", "--help"])
    # Assert
    assert result.exit_code == 0
