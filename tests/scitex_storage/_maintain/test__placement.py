"""placement validate: nothing to report without a separate scratch fs."""

from scitex_storage._maintain._placement import check_placement


def test_placement_without_separate_scratch_reports_nothing(tmp_path):
    # Arrange: scratch on the same filesystem as /
    scratch = "/"
    # Act
    report = check_placement(
        scratch=scratch, home=str(tmp_path), measure_sizes=False, containers=[]
    )
    # Assert
    assert (report["misplaced"], report["level"]) == ([], "ok")


def test_placement_missing_scratch_says_so(tmp_path):
    # Arrange
    scratch = str(tmp_path / "no-such-scratch")
    # Act
    report = check_placement(
        scratch=scratch, home=str(tmp_path), measure_sizes=False, containers=[]
    )
    # Assert
    assert report["scratch_exists"] is False
