"""Unit tests for scitex_storage._alarm (snapshot -> pushed alarm).

NO MOCKS (PA-306), and none are needed: every function here is pure over
dataclasses, so each case is exercised by constructing plain values, which
is data rather than a fake.

Each test makes exactly one assertion (STX-TQ007). The cases pinned
hardest are the ones that fail in the direction of FALSE REASSURANCE,
because that is the direction that produced the incident this module
exists for -- a host reached 364 MB free on 393 GB and nothing reported
it. So: an empty gather must not read as healthy, an unmeasurable
filesystem must not read as healthy, and the inode threshold must fire on
its own, since a byte-only alarm is blind to the exhaustion that fails
writes while ``df`` still shows free space.

The complementary direction is pinned too -- UNKNOWN alone must NOT push,
because an alarm that fires on every transient unreachable host trains its
reader to ignore the channel, which is the same defect arriving later.
"""

import pytest

from scitex_storage._alarm import (
    CRITICAL,
    CRITICAL_FREE_BYTES,
    LARGE_VOLUME_BYTES,
    OK,
    UNKNOWN,
    WARN,
    WARN_FREE_BYTES,
    FleetAlarm,
    Thresholds,
    evaluate_row,
    evaluate_snapshot,
    format_alarm,
)
from scitex_storage._fleet_status import FLAG_PERCENT, FleetSnapshot, HostStorage

GIB = 1024**3


def _row(**kw) -> HostStorage:
    """A healthy row by default; each test perturbs exactly one thing."""
    base = dict(
        host="h",
        role="tier1",
        mount="/m",
        avail_bytes=500 * GIB,
        used_pct=10.0,
        inode_used_pct=10.0,
    )
    base.update(kw)
    return HostStorage(**base)


# --------------------------------------------------------------------------
# Absolute floors -- "how long have I got", which a percentage cannot answer.
# --------------------------------------------------------------------------


def test_critical_floor_fires_even_when_percentage_looks_healthy():
    """A huge volume can sit under the floor at a low percentage used."""
    # Arrange
    row = _row(avail_bytes=CRITICAL_FREE_BYTES - 1, used_pct=1.0, inode_used_pct=1.0)
    # Act
    alarm = evaluate_row(row)
    # Assert
    assert alarm.level == CRITICAL


def test_warn_floor_fires_at_the_boundary():
    """At/under the floor, not merely below it -- boundaries are where bugs live."""
    # Arrange
    row = _row(avail_bytes=WARN_FREE_BYTES)
    # Act
    alarm = evaluate_row(row)
    # Assert
    assert alarm.level == WARN


def test_free_space_just_above_the_warn_floor_is_ok():
    # Arrange
    row = _row(avail_bytes=WARN_FREE_BYTES + 1)
    # Act
    alarm = evaluate_row(row)
    # Assert
    assert alarm.level == OK


# --------------------------------------------------------------------------
# Percentage -- catches a small volume nearly full, where the floor does not.
# --------------------------------------------------------------------------


def test_space_percentage_fires_even_with_generous_free_bytes():
    """A large volume over the percent threshold still has plenty free."""
    # Arrange
    row = _row(avail_bytes=500 * GIB, used_pct=FLAG_PERCENT)
    # Act
    alarm = evaluate_row(row)
    # Assert
    assert alarm.level == WARN


# --------------------------------------------------------------------------
# Inodes -- the blind spot a byte-only alarm has by construction.
# --------------------------------------------------------------------------


def test_inode_threshold_fires_with_space_entirely_healthy():
    # Arrange
    row = _row(inode_used_pct=FLAG_PERCENT)
    # Act
    alarm = evaluate_row(row)
    # Assert
    assert alarm.level == WARN


def test_inode_reason_names_the_silent_failure_mode():
    """The text must say WHY inodes matter; a bare percentage gets ignored."""
    # Arrange
    row = _row(inode_used_pct=FLAG_PERCENT)
    # Act
    alarm = evaluate_row(row)
    # Assert
    assert "df still shows free space" in " ".join(alarm.reasons)


def test_space_and_inode_reasons_are_both_recorded():
    """They fail independently; collapsing them hides one behind the other."""
    # Arrange
    row = _row(avail_bytes=1 * GIB, inode_used_pct=99.0)
    # Act
    alarm = evaluate_row(row)
    # Assert
    assert len(alarm.reasons) == 2


# --------------------------------------------------------------------------
# Unknown is a level, never a silence -- the false-reassurance direction.
# --------------------------------------------------------------------------


def test_row_with_nothing_measured_is_unknown_not_ok():
    # Arrange
    row = _row(avail_bytes=None, used_pct=None, inode_used_pct=None)
    # Act
    alarm = evaluate_row(row)
    # Assert
    assert alarm.level == UNKNOWN


