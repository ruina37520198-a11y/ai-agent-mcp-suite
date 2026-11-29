# Project Brain v0.2.0 Benchmark & Evaluation Report

> 本報告記錄 `project-brain-mcp` v0.2.0 在真實大型混合語言專案（約 2,885 檔）與零設定外部倉庫（無 `.project-brain.json`）上的查詢速度、多代理實戰耗時、Token 消耗與準確度對比。

## Test Environment & Methodology

- **Model**: Identical model tier (`gemini-4-neon-high`) across all control and treatment runs.
- **Isolation**: Every agent ran as an independent read-only subagent with identical task prompts and zero file writes; telemetry (wall-clock duration, turns, tool calls, uncached input tokens, cache-read tokens, output/thinking tokens) was parsed directly from each run's structured transcript log.
- **Control (`No-Brain`)**: Standard read-only file inspection tools only (no MCP servers).
- **Treatment (`Brain v0.1` / `Brain v0.2`)**: Read-only tools + `project-brain` MCP server.
- **Codebases**:
  - **Intra-repo (T1–T3)**: Real production Python + Web (HTML/JS) repository with ~2,885 indexed files, 20,993 symbols, 20,948 dependency/API edges, 138,378 symbol references, 7,228 Markdown sections, and 83 structured issues.
  - **External zero-config repo (T4)**: Independent Python MCP repository (`ai-roundtable-mcp`, ~30 tracked files, **no `.project-brain.json`**) queried from outside the active workspace via `root="<external path>"`.

---

## 1. Direct Query Latency & Payload (Part 1)

Measured against the ~2,885-file repository comparing v0.1 (full tree stat walk on every call) vs v0.2 (read-only SQLite URI + `PROJECT_BRAIN_REFRESH_TTL=3.0`s + `O(k)` target-file mtime verification + compact default symbol outlines):

| Operation | v0.1 Latency | v0.2 Warm Avg | Speedup | Payload Size |
| --- | ---: | ---: | ---: | --- |
| `brain_edit_brief` (service module) | 1,750.7 ms | **13.54 ms** | **129x** | 3,981 -> 3,855 chars |
| `brain_symbols_overview` (104-symbol JS file) | 536.2 ms | **3.81 ms** | **141x** | 13,541 -> **5,334 chars (-60.6%)** |
| `brain_search_docs` (CJK+EN, `scope="active"`) | 565.0 ms | **4.37 ms** | **129x** | 3,418 chars |
| `brain_issues` (`status="open"`) | 649.7 ms | **2.03 ms** | **320x** | 3,999 chars |
| `brain_find_references` (cross-file + dynamic mock) | — | **7.96 ms** | — | 4,851 chars |

---

## 2. End-to-End Multi-Agent Benchmark (Intra-Repo T1–T3)

### Aggregate Totals (T1 + T2 + T3)

| Aggregate Metric | No-Brain Control | Brain v0.1 | Brain v0.2 | v0.2 vs No-Brain | v0.2 vs v0.1 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Total wall-clock time | 848.0 s | 450.0 s | **338.0 s** | **2.51x faster (-60.1%)** | **-24.9% (-112 s)** |
| Agent turns | 64 | 27 | **28** | **-56.3%** | +1 |
| Total tool calls (`read_file` / MCP) | 303 (300 / 0) | 99 (35 / 61) | **88 (46 / 39)** | **-71.0%** | **MCP -36.1%** |
| Uncached input tokens | 1,644,293 | 195,627 | **201,047** | **-87.8%** | +2.8% |
| Cache-read tokens | 12,047,193 | 792,896 | **892,366** | **-92.6%** | +12.5% |
| Output + thinking tokens | 57,130 | 35,556 | **29,864** | **-47.7%** | **-16.0%** |

### Per-Task Breakdown (T1, T2, T3)

