"""Remember which branches had an open PR, for runs that cannot ask GitHub.

A clean-up timer often runs without a GitHub sign-in, and then every repository
is refused. A session of the same user that has one asks GitHub anyway, so every
answer it gets is stored with its time. A run that cannot ask uses the stored
answer while it is younger than a limit, and refuses as before otherwise.

What a stored answer can miss is a PR opened after it. No work is lost then: the
other gates still demand a clean worktree whose commits are all on the remote.
For the same reason merged PRs are NOT taken from a stored answer: they would
stand in for "pushed", and that gate must not rest on an old answer.
No token or other secret is stored, only branch names.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from ._archive_transport import _manifest_dir
from ._durable import atomic_json
from ._worktree_git import PrState, gh_pr_state

SCHEMA = "scitex-storage.worktree-pr-state/v1"
DEFAULT_MAX_AGE = 86_400  # 24 h


def pr_state_dir() -> Path:
    """Where the answers are kept (resolved per call)."""
    return _manifest_dir().parent / "worktree-pr-states"


def _file(repo) -> Path:
    real = os.path.realpath(str(repo))
    return pr_state_dir() / (re.sub(r"[^A-Za-z0-9.-]+", "_", real).strip("_") + ".json")


def store_pr_state(repo, state: PrState, now: float | None = None) -> None:
    path = _file(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(
        path,
        {
            "schema": SCHEMA,
            "repo": os.path.realpath(str(repo)),
            "asked_at": time.time() if now is None else now,
            "open": sorted(state.open or ()),
        },
    )


def load_pr_state(repo, max_age: float, now: float | None = None) -> PrState | None:
    """The stored answer for ``repo``, or ``None`` when there is no usable one."""
    try:
        doc = json.loads(_file(repo).read_text())
        asked, branches = float(doc["asked_at"]), frozenset(doc["open"])
        same = doc["schema"] == SCHEMA and doc["repo"] == os.path.realpath(str(repo))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    age = (time.time() if now is None else now) - asked
    if not same or not 0 <= age <= max_age:
        return None
    return PrState(open=branches, stored_age=age)


def pr_state(repo, max_age: float = DEFAULT_MAX_AGE, ask=gh_pr_state) -> PrState:
    """GitHub's answer, stored for later runs; the stored one when it cannot be asked."""
    state = ask(repo)
    if state.open is not None:
        try:
            store_pr_state(repo, state)
        except OSError as exc:
            state.error = f"answer not stored: {exc}"
        return state
    stored = load_pr_state(repo, max_age) if max_age > 0 else None
    if stored is not None:
        return stored
    if max_age > 0:
        state.error = f"{state.error}; no stored answer younger than {max_age / 3600:g} h"
    return state


# EOF
