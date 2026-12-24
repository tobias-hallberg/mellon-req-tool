# Scaling

How Mellon behaves as documents grow, why, and what is left to do. The numbers come from `benchmarks/`, so they can be re-measured.

## Recommended size

Keep a document to 1,000 objects or fewer, counting headings and information text. A larger specification is better split into components, each with its own set of documents. Nothing enforces this.

- **Everything else is comfortable at 1,000.** Field edits and link checks stay fast up to 5,000. Opening, reloading and structural edits take several seconds at 5,000; see the tables below.
- **Beyond the measurements:** a document much larger than this is hard to review as one piece, and it usually covers several components anyway.

Splitting has one constraint: an object can only link within its own document or to a declared parent, so requirements that components share belong in a common parent document. Repos with many documents haven't been benchmarked; the has-incoming filter scans every link in the repo, so splitting doesn't make it faster.

## Method

`benchmarks/gen_repo.py` builds a repo with two linked documents of N objects each. Every non-heading object in the child links to one object in the parent, and all links start OK. History is N commits, each touching 1–3 random objects, so the repo looks like a document that has been edited about once per object.

```
uv run --no-sync python benchmarks/run_all.py <out-dir> [--export] [N ...]
```

Limits of these numbers:

- The data is synthetic, and the history is linear.
- Qt runs offscreen, so real painting isn't included unless `bench_gui.py` is given `--real-window`.
- Timings are from one Windows machine with antivirus scanning on: the reference machine below.

## Reference machine

Mellon's performance requirements are measured on this machine (definitions: Reference machine). Re-measure there when it changes, and record the new one here.

| | |
|---|---|
| CPU | AMD Ryzen 7 PRO 7840U, 8 cores, 16 threads (a laptop part) |
| Memory | 28 GB usable |
| Disk | Samsung 990 EVO Plus NVMe SSD |
| OS | Windows 11 Pro, build 26300 |
| Antivirus | Microsoft Defender, real-time protection on |

