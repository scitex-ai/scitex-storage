"""An archive never takes the place of an archive that is already there."""

import json
import socket

import pytest

from scitex_storage._transfer._archive import apply_archive, plan_archive
from scitex_storage._transfer._archive_transport import (
    _default_remote_path,
    _manifest_path,
)
from scitex_storage._transfer._restore import apply_restore, plan_restore

DESTINATION = "scitex-nas-02"


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _archive_twice(source, remote_path=None):
    """Archive, make the folder again with other data, archive again."""
    for text in ("old result", "new result 2"):
        _write(source / "data.csv", text)
        apply_archive(plan_archive(source, DESTINATION, remote_path=remote_path))


@pytest.mark.requires_fd
def test_second_archive_leaves_the_first_one_on_the_storage_host(tmp_path, nas):
    # Arrange
    source = tmp_path / "exp"
    # Act
    try:
        _archive_twice(source)
    except FileExistsError:
        pass
    # Assert
    assert "old result" in [p.read_text() for p in nas.rglob("data.csv")]


@pytest.mark.requires_fd
def test_archive_refuses_a_place_that_holds_other_data(tmp_path, nas):
    # Arrange
    source = tmp_path / "exp"
    # Act
    # Assert
    with pytest.raises(FileExistsError, match="already holds"):
        _archive_twice(source, remote_path="~/kept/exp")


@pytest.mark.requires_fd
def test_refused_archive_keeps_the_data_at_the_place(tmp_path, nas):
    # Arrange
    source = tmp_path / "exp"
    # Act
    try:
        _archive_twice(source, remote_path="~/kept/exp")
    except FileExistsError:
        pass
    # Assert
    assert (nas / "kept/exp/data.csv").read_text() == "old result"


@pytest.mark.requires_fd
def test_archive_goes_on_over_a_part_of_the_same_data(tmp_path, nas):
    # Arrange -- what an interrupted run leaves behind
    source = tmp_path / "exp"
    _write(source / "a.csv", "a")
    _write(source / "b.csv", "b")
    _write(nas / "kept/exp/a.csv", "a")
    # Act
    manifest = apply_archive(
        plan_archive(source, DESTINATION, remote_path="~/kept/exp")
    )
    # Assert
    assert manifest.verified == "verified"


def test_default_place_names_this_machine(tmp_path):
    # Arrange
    source = tmp_path / "exp"
    # Act
    place = _default_remote_path(source)
    # Assert
    assert place.split("/")[2] == socket.gethostname()


def test_default_place_differs_by_time(tmp_path):
    # Arrange
    source = tmp_path / "exp"
    # Act
    places = {_default_remote_path(source, now=t) for t in (0.0, 1.0)}
    # Assert
    assert len(places) == 2


def test_restore_finds_an_archive_of_the_old_layout(tmp_path, nas):
    # Arrange -- the old default place had no machine name and no time
    source = tmp_path / "exp"
    place = f"scitex-storage-archive/{str(source).lstrip('/')}"
    _write(nas / place / "data.csv", "old layout")
    record = {
        "source": str(source),
        "destination": DESTINATION,
        "remote_path": f"~/{place}",
        "size_bytes": 10,
        "file_count": 1,
        "checksummed": True,
        "archived_at": 0.0,
    }
    _write(_manifest_path(source), json.dumps(record))
    # Act
    apply_restore(plan_restore(source))
    # Assert
    assert (source / "data.csv").read_text() == "old layout"


LEFTOVER = ".b.csv.VX1JHC"  # the name a killed rsync leaves for ``b.csv``


@pytest.fixture
def killed(tmp_path, nas):
    """A source, and a place where rsync was killed while it wrote ``b.csv``."""
    source = tmp_path / "exp"
    _write(source / "sub/a.csv", "a")
    _write(source / "sub/b.csv", "bbbb")
    _write(nas / "kept/exp/sub/a.csv", "a")
    _write(nas / "kept/exp/sub" / LEFTOVER, "bb")
    return source


def _go_on(source):
    return apply_archive(plan_archive(source, DESTINATION, remote_path="~/kept/exp"))


@pytest.mark.requires_fd
def test_refusal_names_the_unfinished_copy_of_a_killed_run(killed):
    # Arrange
    named = r"unfinished copy(.|\n)*~/kept/exp/sub/\.b\.csv\.VX1JHC  \(of sub/b\.csv\)"
    # Act
    # Assert
    with pytest.raises(FileExistsError, match=named):
        _go_on(killed)


@pytest.mark.requires_fd
def test_refused_run_leaves_the_unfinished_copy_alone(killed, nas):
    # Arrange
    # Act
    try:
        _go_on(killed)
    except FileExistsError:
        pass
    # Assert
    assert (nas / "kept/exp/sub" / LEFTOVER).read_text() == "bb"


@pytest.mark.requires_fd
def test_archive_goes_on_once_the_unfinished_copy_is_removed(killed, nas):
    # Arrange
    (nas / "kept/exp/sub" / LEFTOVER).unlink()
    # Act
    manifest = _go_on(killed)
    # Assert
    assert manifest.verified == "verified"


@pytest.mark.requires_fd
def test_unfinished_copy_of_a_dot_file_is_named_too(tmp_path, nas):
    # Arrange
    source = tmp_path / "exp"
    _write(source / ".env", "full")
    _write(nas / "kept/exp/.env.luyh9R", "fu")
    # Act
    # Assert
    with pytest.raises(FileExistsError, match=r"unfinished copy(.|\n)*\(of \.env\)"):
        _go_on(source)


@pytest.mark.requires_fd
def test_other_data_beside_an_unfinished_copy_is_not_called_unfinished(killed, nas):
    # Arrange
    _write(nas / "kept/exp/other.csv", "other")
    # Act
    # Assert
    with pytest.raises(FileExistsError, match="already holds 2 entries"):
        _go_on(killed)
