"""Tests for ``scitex-storage release swap|rollback|list`` on a real temp tree."""

import json
import os
import shlex

import pytest
from click.testing import CliRunner

from scitex_storage._cli import main
from scitex_storage._cli._release_cmd import EXIT_REFUSED
from scitex_storage._transfer._release_log import release_log_dir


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
    base = tmp_path / "openalex"
    for name in ("2026-11", "2026-12"):
        (base / name).mkdir(parents=True)
        (base / name / "works.jsonl").write_text(name)
    (base / "current").symlink_to(base / "2026-11")
    return base


def _swap_args(tree, *extra):
    return [
        "release",
        "swap",
        "--dataset",
        "openalex",
        "--link",
        str(tree / "current"),
        "--from",
        str(tree / "2026-11"),
        "--to",
        str(tree / "2026-12"),
        "--reason",
        "monthly update",
        *extra,
    ]


def test_release_is_a_registered_verb():
    # Arrange
    # Act
    result = CliRunner().invoke(main, ["release", "--help"])
    # Assert
    assert result.exit_code == 0


def test_dry_run_by_default_leaves_the_link(tree):
    # Arrange
    # Act
    CliRunner().invoke(main, _swap_args(tree))
    # Assert
    assert (tree / "current").resolve() == tree / "2026-11"


def test_dry_run_writes_no_audit(tree):
    # Arrange
    # Act
    CliRunner().invoke(main, _swap_args(tree, "--yes", "--dry-run"))
    # Assert
    assert not release_log_dir().exists()


def test_yes_flag_swaps_the_link(tree):
    # Arrange
    # Act
    CliRunner().invoke(main, _swap_args(tree, "--yes"))
    # Assert
    assert (tree / "current").resolve() == tree / "2026-12"


def test_refusal_exits_18(tree):
    # Arrange
    args = _swap_args(tree, "--yes")
    args[args.index("--to") + 1] = str(tree / "2027-01")
    # Act
    result = CliRunner().invoke(main, args)
    # Assert
    assert result.exit_code == EXIT_REFUSED


def test_recorded_rollback_command_restores_the_previous_release(tree):
    # Arrange
    out = (
        CliRunner()
        .invoke(main, ["--json", *_swap_args(tree, "--yes", "--json")])
        .output
    )
    command = shlex.split(json.loads(out)["audit"]["rollback_command"])
    # Act
    CliRunner().invoke(main, command[1:])
    # Assert
    assert (tree / "current").resolve() == tree / "2026-11"


def test_rollback_verb_restores_the_previous_release(tree):
    # Arrange
    CliRunner().invoke(main, _swap_args(tree, "--yes"))
    # Act
    CliRunner().invoke(
        main,
        [
            "release",
            "rollback",
            "--dataset",
            "openalex",
            "--reason",
            "bad release",
            "--yes",
        ],
    )
    # Assert
    assert (tree / "current").resolve() == tree / "2026-11"


def test_record_only_needs_no_link(tree):
    # Arrange
    # Act
    result = CliRunner().invoke(
        main,
        [
            "release",
            "swap",
            "--dataset",
            "openalex",
            "--record-only",
            "--from",
            "openalex_2026_11",
            "--to",
            "openalex_2026_12",
            "--reason",
            "schema rename",
            "--yes",
        ],
    )
    # Assert
    assert result.exit_code == 0


def test_list_shows_applied_changes(tree):
    # Arrange
    CliRunner().invoke(main, _swap_args(tree, "--yes"))
    # Act
    out = (
        CliRunner()
        .invoke(main, ["release", "list", "--dataset", "openalex", "--json"])
        .output
    )
    # Assert
    assert [r["status"] for r in json.loads(out)["records"]] == ["swapped"]


# EOF
