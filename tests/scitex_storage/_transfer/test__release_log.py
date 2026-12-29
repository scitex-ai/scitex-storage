"""Tests for release audit records: measurement, fingerprint, listing order."""

import json
import os

import pytest

from scitex_storage._transfer._release_log import (
    SCHEMA,
    describe_side,
    latest_applied,
    list_releases,
    new_log_path,
)


@pytest.fixture(autouse=True)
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


def _record(**fields):
    path = new_log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": SCHEMA, **fields}))
    return path


def test_a_name_that_is_not_a_path_is_recorded_as_an_id():
    # Arrange
    # Act
    side = describe_side("openalex_2026_12")
    # Assert
    assert side == {"ref": "openalex_2026_12", "kind": "id"}


def test_a_directory_is_measured(tmp_path):
    # Arrange
    (tmp_path / "r").mkdir()
    (tmp_path / "r" / "a").write_bytes(b"12345")
    # Act
    side = describe_side(str(tmp_path / "r"))
    # Assert
    assert (side["kind"], side["entries"]) == ("directory", 1)


def test_fingerprint_changes_when_a_file_is_resized(tmp_path):
    # Arrange
    (tmp_path / "r").mkdir()
    (tmp_path / "r" / "a").write_bytes(b"12345")
    before = describe_side(str(tmp_path / "r"))["fingerprint"]
    (tmp_path / "r" / "a").write_bytes(b"123456")
    # Act
    after = describe_side(str(tmp_path / "r"))["fingerprint"]
    # Assert
    assert before != after


def test_list_is_newest_first_and_filters_by_dataset():
    # Arrange
    _record(dataset="openalex", status="swapped", n=1)
    _record(dataset="crossref", status="swapped", n=2)
    _record(dataset="openalex", status="swapped", n=3)
    # Act
    order = [r["n"] for r in list_releases("openalex")]
    # Assert
    assert order == [3, 1]


def test_latest_applied_skips_refused_records():
    # Arrange
    _record(dataset="openalex", status="swapped", n=1)
    _record(dataset="openalex", status="refused", n=2)
    # Act
    latest = latest_applied("openalex")
    # Assert
    assert latest["n"] == 1


def test_unreadable_records_are_skipped():
    # Arrange
    path = new_log_path()
    path.parent.mkdir(parents=True)
    path.write_text("{not json")
    # Act
    records = list_releases()
    # Assert
    assert records == []


# EOF