Recorded on 2026-11-07, with the measurement of MELLON-VER-SRS-57 under [Compare](#compare).

## Before this work

Measured on v0.3.0 plus the suspect-link hardening.

| Default behaviour | 500 | 2,000 | 5,000 |
|---|---|---|---|
| Open window | 1.1 s | 6.6 s | not open after 30 min |
| Edit one cell | 1.4 s | 11 s | not reached |
| Suspect scan, fresh process | 0.28 s | 4.9 s | about 87 min (extrapolated) |
| Rescan later in a GUI session | 0.48 s | 222 s | not reached |

With one real scan and its result reused, to expose the other costs. Other benchmarks were running, so these may read up to about 2× high:

| Scan result reused | 500 | 2,000 | 5,000 |
|---|---|---|---|
| Edit one cell | 1.5 s | 6.9 s | 23 s |
| Select an object | 0.05 s | 0.8 s | 4.7 s |
| F5 reload | 0.9 s | 3.8 s | 12.5 s |
| Suspect-only toggle | 0.2 s | 1.0 s | 3.4 s |
| MCP `set_attribute` | 0.3 s | 0.9 s | 4.9 s |

These stayed fast at 5,000: `repo.status()` 52 ms, painting 25 ms, the text filter 116 ms, and re-measuring one grid row under 1 ms.

## After this work

Old and new code ran side by side on identical repos, so they saw the same load. The machine was about 60–65% busy with unrelated work throughout, so all of these read high.

| Offscreen, old → new | 500 | 2,000 |
|---|---|---|
| Open window, second in process | 3.2 s → 0.8 s | 25 s → 2.6 s |
| Edit one cell | 4.3 s → 0.11 s | 42 s → 0.23–0.34 s |
| Select an object, History hidden | 0.13 s → 0.03 s | 1.1 s → 0.04 s |
| F5 reload | 2.3 s → 0.5 s | 21 s → 1.7 s |
| New object | 2.8 s → 0.5 s | 24 s → 1.9 s |
| Suspect-only toggle | 0.26 s → 0.01 s | 1.4 s → 0.04 s |
| Link states after one commit | 1.1 s → 0.02 s | not reached → 0.03 s |

The old code at 2,000 didn't finish its commit step within 280 s.

| At 5,000 objects, new code | Offscreen | Real window | Target | Met? |
|---|---|---|---|---|
| Suspect scan, first ever | 13 s (4.0 s on a quieter run) | 11 s | ≤ 10 s | not under load |
| Link states after one commit | 0.05 s | 0.15 s | ≤ 0.2 s | yes |
| Open window, index on disk | 5.3 s | 6.4 s | ≤ 5 s | no |
| Edit one cell | 0.49 s | 0.41 s | ≤ 0.5 s | yes |
| Select an object, History hidden | 0.04 s | 0.07 s | ≤ 0.2 s | yes |
| F5 reload | 3.5 s | 4.3 s | ≤ 3 s | no |
| New object | 3.9 s | 4.6 s | ≤ 3 s | no |
| Suspect-only toggle | 0.09 s | 0.09 s | ≤ 0.2 s | yes |

The targets were estimates set before the work. The open and reload times are mostly Qt measuring every cell; see below.

**First read of new files.** The very first open after the files were written took 21 s at 500 objects, about 80–97 s at 2,000 and 81 s at 5,000, on old and new code alike. A second open is far faster, so this is the cost of reading files for the first time, which on this machine looks like antivirus scanning. That wasn't verified. Expect it after a fresh clone, not in daily use.

## Compare

`bench_core.py` times the Compare dialog's engine, `diff.compare_document`. MELLON-VER-SRS-57 asks for 2 s at 1,000 objects, with every object's description and one attribute changed; `bench_compare.py` times exactly that, on a repo from `gen_repo.py`.

| Compare | 1,000 | 5,000 |
|---|---|---|
| First commit to HEAD (every object changed) | 0.19 s | 1.0 s |
| HEAD to the working copy (reads every file) | 0.15 s | 0.77 s |
| A few commits apart | | 0.04 s |
| Versions to offer (`document_versions`) | 0.01 s | 0.03 s |
| MELLON-VER-SRS-57: two commits, every object's description and one attribute changed (`bench_compare.py`, best of 5, 2026-11-07) | 1.0 s | |

Files are compared by blob id before anything is parsed, so the cost follows how many objects changed. The working copy has no index of what changed, so every file is read and hashed. The dialog compares on the thread pool, so the window stays usable either way.

## Why it was slow

**The suspect scan.** It walked history separately for every link target, so its cost grew with targets × commits. Each step also read the target document's `objects` tree, and that tree grows with the document. At 5,000 objects this filled libgit2's process-wide 256 MB object cache during the first scan, and each target then cost about 1 s instead of a few milliseconds. The 222 s rescan at 2,000 fits the same cause, though the cliff itself was only reproduced in a separate test.

**The edit path.** With the scan out of the way, a 23 s edit at 5,000 broke down as:

- 34% refreshing the History tab
- 31% parsing the whole document three times
- 18% fingerprinting files on disk
- 16% resetting and re-measuring the grid

## Remaining work

Costs are at 5,000 objects.

**Done after 0.5.2,** measured old → new on another machine (4 CPUs, Linux, offscreen) and not yet on the reference machine:

| At 5,000 objects | Old → new |
|---|---|
| F5 reload | 1.7 s → 0.5 s |
| New object | 2.1 s → 0.9 s |
| Open window, second in process | 3.3 s → 2.7 s |
| Has-incoming filter | 1.9 s → 0.01 s |
| History of an object, 5,000 commits: first | 5–8 s, window frozen → 13–16 s, window responds; 0.2 s in later sessions |
| History of an object, 5,000 commits: later | 5–8 s → 0.2 s |

- **Row heights** are measured by the grid itself, which remembers the height of each text at each width. Qt used to measure every cell of every row, about 295,000 Python `data()` calls.
- **Incoming links** come from an index that each document keeps of its own links by target.
- **History** keeps which files each commit changed, so only the first lookup reads the large trees.

**Model resets.** Create, delete, move, undo and F5 still reset the grid model. Row inserts and removes would avoid that.

**First history.** The first history in a very large repository reads every commit's trees, once per clone: the answers are kept in `.git/mellon-changes.json` (0.4 MB for 5,000 commits).

**MCP.** The parse cache removed most of the cost of re-reading documents: `set_attribute` 4.9 s → 0.2 s, `trace` 10 s → 0.4 s, `show_object` 8.9 s → 0.4 s. The whole `outline` is 1 MB of JSON, too much for an agent to use, so it now takes `root` and `depth` and an agent can read one section at a time. The other reads have no pagination.

**PDF export** was the slowest step until Typst replaced tectonic: 101 s at 1,000 objects and 191 s at 2,000 on the reference machine, and never finished at 5,000. On another machine (4 CPUs, Linux), tectonic took 268 s at 1,000 and Typst takes 1.4 s, 6.5 s at 5,000, and a tenth of that for the next export in the same session. Not yet measured on the reference machine.

**Batch editor primitives.** Each editor call loads the document and writes its files on its own, so a bulk operation repeats that work.

**Memory.** Readings across runs were inconsistent, so memory use at 5,000 is not established.
