"""The release must run the very suites that CI ran."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
RELEASE = "pypi-publish-and-github-release-on-tag.yml"


def _called(name: str, job: str) -> str:
    text = (WORKFLOWS / name).read_text(encoding="utf-8")
    return yaml.safe_load(text)["jobs"][job]["uses"]


@pytest.mark.parametrize(
    ("in_ci", "in_release"),
    [("pytest-matrix", "test"), ("fd-fclones-integration", "integration")],
)
def test_ci_and_release_call_the_same_workflow_at_the_same_revision(in_ci, in_release):
    # Arrange
    ci = _called("ci.yml", in_ci)
    # Act
    release = _called(RELEASE, in_release)
    # Assert
    assert release == ci
