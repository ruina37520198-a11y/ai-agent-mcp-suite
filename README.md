# AI Agent MCP Suite

A zero-dependency local MCP suite containing two complementary tools for multi-platform AI coding agents (**Antigravity**, **Claude Code**, **Codex**, and **Hermes**):

- **[`project-brain-mcp/`](./project-brain-mcp/)**: Local SQLite FTS5 project knowledge base, cross-language symbol/reference code graph, issue tracker, work-claim coordinator, and staged commit guard (`project-brain` / `project-brain-mcp`).
- **[`ai-roundtable-mcp/`](./ai-roundtable-mcp/)**: Local multi-agent contact MCP server, CLI, and localhost-only web dashboard with a designated **Main Router**, concurrency locks, `@mention` auto-scoping, and optional auto-wake adapters for Antigravity (Plugin Sidecar), Codex, and Hermes (`roundtable` / `roundtable-mcp`).

Both packages use **Python >= 3.10 standard library only** (`dependencies = []`) and keep all runtime state local and gitignored.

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
