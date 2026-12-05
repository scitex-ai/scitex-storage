"""Real restic repositories on tmp_path (no mocks, no monkeypatch).

restic must be installed (CI installs the pinned release binary). Without it
these tests report a skip, which is not snapshot coverage.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import shutil
from pathlib import Path

import pytest

from scitex_storage._snapshot import Repo, init_repo


@contextlib.contextmanager
def environ(**values):
    """Set (str) or unset (None) environment variables, restoring them after."""
    saved = {key: os.environ.get(key) for key in values}
    try:
        for key, value in values.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


@pytest.fixture(autouse=True)
def _sandbox_home(tmp_path):
    """Run logs go under a private HOME, never the developer's runtime tree."""
    home = tmp_path / "home"
    home.mkdir()
    with environ(HOME=str(home), RESTIC_CACHE_DIR=str(tmp_path / "restic-cache")):
        yield


@pytest.fixture
def restic_available():
    if not (os.environ.get("SCITEX_STORAGE_RESTIC") or shutil.which("restic")):
        message = "restic not installed (CI installs it); this is not snapshot coverage"
        if os.environ.get("SCITEX_STORAGE_TESTS_REQUIRE_RESTIC") == "1":
            pytest.fail(message)
        pytest.skip(message)


@pytest.fixture
def password_file(tmp_path) -> Path:
    path = tmp_path / "restic.pass"
    path.write_text(secrets.token_urlsafe(32))
    path.chmod(0o600)
    return path


@pytest.fixture
def repo(tmp_path, password_file, restic_available) -> Repo:
    handle = Repo(str(tmp_path / "repo"), str(password_file))
    init_repo(handle)
    return handle


@pytest.fixture
def second_repo(tmp_path, password_file, repo) -> Repo:
    handle = Repo(str(tmp_path / "repo2"), str(password_file))
    init_repo(handle, chunker_from=repo)
    return handle


def make_tree(root: Path, tenants: int = 3, files_per_tenant: int = 4) -> Path:
    """A users-like tree: tenant dirs with files (contents unique per file)."""
    for t in range(tenants):
        for f in range(files_per_tenant):
            path = root / f"user{t}" / "proj" / f"file{f}.txt"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"tenant {t} file {f}\n" * (f + 1))
    return root


@pytest.fixture
def source(tmp_path) -> Path:
    return make_tree(tmp_path / "users")


def capture(action):
    """Run ``action``; return the exception it raised (or None). Never asserts."""
    try:
        action()
    except Exception as exc:  # noqa: BLE001 -- the caller inspects it
        return exc
    return None
