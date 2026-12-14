"""Tests for the audited ``release swap`` / ``rollback`` engine.

Every test runs on a real temporary tree with a real symlink; nothing is
mocked. ``$HOME`` is sandboxed so audit records land inside the test tree.
"""

import json
import os
import threading
from pathlib import Path

import pytest

from scitex_storage._transfer._release import (
    ReleaseRefusedError,
    apply_release_swap,
    plan_release_rollback,
    plan_release_swap,
)
from scitex_storage._transfer._release_log import list_releases, release_log_dir

REASON = "monthly update"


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


@pytest.fixture
def tree(tmp_path):
    base = tmp_path / "data" / "openalex"
    for name, payload in (("2026-11", b"old" * 10), ("2026-12", b"new" * 20)):
        (base / name / "parts").mkdir(parents=True)
        (base / name / "parts" / "works.jsonl").write_bytes(payload)
    (base / "current").symlink_to(base / "2026-11")
    return base


def _swap(tree, to="2026-12", **kwargs):
    plan = plan_release_swap(
        "openalex",
        to=str(tree / to),
        link=str(tree / "current"),
        reason=REASON,
        **kwargs,
    )
    return apply_release_swap(plan)


def _swap_expecting_refusal(tree, **kwargs):
    try:
        _swap(tree, **kwargs)
    except ReleaseRefusedError as exc:
        return str(exc)
    raise AssertionError("the swap was not refused")


def test_swap_points_the_link_at_the_new_release(tree):
    # Arrange
    # Act
    _swap(tree)
    # Assert
    assert (tree / "current").resolve() == tree / "2026-12"


def test_swap_audit_records_who_where_what_why_and_how_to_undo(tree):
    # Arrange
    wanted = {
        "host",
        "user",
        "uid",
        "started_at",
        "finished_at",
        "dataset",
        "from",
        "to",
        "reason",
        "rollback_command",
        "link_target_before",
        "link_target_after",
    }
    # Act
    audit = _swap(tree)
    # Assert
    assert wanted <= set(audit)


def test_swap_audit_on_disk_says_swapped(tree):
    # Arrange
    audit = _swap(tree)
    # Act
    on_disk = json.loads(Path(audit["audit_log"]).read_text())
    # Assert
    assert on_disk["status"] == "swapped"


def test_swap_audit_measures_both_sides(tree):
    # Arrange
    # Act
    audit = _swap(tree)
    # Assert
    assert (audit["from"]["entries"], audit["to"]["apparent_bytes"] >= 60) == (2, True)


def test_swap_audit_carries_a_listing_fingerprint(tree):
    # Arrange
    # Act
    audit = _swap(tree)
    # Assert
    assert audit["to"]["fingerprint"].startswith("sha256-listing:")


def test_swap_leaves_no_temporary_link_behind(tree):
    # Arrange
    # Act
    _swap(tree)
    # Assert
    assert sorted(p.name for p in tree.iterdir()) == ["2026-11", "2026-12", "current"]


def test_swap_is_never_observed_half_done(tree):
    # Arrange
    link = tree / "current"
    misses, stop = [], threading.Event()

    def read():
        while not stop.is_set():
            try:
                os.stat(link)
            except FileNotFoundError:
                misses.append(1)

    reader = threading.Thread(target=read)
    reader.start()
    # Act
    for i in range(20):
        _swap(tree, to="2026-12" if i % 2 == 0 else "2026-11", measure=False)
    stop.set()
    reader.join()
    # Assert
    assert misses == []


def test_relative_link_stays_relative(tree):
    # Arrange
    link = tree / "current"
    link.unlink()
    link.symlink_to("2026-11")
    # Act
    _swap(tree)
    # Assert
    assert os.readlink(link) == "2026-12"


def test_keep_previous_points_previous_link_at_old_release(tree):
    # Arrange
    # Act
    _swap(tree, keep_previous=True)
    # Assert
    assert (tree / "current.previous").resolve() == tree / "2026-11"


def test_first_install_creates_the_link_with_no_rollback(tree):
    # Arrange
    (tree / "current").unlink()
    # Act
    audit = _swap(tree)
    # Assert
    assert (audit["rollback_command"], (tree / "current").resolve()) == (
        None,
        tree / "2026-12",
    )


@pytest.mark.parametrize(
    "setup, to",
    [
        (lambda t: None, "2027-01"),  # missing
        (lambda t: (t / "empty").mkdir(), "empty"),  # empty directory
        (lambda t: (t / "empty.db").touch(), "empty.db"),  # empty file
        (lambda t: None, "2026-11"),  # already current
    ],
    ids=["missing", "empty-dir", "empty-file", "already-current"],
)
def test_swap_refuses_bad_targets(tree, setup, to):
    # Arrange
    setup(tree)
    # Act
    # Assert
    with pytest.raises(ReleaseRefusedError):
        _swap(tree, to=to)


