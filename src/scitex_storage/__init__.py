#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scitex-storage: research-data storage triage.

Local ``VersionStore`` snapshots regular files using immutable content chunks
and streaming manifests, with Git-owned small pointers. Ingest retains its
source; verified checkout never overwrites an occupant. No version-store
cleanup, source deletion, Git LFS protocol, or remote server is enabled.

Current scope (see README for the full roadmap): a read-only, stat-only
directory-tree ``scan`` (delegates its walk to ``fd``) that inventories
the biggest space and inode (file-count) consumers per top-level child of
a root; ``find_duplicates`` — an explicitly opt-in verb that DOES read
file contents (delegated to ``fclones``) to report exact-duplicate
groups; ``images prune`` — rotation for a directory of versioned files
(e.g. dated SIF builds) that never removes a file any symlink in the
directory currently references; ``sweep`` — tars an inode-hog directory
in place (compute-node-only, explicit per-directory confirm required);
and ``archive``/``restore`` — move-not-delete tiering to nas/nas2 over
ssh, verified before the local copy is removed, with a manifest
``restore`` reads back; ``backup`` — same verified copy without the
delete (source retained, manifest marked ``retained_source``); and
``scrub`` — cold re-verification of archived trees against their
manifests. Every mutating command defaults to a dry-run.

