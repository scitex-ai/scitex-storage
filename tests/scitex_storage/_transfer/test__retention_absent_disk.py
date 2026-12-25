"""The sweep keeps the record of staged data whose disk is away."""

import pytest

from scitex_storage._transfer import _retention as retention


@pytest.fixture
def swept(tmp_path):
    """Stage a folder, take its disk away, sweep, bring the disk back."""
    disk, away = tmp_path / "disk", tmp_path / "disk-away"
    (disk / "data").mkdir(parents=True)
    (disk / "data" / "x").write_text("precious")
    registry = tmp_path / "registry.json"
    record = retention.stage_for_retention(disk / "data", registry_path=registry)
    disk.rename(away)
    report = retention.sweep_restorable(dry_run=False, registry_path=registry)
    away.rename(disk)
    return record, report, registry


def test_staged_data_can_be_restored_after_the_disk_is_back(swept, tmp_path):
    # Arrange
    record, _, registry = swept
    # Act
    retention.restore_staged(record.staged_path, registry_path=registry)
    # Assert
    assert (tmp_path / "disk" / "data" / "x").read_text() == "precious"


def test_sweep_names_the_staged_data_it_did_not_find(swept):
    # Arrange
    record, report, _ = swept
    # Act
    reason = report.deferred.get(record.staged_path, "")
    # Assert
    assert "mounted" in reason
