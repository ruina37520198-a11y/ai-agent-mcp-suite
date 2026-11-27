---
name: use-project-brain
description: Query Project Brain before editing files, searching docs, or committing, and adjust project contracts or guard rules via .project-brain.json.
---

# Using Project Brain in Claude Code

1. Run `brain_edit_brief(paths=[...])` before editing source files.
2. Run `brain_search_docs(query="...", scope="active")` to exclude `docs/archive/`, `docs/logs/`, and stray drafts by default.
3. Run `brain_guard(staged_only=True)` before creating a git commit.
4. Adjust custom rules anytime with `project-brain config add-contract` or `project-brain config add-guard-rule`.
