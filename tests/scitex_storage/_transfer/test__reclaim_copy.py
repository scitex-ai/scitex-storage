"""The source of a cross-filesystem reclaim goes only after its content matched.

Real files on two real filesystems. A damaged copy is made by a real ``cp``
program placed first on PATH: it copies, and then changes one byte.
"""

import os
import shutil
import stat
import tempfile
from pathlib import Path

import pytest

from scitex_storage._transfer._reclaim import (
    apply_reclaim,
    load_manifest,
    plan_reclaim,
    restore_reclaim,
)
from scitex_storage._transfer._reclaim_copy import (
    apply_metadata,
    copy_verified,
    publish,
    remove_source,
)


def _attempt(action) -> str:
    """The refusal's text, or "" when the action went through."""
    try:
        action()
    except (OSError, RuntimeError) as error:
        return str(error)
    return ""


@pytest.fixture
def other(tmp_path):
    """A folder on a second real filesystem, with HOME kept inside tmp_path."""
    shm = Path("/dev/shm")
    if not shm.is_dir() or shm.stat().st_dev == tmp_path.stat().st_dev:
        pytest.skip("needs /dev/shm on a filesystem other than tmp_path")
    before = {name: os.environ.get(name) for name in ("HOME", "PATH")}
    os.environ["HOME"] = str(tmp_path / "home")
    try:
        with tempfile.TemporaryDirectory(prefix="stx-reclaim-copy-", dir=shm) as root:
            yield Path(root)
    finally:
        os.environ.update({k: v for k, v in before.items() if v is not None})


@pytest.fixture
def tree(tmp_path):
    """A tree with what a plain copy tends to lose."""
    root = tmp_path / "tree"
    (root / "sub").mkdir(parents=True)
    (root / "empty").mkdir()
    (root / "sub" / "data.bin").write_bytes(b"0123456789")
    (root / "run.sh").write_bytes(b"#!/bin/sh\n")
    (root / "run.sh").chmod(0o777)
    os.link(root / "sub" / "data.bin", root / "z-same-file")
    (root / "link").symlink_to("sub/data.bin")
    os.utime(root / "sub" / "data.bin", ns=(10**18, 10**18 + 123456789))
    os.utime(root / "sub", ns=(10**18, 10**18 + 5))
    return root


@pytest.fixture
def damaging_cp(tmp_path, other):
    """``cp`` that succeeds and leaves one wrong byte of the right length."""
    programs = tmp_path / "programs"
    programs.mkdir()
    program = programs / "cp"
    program.write_text(
        "#!/bin/sh\n"
        f'{shutil.which("cp")} "$@" || exit 1\n'
        'for last in "$@"; do :; done\n'
        'printf X | dd of="$last/sub/data.bin" bs=1 seek=3 conv=notrunc 2>/dev/null\n'
    )
    program.chmod(0o755)
    os.environ["PATH"] = f"{programs}:{os.environ['PATH']}"
    return other


def test_a_wrong_byte_of_the_right_size_keeps_the_source(tree, damaging_cp):
    # Arrange
    plan = plan_reclaim([tree], run_id="damaged", archive_root=str(damaging_cp))
    # Act
    refusal = _attempt(lambda: apply_reclaim(plan))
    # Assert
    assert ("DIFFERENT CONTENT" in refusal, (tree / "sub/data.bin").read_bytes()) == (
        True,
        b"0123456789",
    )


def test_a_refused_copy_is_not_left_at_the_destination(tree, damaging_cp):
    # Arrange
    plan = plan_reclaim([tree], run_id="damaged", archive_root=str(damaging_cp))
    # Act
    _attempt(lambda: apply_reclaim(plan))
    # Assert
    assert list((damaging_cp / "damaged").iterdir()) == []


def _facts(root: Path) -> list:
    """Name, kind, mode, time and content of every entry, and the hard link."""
    facts = []
    for path in sorted([root, *root.rglob("*")]):
        info = path.lstat()
        body = path.read_bytes() if path.is_file() and not path.is_symlink() else b""
        facts.append(
            (str(path.relative_to(root)), info.st_mode, info.st_mtime_ns, body)
        )
    same = (root / "z-same-file").samefile(root / "sub" / "data.bin")
    return [*facts, same]


