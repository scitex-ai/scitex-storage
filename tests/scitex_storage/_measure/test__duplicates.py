"""Unit + integration tests for scitex_storage._measure._duplicates (fclones-backed).

Layered like test__scan.py's fd-dependency section: pure-logic / JSON-
protocol tests control PATH via a real env-var mutation (this repo forbids
`monkeypatch`/`mocker` fixtures ecosystem-wide, STX-NM002) and, where a
fake collaborator is needed, write a real, executable fake `fclones`
script into the isolated PATH directory. Integration tests exercise the
real `fclones` binary and are skipped (with a clear reason) when it isn't
on PATH.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import stat
import sys

import pytest

from scitex_storage._measure._duplicates import find_duplicates
from scitex_storage._measure._scan import MissingSystemDependencyError

_HAVE_FCLONES = bool(shutil.which("fclones"))
requires_fclones = pytest.mark.skipif(
    not _HAVE_FCLONES, reason="requires the `fclones` binary on PATH"
)

# Fake-`fclones` scripts must use this process's actual interpreter even when
# its path contains spaces. PATH is deliberately emptied by the fixture.
_PYTHON3_BIN = sys.executable


def _write_executable(path, body: str, *, interpreter: str = _PYTHON3_BIN) -> None:
    # Shell/Python launcher: exec preserves the script path and argument vector;
    # quoting protects interpreter paths that a kernel shebang cannot represent.
    path.write_text(
        f"#!/bin/sh\n'''exec' {shlex.quote(interpreter)} \"$0\" \"$@\"\n' '''\n{body}"
    )
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def isolated_path_bin_dir(tmp_path):
    """Replace PATH with a fresh, empty directory for the test's duration."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    original_path = os.environ["PATH"]
    os.environ["PATH"] = str(bin_dir)
    yield bin_dir
    os.environ["PATH"] = original_path


# =============================================================================
# Validation (no binary needed -- fails before resolving fclones)
# =============================================================================


def test_find_duplicates_returns_empty_list_for_no_roots():
    # Arrange
    roots = []
    # Act
    groups = find_duplicates(roots)
    # Assert
    assert groups == []


def test_find_duplicates_raises_for_missing_root(tmp_path):
    # Arrange
    missing = tmp_path / "does-not-exist"
    # Act
    # Assert
    with pytest.raises(FileNotFoundError):
        find_duplicates([missing])


def test_find_duplicates_raises_for_non_directory_root(tmp_path):
    # Arrange
    a_file = tmp_path / "a.bin"
    a_file.write_bytes(b"x")
    # Act
    # Assert
    with pytest.raises(NotADirectoryError):
        find_duplicates([a_file])


# =============================================================================
# Missing-binary error handling (real PATH control, no fake binary)
# =============================================================================


def test_find_duplicates_raises_missing_dependency_when_fclones_absent(
    tmp_path, isolated_path_bin_dir
):
    # Arrange
    # (isolated_path_bin_dir is empty: `fclones` does not resolve)
    # Act
    # Assert
    with pytest.raises(MissingSystemDependencyError, match="cargo install fclones"):
        find_duplicates([tmp_path])


# =============================================================================
# fclones JSON protocol (real subprocess, fake `fclones`)
# =============================================================================

_FAKE_FCLONES_ONE_GROUP = """\
import json
print(json.dumps({
    "header": {"stats": {}},
    "groups": [{"file_len": 1, "file_hash": "fakehash", "files": ["/a", "/b"]}],
}))
"""

_FAKE_FCLONES_ALWAYS_FAILS = """\
import sys
print("boom", file=sys.stderr)
sys.exit(2)
"""


def test_find_duplicates_parses_fclones_json_groups(tmp_path, isolated_path_bin_dir):
    # Arrange
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_bytes(b"x")
    b.write_bytes(b"x")
    payload = _FAKE_FCLONES_ONE_GROUP.replace('"/a", "/b"', f"{str(a)!r}, {str(b)!r}")
    _write_executable(isolated_path_bin_dir / "fclones", payload)
    # Act
    groups = find_duplicates([tmp_path])
    # Assert
    assert groups[0] == [a, b]


