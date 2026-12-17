"""expire: guards refuse research trees, git work and live databases; idle
units go through purge; active units and dry-runs delete nothing."""

import os
import time
from pathlib import Path

import pytest

from scitex_storage._maintain._expire import refusal, run_expire
from scitex_storage._maintain._policy import Rule

OLD = time.time() - 30 * 86_400


def _unit(parent: Path, name: str, *, age: bool = True) -> Path:
    unit = parent / name
    (unit / "sub").mkdir(parents=True)
    (unit / "sub" / "f.bin").write_bytes(b"x" * 1024)
    if age:
        for root, dirs, files in os.walk(unit):
            for entry in dirs + files:
                os.utime(os.path.join(root, entry), (OLD, OLD))
        os.utime(unit, (OLD, OLD))
    return unit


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


def test_expire_skips_symlinks(tmp_path, sandbox_home, empty_proc):
    # Arrange: a moved-away cache leaves a symlink behind; it is never a unit
    target = _unit(tmp_path / "elsewhere", "cache")
    pool = tmp_path / "pool"
    pool.mkdir()
    (pool / "cache").symlink_to(target)
    rule = Rule(name="t", kind="expire", options={"paths": [f"{pool}/*"]})
    # Act
    result = run_expire(rule, apply=True, proc=empty_proc)
    # Assert
    assert (target.exists(), result["skipped"][0]["why"]) == (True, "symlink")
