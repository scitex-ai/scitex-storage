"""Tests for the audited ``purge`` engine.

Holder and mount detection run against REAL processes and the real
``/proc/<pid>`` entries. The ``proc`` seam narrows the process table to the
processes a test owns, because a non-root runner cannot inspect other users'
processes -- and the engine rightly refuses when it cannot look.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scitex_storage._transfer import _purge
from scitex_storage._transfer._purge import (
    PurgeRefusedError,
    apply_purge,
    plan_purge,
    purge_log_dir,
)

REASON = "superseded by a newer root"


@pytest.fixture
def home(tmp_path):
    path = tmp_path / "home"
    path.mkdir()
    previous = os.environ.get("HOME")
    os.environ["HOME"] = str(path)
    yield path
    if previous is None:
        os.environ.pop("HOME", None)
    else:
        os.environ["HOME"] = previous


@pytest.fixture
def proc(tmp_path):
    """A process table holding only this test process."""
    path = tmp_path / "proc"
    path.mkdir()
    (path / "self").symlink_to(f"/proc/{os.getpid()}")
    return path


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "work" / "stale-root"
    (root / "sub").mkdir(parents=True)
    (root / "a.bin").write_bytes(b"a" * 8_192)
    (root / "sub" / "b.bin").write_bytes(b"b" * 4_096)
    return root


def _plan(tree, proc, *, reason=REASON, confirm=None):
    return plan_purge(
        tree,
        reason=reason,
        confirm=str(tree) if confirm is None else confirm,
        proc=proc,
    )


def _spawn(proc: Path, cwd: Path, setup: str = ""):
    """A process that has done ``setup`` and now waits."""
    code = f"import time\n{setup}\nprint('ready', flush=True)\ntime.sleep(30)"
    child = subprocess.Popen(
        [sys.executable, "-c", code], cwd=cwd, stdout=subprocess.PIPE
    )
    (proc / str(child.pid)).symlink_to(f"/proc/{child.pid}")
    child.stdout.readline()
    return child


@pytest.fixture
def holder_in_tree(tree, proc):
    child = _spawn(proc, tree / "sub")
    yield child
    child.kill()
    child.wait()


def _apply_or_refusal(plan, proc):
    try:
        return apply_purge(plan, proc=proc)
    except PurgeRefusedError as exc:
        return exc


def test_plan_is_ready_for_an_unused_tree(tree, proc, home):
    # Arrange
    target = tree
    # Act
    plan = _plan(target, proc)
    # Assert
    assert plan.ready, plan.refusals


def test_plan_counts_every_entry(tree, proc, home):
    # Arrange
    target = tree
    # Act
    plan = _plan(target, proc)
    # Assert
    assert plan.entries == 4


def test_plan_deletes_nothing(tree, proc, home):
    # Arrange
    target = tree
    # Act
    _plan(target, proc)
    # Assert
    assert (target / "sub" / "b.bin").exists()


def test_plan_refuses_a_mismatched_confirm(tree, proc, home):
    # Arrange
    wrong = str(tree.parent)
    # Act
    plan = _plan(tree, proc, confirm=wrong)
    # Assert
    assert any("--confirm" in r for r in plan.refusals)


def test_plan_refuses_an_empty_reason(tree, proc, home):
    # Arrange
    blank = "  "
    # Act
    plan = _plan(tree, proc, reason=blank)
    # Assert
    assert any("--reason" in r for r in plan.refusals)


def test_plan_refuses_a_relative_path(proc, home):
    # Arrange
    relative = "stale-root"
    # Act
    plan = plan_purge(relative, reason=REASON, confirm=relative, proc=proc)
    # Assert
    assert any("absolute" in r for r in plan.refusals)


def test_plan_refuses_a_symlink(tree, proc, home):
    # Arrange
    link = tree.parent / "link"
    link.symlink_to(tree)
    # Act
    plan = _plan(link, proc)
    # Assert
    assert any("symlink" in r for r in plan.refusals)


def test_plan_refuses_a_top_level_path(proc, home):
    # Arrange
    top = "/tmp"
    # Act
    plan = plan_purge(top, reason=REASON, confirm=top, proc=proc)
    # Assert
    assert any("top-level" in r for r in plan.refusals)


def test_plan_refuses_an_ancestor_of_home(tmp_path, proc, home):
    # Arrange
    ancestor = tmp_path
    # Act
    plan = plan_purge(ancestor, reason=REASON, confirm=str(ancestor), proc=proc)
    # Assert
    assert any("home" in r for r in plan.refusals)


def test_plan_refuses_a_missing_path(tree, proc, home):
    # Arrange
    gone = tree.parent / "gone"
    # Act
    plan = _plan(gone, proc)
    # Assert
    assert any("nothing at" in r for r in plan.refusals)


def test_plan_refuses_a_process_whose_cwd_is_inside(tree, proc, home, holder_in_tree):
    # Arrange
    pid = holder_in_tree.pid
    # Act
    plan = _plan(tree, proc)
    # Assert
    assert any(f"pid {pid}" in r and "cwd=" in r for r in plan.refusals)


def test_plan_refuses_a_process_holding_an_open_file(tree, proc, home):
    # Arrange
    code = f"f = open({str(tree / 'a.bin')!r})"
    child = _spawn(proc, tree.parent, code)
    # Act
    try:
        plan = _plan(tree, proc)
    finally:
        child.kill()
        child.wait()
    # Assert
    assert any(f"pid {child.pid}" in r and "a.bin" in r for r in plan.refusals)


def test_plan_refuses_a_bind_mount_sourced_inside(tree, proc, home):
    # Arrange: another mount namespace bind-mounts tree/sub at /data.
    device = os.lstat(tree).st_dev
    number = f"{os.major(device)}:{os.minor(device)}"
    inner = _purge._path_in_filesystem(tree, number, proc)
    other = proc / "4242"
    (other / "ns").mkdir(parents=True)
    (other / "ns" / "mnt").symlink_to("mnt:[4026599999]")
    (other / "mountinfo").write_text(
        f"900 1 {os.major(device)}:{os.minor(device)} {inner}/sub /data rw - ext4 /dev/x rw\n"
    )
    # Act
    plan = _plan(tree, proc)
    # Assert
    assert any("bind mount" in r and "/data" in r for r in plan.refusals)


def test_unescape_mount_decodes_octal_spaces():
    # Arrange
    escaped = r"/mnt/with\040space"
    # Act
    decoded = _purge._unescape_mount(escaped)
    # Assert
    assert decoded == "/mnt/with space"


def test_plan_counts_files_hard_linked_from_outside(tree, proc, home):
    # Arrange
    os.link(tree / "a.bin", tree.parent / "kept.bin")
    # Act
    plan = _plan(tree, proc)
    # Assert
    assert plan.hard_linked_outside == 1


def test_plan_counts_internal_hard_links_as_freed(tree, proc, home):
    # Arrange
    os.link(tree / "a.bin", tree / "sub" / "a-again.bin")
    # Act
    plan = _plan(tree, proc)
    # Assert
    assert plan.expected_bytes_freed == plan.allocated_bytes


def test_apply_refuses_a_plan_with_another_confirmed_path(tree, proc, home):
    # Arrange
    plan = _plan(tree, proc, confirm=str(tree.parent))
    # Act
    # Assert
    with pytest.raises(_purge.PurgeRefusedError, match="--confirm"):
        _purge.apply_purge(plan, proc=proc)


def test_apply_deletes_the_tree(tree, proc, home):
    # Arrange
    plan = _plan(tree, proc)
    # Act
    apply_purge(plan, proc=proc)
    # Assert
    assert not tree.exists()


def test_apply_keeps_the_parent(tree, proc, home):
    # Arrange
    plan = _plan(tree, proc)
    # Act
    apply_purge(plan, proc=proc)
    # Assert
    assert tree.parent.is_dir()


def test_apply_writes_a_purged_audit_record(tree, proc, home):
    # Arrange
    plan = _plan(tree, proc)
    # Act
    audit = apply_purge(plan, proc=proc)
    # Assert
    record = json.loads(Path(audit["audit_log"]).read_text())
    assert (record["status"], record["path"], record["reason"]) == (
        "purged",
        str(tree),
        REASON,
    )


def test_apply_records_free_space_before_and_after(tree, proc, home):
    # Arrange
    plan = _plan(tree, proc)
    # Act
    audit = apply_purge(plan, proc=proc)
    # Assert
    assert (
        audit["bytes_freed"] == audit["free_bytes_after"] - audit["free_bytes_before"]
    )


def test_apply_audit_lives_under_purge_logs(tree, proc, home):
    # Arrange
    plan = _plan(tree, proc)
    # Act
    audit = apply_purge(plan, proc=proc)
    # Assert
    assert Path(audit["audit_log"]).parent == purge_log_dir()


def test_apply_refuses_a_holder_that_appeared_after_planning(tree, proc, home):
    # Arrange
    plan = _plan(tree, proc)
    child = _spawn(proc, tree)
    # Act
    try:
        outcome = _apply_or_refusal(plan, proc)
    finally:
        child.kill()
        child.wait()
    # Assert
    assert isinstance(outcome, PurgeRefusedError)


def test_apply_refusal_leaves_the_tree(tree, proc, home):
    # Arrange
    plan = _plan(tree, proc)
    child = _spawn(proc, tree)
    # Act
    try:
        _apply_or_refusal(plan, proc)
    finally:
        child.kill()
        child.wait()
    # Assert
    assert (tree / "a.bin").exists()


def test_apply_refusal_is_audited(tree, proc, home):
    # Arrange
    plan = _plan(tree, proc)
    child = _spawn(proc, tree)
    try:
        _apply_or_refusal(plan, proc)
    finally:
        child.kill()
        child.wait()
    # Act
    statuses = [
        json.loads(p.read_text())["status"] for p in purge_log_dir().glob("*.json")
    ]
    # Assert
    assert statuses == ["refused"]


def test_apply_without_an_audit_destination_deletes_nothing(tree, proc, home):
    # Arrange: the runtime directory is a file, so no audit can be written.
    runtime = home / ".scitex" / "scitex-storage"
    runtime.mkdir(parents=True)
    (runtime / "runtime").write_text("not a directory")
    # Act
    _apply_or_refusal(_plan(tree, proc), proc)
    # Assert
    assert (tree / "a.bin").exists()


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "work" / "index.sqlite"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"d" * 8_192)
    return path


def _file_plan(path, proc, **kwargs):
    return plan_purge(path, reason=REASON, confirm=str(path), proc=proc, **kwargs)


def test_plan_reports_a_regular_file_as_type_file(db, proc, home):
    # Arrange
    target = db
    # Act
    plan = _file_plan(target, proc)
    # Assert
    assert (plan.ready, plan.kind, plan.size) == (True, "file", 8_192)


def test_plan_of_a_file_reports_the_bytes_it_frees(db, proc, home):
    # Arrange
    expected = os.lstat(db).st_blocks * 512
    # Act
    plan = _file_plan(db, proc)
    # Assert
    assert plan.expected_bytes_freed == expected


def test_apply_unlinks_a_regular_file(db, proc, home):
    # Arrange
    plan = _file_plan(db, proc)
    # Act
    apply_purge(plan, proc=proc)
    # Assert
    assert not db.exists()


def test_apply_audits_a_file_with_type_size_and_inode(db, proc, home):
    # Arrange
    inode = os.lstat(db).st_ino
    # Act
    audit = apply_purge(_file_plan(db, proc), proc=proc)
    # Assert
    record = json.loads(Path(audit["audit_log"]).read_text())
    assert (record["status"], record["type"], record["size"], record["inode"]) == (
        "purged",
        "file",
        8_192,
        inode,
    )


def test_plan_refuses_a_symlink_to_a_file(db, proc, home):
    # Arrange
    link = db.parent / "link.sqlite"
    link.symlink_to(db)
    # Act
    plan = _file_plan(link, proc)
    # Assert
    assert any("symlink" in r for r in plan.refusals)


def test_plan_refuses_a_fifo(tmp_path, proc, home):
    # Arrange
    fifo = tmp_path / "work" / "pipe"
    fifo.parent.mkdir(parents=True)
    os.mkfifo(fifo)
    # Act
    plan = _file_plan(fifo, proc)
    # Assert
    assert any("regular file" in r for r in plan.refusals)


def test_apply_without_sidecars_keeps_the_wal(db, proc, home):
    # Arrange
    wal = Path(f"{db}-wal")
    wal.write_bytes(b"w")
    # Act
    apply_purge(_file_plan(db, proc), proc=proc)
    # Assert
    assert wal.exists()


def test_apply_with_sidecars_removes_wal_and_shm(db, proc, home):
    # Arrange
    for suffix in ("-wal", "-shm"):
        Path(f"{db}{suffix}").write_bytes(b"s")
    # Act
    apply_purge(_file_plan(db, proc, with_sidecars=True), proc=proc)
    # Assert
    assert sorted(p.name for p in db.parent.iterdir()) == []


def test_plan_refuses_sidecars_for_a_directory(tree, proc, home):
    # Arrange
    target = tree
    # Act
    plan = _file_plan(target, proc, with_sidecars=True)
    # Assert
    assert any("--with-sidecars" in r for r in plan.refusals)


def test_apply_audits_a_tree_as_type_directory(tree, proc, home):
    # Arrange
    plan = _plan(tree, proc)
    # Act
    audit = apply_purge(plan, proc=proc)
    # Assert
    assert audit["type"] == "directory"


def _sleeper_in(directory):
    """A real child process whose cwd is ``directory``."""
    return subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"], cwd=directory
    )


def test_cwd_identity_matches_an_ancestor_directory(tmp_path):
    # Arrange: identity (device, inode) up the chain, which is what catches a
    # containerised process whose cwd path never string-matches the host path
    inside = tmp_path / "wt" / "deep"
    inside.mkdir(parents=True)
    child = _sleeper_in(inside)
    try:
        # Act
        hit = _purge._cwd_inside_by_identity(
            Path(f"/proc/{child.pid}/cwd"), _purge._dir_identity(tmp_path / "wt")
        )
    finally:
        child.kill()
        child.wait()
    # Assert
    assert hit is True


def test_cwd_identity_rejects_an_unrelated_directory(tmp_path):
    # Arrange
    inside = tmp_path / "wt" / "deep"
    inside.mkdir(parents=True)
    stranger = tmp_path / "other"
    stranger.mkdir()
    child = _sleeper_in(inside)
    try:
        # Act
        hit = _purge._cwd_inside_by_identity(
            Path(f"/proc/{child.pid}/cwd"), _purge._dir_identity(stranger)
        )
    finally:
        child.kill()
        child.wait()
    # Assert
    assert hit is False


# EOF
