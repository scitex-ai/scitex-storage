"""The release must run the very suite that CI ran, at the same pinned revision."""

from __future__ import annotations

import re
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
RELEASE = "pypi-publish-and-github-release-on-tag.yml"


def _revisions(name: str) -> list[str]:
    text = (WORKFLOWS / name).read_text(encoding="utf-8")
    return re.findall(r"uses: \S+/fd-fclones-integration\.yml@(\S+)", text)


def test_ci_and_release_pin_the_same_fd_fclones_workflow():
    # Arrange
    in_ci = _revisions("ci.yml")
    # Act
    in_release = _revisions(RELEASE)
    # Assert
    assert len(in_ci) == 1 and in_release == in_ci
