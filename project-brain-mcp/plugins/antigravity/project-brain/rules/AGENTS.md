# Project Brain Plugin Rules

When working inside any repository configured with `.project-brain.json` (or when `project-brain` MCP tools are available):

1. **One-shot brief before editing or researching**: call `brain_edit_brief(paths=[...], symbols=[...])` before editing code or adding tests so you load matching active contracts, cross-language dependencies, covering tests, open issues, target symbol bodies, and ranked cross-file callers in a single call.
2. **Use batch & compact tools**:
   - Use `brain_symbols_overview(path=...)` first (compact outline by default; pass `include_signature=True` only when full signatures/docstrings are needed).
   - Use `brain_find_symbol(name_paths=[...], include_body=True)` to inspect multiple symbols in one call instead of looping single calls.
   - Use `brain_issues(keywords=[...], status="open")` to OR-match multiple topics in one call.
   - Use `brain_find_references(name_path=..., definition_file=...)` for caller-qualified references (also catches dynamic string refs such as `patch.object`, `monkeypatch.setattr`, and `getattr`).
3. **Active docs first**: prefer `brain_search_docs(query="...", scope="active")` over manually scanning archived logs or stale drafts; only use `scope="history"` when tracing old decisions.
4. **Subagents must inherit MCP**: in Antigravity, the built-in `research` subagent runs in a sandbox **without** local MCP servers (`project-brain` is unavailable to it). Whenever delegating codebase, contract, or impact research on a Project Brain repository, spawn an MCP-enabled subagent instead:
   - Use `invoke_subagent(TypeName="self", ...)`, `/swarm` workers, or `define_subagent(..., EnableMCPTools=True)` (with `EnableWriteTools=False` for read-only research) and tell it to start with `brain_edit_brief` / `brain_code_graph` / `brain_find_references` / `brain_search_docs`.
5. **Pre-commit guard**: run `brain_guard(staged_only=True)` before committing so secrets, personal paths, forbidden files, and custom regex rules are checked against actual staged blobs.
6. **Multi-repo support**: if the active workspace differs from the MCP server's default root, pass `root="<workspace path>"` on tool calls (uninitialized external repos automatically use `~/.cache/project-brain/repos/` without dirtying their `git status`).
7. **Small single-file heuristic**: for tiny, known single-file lookups (<50 lines), direct `read_file` is fine; for multi-file tracing, contract checks, or doc/issue searches, always use `project-brain`.
8. **Rule updates**: adjust project rules cleanly with `project-brain config` commands instead of rewriting large docs.
