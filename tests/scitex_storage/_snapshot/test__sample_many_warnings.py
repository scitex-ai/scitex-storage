"""A listing goes on when restic writes more warnings than a pipe holds."""

import os
import subprocess
import sys

import pytest

_LIST = """
import sys
from scitex_storage._snapshot._restic import Repo
from scitex_storage._snapshot._sample import stream_nodes
print([n["struct_type"] for n in stream_nodes(Repo(*sys.argv[1:]))])
"""


@pytest.fixture
def listing(tmp_path, password_file):
    """List a snapshot in a process of its own, ended after 20 seconds.

    The stand-in restic writes one record, 300 kB of warnings, one record.
    """

    def run(code):
        program = tmp_path / "restic"
        program.write_text(
            "#!/bin/sh\n"
            "echo '{\"struct_type\": \"snapshot\"}'\n"
            "head -c 300000 /dev/zero | tr '\\0' 'w' >&2\n"
            "echo last words >&2\n"
            "echo '{\"struct_type\": \"node\"}'\n"
            f"exit {code}\n"
        )
        program.chmod(0o755)
        return subprocess.run(
            [sys.executable, "-c", _LIST, str(tmp_path / "repo"), str(password_file)],
            env={**os.environ, "SCITEX_STORAGE_RESTIC": str(program)},
            capture_output=True,
            text=True,
            timeout=20,
        )

    return run


def test_listing_ends_after_many_warnings(listing):
    # Arrange
    # Act
    done = listing(0)
    # Assert
    assert done.stdout.strip() == "['snapshot', 'node']"


def test_failed_listing_names_the_last_message(listing):
    # Arrange
    # Act
    done = listing(1)
    # Assert
    assert "last words" in done.stderr
