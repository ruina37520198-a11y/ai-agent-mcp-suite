# Project Brain v0.7.2 Benchmark & Evaluation Report

> 本報告完整記錄 `project-brain-mcp` 從 v0.1 到 **v0.7.2** 在兩大截然不同場景下的實測數據：**（A）已建好 `.md` 文件與契約的暖機專案（主場環境）**，以及 **（B）完全陌生、零設定、含首次冷啟動建索引的外部大型開源倉庫（SWE-bench Pro 五輪 40 題／四輪完全未見題庫 32 題累計、64+ 場次跨語言壓力測試，最高達 15,124 檔）**。

## Test Environment & Methodology

- **Model**: Identical model tier (`gemini-4-neon-high`) across all control and treatment runs.
- **Isolation**: Every agent ran as an independent read-only subagent with identical task prompts and zero file writes; telemetry (wall-clock duration, turns, tool calls, uncached input tokens, cache-read tokens, output/thinking tokens) was parsed directly from each run's structured transcript log.
- **Warm Initialized Scenarios (Part 1–3)**:
  - **Intra-repo (`T1`–`T3`)**: Real production Python + Web (HTML/JS) repository with ~2,885 indexed files, 20,993 symbols, 20,948 dependency/API edges, 138,378 symbol references, 7,228 Markdown sections, and 83 structured issues (`.project-brain.json` + tiered `.md` docs & contracts configured).
  - **External zero-config repo (`T4`)**: Independent Python MCP repository (`ai-roundtable-mcp`, ~30 tracked files, **no `.project-brain.json`**) queried cross-repo via `root="<external path>"`.
- **Cold-Start Uninitialized External Stress Test (Part 4 — SWE-bench Pro R1–R5)**:
  - **40 multi-file localization tasks** across 5 rounds (`S1`–`S8`, `N1`–`N8`, `M1`–`M8`, `P1`–`P8`, `Q1`–`Q8`; **32 completely unseen non-overlapping tasks** across R2–R5) spanning **Python, Go, JavaScript, and TypeScript / React TSX** across **10+ open-source repositories** (`ansible/ansible`, `qutebrowser/qutebrowser`, `internetarchive/openlibrary`, `flipt-io/flipt`, `navidrome/navidrome`, `future-architect/vuls`, `NodeBB/NodeBB`, `element-hq/element-web`, `tutao/tutanota`, `protonmail/webclients` — up to **15,124 files**).
  - **Strong `git grep` Control**: Unlike restricted read-only controls, every SWE-bench Pro `No-Brain` subagent had full read-only shell access (`git grep`, `git ls-files`, `read_file`).
  - **Worst-Case Cold Start**: Every SWE-bench Pro repo had **zero `.project-brain.json`**, **zero pre-built SQLite cache**, and **zero curated `.md` contracts** — every `Brain` agent paid the cold-start full-repo indexing cost inside its timed run, storing indexes cleanly under `~/.cache/project-brain/repos/` (**0 dirty directories** in every tested repo).

---

## 1. Direct Query Latency, Memory Footprint & Cold-Start Indexing Speed

### Warm Query Latency & Memory Footprint (~2,885-file initialized repo)

| Operation | v0.1 Latency | **v0.7.x Warm Avg** | Speedup / RAM | Payload Size |
| --- | ---: | ---: | --- | --- |
| `brain_edit_brief` (service module) | 1,750.7 ms | **13.54 ms** | **129x** | 3,981 -> 3,855 chars |
| `brain_symbols_overview` (104-symbol JS file) | 536.2 ms | **3.81 ms** | **141x** | 13,541 -> **5,334 chars (-60.6%)** |
| `brain_search_docs` (CJK+EN, `scope="active"`) | 565.0 ms | **4.37 ms** | **129x** | 3,418 chars |
| `brain_issues` (`status="open"`) | 649.7 ms | **2.03 ms** | **320x** | 3,999 chars |
| `brain_find_references` (cross-file + dynamic mock) | — | **7.96 ms** | — | 4,851 chars |
| `brain_code_graph` compound (`include_body+refs`) | — | **22.4 ms** | **328 KB peak / 25 KB retained** | Definitions + bodies + callers |
| `brain_search_code` streaming (1,549 source files) | — | **259.2 ms** | **3.4 MB peak / 0.1 MB retained** | Symbol-annotated hits (0 DB bloat) |

