"""Policy parsing: the default parses, bad input is refused, never guessed."""

import pytest

from scitex_storage._maintain._policy import DEFAULT_POLICY, load_policy, parse_policy


def test_default_policy_parses_with_every_kind():
    # Arrange
    text = DEFAULT_POLICY
    # Act
    policy = parse_policy(text, "default")
    # Assert
    assert {r.kind for r in policy.rules} == {
        "expire",
        "worktree-reclaim",
        "docker-reclaim",
        "images-prune",
        "runners-prune",
        "stale-containers",
    }


def test_explicit_missing_policy_is_an_error(tmp_path):
    # Arrange
    missing = tmp_path / "nope.yaml"
    # Act
    call = lambda: load_policy(str(missing))  # noqa: E731
    # Assert
    with pytest.raises(FileNotFoundError, match="nope.yaml"):
        call()


def test_unknown_kind_is_refused():
    # Arrange
    text = "rules: [{name: x, kind: rm-rf}]"
    # Act
    call = lambda: parse_policy(text, "p")  # noqa: E731
    # Assert
    with pytest.raises(ValueError, match="kind must be one of"):
        call()


def test_inverted_levels_are_refused():
    # Arrange
    text = "levels: {warn_free_percent: 5, critical_free_percent: 15}"
    # Act
    call = lambda: parse_policy(text, "p")  # noqa: E731
    # Assert
    with pytest.raises(ValueError, match="critical <= warn"):
        call()
