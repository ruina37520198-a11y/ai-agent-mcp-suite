---
name: use-project-brain
description: Query Project Brain MCP before editing files, searching docs, or committing, and adjust per-project contracts/guard rules cleanly via CLI or .project-brain.json.
---

# Using Project Brain

1. **Before modifying files**: call `brain_edit_brief(paths=[...])` (or `project-brain brief <paths...>`).
2. **Trace callers & cross-language API links**: call `brain_code_graph(query="...", kind="auto")`.
3. **Search docs without noise**: call `brain_search_docs(query="...", scope="active")`. Only use `scope="history"` when explicitly investigating old decisions.
4. **Before committing**: run `brain_guard(staged_only=True)` (or `project-brain guard --staged`).
5. **Working across multiple repositories**: pass `root="<active workspace path>"` to any `brain_*` MCP tool whenever working outside the server's default root.
6. **Customize rules effortlessly**:
   - `project-brain config add-contract --id my-rule --paths "src/auth/**" --notes "Never log tokens"`
   - `project-brain config add-guard-rule --id no-print --pattern "print\\(" --message "Use logger" --paths "src/**"`
   - Put personal machine-only overrides in gitignored `.project-brain.local.json`.