def test_find_duplicates_raises_runtime_error_on_fclones_nonzero_exit(
    tmp_path, isolated_path_bin_dir
):
    # Arrange
    _write_executable(isolated_path_bin_dir / "fclones", _FAKE_FCLONES_ALWAYS_FAILS)
    # Act
    # Assert
    with pytest.raises(RuntimeError, match="boom"):
        find_duplicates([tmp_path])


def test_find_duplicates_passes_max_depth_to_fclones(tmp_path, isolated_path_bin_dir):
    # Arrange
    captured = tmp_path / "captured_argv.json"
    script = f"""\
import json, sys
with open({str(captured)!r}, "w") as f:
    json.dump(sys.argv[1:], f)
print(json.dumps({{"header": {{"stats": {{}}}}, "groups": []}}))
"""
    _write_executable(isolated_path_bin_dir / "fclones", script)
    # Act
    find_duplicates([tmp_path], max_depth=3)
    # Assert
    assert "--depth" in json.loads(captured.read_text())


# =============================================================================
# Integration: real `fclones` (skipped when not installed)
# =============================================================================


@requires_fclones
def test_find_duplicates_groups_identical_files(tmp_path):
    # Arrange
    (tmp_path / "a.bin").write_bytes(b"x" * 50)
    (tmp_path / "b.bin").write_bytes(b"x" * 50)
    (tmp_path / "c.bin").write_bytes(b"y" * 50)
    # Act
    groups = find_duplicates([tmp_path])
    # Assert
    assert any(len(g) == 2 for g in groups)


@requires_fclones
def test_find_duplicates_ignores_different_content_same_size(tmp_path):
    # Arrange
    (tmp_path / "a.bin").write_bytes(b"x" * 50)
    (tmp_path / "b.bin").write_bytes(b"y" * 50)
    # Act
    groups = find_duplicates([tmp_path])
    # Assert
    assert groups == []


@requires_fclones
def test_find_duplicates_is_read_only(tmp_path):
    # Arrange
    f = tmp_path / "a.bin"
    f.write_bytes(b"x" * 50)
    (tmp_path / "b.bin").write_bytes(b"x" * 50)
    before = f.read_bytes()
    # Act
    find_duplicates([tmp_path])
    # Assert
    assert f.read_bytes() == before


@requires_fclones
def test_find_duplicates_across_multiple_roots(tmp_path):
    # Arrange
    root_a = tmp_path / "A"
    root_b = tmp_path / "B"
    (root_a / "x.bin").parent.mkdir(parents=True, exist_ok=True)
    (root_a / "x.bin").write_bytes(b"same" * 20)
    (root_b / "y.bin").parent.mkdir(parents=True, exist_ok=True)
    (root_b / "y.bin").write_bytes(b"same" * 20)
    # Act
    groups = find_duplicates([root_a, root_b])
    # Assert
    assert any(len(g) == 2 for g in groups)


# =============================================================================
# Staged dedupe: size_groups (stat-only) + overlap_bytes (pure logic)
# =============================================================================


def _two_roots_with_shared_size_file(tmp_path):
    """Two roots sharing one 80-byte file plus one unique-length file."""
    root_a = tmp_path / "A"
    root_b = tmp_path / "B"
    (root_a / "x.bin").parent.mkdir(parents=True, exist_ok=True)
    (root_a / "x.bin").write_bytes(b"same" * 20)
    (root_b / "y.bin").parent.mkdir(parents=True, exist_ok=True)
    (root_b / "y.bin").write_bytes(b"same" * 20)
    (root_b / "unique.bin").write_bytes(b"different-length")
    return root_a, root_b


def test_size_groups_reports_shared_size_key_across_roots(tmp_path):
    # Arrange
    root_a, root_b = _two_roots_with_shared_size_file(tmp_path)
    # Act
    from scitex_storage._measure._duplicates import size_groups

    by_size = size_groups([root_a, root_b])
    # Assert
    assert list(by_size) == [80]


