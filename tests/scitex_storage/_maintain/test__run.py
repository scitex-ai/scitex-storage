"""Level stepping: the worst watched filesystem decides; rules run at or
below the current level only."""

import json
import os
import shutil
import subprocess

import pytest

from scitex_storage._maintain._policy import parse_policy
from scitex_storage._maintain._run import _all_repos_refused, measure, run_policy


def test_measure_steps_to_critical(tmp_path):
    # Arrange: any real disk is below 100% free, so 100/100 forces critical
    policy = parse_policy(
        f"watch: [{tmp_path}]\nlevels: {{warn_free_percent: 100, "
        "critical_free_percent: 100}\n",
        "p",
    )
    # Act
    level, rows = measure(policy)
    # Assert
    assert (level, rows[0]["level"]) == ("critical", "critical")


def test_rule_not_due_below_its_level(tmp_path):
    # Arrange
    policy = parse_policy(
        f"watch: [{tmp_path}]\nlevels: {{warn_free_percent: 0, "
        "critical_free_percent: 0}\nrules:\n"
        f"  - {{name: later, kind: expire, when: warn, paths: ['{tmp_path}/*']}}\n",
        "p",
    )
    # Act
    report = run_policy(policy, apply=False, record=False)
    # Assert
    assert (report["level"], report["rules"][0]["ran"]) == ("ok", False)


def test_level_override_makes_a_warn_rule_due(tmp_path, sandbox_home):
    # Arrange
    policy = parse_policy(
        f"watch: [{tmp_path}]\nlevels: {{warn_free_percent: 0, "
        "critical_free_percent: 0}\nrules:\n"
        f"  - {{name: later, kind: expire, when: warn, paths: ['{tmp_path}/none-*']}}\n",
        "p",
    )
    # Act
    report = run_policy(policy, apply=False, level="warn", record=False)
    # Assert
    assert (report["rules"][0]["ran"], report["rules"][0]["ok"]) == (True, True)


@pytest.fixture
def repo_without_known_prs(tmp_path):
    """A real repository whose origin is no GitHub host: its PR state is unknown."""
    origin, repo = tmp_path / "origin.git", tmp_path / "repos" / "one"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(repo)], check=True)
    return repo


def test_a_reclaim_that_refused_every_repo_is_a_failed_rule(
    tmp_path, sandbox_home, repo_without_known_prs
):
    # Arrange
    policy = parse_policy(
        f"watch: [{tmp_path}]\nrules:\n"
        f"  - {{name: worktrees, kind: worktree-reclaim, repos: ['{repo_without_known_prs}']}}\n",
        "p",
    )
    # Act
    rule = run_policy(policy, apply=False, record=False)["rules"][0]
    # Assert
    assert (rule["ok"], "all 1 repo(s) refused" in rule["detail"]) == (False, True), rule


@pytest.mark.parametrize(
    "payload",
    [
        {"repos": ["/a", "/b"], "refusals": {"/a": "PR state unknown"}},
        {"repos": ["/a"], "refusals": {}},
        {"repos": [], "refusals": {}},
    ],
)
def test_a_reclaim_that_looked_somewhere_is_not_a_failure(payload):
    # Arrange
    output = json.dumps(payload)
    # Act
    refused = _all_repos_refused(output)
    # Assert
    assert refused is None


def test_a_reclaim_that_refused_every_repo_says_how_much_waits():
    # Arrange
    trees = [{"size_kb": 3 * 1024**2}, {"size_kb": None}]
    output = json.dumps(
        {"repos": ["/a"], "refusals": {"/a": "PR state unknown"}, "worktrees": trees}
    )
    # Act
    refused = _all_repos_refused(output)
    # Assert
    assert "2 worktree(s), 3.0 GiB, not checked; PR state unknown" in refused


@pytest.fixture
def docker_out_of_reach(tmp_path):
    """The docker client is there, its daemon is not: the socket does not exist."""
    previous = os.environ.get("DOCKER_HOST")
    os.environ["DOCKER_HOST"] = f"unix://{tmp_path}/no-daemon.sock"
    yield
    if previous is None:
        os.environ.pop("DOCKER_HOST", None)
    else:
        os.environ["DOCKER_HOST"] = previous


@pytest.mark.skipif(not shutil.which("docker"), reason="needs the docker client")
def test_a_docker_reclaim_that_refused_is_a_failed_rule(
    tmp_path, sandbox_home, docker_out_of_reach
):
    # Arrange
    policy = parse_policy(
        f"watch: [{tmp_path}]\nrules:\n"
        "  - {name: cache, kind: docker-reclaim, kinds: [build-cache]}\n",
        "p",
    )
    # Act
    rule = run_policy(policy, apply=False, record=False)["rules"][0]
    # Assert
    assert (rule["ok"], "could not query docker" in rule["detail"]) == (False, True), (
        rule
    )
