"""The open-PR question goes to the repository asked about (real processes, no mocks)."""

import os

import pytest

from scitex_storage._transfer._worktree_git import gh_pr_state


@pytest.fixture
def bash_gh_under_a_cd_setup_file(tmp_path):
    """A bash `gh` that names its cwd, in a session whose BASH_ENV changes directory."""
    elsewhere, bin_dir = tmp_path / "elsewhere", tmp_path / "bin"
    elsewhere.mkdir()
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text('#!/bin/bash\nprintf \'[{"headRefName": "%s"}]\' "${PWD##*/}"\n')
    gh.chmod(0o755)
    setup = tmp_path / "setup.bash"
    setup.write_text(f"cd {elsewhere}\n")
    before = {k: os.environ.get(k) for k in ("PATH", "BASH_ENV")}
    os.environ.update(PATH=f"{bin_dir}:{os.environ['PATH']}", BASH_ENV=str(setup))
    try:
        yield
    finally:
        for key, value in before.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def test_open_prs_are_those_of_the_given_repository(tmp_path, bash_gh_under_a_cd_setup_file):
    # Arrange
    repo = tmp_path / "asked-repo"
    repo.mkdir()
    # Act
    state = gh_pr_state(repo)
    # Assert
    assert state.open == frozenset({"asked-repo"})