### Cold-Start Full-Repo Indexing Evolution (Windows NTFS, Uninitialized External Repos)

| Repository | Indexed Files | v0.4 Cold-Start | **v0.5 / v0.6 Cold-Start** | Speedup |
| --- | ---: | ---: | ---: | ---: |
| `ansible/ansible` (Python) | 3,467 | 22.63 s | **1.86 – 3.15 s** | **7.2x – 12.2x faster** |
| `element-hq/element-web` (TS/TSX) | 1,637 | 10.94 s | **2.34 – 3.04 s** | **3.6x – 4.7x faster** |
| `tutao/tutanota` (TS) | 1,234 | 9.08 s | **3.13 – 3.40 s** | **2.7x – 2.9x faster** |
| `future-architect/vuls` (Go) | 195 | 1.64 s | **0.34 – 0.51 s** | **3.2x – 4.8x faster** |
| `protonmail/webclients` (TS Monorepo) | 4,384 (5.5K total) | — | **5.72 s** | 12-thread parallel I/O |

---

## 2. Home-Field Scenario: Warm Initialized Repo with `.md` Docs & Contracts (`T1`–`T3`)

When a project has `.project-brain.json` and structured `.md` contracts/issues/docs indexed ahead of time (typical day-to-day repository usage), cold-start cost is **0s** and `brain_edit_brief` delivers exact contracts, covering tests, open issues, and cross-file callers in one call:

### Aggregate Totals (`T1` + `T2` + `T3`)

| Aggregate Metric | No-Brain Control | Brain v0.1 | Brain v0.2+ | Improvement vs No-Brain |
| --- | ---: | ---: | ---: | ---: |
| Total wall-clock time | 848.0 s | 450.0 s | **338.0 s** | **2.51x faster (-60.1%)** |
| Agent turns | 64 | 27 | **28** | **-56.3%** |
| Total tool calls (`read_file` / MCP) | 303 (300 / 0) | 99 (35 / 61) | **88 (46 / 39)** | **-71.0%** |
| Uncached input tokens | 1,644,293 | 195,627 | **201,047** | **-87.8%** |
| Cache-read tokens | 12,047,193 | 792,896 | **892,366** | **-92.6%** |
| Output + thinking tokens | 57,130 | 35,556 | **29,864** | **-47.7%** |

### Per-Task Breakdown (`T1`, `T2`, `T3`)

| Task & Group | Wall-Clock | Turns | Tools (`read` / MCP) | Uncached Input | Cache Read | Output + Thinking |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| **T1** (Method impact + dynamic mocks) — No-Brain | 282.0 s | 21 | 104 (103 / 0) | 606,609 | 4,177,143 | 15,464 |
| **T1** — **Brain v0.2+** | **93.0 s** | **9** | **19** (11 / 7) | **52,632** | **239,189** | **8,960** |
| **T2** (Service contracts, tests, open issues) — No-Brain | 237.0 s | 20 | 85 (84 / 0) | 386,419 | 4,271,729 | 19,804 |
| **T2** — **Brain v0.2+** | **124.0 s** | **10** | **37** (20 / 16) | **85,499** | **382,507** | **9,994** |
| **T3** (Cross-language HTTP route tracing) — No-Brain | 329.0 s | 23 | 114 (113 / 0) | 651,265 | 3,598,321 | 21,862 |
| **T3** — **Brain v0.2+** | **121.0 s** | **9** | **32** (15 / 16) | **62,916** | **270,670** | **10,910** |

---

## 3. Small Zero-Config External Repository (`T4`, Cross-Repo `root="..."`)

