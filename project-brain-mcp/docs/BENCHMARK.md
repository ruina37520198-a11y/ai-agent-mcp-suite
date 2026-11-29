# Project Brain v0.2.0 Benchmark & Evaluation Report

> 本文件記錄 `project-brain-mcp` v0.2.0 在真實大型混合語言專案與零設定外部倉庫上的效能、Token 節省與準確度實測數據。

## 1. Direct Query Latency & Payload (Part 1)

Measured on a real multi-language production repository (~2,885 indexed files, 20,993 symbols, 20,948 dependency/API edges, 138,378 symbol references, 7,228 Markdown sections, 83 structured issues) using SQLite WAL + read-only URI mode (`PROJECT_BRAIN_REFRESH_TTL=3.0`s + `O(k)` target-file mtime check):

| Operation | v0.1 Latency | v0.2 Warm Avg | Speedup | Payload Size |
| --- | ---: | ---: | ---: | --- |
| `brain_edit_brief` (service module) | 1,750.7 ms | **13.54 ms** | **129x** | 3,981 -> 3,855 chars |
| `brain_symbols_overview` (104-symbol JS file) | 536.2 ms | **3.81 ms** | **141x** | 13,541 -> **5,334 chars (-60.6%)** |
| `brain_search_docs` (CJK+EN, `scope="active"`) | 565.0 ms | **4.37 ms** | **129x** | 3,418 chars |
| `brain_issues` (`status="open"`) | 649.7 ms | **2.03 ms** | **320x** | 3,999 chars |
| `brain_find_references` (cross-file + dynamic mock) | — | **7.96 ms** | — | 4,851 chars |

## 2. End-to-End Multi-Agent A/B/C Benchmark (Intra-Repo, 3 Real Tasks)

All groups ran identical read-only prompts on the same model tier (`gemini-4-neon-high`) against the same ~2,885-file repository:
- **T1**: Target method signature/behavior + all cross-file callers (including dynamic `patch.object` mocks) + active contracts + covering tests + related open issues.
- **T2**: Refactoring pre-flight audit of a service orchestration method (active contracts excluding historical logs, priority test commands, open issues, cross-file callers).
- **T3**: Cross-language HTTP route tracing for two backend endpoints (backend handlers, frontend HTML/JS callers, asset generators, covering tests, UI/locale contracts).

| Aggregate Metric (T1 + T2 + T3) | No-Brain Control | Brain v0.1 | Brain v0.2 | v0.2 vs No-Brain | v0.2 vs v0.1 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Total wall-clock time | 848.0 s | 450.0 s | **338.0 s** | **2.51x faster (-60.1%)** | **-24.9% (-112 s)** |
| Agent turns | 64 | 27 | **28** | **-56.3%** | +1 |
| Total tool calls (`read_file` / MCP) | 303 (300 / 0) | 99 (35 / 61) | **88 (46 / 39)** | **-71.0%** | **MCP -36.1%** |
| Uncached input tokens | 1,644,293 | 195,627 | **201,047** | **-87.8%** | +2.8% |
| Cache-read tokens | 12,047,193 | 792,896 | **892,366** | **-92.6%** | +12.5% |
| Output + thinking tokens | 57,130 | 35,556 | **29,864** | **-47.7%** | **-16.0%** |

### Key Accuracy Findings
- **Dynamic mock blind spot closed**: In T1, v0.1 missed a dynamic `unittest.mock.patch.object(obj, "method", ...)` test reference. v0.2's Schema v4 AST extractor (`ref_kind="dynamic_attr"` for `patch.object`, `monkeypatch.setattr`, `getattr`/`setattr`/`hasattr`/`delattr`) caught **15/15** references cleanly.
- **Per-task wall-clock progression**:
  - T1: `282s -> 110s -> 93s` (MCP calls cut in half: `14 -> 7`).
  - T2: `237s -> 177s -> 124s` (MCP calls cut `27 -> 16` via multi-keyword `brain_issues(keywords=[...])`).
  - T3: `329s -> 163s -> 121s` (turns `10 -> 9`, tools `39 -> 32`).

## 3. Zero-Config External Repository Benchmark (T4, Cross-Repo `root="..."`)

To verify out-of-the-box universality, both groups investigated a **completely separate repository outside the active workspace** (`ai-roundtable-mcp`, ~30 tracked files, **zero `.project-brain.json` configured**): tracing two core functions (`speak`, `register_delivery_hook`), all cross-file callers across CLI/MCP/adapters/tests, covering test suites, and delivery-hook documentation. The `Brain v0.2` agent simply passed `root="<external repo path>"` (including cold-start indexing).

| Metric (T4 External Zero-Config Repo) | No-Brain Control | Brain v0.2 (`root` cross-repo) | Delta |
| --- | ---: | ---: | ---: |
| Total wall-clock time | 274.0 s | **128.0 s** | **2.14x faster (-53.3%)** |
| Agent turns | 20 | **10** | **-50.0%** |
| Total tool calls (`read_file` / MCP) | 185 (184 / 0) | **35 (18 / 16)** | **-81.1%** |
| Uncached input tokens | 187,705 | **55,930** | **-70.2%** |
| Cache-read tokens | 2,322,925 | **274,310** | **-88.2%** |
| Output + thinking tokens | 29,008 | **11,004** | **-62.1%** |

### Zero-Pollution External Cache Behavior
- When querying an external repository via `root="..."` that does **not** have `.project-brain.json` (or `.project-brain.local.json` / `.project-brain/brain.db`), Project Brain automatically stores the SQLite index under the user's cache directory (`~/.cache/project-brain/repos/<slug>-<hash>/brain.db`, configurable via `PROJECT_BRAIN_CACHE_DIR`) so the target repository's working tree and `git status` remain completely clean.

## 4. Practical Guidance & Trade-Offs

- **Subagent MCP inheritance**: In Antigravity, the built-in `research` subagent runs in an isolated sandbox without local MCP servers. Always use MCP-enabled subagents (`TypeName="self"`, `/swarm` workers, or `define_subagent(..., EnableMCPTools=True, EnableWriteTools=False)`) for codebase/contract research.
- **When NOT to invoke MCP**: On platforms with lazy-loaded MCP tool schemas, a subagent's first turn pays a small fixed overhead (~4–5 schema reads) to discover tool signatures. For tiny, known single-file lookups (<50 lines in one file), reading that file directly is faster; for multi-file tracing, refactoring pre-flight checks, API cross-linking, or doc/issue lookups, Project Brain cuts runtime by 2x–2.5x and token usage by 70%–92%.
