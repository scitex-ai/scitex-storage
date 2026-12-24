# SciTeX Storage (<code>scitex-storage</code>)

<p align="center">
  <a href="https://scitex.ai">
    <img src="docs/scitex-icon-navy-inverted.png" alt="SciTeX" width="80">
  </a>
</p>

<p align="center"><b>Find what fills your disk, and move research data away without losing it.</b></p>

<p align="center">
  <a href="https://github.com/scitex-ai/scitex-storage/blob/develop/docs/cli.md">Full Documentation</a> · <code>uv pip install "scitex-storage[all]"</code>
</p>

<!-- scitex-badges:start -->
<p align="center">
  <a href="https://pypi.org/project/scitex-storage/"><img src="https://img.shields.io/pypi/v/scitex-storage?label=pypi" alt="pypi"></a>
  <a href="https://pypi.org/project/scitex-storage/"><img src="https://img.shields.io/pypi/pyversions/scitex-storage?label=python" alt="python"></a>
</p>
<p align="center">
  <a href="https://github.com/scitex-ai/scitex-storage/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/scitex-ai/scitex-storage/ci.yml?branch=develop&label=tests" alt="tests"></a>
  <a href="https://codecov.io/gh/scitex-ai/scitex-storage"><img src="https://img.shields.io/codecov/c/github/scitex-ai/scitex-storage/develop?label=cov" alt="cov"></a>
</p>
<!-- scitex-badges:end -->

---

## Problem and Solution

| # | Problem | Solution |
|---|---------|----------|
| 1 | **The disk is full** and nobody knows which folder is to blame. | **`scan`** lists the largest folders first, by bytes or by number of files, and never reads file contents. |
| 2 | **Writes fail** although space is free, because the filesystem has no inodes (file slots) left. | **`validate-inodes`** shows how close each filesystem is to that limit, at once and without walking it. |
| 3 | **Regret** — a deleted folder was still needed, and there is no way back. | **`reclaim`** moves it aside instead of deleting it, and `reclaim-restore` puts it back. |
| 4 | **Copy, then delete** loses data when the copy is damaged. | **`archive`** compares SHA-256 on both sides, and then keeps the original for seven more days. |
| 5 | **Duplicates** — copies of one file pile up under different names. | **`find-duplicates`** reports files with equal contents and changes nothing. |

## Quick Start