def test_size_groups_lists_both_files_under_shared_size(tmp_path):
    # Arrange
    root_a, root_b = _two_roots_with_shared_size_file(tmp_path)
    # Act
    from scitex_storage._measure._duplicates import size_groups

    by_size = size_groups([root_a, root_b])
    # Assert
    assert sorted(p.name for p in by_size[80]) == ["x.bin", "y.bin"]


def test_size_groups_candidate_bytes_counts_shared_payload(tmp_path):
    # Arrange
    root_a, root_b = _two_roots_with_shared_size_file(tmp_path)
    # Act
    from scitex_storage._measure._duplicates import (
        candidate_bytes,
        size_groups,
    )

    by_size = size_groups([root_a, root_b])
    # Assert
    assert candidate_bytes(by_size) == 80


def test_size_groups_returns_empty_map_without_shared_sizes(tmp_path):
    # Arrange
    (tmp_path / "a.bin").write_bytes(b"x")
    (tmp_path / "b.bin").write_bytes(b"xyz")
    # Act
    from scitex_storage._measure._duplicates import size_groups

    by_size = size_groups([tmp_path])
    # Assert
    assert by_size == {}


def test_size_groups_candidate_bytes_is_none_without_shared_sizes(tmp_path):
    # Arrange
    (tmp_path / "a.bin").write_bytes(b"x")
    (tmp_path / "b.bin").write_bytes(b"xyz")
    # Act
    from scitex_storage._measure._duplicates import (
        candidate_bytes,
        size_groups,
    )

    by_size = size_groups([tmp_path])
    # Assert
    assert candidate_bytes(by_size) is None


def test_size_groups_excludes_deep_files_beyond_max_depth(tmp_path):
    # Arrange
    (tmp_path / "top.bin").write_bytes(b"12345678")
    deep = tmp_path / "sub" / "deep"
    deep.mkdir(parents=True)
    (deep / "deep.bin").write_bytes(b"12345678")
    # Act
    from scitex_storage._measure._duplicates import size_groups

    # Assert
    assert size_groups([tmp_path], max_depth=1) == {}


def test_size_groups_includes_deep_files_without_depth_limit(tmp_path):
    # Arrange
    (tmp_path / "top.bin").write_bytes(b"12345678")
    deep = tmp_path / "sub" / "deep"
    deep.mkdir(parents=True)
    (deep / "deep.bin").write_bytes(b"12345678")
    # Act
    from scitex_storage._measure._duplicates import size_groups

    # Assert
    assert 8 in size_groups([tmp_path])


def test_size_groups_raises_file_not_found_for_missing_root(tmp_path):
    # Arrange
    from scitex_storage._measure._duplicates import size_groups

    # Act
    # Assert
    with pytest.raises(FileNotFoundError):
        size_groups([tmp_path / "missing"])


def test_size_groups_raises_not_a_directory_for_file_root(tmp_path):
    # Arrange
    from scitex_storage._measure._duplicates import size_groups

    not_a_dir = tmp_path / "f.bin"
    not_a_dir.write_bytes(b"x")
    # Act
    # Assert
    with pytest.raises(NotADirectoryError):
        size_groups([not_a_dir])


def _overlap_matrix(tmp_path):
    """Two roots with a known 2x2 overlap layout; returns the matrix."""
    root_a = tmp_path / "A"
    root_b = tmp_path / "B"
    for d in (root_a, root_b):
        d.mkdir()
    a1 = root_a / "a1.bin"
    a1.write_bytes(b"v" * 100)
    a2 = root_a / "a2.bin"
    a2.write_bytes(b"v" * 100)
    b1 = root_b / "b1.bin"
    b1.write_bytes(b"v" * 100)
    c = root_b / "c.bin"
    c.write_bytes(b"other" * 10)
    # Act
    from scitex_storage._measure._duplicates import overlap_bytes

    matrix = overlap_bytes([[a1, a2, b1], [c]], [root_a, root_b])
    # Assert
    return matrix, root_a, root_b


