# AI Agent MCP Suite

> 繁體中文首頁與實測數據請見 [README.zh-TW.md](./README.zh-TW.md)

A zero-dependency local MCP suite containing two complementary tools for multi-platform AI coding agents (**Antigravity**, **Claude Code**, **Codex**, and **Hermes**):

- **[`project-brain-mcp/`](./project-brain-mcp/)**: Local SQLite FTS5 project knowledge base, cross-language symbol/reference code graph, issue tracker, work-claim coordinator, and staged commit guard (`project-brain` / `project-brain-mcp`).
- **[`ai-roundtable-mcp/`](./ai-roundtable-mcp/)**: Local multi-agent contact MCP server, CLI, and localhost-only web dashboard with a designated **Main Router**, concurrency locks, `@mention` auto-scoping, and optional auto-wake adapters for Antigravity (Plugin Sidecar), Codex, and Hermes (`roundtable` / `roundtable-mcp`).

Both packages use **Python >= 3.10 standard library only** (`dependencies = []`) and keep all runtime state local and gitignored.

---

## Measured Benchmarks (`project-brain-mcp` v0.6.0)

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

### 2. Stress Test: Cold-Start Uninitialized External Repos (SWE-bench Pro, 24 Unseen Tasks R2–R4 vs Strong `git grep`)

Zero `.project-brain.json`, zero `.md` contracts, cold SQLite build included inside the timed run across Python, Go, JS, and TS/TSX repos (up to **15,124 files**, zero dirty files via `~/.cache/project-brain/repos/`):

| Metric (24 Unseen Tasks, 48 Runs, v0.4–v0.6) | Strong `git grep` Control | **Project Brain (v0.4–v0.6)** | Delta |
| --- | ---: | ---: | ---: |
| Total wall-clock time | 5,347.0 s | **5,241.0 s** | **-106.0 s (-2.0%)** |
| Agent turns | 422 | **372** | **-11.8%** |
| Uncached input tokens | 2,595.9K | **2,415.1K** | **-7.0%** |
| Cache-read tokens | 25.09M | **20.29M** | **-19.1%** |
| Shell `run_command` calls | 434 | **226** | **-47.9%** |
| Code gold-file recall / Precision | 86.7% / 90.7% | **87.8% / 94.0%** | **+1.1 pts / +3.3 pts** |
| Peak cold MCP wait (9,354-file monorepo in v0.6) | — | **13.0 s** (down from 58s in v0.2) | **0 errors / 0 dirty dirs** |

### 3. Direct Query & Cold-Start Indexing Speed (SQLite WAL + Parallel I/O)

| Operation | Before | **v0.6.0** | Speedup |
| --- | ---: | ---: | ---: |
| Warm `brain_edit_brief` / `overview` / `docs` / `issues` (~2,885 files) | 536–1,751 ms (v0.1) | **2.0–13.5 ms** | **129x–320x** |
| Cold-start index `ansible/ansible` (3,467 indexed files) | 22.63 s (v0.4) | **1.86–3.15 s** | **7.2x–12.2x** |
| Cold-start index `element-hq/element-web` (1,637 indexed files) | 10.94 s (v0.4) | **2.34–3.04 s** | **3.6x–4.7x** |

> Full 4-round (32-task) SWE-bench Pro evolution tables, warm vs cold breakdown, and per-task telemetry: **[`project-brain-mcp/docs/BENCHMARK.md`](./project-brain-mcp/docs/BENCHMARK.md)**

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
