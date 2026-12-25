"""restore / restore_test / repo_status against real restic repositories."""

from __future__ import annotations

import subprocess

import pytest

from scitex_storage._snapshot import (
    SnapshotRefused,
    apply_create,
    plan_create,
    read_status,
    repo_status,
    restore,
    restore_test,
)
from scitex_storage._snapshot._restore import (
    SCRATCH_MARKER,
    remove_scratch,
    tenant_dirs,
)

from .conftest import capture


def _snap(source, repo):
    return apply_create(plan_create([str(source)], repo), repo)


def _git_repo(path):
    path.mkdir(parents=True, exist_ok=True)
    (path / "README").write_text("hello\n")
    env = {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.org",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.org",
        "HOME": str(path),
        "PATH": "/usr/bin:/bin",
    }
    for args in (["init", "-q"], ["add", "README"], ["commit", "-qm", "init"]):
        subprocess.run(["git", "-C", str(path), *args], check=True, env=env)


def test_restore_refuses_a_non_empty_target(source, repo, tmp_path):
    # Arrange
    _snap(source, repo)
    target = tmp_path / "occupied"
    target.mkdir()
    (target / "keep.txt").write_text("do not overwrite")
    # Act
    error = capture(lambda: restore(repo, target))
    # Assert
    assert isinstance(error, SnapshotRefused)


def test_restore_brings_back_file_content(source, repo, tmp_path):
    # Arrange
    _snap(source, repo)
    original = source / "user1" / "proj" / "file2.txt"
    # Act
    target = restore(repo, tmp_path / "restored")
    # Assert
    restored = target / str(original).lstrip("/")
    assert restored.read_text() == original.read_text()


def test_restore_with_include_restores_only_that_path(source, repo, tmp_path):
    # Arrange
    _snap(source, repo)
    wanted = str(source / "user2")
    # Act
    target = restore(repo, tmp_path / "restored", includes=[wanted])
    # Assert
    assert not (target / str(source / "user0").lstrip("/")).exists()


def test_tenant_dirs_are_children_of_the_snapshot_root():
    # Arrange
    snap = {"paths": ["/data/users"]}
    nodes = [
        {"type": "dir", "path": "/data/users/a"},
        {"type": "dir", "path": "/data/users/a/x"},
        {"type": "file", "path": "/data/users/f"},
    ]
    # Act
    tenants = tenant_dirs(snap, nodes)
    # Assert
    assert tenants == ["/data/users/a"]


def test_restore_test_passes_on_a_healthy_snapshot(source, repo, tmp_path):
    # Arrange
    _snap(source, repo)
    # Act
    result = restore_test(repo, tmp_path / "scratch", sample=5, seed=1)
    # Assert
    assert result.ok is True


def test_restore_test_compares_unchanged_files_with_live(source, repo, tmp_path):
    # Arrange
    _snap(source, repo)
    # Act
    result = restore_test(repo, tmp_path / "scratch", sample=12, seed=1)
    # Assert
    assert result.compared_with_live == result.restored_files


def test_restore_test_fsck_checks_restored_git_repos(source, repo, tmp_path):
    # Arrange -- every tenant holds a repo, so the random tenant must too
    for tenant in ("user0", "user1", "user2"):
        _git_repo(source / tenant / "repo")
    _snap(source, repo)
    # Act
    result = restore_test(repo, tmp_path / "scratch", sample=3, seed=2)
    # Assert
    assert result.git_repos_checked == 1


def test_restore_test_keeps_empty_dirs_of_unborn_git_repos(source, repo, tmp_path):
    # Arrange -- an unborn repo (git init, no commit) is only empty directories
    # plus a few small files; dropping empty dirs makes it "not a git repository"
    for tenant in ("user0", "user1", "user2"):
        subprocess.run(
            ["git", "init", "-q", str(source / tenant / "unborn")], check=True
        )
    _snap(source, repo)
    # Act
    result = restore_test(repo, tmp_path / "scratch", sample=1, seed=3)
    # Assert
    assert result.git_failures == []


def test_restore_test_removes_its_scratch(source, repo, tmp_path):
    # Arrange
    _snap(source, repo)
    scratch = tmp_path / "scratch"
    # Act
    restore_test(repo, scratch, sample=3, seed=1)
    # Assert
    assert list(scratch.iterdir()) == []


def test_restore_test_records_verdict(source, repo, tmp_path):
    # Arrange
    _snap(source, repo)
    status = tmp_path / "status.json"
    # Act
    restore_test(repo, tmp_path / "scratch", sample=3, seed=1, status_path=status)
    # Assert
    assert read_status(status)["stages"]["restore_test"]["ok"] is True


def test_restore_test_fails_on_an_empty_repo(repo, tmp_path):
    # Arrange
    status = tmp_path / "status.json"
    # Act
    capture(lambda: restore_test(repo, tmp_path / "scratch", status_path=status))
    # Assert
    assert read_status(status)["stages"]["restore_test"]["ok"] is False


def test_remove_scratch_refuses_a_foreign_marker(tmp_path):
    # Arrange
    scratch = tmp_path / "restore-test-x"
    scratch.mkdir()
    (scratch / SCRATCH_MARKER).write_text("someone-else")
    # Act
    removed = remove_scratch(scratch, "mine")
    # Assert
    assert removed is False


def test_repo_status_names_the_latest_snapshot(source, repo):
    # Arrange
    result = _snap(source, repo)
    # Act
    facts = repo_status(repo)
    # Assert
    assert facts["latest"] == result.snapshot_id


@pytest.fixture
def xattr_file(source):
    """A source file carrying a user xattr (skip where the fs has none)."""
    import os

    path = source / "user0" / "proj" / "file0.txt"
    try:
        os.setxattr(path, "user.stx_test", b"1")
    except OSError:
        pytest.skip("filesystem under tmp_path does not support user xattrs")
    return path


def test_restore_excluding_xattrs_restores_none(xattr_file, source, repo, tmp_path):
    # Arrange
    import os

    _snap(source, repo)
    # Act
    target = restore(repo, tmp_path / "restored", exclude_xattrs=("*",))
    # Assert
    assert "user.stx_test" not in os.listxattr(target / str(xattr_file).lstrip("/"))


def test_restore_keeps_xattrs_by_default(xattr_file, source, repo, tmp_path):
    # Arrange
    import os

    _snap(source, repo)
    # Act
    target = restore(repo, tmp_path / "restored")
    # Assert
    assert "user.stx_test" in os.listxattr(target / str(xattr_file).lstrip("/"))


def _scratch_with_a_linked_folder(tmp_path):
    """A test's scratch folder that holds a restored link to *kept*."""
    kept = tmp_path / "kept"
    kept.mkdir()
    kept.chmod(0o755)
    scratch = tmp_path / "scratch"
    (scratch / "locked").mkdir(parents=True)
    (scratch / SCRATCH_MARKER).write_text("mine", encoding="utf-8")
    (scratch / "link").symlink_to(kept, target_is_directory=True)
    (scratch / "locked").chmod(0o500)
    return scratch, kept


def test_remove_scratch_leaves_the_mode_of_a_linked_folder(tmp_path):
    # Arrange
    scratch, kept = _scratch_with_a_linked_folder(tmp_path)
    # Act
    remove_scratch(scratch, "mine")
    # Assert
    assert kept.stat().st_mode & 0o777 == 0o755


def test_remove_scratch_removes_a_scratch_that_holds_a_link(tmp_path):
    # Arrange
    scratch, _ = _scratch_with_a_linked_folder(tmp_path)
    # Act
    remove_scratch(scratch, "mine")
    # Assert
    assert not scratch.exists()

