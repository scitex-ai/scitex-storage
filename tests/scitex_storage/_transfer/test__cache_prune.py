"""The manager's own command prunes; the record says what it freed.

Real managers on caches inside the test's own folder. Where a manager is not
installed its test is skipped. A manager that fails is a real failing program
placed first on PATH.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from scitex_storage._transfer._cache_prune import (
    CachePruneRefusedError,
    apply_cache_prune,
    cache_prune_log_dir,
    plan_cache_prune,
)

_VARIABLES = (
    "HOME",
    "PATH",
    "UV_CACHE_DIR",
    "APPTAINER_CACHEDIR",
    "npm_config_cache",
    "XDG_CACHE_HOME",
    "PIP_CACHE_DIR",
)

needs_uv = pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv")
needs_npm = pytest.mark.skipif(shutil.which("npm") is None, reason="needs npm")
needs_apptainer = pytest.mark.skipif(
    shutil.which("apptainer") is None, reason="needs apptainer"
)


@pytest.fixture(autouse=True)
def own_caches(tmp_path):
    """Every manager's cache, and the records, inside this test's folder."""
    before = {name: os.environ.get(name) for name in _VARIABLES}
    os.environ.update(
        HOME=str(tmp_path),
        XDG_CACHE_HOME=str(tmp_path / "xdg"),
        UV_CACHE_DIR=str(tmp_path / "uv"),
        PIP_CACHE_DIR=str(tmp_path / "pip"),
        APPTAINER_CACHEDIR=str(tmp_path / "apptainer"),
        npm_config_cache=str(tmp_path / "npm"),
    )
    yield tmp_path
    for name, value in before.items():
        os.environ.pop(name, None)
        if value is not None:
            os.environ[name] = value


@pytest.fixture
def uv_cache(own_caches):
    """A real uv cache with one unreferenced archive of 2 MiB."""
    cache = own_caches / "uv"
    # uv 0.14 and later touch only a folder that is marked as a cache.
    cache.mkdir()
    (cache / "CACHEDIR.TAG").write_text(
        "Signature: 8a477f597d28d172789f06886806bc55\n"
    )
    subprocess.run(["uv", "cache", "prune", "-q"], check=True)
    orphan = cache / "archive-v0" / "nobody-refers-to-me"
    orphan.mkdir(parents=True)
    (orphan / "data.bin").write_bytes(os.urandom(2 << 20))
    return cache


def _program(folder: Path, name: str, body: str) -> None:
    """Place a real program called ``name`` first on PATH."""
    folder.mkdir(exist_ok=True)
    (folder / name).write_text(f"#!/bin/sh\n{body}\n")
    (folder / name).chmod(0o755)
    os.environ["PATH"] = f"{folder}:{os.environ['PATH']}"


def _refusal(action) -> str:
    try:
        action()
    except CachePruneRefusedError as error:
        return str(error)
    return ""


@needs_uv
def test_uv_prunes_an_unreferenced_archive(uv_cache):
    # Arrange
    plan = plan_cache_prune("uv", reason="test")
    # Act
    apply_cache_prune(plan)
    # Assert
    assert not (uv_cache / "archive-v0" / "nobody-refers-to-me").exists()


@needs_uv
def test_the_record_holds_what_was_really_freed(uv_cache):
    # Arrange
    plan = plan_cache_prune("uv", reason="test")
    # Act
    audit = apply_cache_prune(plan)
    record = json.loads(Path(audit["audit_log"]).read_text())
    # Assert
    assert (record["status"], record["reason"], record["bytes_freed"] >= 2 << 20) == (
        "pruned",
        "test",
        True,
    )


@needs_uv
def test_a_plan_removes_nothing(uv_cache):
    # Arrange
    orphan = uv_cache / "archive-v0" / "nobody-refers-to-me" / "data.bin"
    # Act
    plan = plan_cache_prune("uv", reason="test")
    # Assert
    assert (orphan.exists(), plan.allocated_bytes >= 2 << 20) == (True, True)


@needs_npm
def test_npm_checks_its_own_cache(own_caches):
    # Arrange
    (own_caches / "npm" / "_cacache").mkdir(parents=True)
    # Act
    audit = apply_cache_prune(plan_cache_prune("npm", reason="test"))
    # Assert
    assert (audit["status"], audit["cache_dir"]) == ("pruned", str(own_caches / "npm"))


@needs_apptainer
def test_apptainer_keeps_recent_entries(own_caches):
    # Arrange
    (own_caches / "apptainer").mkdir()
    # Act
    audit = apply_cache_prune(plan_cache_prune("apptainer", reason="test"))
    # Assert
    assert (audit["status"], audit["command"][-2:]) == ("pruned", ["--days", "7"])


def test_a_missing_cache_is_nothing_to_do(own_caches):
    # Arrange
    _program(own_caches / "bin", "uv", f"echo {own_caches}/not-there")
    # Act
    audit = apply_cache_prune(plan_cache_prune("uv", reason="test"))
    # Assert
    assert (audit["status"], cache_prune_log_dir().exists()) == ("nothing-to-do", False)


def test_a_failing_manager_is_recorded_as_failed(own_caches):
    # Arrange
    cache = own_caches / "cache"
    cache.mkdir()
    _program(
        own_caches / "bin",
        "uv",
        f'[ "$2" = dir ] && echo {cache} && exit 0\necho "cache is locked" >&2\nexit 2',
    )
    # Act
    audit = apply_cache_prune(plan_cache_prune("uv", reason="test"))
    record = json.loads(Path(audit["audit_log"]).read_text())
    # Assert
    assert (record["status"], record["exit_code"], record["output"]) == (
        "failed",
        2,
        "cache is locked",
    )


def test_a_manager_that_names_no_cache_is_refused(own_caches):
    # Arrange
    _program(own_caches / "bin", "uv", "echo relative/path")
    plan = plan_cache_prune("uv", reason="test")
    # Act
    refusal = _refusal(lambda: apply_cache_prune(plan))
    # Assert
    assert "did not name its cache" in refusal


def test_nothing_runs_without_a_record(own_caches):
    # Arrange -- the folder for the records is a file, so no record can be made
    cache, ran = own_caches / "cache", own_caches / "ran"
    cache.mkdir()
    _program(
        own_caches / "bin",
        "uv",
        f'[ "$2" = dir ] && echo {cache} && exit 0\ntouch {ran}',
    )
    plan = plan_cache_prune("uv", reason="test")
    cache_prune_log_dir().parent.mkdir(parents=True)
    cache_prune_log_dir().write_bytes(b"")
    # Act
    refusal = _refusal(lambda: apply_cache_prune(plan))
    # Assert
    assert ("could not write the audit record" in refusal, ran.exists()) == (
        True,
        False,
    )


def test_an_unknown_manager_is_an_error():
    # Arrange
    name = "conda"
    # Act
    call = lambda: plan_cache_prune(name, reason="test")  # noqa: E731
    # Assert
    with pytest.raises(ValueError, match="unknown manager"):
        call()


# EOF