def test_reclaim_and_restore_give_back_the_same_tree(tree, other):
    # Arrange
    before = _facts(tree)
    plan = plan_reclaim([tree], run_id="round", archive_root=str(other))
    # Act
    apply_reclaim(plan)
    restore_reclaim("round")
    # Assert
    assert _facts(tree) == before


def test_a_destination_without_metadata_still_gets_the_data(tree, other):
    # Arrange -- the route taken where chmod and links are refused (exFAT)
    copy = copy_verified(tree, other / "copy", holds_metadata=False)
    # Act
    remove_source(copy)
    # Assert
    assert (tree.exists(), (other / "copy/sub/data.bin").read_bytes()) == (
        False,
        b"0123456789",
    )


def test_metadata_the_destination_lost_is_reported(tree, other):
    # Arrange
    wanted = {"hard_link_to": "sub/data.bin", "mtime_ns": 10**18 + 123456789}
    # Act
    copy = copy_verified(tree, other / "copy", holds_metadata=False)
    # Assert
    assert copy.metadata["z-same-file"] == wanted


def test_recorded_metadata_restores_the_same_tree(tree, other):
    # Arrange
    before = _facts(tree)
    away = copy_verified(tree, other / "copy", holds_metadata=False)
    remove_source(away)
    # Act
    back = copy_verified(other / "copy", tree, recorded=away.metadata)
    apply_metadata(tree, back.metadata)
    # Assert
    assert _facts(tree) == before


def test_a_source_changed_after_the_copy_is_kept(tree, other):
    # Arrange
    copy = copy_verified(tree, other / "copy")
    (tree / "sub" / "data.bin").write_bytes(b"newer data")
    # Act
    refusal = _attempt(lambda: remove_source(copy))
    # Assert
    assert ("changed after" in refusal, (tree / "sub/data.bin").read_bytes()) == (
        True,
        b"newer data",
    )


def test_a_file_added_after_the_copy_keeps_the_source(tree, other):
    # Arrange
    copy = copy_verified(tree, other / "copy")
    (tree / "empty" / "late").write_bytes(b"late")
    # Act
    _attempt(lambda: remove_source(copy))
    # Assert
    assert (tree / "empty" / "late").read_bytes() == b"late"


def test_a_named_pipe_moves_without_being_opened(tree, other):
    # Arrange -- opening a pipe nobody writes to would wait for ever
    os.mkfifo(tree / "pipe")
    # Act
    remove_source(copy_verified(tree, other / "copy"))
    # Assert
    assert stat.S_ISFIFO((other / "copy" / "pipe").lstat().st_mode)


def test_an_empty_folder_moves(tmp_path, other):
    # Arrange
    empty = tmp_path / "nothing-inside"
    empty.mkdir()
    # Act
    remove_source(copy_verified(empty, other / "copy"))
    # Assert
    assert (empty.exists(), (other / "copy").is_dir()) == (False, True)


@pytest.fixture
def locked_folder(tree):
    """A folder whose content this user may read and not remove."""
    if os.geteuid() == 0:
        pytest.skip("root may remove everything")
    (tree / "sub").chmod(0o555)
    yield tree
    (tree / "sub").chmod(0o755)


def test_a_source_that_cannot_be_emptied_is_refused_whole(locked_folder, other):
    # Arrange
    names = sorted(p.name for p in locked_folder.rglob("*"))
    # Act
    refusal = _attempt(lambda: copy_verified(locked_folder, other / "copy"))
    # Assert
    assert (
        "no permission to empty" in refusal,
        sorted(p.name for p in locked_folder.rglob("*")),
        list(other.iterdir()),
    ) == (True, names, [])


def test_a_finished_move_names_its_source_on_record(tree, other):
    # Arrange
    plan = plan_reclaim([tree], run_id="recorded", archive_root=str(other))
    # Act
    apply_reclaim(plan)
    # Assert
    assert load_manifest("recorded").entries[0].original == str(tree)


def test_publishing_never_replaces_an_existing_name(tmp_path):
    # Arrange
    new, taken = tmp_path / "new", tmp_path / "taken"
    new.write_bytes(b"new")
    taken.write_bytes(b"taken")
    # Act
    _attempt(lambda: publish(new, taken))
    # Assert
    assert (new.read_bytes(), taken.read_bytes()) == (b"new", b"taken")


# EOF