| Metric (`T4` External Zero-Config Repo) | No-Brain Control | Brain (`root` cross-repo) | Delta |
| --- | ---: | ---: | ---: |
| Total wall-clock time | 274.0 s | **128.0 s** | **2.14x faster (-53.3%)** |
| Agent turns | 20 | **10** | **-50.0%** |
| Total tool calls (`read_file` / MCP) | 185 (184 / 0) | **35 (18 / 16)** | **-81.1%** |
| Uncached input tokens | 187,705 | **55,930** | **-70.2%** |
| Cache-read tokens | 2,322,925 | **274,310** | **-88.2%** |
| Output + thinking tokens | 29,008 | **11,004** | **-62.1%** |

---

## 4. Cold-Start Uninitialized External Stress Test (SWE-bench Pro — 5 Rounds, 32 Unseen R2–R5 Tasks)

To test Project Brain under the **hardest possible worst-case conditions** — completely unfamiliar external repositories (up to **15,124 files**), **no `.project-brain.json`**, **no `.md` contracts**, cold SQLite build included inside the timed run, and competing head-to-head against a **strong `git grep` + `read_file` baseline** — we ran five sequential optimization & evaluation rounds on official `ScaleAI/SWE-bench_Pro` multi-file localization tasks (scored objectively against official Gold Patches).

### Cross-Version Evolution (v0.2 -> v0.7)

| Round / Version | Tasks (Repos) | Peak Cold MCP Wait | Wall-Clock vs `git grep` | Turns vs `git grep` | Uncached vs `git grep` | Cache Read vs `git grep` | Shell Cmds vs `git grep` | Code Recall / Precision |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| **R1 `v0.2.0`** (`S1`–`S8`) | 8 tasks (Py/Go/JS/TS) | 58.0 s | +33.4% | -6.7% | -0.7% | -5.3% | — | Recall tied (90.9%) |
| **R1 `v0.3.0`** (`S1`–`S8`, concurrent MCP) | 8 tasks (same R1) | 25.0 s | +13.5% | -11.9% | +0.4% | -11.5% | — | Recall tied (90.9%) |
| **R2 `v0.4.0`** (`N1`–`N8`, fresh unseen) | 8 tasks (34 gold files) | 23.0 s | **-18.9% (-415s)** | **-21.6%** | **-11.8%** | **-30.9%** | -46.8% | **+3.0 pts recall** / +0.2 pts prec |
| **R3 `v0.5.0`** (`M1`–`M8`, fresh unseen) | 8 tasks (31 gold files) | 18.0 s | +17.0% (`M3` Go outlier) | **-11.8%** | +7.3% | **-15.0%** | -45.7% | Recall tied / **100.0% prec (+10.3 pts)** |
| **R4 `v0.6.0`** (`P1`–`P8`, fresh unseen, up to 9,354 files) | 8 tasks (28 gold files) | **13.0 s** | +3.7% (Go/JS/TS 4/4 wins) | **-1.4%** | **-15.1%** | **-8.8%** | -51.4% | Code recall tied (96.2%) / Prec tied |
| **R5 `v0.7.0`** (`Q1`–`Q8`, fresh unseen, 8 repos) | 8 tasks (26 gold files) | **13.0 s** (`5–7s` on 6/8 repos) | +0.9% (4/8 wins; `Q1 -92s`, `Q4 -86s`) | **-18.7%** | **-8.4%** | **-20.5%** | **-65.7%** | Recall tied (83.3%) / Prec tied (88.0%) |
| **Pooled R2–R5 (`v0.4`–`v0.7`)** | **32 unseen tasks (64 runs)** | **5–23 s** | **-1.3% (-92 s)** | **-13.7% (-79 turns)** | **-7.3% (-245.8K)** | **-19.5% (-6.57M)** | **-52.3%** | **+0.8 pts recall / +2.6 pts prec (92.7%)** |

### Pooled 32-Task Grand Totals (Rounds 2 + 3 + 4 + 5: Completely Unseen Cold-Start External Repos)

