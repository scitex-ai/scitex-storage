"""A storage host for the transfer tests: a folder behind stand-in programs.

``nas`` puts small ``ssh`` and ``scp`` programs first in PATH. They run the
command, or copy the file, on this machine with the folder ``nas`` as HOME.
rsync, the shell and every file are real; no other machine is contacted.
"""

import os

import pytest

_SSH = """#!/bin/sh
while [ $# -gt 0 ]; do
  case "$1" in
    -o|-p|-i|-l|-F|-S) shift 2 ;;
    -*) shift ;;
    *) break ;;
  esac
done
shift
HOME='{home}'; export HOME
cd "$HOME" || exit 255
exec sh -c "$*"
"""

_SCP = """#!/bin/sh
while [ $# -gt 2 ]; do shift; done
to=${{2#*:}}
case "$to" in "~/"*) to='{home}'/${{to#??}} ;; esac
exec cp -- "$1" "$to"
"""


@pytest.fixture
def nas(tmp_path):
    """HOME of the stand-in storage host; the test's own HOME is a folder too."""
    remote, local, programs = (tmp_path / n for n in ("nas", "home", "programs"))
    for folder in (remote, local, programs):
        folder.mkdir()
    for name, text in (("ssh", _SSH), ("scp", _SCP)):
        (programs / name).write_text(text.format(home=remote))
        (programs / name).chmod(0o755)
    values = {
        "HOME": str(local),
        "PATH": f"{programs}{os.pathsep}{os.environ['PATH']}",
    }
    previous = {key: os.environ.get(key) for key in values}
    os.environ.update(values)
    yield remote
    for key, value in previous.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
