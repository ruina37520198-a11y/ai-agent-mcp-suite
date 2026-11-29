# AI Agent MCP Suite

> 繁體中文首頁與實測數據請見 [README.zh-TW.md](./README.zh-TW.md)

A zero-dependency local MCP suite containing two complementary tools for multi-platform AI coding agents (**Antigravity**, **Claude Code**, **Codex**, and **Hermes**):

- **[`project-brain-mcp/`](./project-brain-mcp/)**: Local SQLite FTS5 project knowledge base, cross-language symbol/reference code graph, issue tracker, work-claim coordinator, and staged commit guard (`project-brain` / `project-brain-mcp`).
- **[`ai-roundtable-mcp/`](./ai-roundtable-mcp/)**: Local multi-agent contact MCP server, CLI, and localhost-only web dashboard with a designated **Main Router**, concurrency locks, `@mention` auto-scoping, and optional auto-wake adapters for Antigravity (Plugin Sidecar), Codex, and Hermes (`roundtable` / `roundtable-mcp`).

Both packages use **Python >= 3.10 standard library only** (`dependencies = []`) and keep all runtime state local and gitignored.

---

## Measured Benchmarks (`project-brain-mcp` v0.7.1)

Real-world A/B evaluation using identical read-only prompts on the same model tier (`gemini-4-neon-high`), covering both **warm initialized repos with `.md` contracts** and **cold-start uninitialized external repos (SWE-bench Pro)**:

### 1. Home-Field: Warm Initialized Repo with `.md` Docs & Contracts (~2,885 Files, 20,993 Symbols)

3 real tasks combined (method refactor impact + dynamic mock tracing, service contract/issue audit, and cross-language HTTP API route tracing):

| Metric (3 Tasks Combined) | Without Project Brain | Project Brain v0.1 | **Project Brain v0.2+** | Improvement vs No-Brain |
| --- | ---: | ---: | ---: | ---: |
| Total wall-clock time | 848.0 s | 450.0 s | **338.0 s** | **2.51x faster (-60.1%)** |
| Agent turns | 64 | 27 | **28** | **-56.3%** |
| Total tool calls (`read_file` / MCP) | 303 (300 / 0) | 99 (35 / 61) | **88 (46 / 39)** | **-71.0%** |
| Uncached input tokens | 1,644,293 | 195,627 | **201,047** | **-87.8%** |
| Cache-read tokens | 12,047,193 | 792,896 | **892,366** | **-92.6%** |
| Output + thinking tokens | 57,130 | 35,556 | **29,864** | **-47.7%** |

### 2. Stress Test: Cold-Start Uninitialized External Repos (SWE-bench Pro, 32 Unseen Tasks R2–R5 vs Strong `git grep`)

Zero `.project-brain.json`, zero `.md` contracts, cold SQLite build included inside the timed run across Python, Go, JS, and TS/TSX repos (up to **15,124 files**, zero dirty files via `~/.cache/project-brain/repos/`):

| Metric (32 Unseen Tasks, 64 Runs, v0.4–v0.7) | Strong `git grep` Control | **Project Brain (v0.4–v0.7)** | Delta |
| --- | ---: | ---: | ---: |
| Total wall-clock time | 6,955.0 s | **6,863.0 s** | **-92.0 s (-1.3%)** |
| Agent turns | 577 | **498** | **-13.7%** |
| Uncached input tokens | 3,372.4K | **3,126.6K** | **-7.3%** |
| Cache-read tokens | 33.75M | **27.18M** | **-19.5%** |
| Shell `run_command` calls | 574 | **274** | **-52.3% (-65.7% in v0.7)** |
| Code gold-file recall / Precision | 86.0% / 90.1% | **86.8% / 92.7%** | **+0.8 pts / +2.6 pts** |
| Peak cold MCP wait (5K–9K file repos in v0.6–v0.7) | — | **5–13.0 s** (down from 58s in v0.2) | **257 calls / 0 errors / 0 dirty** |

### 3. Direct Query, RAM & Cold-Start Indexing Speed (SQLite WAL + Parallel I/O)

| Operation | Before | **v0.7.x** | Speedup / RAM |
| --- | ---: | ---: | --- |
| Warm `brain_edit_brief` / `overview` / `docs` / `issues` (~2,885 files) | 536–1,751 ms (v0.1) | **2.0–13.5 ms** | **129x–320x** |
| Compound `brain_code_graph` (`include_body+refs`, ~2,885 files) | — | **22.4 ms** | **328 KB peak / 25 KB retained** |
| Streaming `brain_search_code` (1,549 source files, symbol-annotated) | — | **259.2 ms** | **3.4 MB peak / 0.1 MB retained** |
| Cold-start index `ansible/ansible` (3,467 indexed files) | 22.63 s (v0.4) | **1.86–3.15 s** | **7.2x–12.2x** |

> Full 5-round (32-unseen-task R2–R5) SWE-bench Pro evolution tables, warm vs cold breakdown, and per-task telemetry: **[`project-brain-mcp/docs/BENCHMARK.md`](./project-brain-mcp/docs/BENCHMARK.md)**

---

## Quick Start

```bash
# Install both packages (zero external Python dependencies)
pip install -e ./project-brain-mcp
pip install -e ./ai-roundtable-mcp

# 1. Initialize Project Brain inside your target repository
cd /path/to/your-project
project-brain init
project-brain reindex

# 2. Configure AI Roundtable across your AI platforms
roundtable install --platforms auto --dry-run
roundtable install --platforms all
roundtable doctor
```

## Documentation

- Project Brain: [`project-brain-mcp/README.md`](./project-brain-mcp/README.md) | [`project-brain-mcp/README.zh-TW.md`](./project-brain-mcp/README.zh-TW.md) | [`project-brain-mcp/docs/BENCHMARK.md`](./project-brain-mcp/docs/BENCHMARK.md)
- AI Roundtable: [`ai-roundtable-mcp/README.md`](./ai-roundtable-mcp/README.md) | [`ai-roundtable-mcp/README.zh-TW.md`](./ai-roundtable-mcp/README.zh-TW.md)

## Running All Tests

```bash
PYTHONPATH=project-brain-mcp/src python -B -m unittest discover -s project-brain-mcp/tests -v
PYTHONPATH=ai-roundtable-mcp/src python -B -m unittest discover -s ai-roundtable-mcp/tests -v
```

## License

MIT — see [`LICENSE`](./LICENSE).
