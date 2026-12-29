"""Staged data that must wait does not keep the sweep from expired data."""

import pytest

from scitex_storage._transfer import _retention as retention


@pytest.fixture
def swept(tmp_path):
    """33 staged folders; only the last one is expired. One default sweep."""
    registry = tmp_path / "registry.json"
    for number in range(33):
        folder = tmp_path / f"m{number}"
        folder.mkdir()
        (folder / "x").write_text("y")
        last = retention.stage_for_retention(
            folder,
            registry_path=registry,
            retention_days=0 if number == 32 else 3650,
        )
    report = retention.sweep_restorable(
        dry_run=False, registry_path=registry, allow_manual_delete=True
    )
    return last, report


def test_expired_data_behind_waiting_data_is_deleted(swept):
    # Arrange
    last, report = swept
    # Act
    removed = report.removed
    # Assert
    assert removed == [last.staged_path]


def test_waiting_data_is_retained(swept):
    # Arrange
    _, report = swept
    # Act
    retained = report.retained
    # Assert
    assert len(retained) == 32
