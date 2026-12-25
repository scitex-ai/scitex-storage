"""Tests for ``scitex-storage worktree reclaim`` on real temporary repos.

The CLI reads the real process table and asks the real ``gh``. A bare origin
on a local path is not a GitHub remote, so PR state is unknown here: that is
what the refusal test relies on, and the other tests pass ``--no-pr-check``.
"""

import json
import os
import subprocess

import pytest
from click.testing import CliRunner

from scitex_storage._cli import main
from scitex_storage._cli._worktree_cmd import parse_duration


def _git(path, *args):
    return subprocess.run(
        ["git", "-C", str(path), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture(autouse=True)
def home(tmp_path):
    path = tmp_path / "home"
    path.mkdir()
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text(
        "[user]\n\tname = t\n\temail = t@example.org\n[commit]\n\tgpgsign = false\n"
    )
    values = {
        "HOME": str(path),
        "GIT_CONFIG_GLOBAL": str(gitconfig),
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    previous = {key: os.environ.get(key) for key in values}
    os.environ.update(values)
    yield path
    for key, value in previous.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


@pytest.fixture
def world(tmp_path):
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", str(origin))
    repo = tmp_path / "repo"
    _git(tmp_path, "clone", str(origin), str(repo))
    (repo / ".gitignore").write_text(".worktrees/\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    _git(repo, "push", "origin", "HEAD:main")
    wt = repo / ".worktrees" / "agent-a"
    _git(repo, "worktree", "add", "-b", "agent-a", str(wt))
    _git(wt, "push", "origin", "agent-a")
    return repo, wt


FAST = ["--min-idle", "0", "--no-pr-check", "--size-timeout", "10"]


def test_cli_worktree_reclaim_is_a_registered_verb():
    # Arrange
    runner = CliRunner()
    # Act
    result = runner.invoke(main, ["worktree", "reclaim", "--help"])
    # Assert
    assert result.exit_code == 0


def test_cli_dry_run_lists_an_eligible_worktree(world):
    # Arrange
    repo, wt = world
    # Act
    result = CliRunner().invoke(
        main, ["worktree", "reclaim", str(repo), *FAST, "--json"]
    )
    # Assert
    assert [w["eligible"] for w in json.loads(result.output)["worktrees"]] == [True]


def test_cli_dry_run_keeps_the_worktree(world):
    # Arrange
    repo, wt = world
    # Act
    CliRunner().invoke(main, ["worktree", "reclaim", str(repo), *FAST])
    # Assert
    assert wt.exists()


def test_cli_yes_removes_the_worktree(world):
    # Arrange
    repo, wt = world
    # Act
    CliRunner().invoke(main, ["worktree", "reclaim", str(repo), *FAST, "--yes"])
    # Assert
    assert not wt.exists()


def test_cli_dry_run_wins_over_yes(world):
    # Arrange
    repo, wt = world
    # Act
    CliRunner().invoke(
        main, ["worktree", "reclaim", str(repo), *FAST, "--yes", "--dry-run"]
    )
    # Assert
    assert wt.exists()


def test_cli_unknown_pr_state_exits_refused(world):
    # Arrange
    repo, wt = world
    # Act
    result = CliRunner().invoke(
        main, ["worktree", "reclaim", str(repo), "--min-idle", "0", "--yes"]
    )
    # Assert
    assert result.exit_code == 18


def test_cli_config_protect_is_honoured(world, home):
    # Arrange
    repo, wt = world
    config = home / "storage.yaml"
    config.write_text("worktree_reclaim:\n  protect: [agent-a]\n")
    args = ["worktree", "reclaim", str(repo), *FAST, "--config", str(config), "--json"]
    # Act
    result = CliRunner().invoke(main, args)
    # Assert
    assert json.loads(result.output)["worktrees"][0]["reasons"] == ["protected"]


def test_cli_protect_file_is_honoured(world, home):
    # Arrange
    repo, wt = world
    listing = home / "protect.txt"
    listing.write_text("# keep these\nagent-a\n")
    args = [
        "worktree",
        "reclaim",
        str(repo),
        *FAST,
        "--protect-file",
        str(listing),
        "--json",
    ]
    # Act
    result = CliRunner().invoke(main, args)
    # Assert
    assert json.loads(result.output)["worktrees"][0]["reasons"] == ["protected"]


@pytest.mark.parametrize(
    "text,seconds", [("90", 90), ("30m", 1_800), ("2h", 7_200), ("1d", 86_400)]
)
def test_parse_duration_converts_units_to_seconds(text, seconds):
    # Arrange
    given = text
    # Act
    value = parse_duration(given)
    # Assert
    assert value == seconds


def test_a_stored_answer_lets_a_run_without_github_go_on(world):
    # Arrange: the real gh cannot answer for a local origin
    from scitex_storage._transfer._worktree_git import PrState
    from scitex_storage._transfer._worktree_pr_states import store_pr_state

    repo = world[0] if isinstance(world, tuple) else world
    store_pr_state(repo, PrState(open=frozenset()))
    # Act
    result = CliRunner().invoke(main, ["worktree", "reclaim", str(repo), "--min-idle", "0", "--json"])
    # Assert
    assert (result.exit_code, json.loads(result.output)["refusals"]) == (0, {})


def test_store_pr_states_reports_a_repository_it_could_not_ask_about(world):
    # Arrange
    repo = world[0] if isinstance(world, tuple) else world
    # Act
    result = CliRunner().invoke(main, ["worktree", "store-pr-states", str(repo)])
    # Assert
    assert (result.exit_code, "stored: 0 of 1" in result.output) == (18, True)


# EOF