def test_empty_snapshot_is_unknown_not_ok():
    """ "Measured nothing" and "measured everything, all healthy" differ."""
    # Arrange
    snapshot = FleetSnapshot(rows=[])
    # Act
    alarm = evaluate_snapshot(snapshot)
    # Assert
    assert alarm.level == UNKNOWN


def test_unknown_alone_does_not_push():
    """One unreachable host is a transient, not a page."""
    # Arrange
    snapshot = FleetSnapshot(
        rows=[_row(avail_bytes=None, used_pct=None, inode_used_pct=None)]
    )
    # Act
    alarm = evaluate_snapshot(snapshot)
    # Assert
    assert alarm.should_push is False


def test_unknown_is_not_counted_as_healthy_in_the_message():
    # Arrange
    snapshot = FleetSnapshot(
        rows=[_row(avail_bytes=None, used_pct=None, inode_used_pct=None)]
    )
    # Act
    text = format_alarm(evaluate_snapshot(snapshot))
    # Assert
    assert "1 unmeasured" in text


# --------------------------------------------------------------------------
# Fleet roll-up.
# --------------------------------------------------------------------------


def test_fleet_level_is_the_worst_filesystem():
    # Arrange
    snapshot = FleetSnapshot(rows=[_row(), _row(host="h2", avail_bytes=1 * GIB)])
    # Act
    alarm = evaluate_snapshot(snapshot)
    # Assert
    assert alarm.level == CRITICAL


def test_alarming_filesystem_triggers_a_push():
    # Arrange
    snapshot = FleetSnapshot(rows=[_row(avail_bytes=1 * GIB)])
    # Act
    alarm = evaluate_snapshot(snapshot)
    # Assert
    assert alarm.should_push is True


def test_healthy_fleet_does_not_push():
    # Arrange
    snapshot = FleetSnapshot(rows=[_row()])
    # Act
    alarm = evaluate_snapshot(snapshot)
    # Assert
    assert alarm.should_push is False


def test_default_fleet_alarm_is_ok_shaped_not_empty():
    """The dataclass returns the same shape even with nothing in it."""
    # Arrange
    alarm = FleetAlarm()
    # Act
    level = alarm.level
    # Assert
    assert level == OK


# --------------------------------------------------------------------------
# Message rendering -- read under pressure, so it must name host and mount.
# --------------------------------------------------------------------------


def test_message_names_the_host_and_mount():
    # Arrange
    snapshot = FleetSnapshot(
        rows=[_row(host="compute-04", mount="/", avail_bytes=1 * GIB)]
    )
    # Act
    text = format_alarm(evaluate_snapshot(snapshot))
    # Assert
    assert "compute-04:/" in text


def test_critical_sorts_above_warn_in_the_message():
    # Arrange
    snapshot = FleetSnapshot(
        rows=[
            _row(host="w", avail_bytes=WARN_FREE_BYTES),
            _row(host="c", avail_bytes=1 * GIB),
        ]
    )
    # Act
    text = format_alarm(evaluate_snapshot(snapshot))
    # Assert
    assert text.index("[critical]") < text.index("[warn]")


# EOF


# --------------------------------------------------------------------------
# The QUIET message must state its DENOMINATOR, not just its numerator.
# "0 unmeasured" is the same sentence whether two local filesystems were
# checked or the whole fleet was, and the reader cannot audit a denominator
# that is never printed. Measured 2026-08-11: run in a container this line
# read "storage ok: nothing alarming (0 unmeasured)" while three NAS units
# were unreachable and compute-04 -- the host this alarm was written for --
# was never in scope at all.
# --------------------------------------------------------------------------


def test_quiet_message_states_how_many_filesystems_were_checked():
    # Arrange
    snapshot = FleetSnapshot(rows=[_row(), _row(mount="/data")])
    # Act
    text = format_alarm(evaluate_snapshot(snapshot))
    # Assert
    assert "2 filesystem(s)" in text


def test_quiet_message_names_the_host_it_actually_looked_at():
    # Arrange -- naming the host is what reveals that a "fleet" alarm ran
    # against one machine.
    snapshot = FleetSnapshot(rows=[_row(host="compute-04")])
    # Act
    text = format_alarm(evaluate_snapshot(snapshot))
    # Assert
    assert "compute-04" in text


def test_quiet_message_summarises_when_several_hosts_were_checked():
    # Arrange -- listing every host would blow the "read under pressure"
    # budget, so multi-host collapses to a count. The count still separates
    # a one-host run from a fleet sweep, which is the whole point.
    snapshot = FleetSnapshot(rows=[_row(host="compute-04"), _row(host="scitex-nas-01")])
    # Act
    text = format_alarm(evaluate_snapshot(snapshot))
    # Assert
    assert "2 hosts" in text


