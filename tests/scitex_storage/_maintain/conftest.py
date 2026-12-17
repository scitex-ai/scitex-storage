"""Shared real-filesystem fixtures for the maintain tests (no mocks)."""

import os

import pytest


@pytest.fixture
def sandbox_home(tmp_path):
    """$HOME at a real directory under tmp_path; restored afterwards."""
    home = tmp_path / "home"
    home.mkdir()
    previous = os.environ.get("HOME")
    os.environ["HOME"] = str(home)
    try:
        yield home
    finally:
        if previous is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = previous


@pytest.fixture
def empty_proc(tmp_path):
    """A real, empty directory standing in for /proc: no process holds anything."""
    proc = tmp_path / "proc"
    proc.mkdir()
    return proc