| Task & Group | Wall-Clock | Turns | Tools (`read` / MCP) | Uncached Input | Cache Read | Output + Thinking |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| **T1** (Method impact + dynamic mocks) — No-Brain | 282.0 s | 21 | 104 (103 / 0) | 606,609 | 4,177,143 | 15,464 |
| **T1** — Brain v0.1 | 110.0 s | 8 | 23 (8 / 14) | 57,302 | 186,276 | 9,277 |
| **T1** — **Brain v0.2** | **93.0 s** | 9 | **19** (11 / **7**) | **52,632** | 239,189 | **8,960** |
| **T2** (Service contracts, tests, open issues) — No-Brain | 237.0 s | 20 | 85 (84 / 0) | 386,419 | 4,271,729 | 19,804 |
| **T2** — Brain v0.1 | 177.0 s | 9 | 37 (9 / 27) | 73,535 | 302,243 | 12,389 |
| **T2** — **Brain v0.2** | **124.0 s** | 10 | 37 (20 / **16**) | 85,499 | 382,507 | **9,994** |
| **T3** (Cross-language HTTP route tracing) — No-Brain | 329.0 s | 23 | 114 (113 / 0) | 651,265 | 3,598,321 | 21,862 |
| **T3** — Brain v0.1 | 163.0 s | 10 | 39 (18 / 20) | 64,790 | 304,377 | 13,890 |
| **T3** — **Brain v0.2** | **121.0 s** | **9** | **32** (15 / **16**) | **62,916** | **270,670** | **10,910** |

### Accuracy Audit Highlights
- **Dynamic mock blind spot closed**: In T1, v0.1 missed a dynamic `unittest.mock.patch.object(obj, "method", ...)` test reference. v0.2's Schema v4 AST extractor (`ref_kind="dynamic_attr"` covering `patch.object`, `monkeypatch.setattr`, `getattr`/`setattr`/`hasattr`/`delattr`) caught **15/15** references cleanly.
- **Finish order**: In the parallel baseline sweep (6 simultaneous agents), all 3 Brain agents finished 1st, 2nd, and 3rd (`110s`, `163s`, `177s`) before the fastest No-Brain agent (`237s`). With v0.2, T1–T3 dropped further to `93s`, `121s`, and `124s`.

---

## 3. Zero-Config External Repository Benchmark (T4, Cross-Repo `root="..."`)

Task: from an unrelated active workspace, investigate `src/ai_roundtable/core.py` (`speak` & `register_delivery_hook` signatures/lines/behavior, all cross-file callers across CLI/MCP/adapters/tests, covering test suites, and delivery-hook docs) in an external repo with **zero `.project-brain.json` configured**. The `Brain v0.2` agent simply passed `root="<external repo path>"` (cold-start index creation included).

| Metric (T4 External Zero-Config Repo) | No-Brain Control | Brain v0.2 (`root` cross-repo) | Delta |
| --- | ---: | ---: | ---: |
| Total wall-clock time | 274.0 s | **128.0 s** | **2.14x faster (-53.3%)** |
| Agent turns | 20 | **10** | **-50.0%** |
| Total tool calls (`read_file` / MCP) | 185 (184 / 0) | **35 (18 / 16)** | **-81.1%** |
| Uncached input tokens | 187,705 | **55,930** | **-70.2%** |
| Cache-read tokens | 2,322,925 | **274,310** | **-88.2%** |
| Output + thinking tokens | 29,008 | **11,004** | **-62.1%** |

### Zero-Pollution External Cache Behavior
- When querying an uninitialized repository via `root="..."` (no `.project-brain.json`, `.project-brain.local.json`, or existing `.project-brain/brain.db`), Project Brain stores its SQLite index under `~/.cache/project-brain/repos/<slug>-<hash>/brain.db` (overridable via `PROJECT_BRAIN_CACHE_DIR`), leaving the target repository's working tree and `git status` completely untouched.

---

## 4. Practical Guidance & Trade-Offs

- **Subagent MCP inheritance**: In Antigravity, the built-in `research` subagent runs in an isolated sandbox without local MCP servers. Always use MCP-enabled subagents (`TypeName="self"`, `/swarm` workers, or `define_subagent(..., EnableMCPTools=True, EnableWriteTools=False)`) for codebase/contract research.
- **When to read directly**: On platforms with lazy-loaded MCP tool schemas, a subagent's first turn pays a fixed discovery overhead (~4–5 schema reads). For tiny, known single-file lookups (<50 lines in one file), reading that file directly is faster; for multi-file tracing, refactoring pre-flight checks, API cross-linking, or doc/issue lookups, Project Brain cuts runtime by 2.1x–2.5x and token usage by 70%–92%.
