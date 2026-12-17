"""Level stepping: the worst watched filesystem decides; rules run at or
below the current level only."""

from scitex_storage._maintain._policy import parse_policy
from scitex_storage._maintain._run import measure, run_policy


def test_measure_steps_to_critical(tmp_path):
    # Arrange: any real disk is below 100% free, so 100/100 forces critical
    policy = parse_policy(
        f"watch: [{tmp_path}]\nlevels: {{warn_free_percent: 100, "
        "critical_free_percent: 100}\n",
        "p",
    )
    # Act
    level, rows = measure(policy)
    # Assert
    assert (level, rows[0]["level"]) == ("critical", "critical")


def test_rule_not_due_below_its_level(tmp_path):
    # Arrange
    policy = parse_policy(
        f"watch: [{tmp_path}]\nlevels: {{warn_free_percent: 0, "
        "critical_free_percent: 0}\nrules:\n"
        f"  - {{name: later, kind: expire, when: warn, paths: ['{tmp_path}/*']}}\n",
        "p",
    )
    # Act
    report = run_policy(policy, apply=False, record=False)
    # Assert
    assert (report["level"], report["rules"][0]["ran"]) == ("ok", False)


def test_level_override_makes_a_warn_rule_due(tmp_path, sandbox_home):
    # Arrange
    policy = parse_policy(
        f"watch: [{tmp_path}]\nlevels: {{warn_free_percent: 0, "
        "critical_free_percent: 0}\nrules:\n"
        f"  - {{name: later, kind: expire, when: warn, paths: ['{tmp_path}/none-*']}}\n",
        "p",
    )
    # Act
    report = run_policy(policy, apply=False, level="warn", record=False)
    # Assert
    assert (report["rules"][0]["ran"], report["rules"][0]["ok"]) == (True, True)
