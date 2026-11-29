---
name: use-project-brain
description: Query Project Brain MCP before editing files, researching codebases with MCP-enabled subagents, searching active docs, or committing, and adjust per-project contracts/guard rules cleanly via CLI or .project-brain.json.
---

# Using Project Brain

## Core Workflow

1. **Turn-1 primary entry points (pick immediately)**:
   - Known files to edit/research: `brain_edit_brief(paths=[...], symbols=["Class.method"])` for contracts, dependencies, tests, issues, symbol bodies, and cross-file callers in ONE call.
   - Known symbol / class / route: `brain_code_graph(queries=[...], include_body=True, include_refs=True)` for definitions + bodies + callers in ONE call.
   - Non-symbol literal / regex / error string: `brain_search_code(query="..." or queries=[...], relative_path="...")` for symbol-annotated code search without shell grep.
2. **Targeted follow-up navigation**:
   - Large file outline: `brain_symbols_overview(path="...")` (compact outline by default; `truncated: true` if >80 symbols).
   - Exact batch symbol bodies: `brain_find_symbol(name_paths=["ClassA.m1", "ClassB.m2"], include_body=True)`.
   - Deep cross-file callers & dynamic mocks: `brain_find_references(name_path="Class.method", definition_file="...")` (includes `patch.object`, `monkeypatch.setattr`, `getattr`, and 2-hop barrel re-exports).
3. **Search docs & issues without noise**:
   - Docs: `brain_search_docs(query="...", scope="active")`. Only use `scope="history"` when explicitly investigating old decisions.
   - Issues: `brain_issues(keywords=["topicA", "topicB"], status="open")` to OR-match multiple keywords in one call.
4. **Subagent MCP Rule (Critical for Antigravity)**:
   - Antigravity's built-in `research` subagent does **not** receive local MCP servers (`project-brain` is unavailable inside it), causing heavy full-file scanning and high token usage.
   - When delegating codebase/contract/impact research on a Project Brain repo, use an MCP-enabled subagent instead:
     - `invoke_subagent(TypeName="self", ...)`, **or**
     - `define_subagent(Name="brain-researcher", EnableMCPTools=True, EnableWriteTools=False, ...)` and invoke it, **or**
     - `/swarm` workers (which inherit MCP tools).
   - Instruct the subagent to start with `brain_edit_brief(..., symbols=[...])` / `brain_code_graph` / `brain_find_references` / `brain_search_docs` instead of broad `read_file` loops.
5. **Before committing**:
   - Run `brain_guard(staged_only=True)` (or `project-brain guard --staged`).
6. **Working across multiple repositories**:
   - Pass `root="<active workspace path>"` to any `brain_*` MCP tool whenever working outside the server's default root.
7. **Customize rules effortlessly**:
   - `project-brain config add-contract --id my-rule --paths "src/auth/**" --notes "Never log tokens"`
   - `project-brain config add-guard-rule --id no-print --pattern "print\\(" --message "Use logger" --paths "src/**"`
   - Put personal machine-only overrides in gitignored `.project-brain.local.json`.
