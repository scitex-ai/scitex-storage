"""Stored PR answers for runs that cannot ask GitHub (real files, no mocks)."""

import time

import pytest

from scitex_storage._transfer._worktree_git import PrState
from scitex_storage._transfer._worktree_pr_states import (
    load_pr_state,
    pr_state,
    store_pr_state,
)


@pytest.fixture
def home(tmp_path):
    import os

    before = {k: os.environ.get(k) for k in ("HOME", "SCITEX_DIR")}
    os.environ.update(HOME=str(tmp_path / "home"), SCITEX_DIR=str(tmp_path / "home" / ".scitex"))
    try:
        yield tmp_path
    finally:
        for key, value in before.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _signed_out(_repo):
    return PrState(open=None, error="please run gh auth login")


def _signed_in(_repo):
    return PrState(open=frozenset({"feat/a"}), merged=frozenset({"feat/b"}))


def test_an_answer_serves_a_later_run_that_cannot_ask(home):
    # Arrange
    pr_state(home / "repo", ask=_signed_in)
    # Act
    state = pr_state(home / "repo", ask=_signed_out)
    # Assert
    assert state.open == frozenset({"feat/a"})


def test_merged_prs_are_not_taken_from_a_stored_answer(home):
    # Arrange
    pr_state(home / "repo", ask=_signed_in)
    # Act
    state = pr_state(home / "repo", ask=_signed_out)
    # Assert
    assert state.merged == frozenset()


@pytest.mark.parametrize("age, usable", [(0, True), (3_600, True), (90_000, False), (-600, False)])
def test_only_a_recent_answer_counts(home, age, usable):
    # Arrange
    now = time.time()
    store_pr_state(home / "repo", _signed_in(None), now=now - age)
    # Act
    state = load_pr_state(home / "repo", max_age=86_400, now=now)
    # Assert
    assert (state is not None) == usable


def test_an_answer_belongs_to_one_repository(home):
    # Arrange
    pr_state(home / "repo", ask=_signed_in)
    # Act
    state = pr_state(home / "other", ask=_signed_out)
    # Assert
    assert state.open is None


def test_stored_answers_can_be_switched_off(home):
    # Arrange
    pr_state(home / "repo", ask=_signed_in)
    # Act
    state = pr_state(home / "repo", max_age=0, ask=_signed_out)
    # Assert
    assert state.open is None


def test_the_refusal_keeps_the_reason_and_says_what_was_missing(home):
    # Arrange
    repo = home / "repo"
    # Act
    state = pr_state(repo, ask=_signed_out)
    # Assert
    assert state.error == "please run gh auth login; no stored answer younger than 24 h"


def test_a_damaged_file_is_no_answer(home):
    # Arrange
    pr_state(home / "repo", ask=_signed_in)
    from scitex_storage._transfer._worktree_pr_states import _file

    _file(home / "repo").write_text("{")
    # Act
    state = load_pr_state(home / "repo", max_age=86_400)
    # Assert
    assert state is None


# EOF
