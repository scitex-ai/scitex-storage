# Storage GUI contract

The implementation lives in `_django/organize.py`, `_django/logical_move.py`,
`_django/reorganize.py`, `_django/volumes.py`, and `_logical_tiers.py`. The organize
tabs are Usage, Move, Duplicates, and Reorganize. The CLI backup operation is
independent of these tabs.

## Scope and identity

A request without a project starts in All Projects. `scope=all` overrides a
remembered project without writing that global preference. An explicit project
is resolved through the SDK's authorized provider using `remember=False`;
missing or unauthorized explicit selections return 403. The picker uses the
SDK's request-local `view_scope`/`view_project` attributes and the leaf updates
its URL on a real selection event.

The host supplies authorized volume roots. Displayed paths use a separate
`display_root` or `/home/<username>` label; this never changes real I/O roots.
Usage's sunburst scans the selected authorized root or exact project root.
Its full center disk goes up one level within the already-loaded hierarchy,
including clicks/taps on its labels or inner edge. The `..` affordance and
Enter/Space share that action; the scoped root is disabled and never invents a
filesystem ancestor. Breadcrumbs and ring drill-down remain available. Hash
restoration only matches loaded child nodes; malformed encodings reset safely
to that same scoped root, with no ancestor requests.
The Usage endpoint accepts an owned volume key or an authorized project ID,
not a free-form filesystem root. Traversal-shaped/foreign selectors return 403;
`path`/`root` query values cannot replace the selected host-authorized root.
Directory symlinks may appear as link entries but their target trees are not
recursed. These existing boundaries are covered through actual SDK project and
volume provider fixtures; the center control adds no filesystem endpoint.
Single-child folders render a complete colored annulus rather than leaving an
empty ring. Ring clicks still drill into the loaded child; the center remains
the one-level parent control.
Capacity cards are filesystem capacity, not claimed personal usage/quota.
Duplicates calls the real read-only content matcher, with a depth bound; missing
fclones is shown as unavailable rather than an empty successful report. Engine
warnings, unknown diagnostics or a positive reported missing-file count also
make the report unavailable, even when the engine exits zero. No partial clean
verdict or skipped-file count is claimed. Protocol controls are in
`tests/integration/scitex_storage/_measure/test_engine_diagnostics.py`. The GUI
passes a 60-second deadline to the hashing subprocess itself; expiry kills and
reaps it instead of leaving it behind after a request timeout. A report with
more than 50 groups displays its actual total and labels the displayed subset.
Groups exclude symlink targets and repeated inode aliases. The savings estimate
counts independently removable single-link copies while retaining a physical
copy; removing one hardlink name is not treated as freeing its inode. Missing
files are not assumed to occupy space. These are logical file bytes, not a
measurement of compression, sparse allocation or reflink sharing. The owning
controls are `tests/scitex_storage/_measure/test__duplicate_identity.py`.

The Duplicates tab offers a read-only GET selector: Content groups (the default),
Immediate folders, or Top-level folders. It preserves the authorized All/Project
scope and project selector. Folder grouping delegates to the public leaf
`group_duplicates` helper; it does not pick a keeper or expose a resolve action.
Folder labels and paths use the same logical user-facing translation as the
flat report, never raw host mount paths. Labels are HTML-escaped.

The existing first-50-groups/first-10-paths display bounds still apply. Folder
counts describe the full content group; only folders containing displayed
paths are expanded, with the existing additional-path count retained. The
hashing subprocess still receives 60 seconds at depth 4. Report preparation,
grouping and savings inspection share a cooperative 60-second budget inside the
existing 62-second request worker wait. Timeout/error does not render a partial
successful report; an expired request signals cancellation to metadata checks.
Blocking filesystem calls cannot be interrupted, so a hard worker lifetime
remains unqualified. Host deployment and visual acceptance are separate from
the source/standalone behavior described here. Owning controls:
`tests/scitex_storage/_django/test__duplicate_report.py` and
`tests/integration/scitex_storage/_measure/test_duplicate_report_budget.py`.

## Logical tiers and estimates

`SCITEX_STORAGE_TIER_BINDINGS` maps a logical hot/warm/cool/cold name to one
volume provider key. Without a mapping, exactly one authorized volume declaring
that tier can be used. Missing or ambiguous tiers stay disabled. Malformed host mappings return a typed
503 response rather than a partial or misleading move view. Physical
archive host names are not an end-user tier selector. Remote archive transports
remain a separate CLI/Python operation; the browser requires mounted endpoints.

