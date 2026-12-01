# Project Brain Plugin Rules

When working inside any repository configured with `.project-brain.json` (or when `project-brain` MCP tools are available):

1. **Turn-1 primary entry points (pick immediately without deliberating across 5 tools)**:
   - Known files to edit/research: call `brain_edit_brief(paths=[...], symbols=[...])` to load active contracts, cross-language dependencies, covering tests, open issues, target symbol bodies, and ranked cross-file callers in one call.
   - Known symbol / class / route: call `brain_code_graph(queries=[...], include_body=True, include_refs=True)` for definitions + source bodies + ranked cross-file callers in one call.
   - Non-symbol literal / regex / error string / config key: call `brain_search_code(query="..." or queries=[...], relative_path="...")` to get symbol-annotated hits (`Class.method`) without shell grep.
2. **Targeted follow-up tools (only when needed after Turn 1)**:
   - `brain_symbols_overview(path=...)` for compact large-file outlines (`include_signature=True` only when full signatures/docstrings are needed).
   - `brain_find_symbol(name_paths=[...], include_body=True)` for narrow batch symbol body slices.
   - `brain_find_references(name_path=..., definition_file=...)` for deep caller scans (includes dynamic string refs like `patch.object`/`monkeypatch.setattr`/`getattr` and 2-hop barrel re-exports).
   - `brain_issues(keywords=[...], status="open")` to OR-match multiple topics in one call.
3. **Active docs first**: prefer `brain_search_docs(query="...", scope="active")` over manually scanning archived logs or stale drafts; only use `scope="history"` when tracing old decisions.
4. **Subagents must inherit MCP**: in Antigravity, the built-in `research` subagent runs in a sandbox **without** local MCP servers (`project-brain` is unavailable to it). Whenever delegating codebase, contract, or impact research on a Project Brain repository, spawn an MCP-enabled subagent instead:
   - Use `invoke_subagent(TypeName="self", ...)`, `/swarm` workers, or `define_subagent(..., EnableMCPTools=True)` (with `EnableWriteTools=False` for read-only research) and tell it to start with `brain_edit_brief` / `brain_code_graph` / `brain_find_references` / `brain_search_docs`.
5. **Pre-commit guard**: run `brain_guard(staged_only=True)` before committing so secrets, personal paths, forbidden files, and custom regex rules are checked against actual staged blobs.
6. **Multi-repo support**: if the active workspace differs from the MCP server's default root, pass `root="<workspace path>"` on tool calls (uninitialized external repos automatically use `~/.cache/project-brain/repos/` without dirtying their `git status`).
7. **Small single-file heuristic**: for tiny, known single-file lookups (<50 lines), direct `read_file` is fine; for multi-file tracing, contract checks, or doc/issue searches, always use `project-brain`.
8. **Rule updates**: adjust project rules cleanly with `project-brain config` commands instead of rewriting large docs.
9. **Compaction & handover checkpoints**: when prompted by `[Project Brain Pre-Compaction Notice]` (or before `/compact` / switching sessions), call `brain_handoff(action="save", slot=..., goal=..., verified=..., in_progress=..., dead_ends=..., next_steps=..., constraints=..., files=...)`; the compaction hook restores it automatically after compaction, and new sessions can resume via `brain_handoff(action="load")`.
