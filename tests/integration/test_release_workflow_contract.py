"""The release runs its tests on GitHub's machines and builds on our own.

Four conditions belong to that split:

1. the test jobs can only read the repository and get no secret (at most the
   token of the coverage report);
2. nothing they make reaches the build or the publication;
3. the publication needs the build, the build needs tests that passed;
4. no build or publish job restores a cache that a test job could have written.
"""

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"
RELEASE = "pypi-publish-and-github-release-on-tag.yml"
HOSTED = '["ubuntu-latest"]'


AUTHORIZED = "needs.runner-admission.outputs.native_authorized == 'true'"


def _jobs(name=RELEASE):
    return yaml.safe_load((WORKFLOWS / name).read_text())["jobs"]


def _suite():
    return _jobs("release-tests.yml")["suite"]


# --- the same tests as before the split, on a hosted machine -------------------


def test_the_whole_suite_runs_and_lists_every_skipped_test():
    # Arrange
    suite = _suite()
    # Act
    command = suite["steps"][-1]["run"]
    # Assert
    assert (suite["runs-on"], command) == (
        "ubuntu-24.04",
        'pytest "$GITHUB_WORKSPACE/tests/" -q -rs',
    )


@pytest.mark.parametrize(
    "program",
    ["rsync", "ssh", "fdfind", "fclones", "uv", "npm", "apptainer", "docker", "gpg"],
)
def test_a_missing_program_fails_the_job_instead_of_skipping_its_tests(program):
    # Arrange
    (step,) = [s for s in _suite()["steps"] if "Require every" in s.get("name", "")]
    # Act
    required = step["run"].partition("for program in ")[2].partition(";")[0].split()
    # Assert
    assert program in required


def test_the_test_matrix_of_the_release_runs_on_a_hosted_machine():
    # Arrange
    job = _jobs()["test"]
    # Act
    where = job["with"]["runs_on"]
    # Assert
    assert where == HOSTED


# --- 1. read only, no secret but the coverage token -----------------------------


@pytest.mark.parametrize(
    ("name", "secrets"), [("test", {"CODECOV_TOKEN"}), ("integration", set())]
)
def test_a_test_job_can_only_read_and_gets_at_most_the_coverage_token(name, secrets):
    # Arrange
    job = _jobs()[name]
    # Act
    given = (job["permissions"], set(job.get("secrets", {})))
    # Assert
    assert given == ({"contents": "read"}, secrets)


def test_the_test_workflow_can_only_read_and_names_no_secret():
    # Arrange
    text = (WORKFLOWS / "release-tests.yml").read_text()
    # Act
    workflow = yaml.safe_load(text)
    # Assert
    assert (
        workflow["permissions"],
        "permissions" in workflow["jobs"]["suite"],
        "secrets." in text or "github.token" in text,
    ) == ({"contents": "read"}, False, False)


def test_the_checkout_leaves_no_credential_for_the_tests():
    # Arrange
    checkout = _suite()["steps"][0]
    # Act
    persisted = checkout["with"]["persist-credentials"]
    # Assert
    assert persisted is False


# --- 2. nothing flows into the publication -------------------------------------


def test_the_test_workflow_hands_out_no_output():
    # Arrange
    workflow = yaml.safe_load((WORKFLOWS / "release-tests.yml").read_text())
    # Act
    call = workflow.get("on", workflow.get(True))["workflow_call"]
    # Assert
    assert (call, "outputs" in workflow["jobs"]["suite"]) == ({}, False)


def test_the_test_workflow_uses_only_actions_that_keep_nothing():
    # Arrange
    steps = _suite()["steps"]
    # Act
    actions = [step["uses"].split("@")[0] for step in steps if "uses" in step]
    # Assert
    assert actions == [
        "actions/checkout",
        "actions/setup-python",
        "astral-sh/setup-uv",
    ]


@pytest.mark.parametrize("name", ["build", "publish", "release"])
def test_no_later_job_reads_an_output_of_the_tests(name):
    # Arrange
    text = yaml.safe_dump(_jobs()[name], width=10_000)
    # Act
    reads = "needs.test.outputs" in text or "needs.integration.outputs" in text
    # Assert
    assert not reads


def test_the_build_job_downloads_nothing():
    # Arrange
    steps = _jobs()["build"]["steps"]
    # Act
    actions = [step["uses"].split("@")[0] for step in steps if "uses" in step]
    # Assert
    assert actions == ["actions/checkout", "actions/upload-artifact"]


# --- 3. no publication without a build, no build without passed tests ----------


def test_the_build_runs_only_after_every_test_job_passed():
    # Arrange
    job = _jobs()["build"]
    # Act
    gate = (job["needs"], " ".join(job["if"].split()))
    # Assert
    assert gate == (
        ["runner-admission", "require-release-admission", "test", "integration"],
        "${{ " + AUTHORIZED + " && needs.test.result == 'success'"
        " && needs.integration.result == 'success' }}",
    )


@pytest.mark.parametrize(
    ("name", "needed"), [("publish", ["build"]), ("release", ["build", "publish"])]
)
def test_the_publication_needs_the_build(name, needed):
    # Arrange
    job = _jobs()[name]
    # Act
    gate = (job["needs"], job["if"])
    # Assert
    assert gate == (
        ["runner-admission", "require-release-admission", *needed],
        "${{ " + AUTHORIZED + " }}",
    )


def test_a_failed_test_step_cannot_be_ignored():
    # Arrange
    suite = _suite()
    # Act
    ignoring = [
        part
        for part in [suite, *suite["steps"]]
        if "continue-on-error" in part or "if" in part
    ]
    # Assert
    assert ignoring == []


@pytest.mark.parametrize("function", ["always(", "failure(", "cancelled("])
def test_no_release_job_replaces_the_implicit_success_check(function):
    # Arrange
    # GitHub adds `success() &&` to a condition that names no status function.
    conditions = [str(job.get("if", "")) for job in _jobs().values()]
    # Act
    replaced = any(function in condition for condition in conditions)
    # Assert
    assert not replaced


# --- 4. no build or publication from a cache -----------------------------------


@pytest.mark.parametrize("name", ["build", "publish", "release"])
def test_no_job_around_the_publication_restores_a_cache(name):
    # Arrange
    steps = _jobs()[name]["steps"]
    # Act
    cached = [
        step
        for step in steps
        if "cache" in step.get("uses", "")
        or "cache" in step.get("with", {})
        or "setup-uv" in step.get("uses", "")
    ]
    # Assert
    assert cached == []


def test_the_tests_write_no_cache():
    # Arrange
    (uv,) = [s for s in _suite()["steps"] if "setup-uv" in s.get("uses", "")]
    # Act
    enabled = uv["with"]["enable-cache"]
    # Assert
    assert enabled is False
