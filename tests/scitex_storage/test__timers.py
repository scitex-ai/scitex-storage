"""Tests for the systemd timer renderer/installer (units written to a temp dir)."""

from pathlib import Path

from scitex_storage._timers import MARKER, apply_timer, list_timers, plan_timer


def _plan(tmp_path, **kw):
    kw.setdefault("args", ["/scratch/runners", "--idle-days", "2"])
    kw.setdefault("every", "1h")
    return plan_timer(
        "runners-prune",
        executable="/opt/venv/bin/scitex-storage",
        unit_dir=tmp_path,
        **kw,
    )


def test_plan_renders_exec_with_verb_args_yes_and_json(tmp_path):
    # Arrange
    plan = _plan(tmp_path)
    # Act
    exec_line = next(
        l for l in plan.service_text.splitlines() if l.startswith("ExecStart=")
    )
    # Assert
    assert exec_line == (
        "ExecStart=/opt/venv/bin/scitex-storage job run --job runners-prune "
        "--step runners-prune -- runners prune /scratch/runners "
        "--idle-days 2 --yes --json"
    )


def test_plan_alarm_does_not_append_yes(tmp_path):
    # Arrange
    plan = plan_timer(
        "alarm",
        args=["--path", "/scratch"],
        every="10min",
        executable="/x/scitex-storage",
        unit_dir=tmp_path,
    )
    # Act
    text = plan.service_text
    # Assert
    assert "--yes" not in text


def test_plan_renders_interval_in_timer(tmp_path):
    # Arrange
    plan = _plan(tmp_path, every="30min")
    # Act
    text = plan.timer_text
    # Assert
    assert "OnUnitActiveSec=30min" in text


def test_plan_refuses_unknown_job(tmp_path):
    # Arrange
    job = "rm-rf"
    # Act
    plan = plan_timer(job, args=[], every="1h", unit_dir=tmp_path)
    # Assert
    assert not plan.ready


def test_plan_refuses_malformed_interval(tmp_path):
    # Arrange
    every = "hourly; rm"
    # Act
    plan = _plan(tmp_path, every=every)
    # Assert
    assert not plan.ready


def test_plan_refuses_relative_env_file(tmp_path):
    # Arrange
    env_file = "~/.scitex/alarm.env"
    # Act
    plan = _plan(tmp_path, env_file=env_file)
    # Assert
    assert not plan.ready


def test_apply_writes_marked_units(tmp_path):
    # Arrange
    plan = _plan(tmp_path)
    # Act
    apply_timer(plan, enable=False)
    # Assert
    assert MARKER in (tmp_path / "scitex-storage-runners-prune.timer").read_text()


def test_apply_refuses_to_overwrite_unmanaged_unit(tmp_path):
    # Arrange
    (tmp_path / "scitex-storage-runners-prune.service").write_text("[Service]\n")
    plan = _plan(tmp_path)
    # Act
    try:
        apply_timer(plan, enable=False)
    except FileExistsError:
        pass
    # Assert
    assert (
        tmp_path / "scitex-storage-runners-prune.service"
    ).read_text() == "[Service]\n"


def test_list_timers_reports_installed_unit(tmp_path):
    # Arrange
    apply_timer(_plan(tmp_path), enable=False)
    # Act
    rows = list_timers(unit_dir=tmp_path)
    # Assert
    assert [r["unit"] for r in rows] == ["scitex-storage-runners-prune"]
