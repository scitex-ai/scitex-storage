"""Streaming selection for the restore test, against real restic repositories."""

from __future__ import annotations

import random

from scitex_storage._snapshot import apply_create, plan_create, restore_test
from scitex_storage._snapshot._sample import (
    dump_file,
    sample_snapshot,
    stream_nodes,
    tenant_nodes,
)


def _snap(source, repo):
    return apply_create(plan_create([str(source)], repo), repo)


def test_stream_nodes_yields_the_snapshot_record_first(source, repo):
    # Arrange
    _snap(source, repo)
    # Act
    first = next(iter(stream_nodes(repo)))
    # Assert
    assert (first.get("struct_type") or first.get("message_type")) == "snapshot"


def test_sample_is_bounded_by_the_requested_size(source, repo):
    # Arrange -- the fixture tree holds 12 files
    _snap(source, repo)
    # Act
    picked = sample_snapshot(repo, sample=5, rng=random.Random(1))
    # Assert
    assert len(picked.sample) == 5


def test_sample_counts_every_file_seen(source, repo):
    # Arrange
    _snap(source, repo)
    # Act
    picked = sample_snapshot(repo, sample=5, rng=random.Random(1))
    # Assert
    assert picked.files_seen == 12


def test_tenant_counts_are_per_child_of_the_root(source, repo):
    # Arrange -- three tenants of four files each
    _snap(source, repo)
    # Act
    picked = sample_snapshot(repo, sample=1, rng=random.Random(1))
    # Assert
    assert sorted(picked.tenant_files.values()) == [4, 4, 4]


def test_pick_tenant_skips_tenants_over_the_cap(source, repo):
    # Arrange
    _snap(source, repo)
    picked = sample_snapshot(repo, sample=1, rng=random.Random(1))
    # Act
    tenant = picked.pick_tenant(random.Random(1), max_files=3)
    # Assert
    assert tenant is None


def test_tenant_nodes_lists_only_that_tenant(source, repo):
    # Arrange
    _snap(source, repo)
    tenant = str(source / "user1")
    # Act
    nodes = tenant_nodes(repo, tenant)
    # Assert
    assert len(nodes) == 4


def test_dump_file_writes_the_snapshot_content(source, repo, tmp_path):
    # Arrange
    _snap(source, repo)
    original = source / "user2" / "proj" / "file3.txt"
    target = tmp_path / "dumped.txt"
    # Act
    dump_file(repo, str(original), target)
    # Assert
    assert target.read_text() == original.read_text()


def test_restore_test_without_an_eligible_tenant_still_checks_the_sample(
    source, repo, tmp_path
):
    # Arrange
    _snap(source, repo)
    # Act
    result = restore_test(
        repo, tmp_path / "scratch", sample=5, seed=1, max_tenant_files=1
    )
    # Assert
    assert result.ok and result.tenant is None and result.restored_files == 5
