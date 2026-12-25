"""Tests for ``worktree reclaim`` against REAL git repositories.

Every test builds a bare "origin", a clone of it and linked worktrees in
``tmp_path``. PR state is handed in through ``pr_lookup`` (the API's own
parameter), so no test talks to GitHub. The ``proc`` seam narrows the process
table to processes the test owns, as in the ``purge`` tests; holder detection
still reads the real ``/proc/<pid>`` entries.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

from scitex_storage._transfer._worktree_git import PrState
from scitex_storage._transfer._worktree_reclaim import (
    WorktreeReclaimOptions,
    apply_worktree_reclaim,
    plan_worktree_reclaim,
    worktree_reclaim_log_dir,
)


def _git(path, *args):
    return subprocess.run(
        ["git", "-C", str(path), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture(autouse=True)
def isolated(tmp_path):
    """Sandboxed HOME (audit records) and git identity."""
    home = tmp_path / "home"
    home.mkdir()
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text(
        "[user]\n\tname = t\n\temail = t@example.org\n"
        "[commit]\n\tgpgsign = false\n[init]\n\tdefaultBranch = main\n"
    )
    values = {
        "HOME": str(home),
        "GIT_CONFIG_GLOBAL": str(gitconfig),
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    previous = {key: os.environ.get(key) for key in values}
    os.environ.update(values)
    yield home
    for key, value in previous.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


@pytest.fixture
def repo(tmp_path):
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", str(origin))
    main = tmp_path / "repo"
    _git(tmp_path, "clone", str(origin), str(main))
    (main / ".gitignore").write_text(".worktrees/\nGITIGNORED/\nbuild/\n")
    (main / "README").write_text("hello\n")
    _git(main, "add", ".")
    _git(main, "commit", "-m", "init")
    _git(main, "push", "origin", "HEAD:main")
    return main


@pytest.fixture
def proc(tmp_path):
    path = tmp_path / "proc"
    path.mkdir()
    (path / "self").symlink_to(f"/proc/{os.getpid()}")
    return path


def _add(repo, name, *, parent=None, push=True):
    base = Path(parent) if parent else repo
    path = base / ".worktrees" / name
    _git(repo, "worktree", "add", "-b", name, str(path))
    (path / f"{name}.txt").write_text(name)
    _git(path, "add", ".")
    _git(path, "commit", "-m", name)
    if push:
        _git(path, "push", "origin", name)
    return path


def _plan(repo, proc, tmp_path, prs=None, **opts):
    opts.setdefault("min_idle", 0)
    return plan_worktree_reclaim(
        [repo],
        options=WorktreeReclaimOptions(**opts),
        pr_lookup=lambda _repo: prs or PrState(),
        proc=proc,
        cwd=str(tmp_path),
    )


def _apply(plan, proc, tmp_path, prs=None):
    return apply_worktree_reclaim(
        plan, pr_lookup=lambda _repo: prs or PrState(), proc=proc, cwd=str(tmp_path)
    )


def _verdict(plan, path):
    return next(w for w in plan.worktrees if Path(w.path) == Path(path))


def test_clean_pushed_worktree_is_removed(repo, proc, tmp_path):
    # Arrange
    wt = _add(repo, "agent-a")
    # Act
    _apply(_plan(repo, proc, tmp_path), proc, tmp_path)
    # Assert
    assert not wt.exists()


def test_dry_run_changes_nothing(repo, proc, tmp_path):
    # Arrange
    wt = _add(repo, "agent-a")
    # Act
    _plan(repo, proc, tmp_path)
    # Assert
    assert (wt / "agent-a.txt").exists()


def test_dry_run_writes_no_audit(repo, proc, tmp_path):
    # Arrange
    _add(repo, "agent-a")
    # Act
    _plan(repo, proc, tmp_path)
    # Assert
    assert not worktree_reclaim_log_dir().exists()


def test_main_worktree_is_never_a_candidate(repo, proc, tmp_path):
    # Arrange
    _add(repo, "agent-a")
    # Act
    plan = _plan(repo, proc, tmp_path, under=str(tmp_path))
    # Assert
    assert str(repo) not in [w.path for w in plan.worktrees]


def test_worktree_holding_the_cwd_is_skipped(repo, proc, tmp_path):
    # Arrange
    wt = _add(repo, "agent-a")
    # Act
    plan = plan_worktree_reclaim(
        [repo],
        options=WorktreeReclaimOptions(min_idle=0),
        pr_lookup=lambda _r: PrState(),
        proc=proc,
        cwd=str(wt),
    )
    # Assert
    assert "contains the current working directory" in _verdict(plan, wt).reasons


def test_match_limits_candidates(repo, proc, tmp_path):
    # Arrange
    _add(repo, "agent-a")
    _add(repo, "human-b")
    # Act
    plan = _plan(repo, proc, tmp_path, match="agent-*")
    # Assert
    assert [Path(w.path).name for w in plan.worktrees] == ["agent-a"]


def test_dirty_worktree_is_skipped(repo, proc, tmp_path):
    # Arrange
    wt = _add(repo, "agent-a")
    (wt / "scratch.txt").write_text("unsaved")
    # Act
    plan = _plan(repo, proc, tmp_path)
    # Assert
    assert "uncommitted changes (1 entry)" in _verdict(plan, wt).reasons


def test_unpushed_worktree_is_skipped(repo, proc, tmp_path):
    # Arrange
    wt = _add(repo, "agent-a", push=False)
    # Act
    plan = _plan(repo, proc, tmp_path)
    # Assert
    assert "1 commit(s) not on origin" in _verdict(plan, wt).reasons


def test_merged_pr_admits_unpushed_commits(repo, proc, tmp_path):
    # Arrange
    wt = _add(repo, "agent-a", push=False)
    prs = PrState(merged=frozenset({"agent-a"}))
    # Act
    plan = _plan(repo, proc, tmp_path, prs=prs)
    # Assert
    assert _verdict(plan, wt).eligible


def test_open_pr_is_skipped(repo, proc, tmp_path):
    # Arrange
    wt = _add(repo, "agent-a")
    prs = PrState(open=frozenset({"agent-a"}))
    # Act
    plan = _plan(repo, proc, tmp_path, prs=prs)
    # Assert
    assert "open PR for agent-a" in _verdict(plan, wt).reasons


def test_unknown_pr_state_refuses_the_repo(repo, proc, tmp_path):
    # Arrange
    _add(repo, "agent-a")
    prs = PrState(open=None, error="gh is not installed")
    # Act
    plan = _plan(repo, proc, tmp_path, prs=prs)
    # Assert
    assert plan.eligible == []


def test_a_stored_answer_is_named_in_the_plan(repo, proc, tmp_path):
    # Arrange
    wt = _add(repo, "agent-a")
    prs = PrState(open=frozenset(), stored_age=7_200)
    # Act
    plan = _plan(repo, proc, tmp_path, prs=prs)
    # Assert
    assert "open PRs as of 2.0 h ago (stored answer)" in _verdict(plan, wt).notes


def test_no_pr_check_admits_unknown_pr_state(repo, proc, tmp_path):
    # Arrange
    wt = _add(repo, "agent-a")
    prs = PrState(open=None, error="gh is not installed")
    # Act
    plan = _plan(repo, proc, tmp_path, prs=prs, pr_check=False)
    # Assert
    assert _verdict(plan, wt).eligible


def test_recent_activity_is_skipped(repo, proc, tmp_path):
    # Arrange
    wt = _add(repo, "agent-a")
    # Act
    plan = _plan(repo, proc, tmp_path, min_idle=3600)
    # Assert
    assert any(r.startswith("active") for r in _verdict(plan, wt).reasons)


def test_index_rewrite_is_not_activity(repo, proc, tmp_path):
    # Arrange: old commit + old gitdir HEAD files, then a fresh index write
    wt = _add(repo, "agent-a")
    gitdir = Path(_git(wt, "rev-parse", "--absolute-git-dir"))
    for name in ("HEAD", "logs/HEAD"):
        os.utime(gitdir / name, (1, 1))
    commit_time = int(_git(wt, "log", "-1", "--format=%ct"))
    os.utime(gitdir / "index", None)
    # Act
    plan = plan_worktree_reclaim(
        [repo],
        options=WorktreeReclaimOptions(min_idle=3600),
        pr_lookup=lambda _r: PrState(),
        proc=proc,
        cwd=str(tmp_path),
        now=commit_time + 7200,
    )
    # Assert
    assert _verdict(plan, wt).eligible


def _plan_two_hours_after_the_commit(repo, wt, proc, tmp_path):
    return plan_worktree_reclaim(
        [repo],
        options=WorktreeReclaimOptions(min_idle=3600),
        pr_lookup=lambda _r: PrState(),
        proc=proc,
        cwd=str(tmp_path),
        now=int(_git(wt, "log", "-1", "--format=%ct")) + 7200,
    )


def test_reflog_rewritten_by_git_gc_is_not_activity(repo, proc, tmp_path):
    # Arrange: nothing happened for two hours, then `git gc` rewrote the reflog file
    wt = _add(repo, "agent-a")
    gitdir = Path(_git(wt, "rev-parse", "--absolute-git-dir"))
    just_now = int(_git(wt, "log", "-1", "--format=%ct")) + 7100
    os.utime(gitdir / "logs" / "HEAD", (just_now, just_now))
    # Act
    plan = _plan_two_hours_after_the_commit(repo, wt, proc, tmp_path)
    # Assert
    assert _verdict(plan, wt).eligible, _verdict(plan, wt).reasons


def test_a_recent_reflog_entry_is_activity(repo, proc, tmp_path):
    # Arrange: a checkout or reset 100 s ago, with an old file time
    wt = _add(repo, "agent-a")
    log = Path(_git(wt, "rev-parse", "--absolute-git-dir")) / "logs" / "HEAD"
    just_now = int(_git(wt, "log", "-1", "--format=%ct")) + 7100
    head = _git(wt, "rev-parse", "HEAD")
    log.write_text(
        log.read_text() + f"{head} {head} A B <a@b.c> {just_now} +0900\treset: moving to HEAD\n"
    )
    os.utime(log, (1, 1))
    # Act
    plan = _plan_two_hours_after_the_commit(repo, wt, proc, tmp_path)
    # Assert
    assert any(r.startswith("active") for r in _verdict(plan, wt).reasons)


def test_locked_worktree_is_skipped(repo, proc, tmp_path):
    # Arrange
    wt = _add(repo, "agent-a")
    _git(repo, "worktree", "lock", "--reason", "in use elsewhere", str(wt))
    # Act
    plan = _plan(repo, proc, tmp_path)
    # Assert
    assert "locked: in use elsewhere" in _verdict(plan, wt).reasons


def test_protected_worktree_is_skipped(repo, proc, tmp_path):
    # Arrange
    wt = _add(repo, "keep")
    # Act
    plan = _plan(repo, proc, tmp_path, protect=("keep",))
    # Assert
    assert "protected" in _verdict(plan, wt).reasons


def test_worktree_nested_in_a_protected_one_is_skipped(repo, proc, tmp_path):
    # Arrange
    parent = _add(repo, "keep")
    child = _add(repo, "agent-c", parent=parent)
    # Act
    plan = _plan(repo, proc, tmp_path, protect=("keep",))
    # Assert
    assert "protected" in _verdict(plan, child).reasons


def test_parent_with_a_kept_child_is_skipped(repo, proc, tmp_path):
    # Arrange
    parent = _add(repo, "agent-p")
    child = _add(repo, "agent-c", parent=parent)
    (child / "scratch.txt").write_text("unsaved")
    # Act
    plan = _plan(repo, proc, tmp_path)
    # Assert
    assert any(
        r.startswith("contains worktree") for r in _verdict(plan, parent).reasons
    )


def test_nested_child_then_parent_removed_in_one_run(repo, proc, tmp_path):
    # Arrange
    parent = _add(repo, "agent-p")
    _add(repo, "agent-c", parent=parent)
    # Act
    _apply(_plan(repo, proc, tmp_path), proc, tmp_path)
    # Assert
    assert not parent.exists()


def test_nested_child_is_removed_before_parent(repo, proc, tmp_path):
    # Arrange
    parent = _add(repo, "agent-p")
    child = _add(repo, "agent-c", parent=parent)
    # Act
    result = _apply(_plan(repo, proc, tmp_path), proc, tmp_path)
    # Assert
    removed = [r["path"] for r in result["results"] if r["result"] == "removed"]
    assert removed == [str(child), str(parent)]


def test_process_with_cwd_inside_is_skipped(repo, proc, tmp_path):
    # Arrange
    wt = _add(repo, "agent-a")
    child = subprocess.Popen(["sleep", "30"], cwd=wt)
    (proc / str(child.pid)).symlink_to(f"/proc/{child.pid}")
    try:
        # Act
        plan = _plan(repo, proc, tmp_path)
    finally:
        child.kill()
        child.wait()
    # Assert
    assert any(r.startswith("in use by pid") for r in _verdict(plan, wt).reasons)


def test_gates_are_rechecked_before_removal(repo, proc, tmp_path):
    # Arrange
    wt = _add(repo, "agent-a")
    plan = _plan(repo, proc, tmp_path)
    (wt / "late.txt").write_text("written after the plan")
    # Act
    _apply(plan, proc, tmp_path)
    # Assert
    assert (wt / "late.txt").exists()


def test_rescue_copies_a_gitignored_file(repo, proc, tmp_path):
    # Arrange
    wt = _add(repo, "agent-a")
    (wt / "GITIGNORED").mkdir()
    (wt / "GITIGNORED" / "notes.md").write_text("keep me")
    # Act
    result = _apply(_plan(repo, proc, tmp_path), proc, tmp_path)
    # Assert
    rescued = Path(result["results"][0]["rescued_to"]) / "GITIGNORED" / "notes.md"
    assert rescued.read_text() == "keep me"


def test_rescue_preserves_a_dangling_symlink(repo, proc, tmp_path):
    # Arrange
    wt = _add(repo, "agent-a")
    (wt / "GITIGNORED").mkdir()
    (wt / "GITIGNORED" / "dangling").symlink_to("/nonexistent/target")
    # Act
    result = _apply(_plan(repo, proc, tmp_path), proc, tmp_path)
    # Assert
    rescued = Path(result["results"][0]["rescued_to"]) / "GITIGNORED" / "dangling"
    assert os.readlink(rescued) == "/nonexistent/target"


def test_worktrees_with_one_folder_name_keep_all_rescued_files(repo, proc, tmp_path):
    # Arrange
    for name in ("alice", "bob"):
        wt = repo / ".worktrees" / name / "fix"
        _git(repo, "worktree", "add", "-b", f"{name}-fix", str(wt))
        (wt / "GITIGNORED").mkdir()
        (wt / "GITIGNORED" / "notes.md").write_text(f"notes of {name}")
    # Act
    result = _apply(_plan(repo, proc, tmp_path), proc, tmp_path)
    # Assert
    assert {p.read_text() for p in Path(result["log_dir"]).rglob("notes.md")} == {
        "notes of alice",
        "notes of bob",
    }


def test_a_worktree_on_a_disk_that_is_away_keeps_its_git_state(repo, proc, tmp_path):
    # Arrange -- a commit that only the detached HEAD of that worktree names
    disk, away = tmp_path / "usb", tmp_path / "usb-away"
    disk.mkdir()
    _git(repo, "worktree", "add", "--detach", str(disk / "wt"))
    (disk / "wt" / "work.txt").write_text("work")
    _git(disk / "wt", "add", ".")
    _git(disk / "wt", "commit", "-m", "only here")
    _add(repo, "agent-a")
    disk.rename(away)
    # Act
    _apply(_plan(repo, proc, tmp_path), proc, tmp_path)
    away.rename(disk)
    # Assert
    assert _git(disk / "wt", "log", "-1", "--format=%s") == "only here"


def test_ignored_files_not_rescued_are_reported(repo, proc, tmp_path):
    # Arrange
    wt = _add(repo, "agent-a")
    (wt / "build").mkdir()
    (wt / "build" / "out.bin").write_bytes(b"x")
    # Act
    plan = _plan(repo, proc, tmp_path)
    # Assert
    assert _verdict(plan, wt).lost == ["build/ (1 file)"]


@pytest.mark.parametrize("allow_lost", [False, True])
def test_ignored_data_keeps_the_worktree_unless_allowed(repo, proc, tmp_path, allow_lost):
    # Arrange: a release archive that git ignores and nobody else has
    wt = _add(repo, "agent-a")
    (wt / "build").mkdir()
    (wt / "build" / "release.zip").write_text("only copy")
    # Act
    _apply(_plan(repo, proc, tmp_path, allow_lost=allow_lost), proc, tmp_path)
    # Assert
    assert wt.exists() is not allow_lost


@pytest.mark.parametrize(
    "cache", ["__pycache__/m.pyc", "pkg.egg-info/PKG-INFO", ".coverage.host.pid1.X"]
)
def test_a_cache_does_not_keep_the_worktree(repo, proc, tmp_path, cache):
    # Arrange
    wt = _add(repo, "agent-a")
    (wt / "build" / cache).parent.mkdir(parents=True)
    (wt / "build" / cache).write_text("x")
    # Act
    plan = _plan(repo, proc, tmp_path)
    # Assert
    assert _verdict(plan, wt).eligible, _verdict(plan, wt).reasons


def test_git_repository_in_ignored_dir_blocks_removal(repo, proc, tmp_path):
    # Arrange
    wt = _add(repo, "agent-a")
    _git(tmp_path, "init", str(wt / "build" / "inner"))
    # Act
    plan = _plan(repo, proc, tmp_path)
    # Assert
    assert (
        "contains a git repository in ignored build/inner/"
        in _verdict(plan, wt).reasons
    )


def test_audit_jsonl_records_the_removal(repo, proc, tmp_path):
    # Arrange
    _add(repo, "agent-a")
    # Act
    result = _apply(_plan(repo, proc, tmp_path), proc, tmp_path)
    # Assert
    lines = (Path(result["log_dir"]) / "records.jsonl").read_text().splitlines()
    assert [(r["phase"], r.get("result")) for r in map(json.loads, lines)] == [
        ("intent", None),
        ("outcome", "removed"),
    ]


def test_audit_records_df_before_and_after(repo, proc, tmp_path):
    # Arrange
    _add(repo, "agent-a")
    # Act
    result = _apply(_plan(repo, proc, tmp_path), proc, tmp_path)
    # Assert
    run = json.loads((Path(result["log_dir"]) / "run.json").read_text())
    assert bool(run["df_before"]) and bool(run["df_after"])


def test_skipped_worktree_is_audited(repo, proc, tmp_path):
    # Arrange
    wt = _add(repo, "agent-a", push=False)
    # Act
    result = _apply(_plan(repo, proc, tmp_path), proc, tmp_path)
    # Assert
    assert result["results"][0]["result"] == "skipped" and wt.exists()


def test_branch_survives_removal(repo, proc, tmp_path):
    # Arrange
    _add(repo, "agent-a")
    # Act
    _apply(_plan(repo, proc, tmp_path), proc, tmp_path)
    # Assert
    assert _git(repo, "branch", "--list", "agent-a").strip("* ") == "agent-a"


# EOF