def test_quiet_message_still_reports_the_unmeasured_count():
    # Arrange -- the numerator must not be lost while adding the denominator.
    snapshot = FleetSnapshot(rows=[_row()])
    # Act
    text = format_alarm(evaluate_snapshot(snapshot))
    # Assert
    assert "0 unmeasured" in text


# --------------------------------------------------------------------------
# Unit tests for configurable floors and the large-volume rule (#181).
# --------------------------------------------------------------------------

GIB = 1024**3
TIB = 1024**4


def _sized_row(**kw) -> HostStorage:
    base = dict(
        host="h",
        role="tier1",
        mount="/m",
        size_bytes=500 * GIB,
        avail_bytes=400 * GIB,
        used_pct=20.0,
        inode_used_pct=1.0,
    )
    base.update(kw)
    return HostStorage(**base)


NAS = Thresholds.from_gib(warn_free_gib=100, critical_free_gib=30)


def test_custom_warn_floor_fires_where_the_default_would_not():
    # Arrange
    row = _sized_row(size_bytes=12 * TIB, avail_bytes=90 * GIB, used_pct=99.0)
    # Act
    level = evaluate_row(row, NAS).level
    # Assert
    assert level == WARN


def test_custom_critical_floor_fires():
    # Arrange
    row = _sized_row(size_bytes=12 * TIB, avail_bytes=29 * GIB, used_pct=99.8)
    # Act
    level = evaluate_row(row, NAS).level
    # Assert
    assert level == CRITICAL


def test_large_volume_above_the_floor_is_ok_despite_high_percent():
    """The /volume1 case: 98% used but 305 GiB free is not an alarm."""
    # Arrange
    row = _sized_row(size_bytes=12 * TIB, avail_bytes=305 * GIB, used_pct=98.0)
    # Act
    level = evaluate_row(row, NAS).level
    # Assert
    assert level == OK


def test_small_volume_keeps_the_percent_rule():
    # Arrange
    row = _sized_row(size_bytes=200 * GIB, avail_bytes=25 * GIB, used_pct=88.0)
    # Act
    level = evaluate_row(row).level
    # Assert
    assert level == WARN


def test_large_volume_without_free_bytes_still_uses_percent():
    """A missing number must not turn into silence."""
    # Arrange
    row = _sized_row(size_bytes=12 * TIB, avail_bytes=None, used_pct=97.0)
    # Act
    level = evaluate_row(row).level
    # Assert
    assert level == WARN


def test_large_volume_inode_percent_still_warns():
    """Inodes have no byte floor; the large-volume rule must not hide them."""
    # Arrange
    row = _sized_row(size_bytes=12 * TIB, avail_bytes=305 * GIB, inode_used_pct=95.0)
    # Act
    level = evaluate_row(row, NAS).level
    # Assert
    assert level == WARN


def test_cutoff_is_inclusive_at_one_tib():
    # Arrange
    row = _sized_row(
        size_bytes=LARGE_VOLUME_BYTES, avail_bytes=200 * GIB, used_pct=90.0
    )
    # Act
    level = evaluate_row(row).level
    # Assert
    assert level == OK


def test_inverted_floors_are_refused():
    """critical > warn would make CRITICAL unreachable -- a gate that cannot fire."""
    # Arrange
    kwargs = dict(warn_free_gib=10, critical_free_gib=50)

    # Act
    def build():
        return Thresholds.from_gib(**kwargs)

    # Assert
    with pytest.raises(ValueError):
        build()


def test_from_gib_none_keeps_the_default_floor():
    # Arrange
    default = Thresholds()
    # Act
    built = Thresholds.from_gib(None, None)
    # Assert
    assert built == default


def test_snapshot_threshold_reaches_every_row():
    # Arrange
    snap = FleetSnapshot(
        rows=[
            _sized_row(mount="/a"),
            _sized_row(mount="/b", size_bytes=12 * TIB, avail_bytes=50 * GIB),
        ],
        generated_at="T",
    )
    # Act
    level = evaluate_snapshot(snap, NAS).level
    # Assert
    assert level == WARN


def test_from_gib_sets_flag_percent():
    # Arrange
    percent = 95.0
    # Act
    thresholds = Thresholds.from_gib(flag_percent=percent)
    # Assert
    assert thresholds.flag_percent == percent


def test_from_gib_keeps_default_flag_percent_when_none():
    # Arrange
    percent = None
    # Act
    thresholds = Thresholds.from_gib(flag_percent=percent)
    # Assert
    assert thresholds.flag_percent == FLAG_PERCENT


def test_from_gib_rejects_flag_percent_above_100():
    # Arrange
    percent = 101.0
    # Act
    try:
        Thresholds.from_gib(flag_percent=percent)
        error = None
    except ValueError as exc:
        error = exc
    # Assert
    assert isinstance(error, ValueError)