def test_overlap_bytes_counts_duplicates_of_a_under_b(tmp_path):
    # Arrange
    matrix, root_a, root_b = _overlap_matrix(tmp_path)
    # Act
    a, b = str(root_a.resolve()), str(root_b.resolve())
    # Assert
    assert matrix[a][b] == 200  # both A files exist under B


def test_overlap_bytes_counts_duplicates_of_b_under_a(tmp_path):
    # Arrange
    matrix, root_a, root_b = _overlap_matrix(tmp_path)
    # Act
    a, b = str(root_a.resolve()), str(root_b.resolve())
    # Assert
    assert matrix[b][a] == 100  # one B file exists under A


def test_overlap_bytes_counts_redundant_copy_inside_a(tmp_path):
    # Arrange
    matrix, root_a, root_b = _overlap_matrix(tmp_path)
    # Act
    a = str(root_a.resolve())
    # Assert
    assert matrix[a][a] == 100  # one redundant copy strictly inside A


def test_overlap_bytes_reports_zero_for_unique_files_in_b(tmp_path):
    # Arrange
    matrix, root_a, root_b = _overlap_matrix(tmp_path)
    # Act
    b = str(root_b.resolve())
    # Assert
    assert matrix[b][b] == 0


# EOF


@pytest.mark.parametrize(
    "deadline", [0, -1, float("nan"), float("inf"), -float("inf"), True, "1", 10**400]
)
def test_find_duplicates_refuses_invalid_deadline_before_process_start(deadline):
    # Arrange
    roots = []
    # Act
    # Assert
    with pytest.raises(ValueError, match="timeout_s"):
        find_duplicates(roots, timeout_s=deadline)


def test_timeout_kills_and_reaps_actual_fclones_process(
    isolated_path_bin_dir, tmp_path
):
    # Arrange
    import time

    marker = tmp_path / "started.pid"
    heartbeat = tmp_path / "still-running"
    _write_executable(
        isolated_path_bin_dir / "fclones",
        "import os,time\nfrom pathlib import Path\n"
        f"Path({str(marker)!r}).write_text(str(os.getpid()))\n"
        "deadline = time.monotonic() + 120\n"
        "while time.monotonic() < deadline:\n"
        f"    Path({str(heartbeat)!r}).write_text(str(time.monotonic_ns()))\n"
        "    time.sleep(0.01)\n"
        "print('{\"groups\": []}')\n",
    )
    source = tmp_path / "source"
    source.mkdir()
    # Act: on a busy machine the program may not have started within the first
    # limit, and then there is nothing to kill. Try again with a longer one.
    failure = None
    for limit in (0.5, 4, 32):
        started = time.monotonic()
        try:
            find_duplicates([source], timeout_s=limit)
        except TimeoutError as exc:
            failure = exc
        elapsed = time.monotonic() - started
        if heartbeat.exists():
            break
    pid = int(marker.read_text())
    try:
        os.kill(pid, 0)
        child_alive = True
    except ProcessLookupError:
        child_alive = False
    try:
        os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        reaped = True
    else:
        reaped = False
    final_heartbeat = heartbeat.read_bytes()
    time.sleep(0.05)
    # Assert
    assert (
        failure is not None
        and not child_alive
        and reaped
        and elapsed < 100
        and heartbeat.read_bytes() == final_heartbeat
    )


def test_explicit_deadline_preserves_completed_group_protocol(
    isolated_path_bin_dir, tmp_path
):
    # Arrange
    left, right = tmp_path / "a.txt", tmp_path / "b.txt"
    left.write_text("owned protocol file")
    right.write_bytes(left.read_bytes())
    payload = json.dumps({"groups": [{"files": [str(left), str(right)]}]})
    _write_executable(isolated_path_bin_dir / "fclones", f"print({payload!r})\n")
    # Act
    groups = find_duplicates([tmp_path], timeout_s=3)
    # Assert
    assert groups == [[left, right]]
