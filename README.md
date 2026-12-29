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
| 1 | **The disk is full** and nobody knows which folder is to blame. | **`scan`** lists the largest folders first. |
| 2 | **Writes fail** although space is free: too many small files. | **`scan --sort files`** and `validate-inodes` show where, and how close the limit is. |
| 3 | **Regret** — a deleted folder was still needed. | **`reclaim`** moves it aside; `reclaim-restore` puts it back. |
| 4 | **Bad copies** — the original is deleted, and the copy turns out damaged. | **`archive`** compares both sides first, and keeps the original for seven more days. |

## Quick Start

### Try it first

Count files in an invented data folder. Install the `fd` executable (`fd-find` on Debian or Ubuntu) before running this example.

```bash
pip install scitex-storage
```

Copy this into `example.py` and run `python example.py`.

```python
from pathlib import Path

from scitex_storage import scan

folder = Path("data") / "practice"
folder.mkdir(parents=True)
(folder / "reading.csv").write_text("reading\n12\n", encoding="utf-8")
for entry in scan("data").children:
    print(f"{entry.name}: {entry.file_count} file")
```

It prints:

```text
practice: 1 file
```

Tested with 0.18.0.

### Your own data folder

These commands use an existing `data/` directory.

```bash
scitex-storage scan data
```

```
1.9 GB in 6,260 files across 3 top-level children  (sorted by size)

        SIZE       FILES  CHILD
  ----------  ----------  ------------------------
      1.9 GB          48  recordings/
     10.3 MB          12  figures/
     35.2 KB       6,200  old-run/
```

Looking changes nothing. To move a folder aside:

```bash
scitex-storage reclaim data/old-run         # shows the plan only
scitex-storage reclaim data/old-run --yes   # moves it to data/.old/RUN_ID/
scitex-storage reclaim-restore RUN_ID       # puts it back
```

> This frees no space: the folder stays on the same disk. Add
> `--archive-root DIR` to move it to another one.

## Installation

```bash
uv pip install "scitex-storage[all]"
sudo apt install fd-find rsync   # macOS: brew install fd rsync
```

<details>
<summary><b>Which command needs which program</b></summary>

<br>

| Program | Needed by |
|---|---|
| [`fd`](https://github.com/sharkdp/fd) | `scan`, `sweep`, `archive`, `backup`, `tier` |
| [`rsync`](https://rsync.samba.org/) | `move`, `archive`, `backup`, `restore`, `tier` (also on the remote host) |
| [`fclones`](https://github.com/pkolaczk/fclones) (`cargo install fclones`) | `find-duplicates` |
| [`restic`](https://restic.net/) | `snapshot` |

Python >= 3.10. `archive`, `move` and `tier` apply only on Linux. Without
`[all]` you get the command line and the Python API, but no GUI.

</details>

## Architecture

```mermaid
flowchart LR
    plan["Plan<br/>(default)"] -->|"--yes"| copy["Copy"]
    copy --> check{"Contents equal?"}
    check -->|"no, or could not check"| keep["Original stays"]
    check -->|yes| stage["Original kept<br/>seven more days"]
    stage -->|"sweep-restorable --yes"| free["Space is free"]
```

<p align="center"><sub><b>Figure 1.</b> How <code>archive</code>, <code>tier</code> and <code>move</code> protect the original.</sub></p>

> **These delete for good:** `purge`, `retire`, `images prune`, `cache prune`,
> `docker reclaim`, `runners prune`, `sweep-restorable`. **`sweep`** replaces a
> folder by a tar, after comparing the two. Read [Before you apply](docs/cli.md#before-you-apply) first.

## Four Interfaces

<details open>
<summary>💻 <strong>CLI</strong> ⭐⭐⭐ — <code>scitex-storage</code></summary>

<br>

| To | Commands |
|---|---|
| look | `scan`, `validate-inodes`, `find-duplicates` |
| move on this computer | `reclaim`, `relocate`, `move` |
| use another computer | `archive`, `restore`, `backup`, `tier`, `snapshot` |
| free space | `images prune`, `sweep`, `cache prune`, `docker reclaim`, `worktree reclaim`, `purge` |
| run on a schedule | `alarm`, `maintenance run`, `timers` |

`archive`, `backup` and `tier` accept only
[a fixed list of host names](docs/cli.md#remote-hosts) in this release.
**[Full CLI reference](docs/cli.md)**

</details>

<details>
<summary>🐍 <strong>Python API</strong> ⭐⭐ — <code>import scitex_storage</code></summary>

<br>

```python
import scitex_storage as ss

result = ss.scan("data")
print(result.by_size()[0].name)         # recordings
print(result.by_file_count()[0].name)   # old-run
```

**[Full API reference](docs/cli.md#python-api)**

</details>

<details>
<summary>🌐 <strong>Browser GUI</strong> ⭐⭐ — <code>scitex-storage gui open</code></summary>

<br>

Usage, moves, duplicates and reorganizing, on your computer or in SciTeX Hub.
**[Full GUI reference](docs/gui-storage.md)**

</details>

<details>
<summary>📖 <strong>Skills</strong> ⭐⭐ — <code>scitex-storage skills list</code></summary>

<br>

Pages for AI agents. **[Full skills directory](src/scitex_storage/_skills/scitex-storage/SKILL.md)**

</details>

## SciTeX Ecosystem

```mermaid
flowchart LR
    storage["<b>scitex-storage</b>"] -->|copy over ssh| ssh["scitex-ssh"]
    sdk["scitex-sdk"] -->|GUI frame| storage
    storage -->|app, by entry point| hub["scitex-hub"]
```

<p align="center"><sub><b>Figure 2.</b> scitex-storage and the packages it is most often used with.</sub></p>

- **scitex-ssh** owns the connection; storage decides what may move and checks the result.
- **scitex-sdk** gives the GUI its shared look.
- **scitex-hub** shows the GUI; storage does not import the hub.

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