Install the package and `fd` ([Installation](#installation)). Then look, without
changing anything:

```bash
scitex-storage scan ~/data                # largest folders first
scitex-storage scan ~/data --sort files   # most files first
scitex-storage validate-inodes ~/data     # will the filesystem run out of files?
```

```
scitex-storage scan  /home/user/data
====================================
88.4 GB in 412,003 files across 3 top-level children  (sorted by size)

        SIZE       FILES  CHILD
  ----------  ----------  ------------------------
     71.2 GB     118,204  recordings/
     13.1 GB     281,766  old-run/
      4.1 GB      12,033  figures/
  ----------  ----------  ------------------------
     88.4 GB     412,003  TOTAL
```

Move a folder aside, and take it back if you were wrong:

```bash
scitex-storage reclaim ~/data/old-run         # prints the plan, changes nothing
scitex-storage reclaim ~/data/old-run --yes   # moves it to ~/data/.old/RUN_ID/
scitex-storage reclaim --status               # lists the run ids
scitex-storage reclaim-restore RUN_ID         # puts it back, at once
```

> **This frees no space yet.** The folder is still on the same disk. Add
> `--archive-root DIR` on another filesystem to free space here. The original
> is then removed only after the SHA-256 of every entry matches.

### Before you add `--yes`

Commands that move or delete print a plan first. They act only with `--yes`;
`images prune` and `sweep` use `--apply`. Three commands act at once:
`reclaim-restore` and `relocate-restore`, which never overwrite a file, and
`document-sorter run`, which has `--dry-run`.

| Command | What it does to your files |
|---|---|
| `purge`, `retire`, `images prune`, `sweep-restorable`, `cache prune`, `docker reclaim`, `runners prune` | They delete for good. |
| `worktree reclaim` | It removes finished git worktrees. It copies out only the ignored files you chose to rescue. |
| `sweep` | It packs a folder into a tar and deletes the folder. The tar leaves out links to folders and empty folders, and is not compared with the originals. |
| `archive`, `tier`, `move` | They keep the original on the same disk for seven days. The space comes back only when you then run `sweep-restorable --yes` (with `--verify-remote` after `archive` and `tier`). |

<p align="center"><sub><b>Table 1.</b> What to know before applying a plan. Stop programs that write to a folder before you move it.</sub></p>

## Installation

```bash
uv pip install "scitex-storage[all]"
```

Requires Python >= 3.10. `archive`, `move` and `tier` apply only on Linux.
Some commands call a system program, and name it if it is missing:

```bash
sudo apt install fd-find rsync   # Debian/Ubuntu; macOS: brew install fd rsync
cargo install fclones            # macOS: brew install fclones
```

<details>
<summary><b>Extras and system programs</b></summary>

<br>

| Extra | Adds |
|---|---|
| (none) | command line and Python API |
| `gui` | the browser interface (Django, scitex-sdk, scitex-dev) |
| `dev`, `docs` | tests, documentation build |
| `all` | all of the above |

| Program | Needed by |
|---|---|
| [`fd`](https://github.com/sharkdp/fd) (`fdfind` on Debian/Ubuntu) | `scan`, `sweep`, `archive`, `backup`, `tier` |
| [`fclones`](https://github.com/pkolaczk/fclones) | `find-duplicates` |
| [`rsync`](https://rsync.samba.org/) | `move`, `archive`, `backup`, `restore`, `tier` (also on the remote host) |
| [`restic`](https://restic.net/) | `snapshot` |

</details>

## Architecture

```mermaid
flowchart LR
    data[("your data")] --> look["Look<br/>scan, find-duplicates"]
    look --> plan["Plan<br/>dry run by default"]
    plan -->|"with --yes"| copy["Copy"]
    copy --> check{"SHA-256 equal<br/>on both sides?"}
    check -->|no| keep["Original stays"]
    check -->|yes| stage["Original set aside<br/>for seven days"]
    stage -->|"sweep-restorable --yes"| free["Space is free"]
```

<p align="center"><sub><b>Figure 1.</b> How <code>archive</code>, <code>tier</code> and <code>move</code> treat an original. "Could not check" counts as "no".</sub></p>

- **Looking never changes data.** `scan` reads only sizes and dates. `find-duplicates` is a separate command because it reads every candidate file.
- **Every move leaves a record** under `~/.scitex/scitex-storage/runtime/`, and the restore commands read it. Keep that folder.
- **The rules for deleting** are written down in the [safety contract](src/scitex_storage/_skills/scitex-storage/05_safety-contract.md).

> **Remote hosts.** In this release `archive`, `backup` and `tier` accept only a
> fixed list of host names, shown by `scitex-storage archive --help`. To use
> them, give your server one of these names as a `Host` in `~/.ssh/config`.

## Four Interfaces

<details>
<summary>💻 <strong>CLI</strong> ⭐⭐⭐ — <code>scitex-storage</code></summary>

<br>

| To | Commands |
|---|---|
| look | `scan`, `survey`, `validate-inodes`, `find-duplicates`, `verify-content` |
| move on this computer | `reclaim`, `relocate`, `move` |
| use another computer | `archive`, `restore`, `backup`, `tier`, `snapshot` |
| free space | `images prune`, `sweep`, `cache prune`, `docker reclaim`, `worktree reclaim`, `purge` |
| run on a schedule | `alarm`, `maintenance run`, `timers` |

`scitex-storage COMMAND --help` explains each one with examples; most have `--json`.
**[Full CLI reference](docs/cli.md)**

</details>

<details>
<summary>🐍 <strong>Python API</strong> ⭐⭐ — <code>import scitex_storage</code></summary>

<br>

```python
import scitex_storage as ss

result = ss.scan("~/data")
print(result.by_size()[0].name)         # largest folder
print(result.by_file_count()[0].name)   # folder with the most files

for group in ss.find_duplicates(["~/data"]):   # reads file contents
    print(group)
```

**[Full API reference](docs/cli.md#python-api)**

</details>

<details>
<summary>🌐 <strong>Browser GUI</strong> ⭐⭐ — <code>scitex-storage gui open</code></summary>

<br>

Tabs for usage, moves, duplicates and reorganizing a folder, on your own
computer or inside SciTeX Hub. Needs the `gui` or `all` extra.
**[Full GUI reference](docs/gui-storage.md)**

</details>

<details>
<summary>📖 <strong>Skills</strong> ⭐⭐ — <code>scitex-storage skills list</code></summary>

<br>

Pages for AI agents: safety contract, tiers, snapshots, worktrees, environment
variables. **[Full skills directory](src/scitex_storage/_skills/scitex-storage/SKILL.md)**

</details>

There is no MCP server yet; `scitex-storage mcp list-tools` reports zero tools.

## SciTeX Ecosystem

```mermaid
flowchart LR
    storage["<b>scitex-storage</b>"] -->|sync_dir, exec_remote| ssh["scitex-ssh"]
    storage -->|PDF text| io["scitex-io"]
    storage -->|alarm mail| notification["scitex-notification"]
    sdk["scitex-sdk"] -->|app shell| storage
    storage -->|app, by entry point| hub["scitex-hub"]
```

<p align="center"><sub><b>Figure 2.</b> scitex-storage and the packages it is most often used with.</sub></p>

- **scitex-ssh** owns the connection and calls `rsync`; storage decides what may move and checks the result.
- **scitex-io** reads the text of scanned PDFs for `document-sorter`.
- **scitex-notification** sends the mail of `alarm --notify email`.
- **scitex-sdk** gives the GUI its shared look; only the `gui` extra needs it.
- **scitex-hub** finds the GUI by its `scitex.apps` entry point; storage does not import the hub.

## Part of SciTeX

`scitex-storage` is part of [**SciTeX**](https://scitex.ai).

>Four Freedoms for Scientific Research
>
>0. The freedom to **run** your research anywhere — your machine, your terms.
>1. The freedom to **study** how every step works — from raw data to final manuscript.
>2. The freedom to **redistribute** your workflows, not just your papers.
>3. The freedom to **modify** any module and share improvements with the community.
>
>AGPL-3.0 — because we believe research infrastructure deserves the same freedoms as the software it runs on.

---

<p align="center">
  <a href="https://scitex.ai" target="_blank"><img src="docs/scitex-icon-navy-inverted.png" alt="SciTeX" width="40"/></a>
</p>
