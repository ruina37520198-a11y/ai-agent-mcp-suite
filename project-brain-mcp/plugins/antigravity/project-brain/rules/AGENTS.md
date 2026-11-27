# Project Brain Plugin Rules

When working inside any repository configured with `.project-brain.json` (or when `project-brain` MCP tools are available):

1. Call `brain_edit_brief(paths=[...])` before editing code or adding tests so you only load the active rules, cross-language dependencies, covering tests, and open issues relevant to those files.
2. Prefer `brain_search_docs(query="...", scope="active")` over manually scanning archived logs or stale drafts.
3. Run `brain_guard(staged_only=True)` before committing so secrets, personal paths, forbidden files, and custom regex rules are checked against actual staged blobs.
4. If the active workspace differs from the MCP server's default root, pass `root="<workspace path>"` on tool calls so Project Brain inspects that workspace's own `.project-brain.json` and docs.
5. Help the user adjust rules cleanly with `project-brain config` commands instead of rewriting large docs.