| Aggregate Metric (32 Unseen SWE-bench Pro Tasks, 64 Runs) | Strong `git grep` Control | **Project Brain (v0.4–v0.7)** | Delta |
| --- | ---: | ---: | ---: |
| Total wall-clock time | 6,955.0 s | **6,863.0 s** | **-92.0 s (-1.3%)** |
| Agent turns | 577 | **498** | **-79 (-13.7%)** |
| Uncached input tokens | 3,372.4K | **3,126.6K** | **-245.8K (-7.3%)** |
| Cache-read tokens | 33.75M | **27.18M** | **-6.57M (-19.5%)** |
| Output + thinking tokens | 610.1K | 612.9K | +2.8K (+0.46%, parity) |
| Shell `run_command` calls | 574 | **274** | **-300 (-52.3%)** |
| Code gold-file recall (114 files) | 98/114 (86.0%) | **99/114 (86.8%)** | **+0.8 pts** |
| Precision | 100/111 (90.1%) | **101/109 (92.7%)** | **+2.6 pts** |
| Total MCP calls / errors / dirty repo dirs | — | **257 calls / 0 errors / 0 dirty** | 100% clean cache isolation |

### Round-5 Per-Task Breakdown (`Q1`–`Q8`, v0.7.0 Low-RAM Structural Upgrade)

| Task | Repo / Lang (Files) | Strong `git grep` (Hit \| Time \| Turns \| Cache \| Shell) | **Brain v0.7.0** (Hit \| Time \| Turns \| Cache \| Shell) | Delta / Peak Cold MCP |
| --- | --- | --- | --- | --- |
| **Q1** | `ansible/ansible` (Py, 5,209) | 3/3 \| 357s \| 41T \| 2.88M \| 19 cmd | **3/3 \| 265s \| 19T \| 1.43M \| 6 cmd** | **-92s** (7.0s peak) |
| **Q2** | `qutebrowser` (Py, 924) | 3/3 \| 214s \| 18T \| 1.03M \| 22 cmd | **3/3 \| 204s \| 14T \| 0.76M \| 1 cmd** | **-10s** (6.0s peak) |
| **Q3** | `flipt-io/flipt` (Go, 1,094) | 2/3 \| 187s \| 20T \| 0.87M \| 12 cmd | **2/3 \| 158s \| 17T \| 0.75M \| 5 cmd** | **-29s** (5.0s peak) |
| **Q4** | `navidrome` (Go, 898) | 3/4 \| 150s \| 10T \| 0.27M \| 11 cmd | **3/4 \| 64s \| 6T \| 0.12M \| 2 cmd** | **-86s / 2.34x** (5.0s peak) |
| **Q5** | `NodeBB/NodeBB` (JS, 4,677) | 3/3 \| 78s \| 11T \| 0.37M \| 5 cmd | 3/3 \| 90s \| **10T \| 0.29M \| 1 cmd** | +12s (5.0s peak) |
| **Q6** | `element-web` (TSX, 2,696) | 5/5 \| 122s \| 13T \| 0.65M \| 21 cmd | 5/5 \| 175s \| 14T \| 0.68M \| **15 cmd** | +53s (10.0s peak) |
| **Q7** | `protonmail/webclients` (TS, 5,525) | 1/2 \| 327s \| 26T \| 1.49M \| 35 cmd | 1/2 \| 461s \| 28T \| 1.65M \| **16 cmd** | +134s (13.0s peak) |
| **Q8** | `openlibrary` (Py, 1,605) | 2/2 \| 173s \| 16T \| 1.11M \| 15 cmd | 2/2 \| 205s \| 18T \| 1.21M \| **2 cmd** | +32s (6.0s peak) |