def test_swap_refuses_a_target_outside_the_allowed_roots(tree, tmp_path):
    # Arrange
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "x").write_text("x")
    plan = plan_release_swap(
        "openalex", to=str(outside), link=str(tree / "current"), reason=REASON
    )
    # Act
    # Assert
    assert any("outside the allowed roots" in r for r in plan.refusals)


def test_swap_refuses_a_symlink_escaping_the_allowed_roots(tree, tmp_path):
    # Arrange
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "x").write_text("x")
    (tree / "sneaky").symlink_to(outside)
    # Act
    # Assert
    with pytest.raises(ReleaseRefusedError):
        _swap(tree, to="sneaky")


def test_swap_refuses_when_link_moved_since_from(tree):
    # Arrange
    plan = plan_release_swap(
        "openalex",
        to=str(tree / "2026-12"),
        from_=str(tree / "2026-12"),
        link=str(tree / "current"),
        reason=REASON,
    )
    # Act
    # Assert
    assert not plan.ready


def test_swap_refuses_a_link_that_is_a_real_directory(tree):
    # Arrange
    (tree / "current").unlink()
    (tree / "current").mkdir()
    # Act
    # Assert
    with pytest.raises(ReleaseRefusedError):
        _swap(tree)


def test_refused_swap_leaves_the_link_untouched(tree):
    # Arrange
    to = "2027-01"
    # Act
    _swap_expecting_refusal(tree, to=to)
    # Assert
    assert (tree / "current").resolve() == tree / "2026-11"


def test_refused_swap_is_audited_as_refused(tree):
    # Arrange
    to = "2027-01"
    # Act
    _swap_expecting_refusal(tree, to=to)
    # Assert
    statuses = [r["status"] for r in list_releases("openalex")]
    assert statuses == ["refused"]


def test_unwritable_audit_means_the_link_is_not_touched(tree, home):
    # Arrange
    release_log_dir().parent.mkdir(parents=True)
    release_log_dir().write_text("not a directory")
    # Act
    _swap_expecting_refusal(tree)
    # Assert
    assert (tree / "current").resolve() == tree / "2026-11"


def test_plan_alone_changes_nothing_and_writes_no_audit(tree):
    # Arrange
    # Act
    plan_release_swap(
        "openalex", to=str(tree / "2026-12"), link=str(tree / "current"), reason=REASON
    )
    # Assert
    assert ((tree / "current").resolve(), release_log_dir().exists()) == (
        tree / "2026-11",
        False,
    )


def test_rollback_returns_to_the_previous_release(tree):
    # Arrange
    _swap(tree)
    # Act
    apply_release_swap(plan_release_rollback("openalex", reason="bad release"))
    # Assert
    assert (tree / "current").resolve() == tree / "2026-11"


def test_rollback_audit_names_the_change_it_undoes(tree):
    # Arrange
    first = _swap(tree)
    # Act
    audit = apply_release_swap(plan_release_rollback("openalex", reason="bad release"))
    # Assert
    assert (audit["operation"], audit["rolls_back"]) == ("rollback", first["id"])


def test_rollback_without_history_is_refused():
    # Arrange
    # Act
    plan = plan_release_rollback("openalex", reason="bad release")
    # Assert
    assert not plan.ready


def test_record_only_writes_a_record_and_touches_nothing(tree):
    # Arrange
    plan = plan_release_swap(
        "openalex",
        to="openalex_2026_12",
        from_="openalex_2026_11",
        record_only=True,
        reason="schema rename",
    )
    # Act
    audit = apply_release_swap(plan)
    # Assert
    assert (audit["status"], audit["mode"], audit["to"]["kind"]) == (
        "recorded",
        "record-only",
        "id",
    )


def test_record_only_rollback_needs_the_record_only_flag(tree):
    # Arrange
    apply_release_swap(
        plan_release_swap(
            "openalex",
            to="openalex_2026_12",
            from_="openalex_2026_11",
            record_only=True,
            reason="schema rename",
        )
    )
    # Act
    plan = plan_release_rollback("openalex", reason="revert")
    # Assert
    assert not plan.ready


def test_record_only_rollback_records_the_reverse(tree):
    # Arrange
    apply_release_swap(
        plan_release_swap(
            "openalex",
            to="openalex_2026_12",
            from_="openalex_2026_11",
            record_only=True,
            reason="schema rename",
        )
    )
    # Act
    audit = apply_release_swap(
        plan_release_rollback("openalex", reason="revert", record_only=True)
    )
    # Assert
    assert (audit["from"]["ref"], audit["to"]["ref"]) == (
        "openalex_2026_12",
        "openalex_2026_11",
    )


def test_record_only_requires_from():
    # Arrange
    # Act
    plan = plan_release_swap(
        "openalex", to="openalex_2026_12", record_only=True, reason="x"
    )
    # Assert
    assert not plan.ready


def test_dataset_name_is_validated(tree):
    # Arrange
    # Act
    plan = plan_release_swap(
        "../etc", to=str(tree / "2026-12"), link=str(tree / "current"), reason=REASON
    )
    # Assert
    assert not plan.ready


# EOF
