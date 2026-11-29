---
name: use-project-brain
description: Query Project Brain before editing files, researching codebases with MCP-enabled subagents, searching docs, or committing, and adjust project contracts or guard rules via .project-brain.json.
---

# Using Project Brain in Claude Code

1. **Turn-1 primary entry points**: known files -> `brain_edit_brief(paths=[...], symbols=["Class.method"])`; known symbol/route -> `brain_code_graph(queries=[...], include_body=True, include_refs=True)`; literal/regex/error string -> `brain_search_code(query="..." or queries=[...], relative_path="...")`.
2. **Targeted follow-ups**: `brain_symbols_overview(path=...)`, `brain_find_symbol(name_paths=[...], include_body=True)`, `brain_find_references(name_path=..., definition_file=...)` (also catches `patch.object`/`monkeypatch.setattr`/`getattr` and 2-hop barrel re-exports), and `brain_issues(keywords=[...], status="open")`.
3. Run `brain_search_docs(query="...", scope="active")` to exclude `docs/archive/`, `docs/logs/`, and stray drafts by default.
4. When spawning subagents for codebase research, ensure the subagent has MCP access to `project-brain` (avoid MCP-less research sandboxes on large repos) so it queries Project Brain instead of full-scanning files.
5. Run `brain_guard(staged_only=True)` before creating a git commit.
6. Adjust custom rules anytime with `project-brain config add-contract` or `project-brain config add-guard-rule`.