`SCITEX_STORAGE_TIER_RATES` optionally gives each tier a three-letter currency
and `per_gb_month` decimal rate. Estimates multiply selected bytes / 1,000,000,000
by that rate and days / 30 for 1, 7, and 30 days. No default commercial price is
invented; unconfigured rates say so. Transfer/service charges are excluded.

The separate **Example cost calculator** uses a clearly labelled 100 GB example
size, never the selected project’s measured usage. Its editable illustrative
fixtures start at USD 0.10 / 0.03 / 0.01 per decimal GB per 30-day month for
Warm / Cool / Cold. They were initially based on the
[2026-11-02 Hub landing-page pricing snapshot](https://github.com/scitex-ai/scitex-hub/blob/54f4a8691a5369569feb1cb87346d160abd1d747/apps/infra/public_app/data/pricing.json).
Hot has no numeric fixture: the reference card includes scratch with active
compute. Users may enter any valid nonnegative example rate, including zero.
These are display-only fixtures, not current billing rates or a synchronization
promise; Storage does not import Hub or read its price file at runtime.

Submitting examples is a separate GET action. It retains request-local scope and
move draft fields, does not plan or apply a move, and writes no settings, session,
preferences or user data. Visible Move controls share the example GET form owner
through native HTML association, so fresh draft edits are included on submission.
The visual Move form remains distinct for the host’s existing nearest-action
Enter routing; no second handler is installed. Calculate ignores incomplete
Move-field browser validation and never sends `plan=1`. Plan retains the Move
fields’ native required checks, and Apply remains a separate POST form. Optional
plain-text decimal example inputs are validated by the server, so an example
error cannot block unrelated Move-field browser validation or explicit planning.

Calculations use Decimal, 1/7/30-day durations and six
decimal output places. Input accepts plain nonnegative decimals with at most
16 integer and 9 fractional digits; negative/nonfinite/exponent/oversized inputs
show errors rather than stale estimates. These calculator formatting bounds
are not storage-size limits. Allowances, compute, transfer and service fees are
excluded, and example edits never enable an unavailable tier.

## Moves and recovery

Planning performs no writes. Applying is POST-only with an explicit confirmation,
both endpoint containment checks, and project write authorization. Hosted moves
refuse missing storage capabilities or incomplete project-root catalogs; a
read-only project produces 403. Registered
project roots cannot be relocated until a host project-location update port
exists. User-specific manifests come from the trusted host home provider
(Django setting `SCITEX_USER_HOME_PROVIDER`), never
a browser absolute path or a process-global HOME substitution. The provider home
must be canonical and the resolved receipt path must stay inside it, including
when child directories are symbolic links.

The backend `plan_move` / `apply_move` transaction performs bounded rsync into a
private sibling, SHA checks source/copy/source, publishes without overwriting,
and stages the original for seven days. Source/destination paths may not overlap
the transaction state directory, so a move cannot relocate or copy its own
journal. Timeouts terminate the actual rsync group and acknowledge descendant
shutdown before cleaning private transfer files. Unverifiable termination stays
`cancelling` with its process and temporary path retained. Recorded intermediate phases are historical state, not proof
that a worker is still running; interrupted moves require recovery.

Public `restore_staged` restores a verified original without overwriting.
`sweep_restorable` is bounded and explicit: expired move originals require a
valid completed receipt and a current matching destination. Missing/corrupt
copies or exhausted budgets defer cleanup. This page schedules no cleanup and
performs no background operation merely because it was opened.

Regression evidence: `test_logical_move.py`, `test__move.py`,
`test__retention.py`, `test__logical_tiers.py`, and the scoped GUI tests.

## Reorganize

Reorganize is the browser front of `scitex-storage relocate`. The user picks one of
their own locations (a volume key; the option text is the logical display path, never
the volume label, which may be a physical host name) plus a relative folder, and pastes
a YAML plan. The flow is Preview, then Apply, then Undo; every POST re-authorizes the folder.

- **Folder:** containment-checked with `contained_dir`. A volume root is refused.
- **Project scope:** the folder must lie inside a project the user may edit.
- **All scope:** a folder containing a registered project root is refused, so a project
  cannot be relocated silently.
- **Apply:** re-plans and compares `plan_fingerprint` with the previewed fingerprint
  (run ids excluded). A changed tree or plan is refused with a request to preview again.
  Conflicts refuse the whole plan.
- **Manifests:** stored in the user's jailed home
  (`.scitex/scitex-storage/runtime/relocate-manifests`). Undo accepts only a run id whose
  root lies inside the user's own volumes; path-like ids are rejected.
- **Pages:** show folder-relative paths only. Physical mount paths and volume labels
  never appear.
