# AI Agent MCP Suite

> 繁體中文首頁與實測數據請見 [README.zh-TW.md](./README.zh-TW.md)

A zero-dependency local MCP suite containing two complementary tools for multi-platform AI coding agents (**Antigravity**, **Claude Code**, **Codex**, and **Hermes**):

- **[`project-brain-mcp/`](./project-brain-mcp/)**: Local SQLite FTS5 project knowledge base, cross-language symbol/reference code graph, issue tracker, work-claim coordinator, and staged commit guard (`project-brain` / `project-brain-mcp`).
- **[`ai-roundtable-mcp/`](./ai-roundtable-mcp/)**: Local multi-agent contact MCP server, CLI, and localhost-only web dashboard with a designated **Main Router**, concurrency locks, `@mention` auto-scoping, and optional auto-wake adapters for Antigravity (Plugin Sidecar), Codex, and Hermes (`roundtable` / `roundtable-mcp`).

Both packages use **Python >= 3.10 standard library only** (`dependencies = []`) and keep all runtime state local and gitignored.

---

## Measured Benchmarks (`project-brain-mcp` v0.2.0)

Real-world A/B/C evaluation using identical read-only research prompts on the same model tier (`gemini-4-neon-high`):

### 1. Multi-Agent End-to-End Tasks (Large Multi-Language Repo: ~2,885 Files, 20,993 Symbols)

3 real tasks combined (method refactor impact + dynamic mock tracing, service contract/issue audit, and cross-language HTTP API route tracing):

| Metric (3 Tasks Combined) | Without Project Brain | Project Brain v0.1 | Project Brain v0.2 | v0.2 vs No-Brain |
| --- | ---: | ---: | ---: | ---: |
| Total wall-clock time | 848.0 s | 450.0 s | **338.0 s** | **2.51x faster (-60.1%)** |
| Agent turns | 64 | 27 | **28** | **-56.3%** |
| Total tool calls (`read_file` / MCP) | 303 (300 / 0) | 99 (35 / 61) | **88 (46 / 39)** | **-71.0%** |
| Uncached input tokens | 1,644,293 | 195,627 | **201,047** | **-87.8%** |
| Cache-read tokens | 12,047,193 | 792,896 | **892,366** | **-92.6%** |
| Output + thinking tokens | 57,130 | 35,556 | **29,864** | **-47.7%** |

### 2. Zero-Config External Repository (`root="..."` Cross-Repo Query, No `.project-brain.json`)

Investigating an external repository outside the active workspace (cold-start indexing included; zero files written into the external repo via `~/.cache/project-brain/repos/`):

| Metric (External Zero-Config Repo) | Without Project Brain | Project Brain v0.2 | Delta |
| --- | ---: | ---: | ---: |
| Total wall-clock time | 274.0 s | **128.0 s** | **2.14x faster (-53.3%)** |
| Agent turns | 20 | **10** | **-50.0%** |
| Total tool calls (`read_file` / MCP) | 185 (184 / 0) | **35 (18 / 16)** | **-81.1%** |
| Uncached input tokens | 187,705 | **55,930** | **-70.2%** |
| Cache-read tokens | 2,322,925 | **274,310** | **-88.2%** |
| Output + thinking tokens | 29,008 | **11,004** | **-62.1%** |

### 3. Direct Query Speed (SQLite WAL + Read-Only TTL Cache)

| Query Operation (~2,885 Files) | v0.1 | v0.2 Warm Avg | Speedup |
| --- | ---: | ---: | ---: |
| `brain_edit_brief` | 1,750.7 ms | **13.54 ms** | **129x** |
| `brain_symbols_overview` (104-symbol JS file) | 536.2 ms | **3.81 ms** | **141x** (payload **-60.6%**) |
| `brain_search_docs` (CJK+EN, `scope="active"`) | 565.0 ms | **4.37 ms** | **129x** |
| `brain_issues` (`status="open"`) | 649.7 ms | **2.03 ms** | **320x** |

> Full per-task breakdown, dynamic mock reference audit (`patch.object` / `monkeypatch` / `getattr`), and subagent MCP notes: **[`project-brain-mcp/docs/BENCHMARK.md`](./project-brain-mcp/docs/BENCHMARK.md)**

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
