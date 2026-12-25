---
description: |
  [TOPIC] scitex-storage reclaim checks and duplicate reports
  [DETAILS] What `reclaim` refuses and compares before it removes a source,
  how a run is restored, and how duplicate reports are made and read.
tags: [scitex-storage-reclaim-duplicates]
---

# Reclaim checks and duplicate reports

## `reclaim PATH... [--archive-root DIR] --yes`

- Before the first move, the whole run is refused when: a source is missing or
  not readable; sources, or sources and archives, are nested; two sources share
  one archive name; an archive name is taken; a source holds the run records;
  the run ID was used before; the archive filesystem has too little space.
- Same filesystem: an atomic rename that never overwrites.
- Another filesystem: copy to a temporary name (holes kept), flush, SHA-256 of
  every entry on both sides, publish, record in the manifest, check that the
  source did not change, remove the source. Anything else than equal content
  discards the copy and keeps the source.
- Also refused there: another filesystem mounted inside the source, and a source
  that the caller may not remove.
- What the archive filesystem cannot hold (exFAT: modes, owners, links, exact
  times, attributes) goes to `metadata` in the manifest. `reclaim-restore` puts
  it back, and prints what it was not allowed to set (often: owners).
- Records: `~/.scitex/scitex-storage/runtime/reclaim-manifests/<run>.json` grows
  with every move; `<run>.started` holds the plan and stays, also after a failure.
- Not covered: resuming a stopped copy, another program changing the same paths
  at the same time, and hard links between two selected trees (copied twice).

## `find-duplicates`

`find-duplicates` reads file contents through `fclones`; `--sizes-only` is
the stat-only candidate prepass, not proof of equal content. Exact groups
exclude final symlinks and repeated regular-file inodes. Engine errors,
non-informational stderr diagnostics even with exit zero, positive reported
missing-file counts,
invalid engine JSON (including missing/malformed group or path arrays), and
files disappearing before identity inspection fail
with exit 1 and a readable stderr error, including with `--json`; stdout
does not contain a successful or partial duplicate result. A vanished-file
count with partial results is not implemented yet. Unknown diagnostics are
conservatively refused; known timestamped fclones informational logs are allowed.
Diagnostic controls: `tests/integration/scitex_storage/_measure/test_engine_diagnostics.py`.
Other controls:
`tests/scitex_storage/_cli/test__duplicates_cmd.py` exercises the real CLI
process with owned engine-protocol fixtures; native identity controls are
in `tests/scitex_storage/_measure/test__duplicate_identity.py`.

The `--sizes-only` walk skips entries that vanish while walking, but propagates
other inspection failures (for example permission denial). Such a failure exits
nonzero with a readable stderr diagnostic and no successful or partial JSON
result. It does not count skipped entries or prove content equality. Controls:
`tests/integration/scitex_storage/_measure/test_size_scan_errors.py`.

`find-duplicates --group-by parent|top-level` adds a location breakdown of each
confirmed content group. Default output is unchanged. JSON adds `group_by` and
`location_groups`; each item retains its zero-based content `group_index`,
`relationship` (`within-location` or `across-locations`) and sorted `locations`
with canonical `directory` and `files`. Parent mode uses the immediate parent.
Top-level mode uses the most specific selected root's first child directory;
files directly under that root use the root itself. Root argument order and
directory aliases do not change ownership. Missing members and files outside
all top-level roots fail rather than being omitted. `--sizes-only --group-by`
is refused before hashing. This breakdown makes no keeper/deletion decision.
Controls: `tests/integration/scitex_storage/_measure/test_duplicate_locations.py`
and `test_duplicate_locations_cli.py` in the same directory, including native
fclones CLI checks.
