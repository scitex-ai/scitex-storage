"""``scitex-storage cache prune``: dry-run by default, exit codes, policy rule."""

import json
import os

import pytest
from click.testing import CliRunner

from scitex_storage._cli import main
from scitex_storage._maintain._policy import DEFAULT_POLICY, parse_policy
from scitex_storage._maintain._run import run_policy


@pytest.fixture(autouse=True)
def fake_uv(tmp_path):
    """A program named uv: names a cache here, empties it, or fails on request."""
    cache, programs = tmp_path / "cache", tmp_path / "bin"
    cache.mkdir()
    programs.mkdir()
    (cache / "old.bin").write_bytes(b"x" * 100_000)
    (programs / "uv").write_text(
        f'#!/bin/sh\n[ "$2" = dir ] && echo {cache} && exit 0\n'
        f"[ -e {tmp_path}/fail ] && exit 2\nrm -f {cache}/old.bin\n"
    )
    (programs / "uv").chmod(0o755)
    before = {name: os.environ.get(name) for name in ("HOME", "PATH")}
    os.environ.update(HOME=str(tmp_path), PATH=f"{programs}:{os.environ['PATH']}")
    yield tmp_path
    os.environ.update({k: v for k, v in before.items() if v is not None})


def _run(*args):
    return CliRunner().invoke(main, ["cache", "prune", *args])


def test_the_default_is_a_dry_run(fake_uv):
    # Arrange
    old = fake_uv / "cache" / "old.bin"
    # Act
    result = _run("uv", "--reason", "test")
    # Assert
    assert (result.exit_code, old.exists()) == (0, True)


def test_dry_run_wins_over_yes(fake_uv):
    # Arrange
    old = fake_uv / "cache" / "old.bin"
    # Act
    _run("uv", "--reason", "test", "--yes", "--dry-run")
    # Assert
    assert old.exists()


def test_yes_prunes_and_reports_the_freed_bytes(fake_uv):
    # Arrange
    args = ("uv", "--reason", "test", "--yes", "--json")
    # Act
    audit = json.loads(_run(*args).output)["audit"]
    # Assert
    assert (audit["status"], audit["bytes_freed"] >= 100_000) == ("pruned", True)


def test_a_failing_manager_exits_19(fake_uv):
    # Arrange
    (fake_uv / "fail").touch()
    # Act
    result = _run("uv", "--reason", "test", "--yes")
    # Assert
    assert result.exit_code == 19


def test_an_unknown_manager_is_a_usage_error():
    # Arrange
    name = "conda"
    # Act
    result = _run(name, "--reason", "test")
    # Assert
    assert result.exit_code == 2


def test_a_policy_rule_prunes_the_cache(fake_uv):
    # Arrange
    policy = parse_policy(
        f"watch: [{fake_uv}]\nrules:\n"
        "  - {name: caches, kind: cache-prune, managers: [uv]}\n",
        "p",
    )
    # Act
    rule = run_policy(policy, apply=True, record=False)["rules"][0]
    # Assert
    assert (rule["ok"], (fake_uv / "cache" / "old.bin").exists()) == (True, False)


def test_an_unknown_manager_in_a_policy_is_an_error():
    # Arrange
    text = "rules:\n  - {name: caches, kind: cache-prune, managers: [conda]}\n"
    # Act
    call = lambda: parse_policy(text, "p")  # noqa: E731
    # Assert
    with pytest.raises(ValueError, match="conda"):
        call()


def test_the_built_in_policy_has_no_active_cache_rule():
    # Arrange
    policy = parse_policy(DEFAULT_POLICY, "default")
    # Act
    kinds = [rule.kind for rule in policy.rules]
    # Assert
    assert "cache-prune" not in kinds


def test_the_commented_example_works_when_enabled():
    # Arrange
    start = DEFAULT_POLICY.index("  # - name: package-caches")
    example = DEFAULT_POLICY[start:].split("  # Versioned image")[0]
    text = "rules:\n" + example.replace("  # ", "  ")
    # Act
    rules = parse_policy(text, "p").rules
    # Assert
    assert [(r.kind, r.when, r.options) for r in rules] == [
        ("cache-prune", "warn", {"managers": ["uv"]})
    ]


# EOF