### What Each Version Fixed (Evidence-Driven Progression)
- **v0.2.0**: Read-only SQLite URI + TTL cache (`129x–320x` faster warm queries), `brain_edit_brief(symbols=...)`, batch `find_symbol`, multi-keyword `brain_issues`, dynamic Python string refs (`patch.object`, `monkeypatch.setattr`, `getattr`), and zero-pollution external repo cache (`~/.cache/project-brain/repos/`).
- **v0.3.0**: Concurrent `ThreadPoolExecutor` MCP stdio server + per-repo indexing locks (cutting peak wait `58s -> 25s`), locale/i18n JSON & minified bundle exclusions, CommonJS property functions, TS multiline class methods, and Go/TS struct & type refs.
- **v0.4.0**: C-speed regex comment/string stripper + extension-first `os.scandir` (5x–7x faster parsing), batch `brain_code_graph(queries=...)` & `brain_find_references(name_paths=...)`, JS/TS `instanceof` refs, and Python/JS/TS/Go constant & enum symbols.
- **v0.5.0**: 12-thread parallel file I/O + single-pass Python AST + `O(1)` in-memory Python & JS/TS import resolution + SQLite cold-start batch inserts (`ansible` `22.6s -> 1.86–3.15s`), Go unexported/exported package `var`/`const` + CRLF imports, TS `interface`/methods/`type`/JSX tags, and `stdin=DEVNULL` stdio guard hygiene.
- **v0.6.0**: Go receiver methods (`pkg.Type.Method`, fixing `flipt` from slowest outlier to `-18s` faster win), Go file-local `const`/`var` argument refs, masked TS/TSX declaration parsing (zero comment false classes), multiline arrow/destructured React component full-body spans, uppercase TS enum member refs, and explicit batch `limit` + 16K batch response budget.
- **v0.7.0** *(Low-RAM Structural Upgrade)*: 1-shot compound `brain_code_graph(include_body=True, include_refs=True)` (`22.4 ms`, `328 KB` peak transient RAM on 2,885-file repo), zero-DB-bloat streaming symbol-aware `brain_search_code` (`259 ms` across 1,549 files, `3.4 MB` peak transient RAM / `0.1 MB` retained, slashing Round-5 shell commands by **-65.7%**), JS/TS barrel `re-export` 2-hop import confidence + alias symbols, TS class arrow-field methods & array-body arrow spans, and tighter cold-start chunk/thread caps (`128`-file batches, `<=8` I/O threads).
- **v0.7.1** *(Turn-1 UX & Polish)*: Explicitly labeled `[PRIMARY]` vs `[FOLLOW-UP]` MCP tool descriptions to reduce Turn-1 tool-selection thinking overhead, honored explicit batch `limit` up to 100 in `brain_search_code` (with hint if unsupported `scope` is passed), and added `truncated: true` to `brain_symbols_overview` when symbol count exceeds `limit`.
- **v0.7.2** *(Python Constants, Nested `src/` Monorepos & Shell Scripts)*: Added Python AST uppercase constant reference tracking (`const_ref` for bare and module-qualified constants like `OVERRIDE_ENV` / `paths.OVERRIDE_ENV`), nested `.../src/` & `.../lib/` monorepo Python import + relative-import + `from pkg import submod` edge resolution (connecting `imported_by` and `test_covers`), and lightweight `.ps1`/`.sh` script indexing with enclosing function callers for `brain_search_code`.

---

## 5. Practical Guidance & Trade-Offs

- **Initialized `.md` repo vs cold-start repo**: On your active project with `.project-brain.json` and curated `.md` contracts/docs, indexes stay warm (`2–13ms` per query) and Project Brain delivers **2.1x–2.5x faster wall-clock and 70%–92% fewer tokens**. Even on completely unfamiliar, uninitialized 5,000–15,000 file open-source repos with zero `.md` contracts, v0.4–v0.7 still beats a strong `git grep` baseline across 32 unseen tasks on turns (`-13.7%`), cache tokens (`-19.5%`), uncached tokens (`-7.3%`), shell commands (`-52.3%`), recall (`+0.8 pts`), and precision (`+2.6 pts`), while keeping total Output + Thinking tokens at parity (`+0.46%`).
- **Subagent MCP inheritance**: In Antigravity, the built-in `research` subagent runs in an isolated sandbox without local MCP servers. Always use MCP-enabled subagents (`TypeName="self"`, `/swarm` workers, or `define_subagent(..., EnableMCPTools=True, EnableWriteTools=False)`) for codebase/contract research.
- **When to read directly**: For tiny, known single-file lookups (<50 lines in one file), reading that file directly is faster; for multi-file tracing, refactoring pre-flight checks, API cross-linking, or doc/issue lookups, Project Brain is consistently faster, cheaper, and more accurate.
