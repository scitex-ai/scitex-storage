"""maintain: policy parsing, level stepping, expire guards and deletion, the
placement check, and the namespace-proof holder test. Real files only; an
empty directory stands in for /proc where a test must not see this host's
processes (it is a real directory, not a mock)."""

import os
import time
from pathlib import Path

import pytest
from click.testing import CliRunner

from scitex_storage._cli import main
from scitex_storage._maintain import (
    DEFAULT_POLICY,
    check_placement,
    load_policy,
    measure,
    parse_policy,
    run_policy,
)
from scitex_storage._maintain._expire import refusal, run_expire
from scitex_storage._maintain._policy import Rule
from scitex_storage._transfer._purge import _cwd_inside_by_identity, _dir_identity

OLD = time.time() - 30 * 86_400


@pytest.fixture
def sandbox_home(tmp_path):
    """$HOME at a real directory under tmp_path; restored afterwards."""
    home = tmp_path / "home"
    home.mkdir()
    previous = os.environ.get("HOME")
    os.environ["HOME"] = str(home)
    try:
        yield home
    finally:
        if previous is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = previous


@pytest.fixture
def empty_proc(tmp_path):
    proc = tmp_path / "proc"
    proc.mkdir()
    return proc


def _aged(path: Path) -> Path:
    for root, dirs, files in os.walk(path):
        for name in dirs + files:
            os.utime(os.path.join(root, name), (OLD, OLD))
    os.utime(path, (OLD, OLD))
    return path


def _unit(parent: Path, name: str, *, age: bool = True) -> Path:
    unit = parent / name
    (unit / "sub").mkdir(parents=True)
    (unit / "sub" / "f.bin").write_bytes(b"x" * 1024)
    return _aged(unit) if age else unit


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


@pytest.mark.parametrize(
    "marker, why",
    [(".git", "git repository"), ("PG_VERSION", "live database")],
)
def test_expire_refuses_git_and_databases(tmp_path, marker, why):
    # Arrange
    unit = _unit(tmp_path, "u")
    (unit / marker).write_text("x")
    # Act
    reason = refusal(unit)
    # Assert
    assert why in reason


def test_expire_refuses_research_tree_under_proj(sandbox_home):
    # Arrange
    unit = _unit(sandbox_home / "proj", "experiment")
    # Act
    reason = refusal(unit)
    # Assert
    assert "protected location" in reason


def test_expire_deletes_idle_unit_and_keeps_active_one(
    tmp_path, sandbox_home, empty_proc
):
    # Arrange
    pool = tmp_path / "pool"
    idle = _unit(pool, "idle")
    active = _unit(pool, "active", age=False)
    rule = Rule(
        name="t", kind="expire", options={"idle_days": 7, "paths": [f"{pool}/*"]}
    )
    # Act
    result = run_expire(rule, apply=True, proc=empty_proc)
    # Assert
    assert (idle.exists(), active.exists(), result["deleted"]) == (
        False,
        True,
        [str(idle)],
    )


def test_expire_dry_run_deletes_nothing(tmp_path, sandbox_home, empty_proc):
    # Arrange
    idle = _unit(tmp_path / "pool", "idle")
    rule = Rule(name="t", kind="expire", options={"paths": [f"{tmp_path}/pool/*"]})
    # Act
    result = run_expire(rule, apply=False, proc=empty_proc)
    # Assert
    assert (idle.exists(), len(result["would_delete"])) == (True, 1)


def test_cwd_identity_matches_ancestor_and_rejects_stranger(tmp_path):
    # Arrange
    inside = tmp_path / "wt" / "deep"
    inside.mkdir(parents=True)
    stranger = tmp_path / "other"
    stranger.mkdir()
    previous = os.getcwd()
    os.chdir(inside)
    try:
        # Act
        hit = _cwd_inside_by_identity(
            Path("/proc/self/cwd"), _dir_identity(tmp_path / "wt")
        )
        miss = _cwd_inside_by_identity(Path("/proc/self/cwd"), _dir_identity(stranger))
    finally:
        os.chdir(previous)
    # Assert
    assert (hit, miss) == (True, False)


def test_placement_without_separate_scratch_reports_nothing(tmp_path):
    # Arrange: scratch on the same filesystem as /
    scratch = "/"
    # Act
    report = check_placement(scratch=scratch, home=str(tmp_path), measure_sizes=False)
    # Assert
    assert (report["misplaced"], report["level"]) == ([], "ok")


def test_maintain_cli_prints_default_policy():
    # Arrange
    argv = ["maintain", "--print-default-policy"]
    # Act
    result = CliRunner().invoke(main, argv)
    # Assert
    assert (result.exit_code, "kind: worktree-reclaim" in result.output) == (0, True)