Public names — including ``__version__`` — are exposed via PEP 562
``__getattr__`` (lazy, on first access) so ``import scitex_storage`` itself
stays cheap — every CLI invocation and every shell tab-completion pays this
cost (see the python-api skill's "PEP 562 module __getattr__" section).
``__version__`` in particular defers even the ``import importlib.metadata``
statement itself, not just the ``version()`` call — that stdlib import
alone measured ~280ms in this environment (dist-metadata scanning cost,
not this package's own code), so doing it eagerly at module top-level
would defeat the whole point of the lazy design.
"""

from __future__ import annotations

# Public-name -> source-submodule map. ONE row per public symbol.
_LAZY_ATTRS: dict[str, str] = {
    "ChunkingConfig": "_versions",
    "NativeChunkerUnavailable": "_versions",
    "ChunkRef": "_versions",
    "VersionManifest": "_versions",
    "IntegrityError": "_versions",
    "SourceChangedError": "_versions",
    "GitPointer": "_versions",
    "read_git_pointer": "_versions",
    "render_git_pointer": "_versions",
    "write_git_pointer": "_versions",
    "IngestResult": "_versions",
    "VersionStore": "_versions",
    "MovePlan": "_transfer._move",
    "MoveManifest": "_transfer._move",
    "MoveRecoveryRequired": "_transfer._move",
    "MoveInProgress": "_transfer._move",
    "MoveCancelled": "_transfer._move",
    "plan_move": "_transfer._move",
    "apply_move": "_transfer._move",
    "get_move_status": "_transfer._move",
    "ChildUsage": "_measure._scan",
    "MissingSystemDependencyError": "_measure._scan",
    "RootScan": "_measure._scan",
    "scan": "_measure._scan",
    "scan_roots": "_measure._scan",
    "find_duplicates": "_measure._duplicates",
    "group_duplicates": "_measure._duplicate_locations",
    "ApplyResult": "_images",
    "PruneCandidate": "_images",
    "PrunePlan": "_images",
    "SkippedInUse": "_images",
    "apply_prune": "_images",
    "plan_prune": "_images",
    "SweepCandidate": "_transfer._sweep",
    "SweepPlan": "_transfer._sweep",
    "SweepResult": "_transfer._sweep",
    "SweptCandidate": "_transfer._sweep",
    "SweptEntry": "_transfer._sweep",
    "apply_sweep": "_transfer._sweep",
    "plan_sweep": "_transfer._sweep",
    "sweep_status": "_transfer._sweep",
    "StagedRecord": "_transfer._retention",
    "SweepReport": "_transfer._retention",
    "stage_for_retention": "_transfer._retention",
    "sweep_restorable": "_transfer._retention",
    "restore_staged": "_transfer._retention",
    "ArchiveManifest": "_transfer._archive",
    "ArchivePlan": "_transfer._archive",
    "RestorePlan": "_transfer._archive",
    "ScrubReport": "_transfer._scrub",
    "apply_archive": "_transfer._archive",
    "apply_restore": "_transfer._archive",
    "plan_archive": "_transfer._archive",
    "plan_restore": "_transfer._archive",
    "scrub_manifest": "_transfer._scrub",
    "ReleaseSwapPlan": "_transfer._release",
    "ReleaseRefusedError": "_transfer._release",
    "plan_release_swap": "_transfer._release",
    "plan_release_rollback": "_transfer._release",
    "apply_release_swap": "_transfer._release",
    "list_releases": "_transfer._release_log",
    "WorktreeReclaimOptions": "_transfer._worktree_reclaim",
    "WorktreeReclaimPlan": "_transfer._worktree_reclaim",
    "WorktreeVerdict": "_transfer._worktree_reclaim",
    "plan_worktree_reclaim": "_transfer._worktree_reclaim",
    "apply_worktree_reclaim": "_transfer._worktree_reclaim",
    "Classification": "_document_pipeline",
    "DocumentSorterConfig": "_document_pipeline",
    "DocumentOutcome": "_document_pipeline",
    "RawDocument": "_document_pipeline",
    "RunSummary": "_document_pipeline",
    "ScanSnapFolderSource": "_document_pipeline",
    "Source": "_document_pipeline",
    "classify": "_document_pipeline",
    "detect_keep_original": "_document_pipeline",
    "extract_date": "_document_pipeline",
    "extract_text": "_document_pipeline",
    "load_config": "_document_pipeline",
    "process_document": "_document_pipeline",
    "process_inbox": "_document_pipeline",
    "AuditContext": "_broker",
    "BrokerPolicy": "_broker",
    "NasExecutor": "_broker",
    "NodeProjector": "_broker",
    "StoragePlan": "_broker",
    "StorageContractEvidence": "_broker",
    "StorageReadback": "_broker",
    "StorageRequest": "_broker",
    "StorageResource": "_broker",
    "StorageRoot": "_broker",
    "plan_storage": "_broker",
    "validate_readback": "_broker",
    "validate_storage_contract": "_broker",
}


def __getattr__(name: str):
    """PEP 562 lazy-loader: import on first access, cache, return."""
    if name == "__version__":
        from importlib.metadata import PackageNotFoundError
        from importlib.metadata import version as _get_version

        try:
            value = _get_version("scitex-storage")
        except PackageNotFoundError:  # source checkout without an installed dist
            value = "0.0.0+local"  # PEP 440 local version segment
        globals()["__version__"] = value
        return value

    mod_name = _LAZY_ATTRS.get(name)
    if mod_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib import import_module

    attr = getattr(import_module(f".{mod_name}", __name__), name)
    globals()[name] = attr  # cache; subsequent access skips this branch
    return attr


def __dir__() -> list[str]:
    return sorted(set(_LAZY_ATTRS) | set(globals()))


# Literal (not computed) so PA-101's static AST check can see it. Keep in
# sync with the _LAZY_ATTRS keys above.
__all__ = [
    "ChunkingConfig",
    "NativeChunkerUnavailable",
    "ChunkRef",
    "VersionManifest",
    "IntegrityError",
    "SourceChangedError",
    "GitPointer",
    "read_git_pointer",
    "render_git_pointer",
    "write_git_pointer",
    "IngestResult",
    "VersionStore",
    "MovePlan",
    "MoveManifest",
    "MoveRecoveryRequired",
    "MoveInProgress",
    "MoveCancelled",
    "plan_move",
    "apply_move",
    "get_move_status",
    "ChildUsage",
    "MissingSystemDependencyError",
    "RootScan",
    "scan",
    "scan_roots",
    "find_duplicates",
    "group_duplicates",
    "ApplyResult",
    "PruneCandidate",
    "PrunePlan",
    "SkippedInUse",
    "apply_prune",
    "plan_prune",
    "SweepCandidate",
    "SweepPlan",
    "SweepResult",
    "SweptCandidate",
    "SweptEntry",
    "apply_sweep",
    "plan_sweep",
    "sweep_status",
    "StagedRecord",
    "SweepReport",
    "stage_for_retention",
    "sweep_restorable",
    "restore_staged",
    "ArchiveManifest",
    "ArchivePlan",
    "RestorePlan",
    "apply_archive",
    "apply_restore",
    "plan_archive",
    "plan_restore",
    "ScrubReport",
    "scrub_manifest",
    "ReleaseSwapPlan",
    "ReleaseRefusedError",
    "plan_release_swap",
    "plan_release_rollback",
    "apply_release_swap",
    "list_releases",
    "WorktreeReclaimOptions",
    "WorktreeReclaimPlan",
    "WorktreeVerdict",
    "plan_worktree_reclaim",
    "apply_worktree_reclaim",
    "Classification",
    "DocumentSorterConfig",
    "DocumentOutcome",
    "RawDocument",
    "RunSummary",
    "ScanSnapFolderSource",
    "Source",
    "classify",
    "detect_keep_original",
    "extract_date",
    "extract_text",
    "load_config",
    "process_document",
    "process_inbox",
    "AuditContext",
    "BrokerPolicy",
    "NasExecutor",
    "NodeProjector",
    "StoragePlan",
    "StorageContractEvidence",
    "StorageReadback",
    "StorageRequest",
    "StorageResource",
    "StorageRoot",
    "plan_storage",
    "validate_readback",
    "validate_storage_contract",
    "__version__",
]

# EOF
