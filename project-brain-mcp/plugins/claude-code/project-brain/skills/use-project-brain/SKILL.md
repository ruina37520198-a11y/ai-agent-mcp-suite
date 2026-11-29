---
name: use-project-brain
description: Query Project Brain before editing files, researching codebases with MCP-enabled subagents, searching docs, or committing, and adjust project contracts or guard rules via .project-brain.json.
---

# Using Project Brain in Claude Code

1. Run `brain_edit_brief(paths=[...], symbols=["Class.method"])` before editing or researching source files to load active contracts, impact, tests, symbol bodies, and ranked cross-file callers in one call.
2. Prefer batch & compact queries: `brain_symbols_overview(path=...)`, `brain_find_symbol(name_paths=[...], include_body=True)`, `brain_find_references(name_path=..., definition_file=...)` (also catches `patch.object`/`monkeypatch.setattr`/`getattr`), and `brain_issues(keywords=[...], status="open")`.
3. Run `brain_search_docs(query="...", scope="active")` to exclude `docs/archive/`, `docs/logs/`, and stray drafts by default.
4. When spawning subagents for codebase research, ensure the subagent has MCP access to `project-brain` (avoid MCP-less research sandboxes on large repos) so it queries Project Brain instead of full-scanning files.
5. Run `brain_guard(staged_only=True)` before creating a git commit.
6. Adjust custom rules anytime with `project-brain config add-contract` or `project-brain config add-guard-rule`.
