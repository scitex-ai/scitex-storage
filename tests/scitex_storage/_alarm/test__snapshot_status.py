"""Snapshot status file -> alarm row (dead-man's switch). Pure decisions."""

from __future__ import annotations

import datetime

from scitex_storage._alarm._decide import CRITICAL, OK, WARN, FleetAlarm
from scitex_storage._alarm._snapshot_status import (
    evaluate_snapshot_status,
    read_snapshot_rows,
    with_rows,
)

NOW = datetime.datetime(2026, 12, 4, 12, 0, tzinfo=datetime.timezone.utc)


def _ago(hours: float) -> str:
    return (NOW - datetime.timedelta(hours=hours)).isoformat()


def _status(success_hours=1.0, **stages):
    status = {"host": "nas", "last_success_at": _ago(success_hours), "stages": {}}
    for name, (ok, hours) in stages.items():
        status["stages"][name] = {"ok": ok, "at": _ago(hours), "detail": name}
    return status


def _level(status, **kw):
    return evaluate_snapshot_status(status, label="hub", now=NOW, **kw).level


def test_fresh_success_is_ok():
    # Arrange
    status = _status(success_hours=2, create=(True, 2))
    # Act
    level = _level(status)
    # Assert
    assert level == OK


def test_missing_status_is_critical():
    # Arrange
    status = {}
    # Act
    level = _level(status)
    # Assert
    assert level == CRITICAL


def test_stale_success_is_warn():
    # Arrange
    status = _status(success_hours=30)
    # Act
    level = _level(status, max_age_hours=26)
    # Assert
    assert level == WARN


def test_very_stale_success_is_critical():
    # Arrange
    status = _status(success_hours=60)
    # Act
    level = _level(status, max_age_hours=26)
    # Assert
    assert level == CRITICAL


def test_never_succeeded_is_critical():
    # Arrange
    status = {"host": "nas", "stages": {}}
    # Act
    level = _level(status)
    # Assert
    assert level == CRITICAL


def test_failed_copy_is_critical():
    # Arrange
    status = _status(success_hours=1, copy=(False, 1))
    # Act
    level = _level(status)
    # Assert
    assert level == CRITICAL


def test_unit_failure_after_last_success_is_critical():
    # Arrange
    status = _status(success_hours=5, unit=(False, 1))
    # Act
    level = _level(status)
    # Assert
    assert level == CRITICAL


def test_unit_failure_superseded_by_later_success_is_ok():
    # Arrange
    status = _status(success_hours=1, create=(True, 1), unit=(False, 5))
    # Act
    level = _level(status)
    # Assert
    assert level == OK


def _with_via(status, stage, via):
    status["stages"][stage]["via"] = via
    return status


def test_unit_failure_superseded_by_later_scheduled_create_is_ok():
    # Arrange
    status = _with_via(
        _status(success_hours=1, create=(True, 1), unit=(False, 5)), "create", "systemd"
    )
    # Act
    level = _level(status)
    # Assert
    assert level == OK


def test_manual_create_does_not_clear_unit_failure():
    # Arrange
    status = _with_via(
        _status(success_hours=1, create=(True, 1), unit=(False, 5)), "create", "cli"
    )
    # Act
    level = _level(status)
    # Assert
    assert level == CRITICAL


def test_manual_create_reason_says_it_does_not_clear():
    # Arrange
    status = _with_via(
        _status(success_hours=1, create=(True, 1), unit=(False, 5)), "create", "cli"
    )
    # Act
    row = evaluate_snapshot_status(status, label="hub", now=NOW)
    # Assert
    assert "manual run since does not clear it" in row.reasons[0]


def test_unit_marked_succeeded_after_failure_is_ok():
    # Arrange
    status = _status(success_hours=1, create=(True, 1), unit=(True, 0.5))
    # Act
    level = _level(status)
    # Assert
    assert level == OK


def test_stale_second_copy_is_warn():
    # Arrange
    status = _status(success_hours=1, copy=(True, 30))
    # Act
    level = _level(status, max_age_hours=26)
    # Assert
    assert level == WARN


def test_old_restore_test_is_warn():
    # Arrange
    status = _status(success_hours=1, restore_test=(True, 24 * 9))
    # Act
    level = _level(status, restore_test_max_age_days=8)
    # Assert
    assert level == WARN


def test_row_mount_names_the_status_file():
    # Arrange
    status = _status()
    # Act
    row = evaluate_snapshot_status(status, label="/var/lib/x.json", now=NOW)
    # Assert
    assert row.mount == "snapshot:/var/lib/x.json"


def test_read_rows_of_absent_file_is_critical(tmp_path):
    # Arrange
    path = tmp_path / "absent.json"
    # Act
    rows = read_snapshot_rows([path], now=NOW)
    # Assert
    assert rows[0].level == CRITICAL


def test_with_rows_raises_fleet_level():
    # Arrange
    alarm = FleetAlarm(level=OK, filesystems=[])
    row = evaluate_snapshot_status({}, label="hub", now=NOW)
    # Act
    merged = with_rows(alarm, [row])
    # Assert
    assert merged.level == CRITICAL
