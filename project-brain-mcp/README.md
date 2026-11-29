# Project Brain MCP (`project-brain-mcp`)

> 中文說明請見 [README.zh-TW.md](README.zh-TW.md)

**Zero-dependency local MCP server, cross-language code graph, CJK+English tiered FTS5 knowledge base, and staged commit guard for AI coding agents.**

Works out-of-the-box with **Claude Code**, **OpenAI Codex CLI**, **Antigravity**, **Cursor**, and **Windsurf** using only Python `>= 3.10` standard library (`sqlite3` + FTS5 + `ast`). No vector DB, no Docker, no API keys, and zero token-burning full-repo scans.

---

## Why Project Brain?

When repositories grow past dozens of Markdown files, AI coding agents either:
1. Waste thousands of tokens reading every doc upfront, **or**
2. Skip docs altogether and violate hidden architectural contracts or break cross-language callers.

**Project Brain fixes both:**
- **`brain_edit_brief`**: Pass the files you plan to edit (and optional `symbols=["MyClass.run"]`) and get back *only* matching contract rules, cross-language dependencies (`Python <-> JS/TS API`, C#, Go, Rust), covering tests, open issues, target symbol bodies, ranked cross-file callers, and active agent claims in **one call**.
- **`brain_code_graph` & `brain_search_code`**: 1-shot compound lookups (`include_body=True, include_refs=True` returns definitions + source bodies + ranked cross-file callers in ~22 ms / 0.3 MB peak RAM), plus low-RAM streaming literal/regex code search (`brain_search_code`, ~259 ms across 1,549 files / 3.4 MB transient RAM, zero SQLite FTS bloat) that annotates every hit with its enclosing `Class.method`.
- **`brain_symbols_overview` / `brain_find_symbol` / `brain_find_references`**: Zero-LSP semantic code navigation—compact outlines (`include_signature=False` by default), batch symbol body lookup (`name_paths=[...]`), and caller-qualified references ranked by 2-hop barrel `re-export` + import-graph confidence (including dynamic string refs like `patch.object`, `monkeypatch.setattr`, and `getattr`).
- **`brain_search_docs` & `brain_issues`**: Tiered SQLite FTS5 (`trigram` + `unicode61`) keeps `AGENTS.md`, active docs, skills, and READMEs front-and-center (`scope="active"`), while isolating `docs/archive/`, `docs/logs/`, `docs/plans/`, untrusted dot-dirs, and symlinks unless explicitly queried. `brain_issues` supports multi-keyword OR search via `keywords=[...]` in one call.
- **`brain_guard`**: Reads **actual Git staged blobs** (`git diff -z` + `git show :<path>`), catching leaked API keys, hardcoded personal paths, forbidden files, config errors, and your custom regex rules before `git commit`.
- **Sub-10ms warm queries**: Read-only SQLite URI mode with per-server refresh TTL (`PROJECT_BRAIN_REFRESH_TTL`, default `3.0`s) plus `O(k)` target-file mtime verification avoids re-walking the entire repository on back-to-back MCP calls while staying fresh on edited files.

---

## Measured Results (v0.7.2)

| Benchmark Scenario (Same Model `gemini-4-neon-high`) | Baseline | **Project Brain** | Improvement |
| --- | ---: | ---: | ---: |
| **Warm repo with `.md` contracts** (~2,885 files, 3 tasks): wall-clock | 848.0 s | **338.0 s** | **2.51x faster (-60.1%)** |
| Warm repo with `.md` contracts: uncached / cache-read tokens | 1.64M / 12.05M | **201K / 892K** | **-87.8% / -92.6%** |
| Small zero-config external repo (`root="..."`): wall-clock & tokens | 274.0 s / 188K | **128.0 s / 56K** | **2.14x faster / -70.2% unc.** |
| **Cold-start SWE-bench Pro** (32 unseen tasks R2–R5 vs strong `git grep`) | 577 turns / 33.75M cache | **498 turns / 27.18M cache** | **-13.7% turns / -19.5% cache / -52.3% shell / +2.6 pts prec** |
| Direct warm query latency (`brief` / `overview` / `docs` / `issues`) | 536–1,751 ms (v0.1) | **2.0–13.5 ms** | **129x–320x faster** |
| Compound `brain_code_graph` / streaming `brain_search_code` | — | **22.4 ms / 259.2 ms** | **0.3 MB / 3.4 MB peak RAM (zero DB bloat)** |
| Parallel cold-start indexing (`ansible` 3,467 indexed files) | 22.63 s (v0.4) | **1.86–3.15 s** | **7.2x–12.2x faster** |

See full 5-round (32-unseen-task) tables and methodology in [docs/BENCHMARK.md](docs/BENCHMARK.md).

---

## Just Ask Your AI Agent (No Manual Setup Required)

If you don't want to configure anything yourself, **copy and paste this prompt to your AI coding agent** (Claude Code, Codex, Antigravity, or Cursor) inside your project:

> Install `project-brain-mcp` from `<REPO_URL>` (via `pipx install git+<REPO_URL>` or `pip install git+<REPO_URL>`), then inspect this repository's existing `.md` documentation layout (constitution docs, active specs/docs, archived/historical logs, and any issue tracker) and source folders:
> 1. Run `project-brain init --clients <your-client> --agents-md` (or `--clients all` if needed).
> 2. Map our actual `.md` folders into `.project-brain.json` (`docs.trusted_dot_roots`, `active_globs`, `history_globs`, `planning_globs`, `debug_globs`, `issue_globs`) and add key `contracts` linking code modules to their corresponding `.md` docs.
> 3. Run `project-brain config validate`, `project-brain check`, and `project-brain reindex --force`, verify `doc_tiers` looks right, and confirm MCP is connected cleanly.

*(Replace `<REPO_URL>` with this repository's GitHub URL, and `<your-client>` with `claude`, `codex`, `agy`, `cursor`, or `windsurf`.)*

---

## 2-Minute Quick Start (CLI)

```bash
# 1. Install (no external dependencies)
pipx install .
# or: pip install -e .

# 2. Initialize inside any repository (auto-detects language & configures MCP clients)
cd /path/to/your-project
project-brain init --clients claude codex cursor --agents-md
```

This creates a clean `.project-brain.json`, adds `.project-brain/` and `.project-brain.local.json` to `.gitignore`, and merges the `project-brain` MCP server safely without overwriting your existing MCP configs.

---

## Easy Rule Customization

Project Brain merges configuration in 4 simple layers:

```
Built-in Preset  -->  .project-brain.json (team)  -->  .project-brain.local.json (personal, gitignored)
```

### 1. Pick a Built-in Preset

View available presets with `project-brain config presets`:
- `default`: General code + Markdown repos (`AGENTS.md`, `docs/**`, `docs/archive/**`).
- `python-web`: Python backends + JS/TS/HTML frontends with API cross-linking reminders.
- `unity-csharp`: Excludes `Library/`, `Temp/`, `Obj/`, `Logs/`, `Builds/` automatically.
- `docs-heavy`: Spec/ADR/RFC-first repos isolating meetings, drafts, and incident logs.

### 2. Add Rules in One Command (No Manual JSON Required)

```bash
# Attach a rule & test check to any folder glob
project-brain config add-contract \
  --id auth-boundary \
  --paths "src/auth/**" \
  --docs docs/contracts/auth.md \
  --checks "pytest tests/test_auth.py" \
  --notes "Never persist raw session tokens to disk."

# Add a custom regex guard rule (error blocks commit; warning alerts)
project-brain config add-guard-rule \
  --id no-debug-print \
  --pattern "\\bprint\\(" \
  --message "Use structured logger instead of print()" \
  --severity error \
  --paths "src/**" \
  --exclude-paths "src/cli/**"

# Warn whenever critical files are touched
project-brain config add-protected \
  --paths "migrations/**" ".github/workflows/**" \
  --message "Requires team review before merging."
```

Add `--local` to any of the commands above to store the rule in your personal `.project-brain.local.json` without dirtying git!

### 3. Or Edit `.project-brain.json` Directly (With IDE Schema Autocomplete)

```json
{
  "$schema": "./schema/project-brain.schema.json",
  "preset": "python-web",
  "contracts": {
    "billing": {
      "title": "Billing Idempotency",
      "paths": ["src/billing/**"],
      "docs": ["docs/billing.md"],
      "checks": ["pytest tests/test_billing.py"],
      "notes": "Every webhook handler must check idempotency_key."
    }
  },
  "guard": {
    "forbidden_paths": [".env", ".env.*", "*.pem"],
    "custom_rules": [
      {
        "id": "no-hardcoded-prod-url",
        "pattern": "https://prod\\.internal\\.example",
        "message": "Read base URL from env config instead.",
        "severity": "error"
      }
    ]
  }
}
```

Whenever you modify `.project-brain.json`, validate anytime with `project-brain config validate`; doc tiers automatically re-align on the next query.

---

## Multi-Platform Setup & Plugins

- **CLI auto-setup**: `project-brain init --clients claude codex cursor agy windsurf`
- **Multi-project Antigravity / Global MCP**: every MCP tool accepts an optional `root` argument (`brain_edit_brief(..., root="/path/to/repo")`), so one global server seamlessly inspects any workspace's own `.project-brain.json` and docs. Uninitialized external repositories (without `.project-brain.json`) automatically store their index in `~/.cache/project-brain/repos/` (override via `PROJECT_BRAIN_CACHE_DIR`), leaving external repos completely clean (`git status` untouched).
- **Subagents & MCP Visibility (Important for Antigravity)**: built-in read-only `research` subagents run in an isolated sandbox **without** local MCP servers, so they fall back to brute-force file reading. To let subagents actually use `project-brain` MCP, spawn `TypeName="self"`, `/swarm` workers, or define a dedicated read-only subagent with `EnableMCPTools=True` (`EnableWriteTools=False`).
- **Benchmarks & Real-World Evaluation**: see [docs/BENCHMARK.md](docs/BENCHMARK.md) (129x–320x faster warm queries, 2.5x faster end-to-end agent tasks, 70%–92% token savings across both initialized and zero-config external repos).
- **Antigravity Plugin Bundle**: see [plugins/antigravity/project-brain/README.md](plugins/antigravity/project-brain/README.md)
- **Claude Code Plugin Bundle**: see [plugins/claude-code/project-brain/README.md](plugins/claude-code/project-brain/README.md)

## Security Guarantees

- `followlinks=False`, rejecting symlinks and paths resolving outside the repo root.
- Arbitrary hidden dot-directories (`.hidden`, `.cache`, etc.) are never crawled unless explicitly listed in `docs.trusted_dot_roots`.
- Staged commit guard reads actual Git index blobs via `git show :<path>` (NUL-delimited `-z` paths), never fooled by clean working-tree copies or non-ASCII filenames.

## License

MIT License - see [LICENSE](LICENSE).
