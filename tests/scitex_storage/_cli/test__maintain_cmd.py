"""CLI surface of `maintenance run` and `placement validate`."""

from click.testing import CliRunner

from scitex_storage._cli import main


def test_maintenance_run_prints_default_policy():
    # Arrange
    argv = ["maintenance", "run", "--print-default-policy"]
    # Act
    result = CliRunner().invoke(main, argv)
    # Assert
    assert (result.exit_code, "kind: worktree-reclaim" in result.output) == (0, True)


def test_maintenance_run_refuses_missing_policy(tmp_path):
    # Arrange
    argv = ["maintenance", "run", "--policy", str(tmp_path / "absent.yaml")]
    # Act
    result = CliRunner().invoke(main, argv)
    # Assert
    assert (result.exit_code, "policy file not found" in result.output) == (1, True)
