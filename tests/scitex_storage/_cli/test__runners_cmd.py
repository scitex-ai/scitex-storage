"""Registration test for the `scitex-storage runners` CLI group."""

from click.testing import CliRunner

from scitex_storage._cli import main


def test_cli_runners_group_is_registered():
    # Arrange
    runner = CliRunner()
    # Act
    result = runner.invoke(main, ["runners", "--help"])
    # Assert
    assert result.exit_code == 0
