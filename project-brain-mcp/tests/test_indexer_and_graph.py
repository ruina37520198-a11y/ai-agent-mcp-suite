"""Tests for multi-language indexing, .gitignore/dot-dir/symlink safety, CJK FTS5, and config-change rebuild."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from project_brain.briefing import get_edit_brief, query_code_graph, query_issues, search_docs  # noqa: E402
from project_brain.config import upsert_contract  # noqa: E402
from project_brain.indexer import build_or_update_index  # noqa: E402


class IndexerAndGraphTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self._seed_repo()

    def _put(self, rel: str, content: str) -> Path:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    def _seed_repo(self):
        self._put(".gitignore", "ignored_dir/\n*.log\n")
        self._put("AGENTS.md", "# Repo Rules\n\nUse strict type checks.\n")
        self._put("docs/auth.md", "# Auth Spec\n\n## Token Exchange\n\n授權交換必須經過集中驗簽。\n")
        self._put("docs/archive/old_auth.md", "# Old Auth\n\n授權交換舊草案，已淘汰。\n")
        self._put(".agents/skills/review/SKILL.md", "---\nname: review\ndescription: Review code\n---\n\nCheck edge cases.\n")
        self._put(".codex/scratch.md", "# Hidden Codex Draft\n\nLEAK_PROBE_TOKEN 授權交換實驗。\n")
        self._put(".hidden/note.md", "# Hidden Note\n\nLEAK_PROBE_TOKEN 授權交換。\n")
        self._put("ignored_dir/skip.py", "def should_ignore():\n    return 1\n")
        self._put("stray_note.md", "# Stray\n\nLEAK_PROBE_TOKEN unindexed active.\n")
        self._put(
            "docs/issues/ISSUES.md",
            "# Issue Tracker\n\n| ID | Summary | Status | Next | Area |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| ISSUE-101 | Login retry hang | open | Add timeout | Auth |\n"
            "| ISSUE-102 | Old CSS typo | closed | Done | Web |\n",
        )
        self._put("src/__init__.py", "")
        self._put(
            "src/auth.py",
            '"""Auth module."""\nROUTE = "/api/v1/login"\n\ndef verify_token(tok):\n    return bool(tok)\n',
        )
        self._put("web/app.ts", "export async function doLogin() {\n  return fetch('/api/v1/login');\n}\n")
        self._put("unity/PlayerMove.cs", "namespace Game {\n  public class PlayerMove {\n    public void Step() {}\n  }\n}\n")
        self._put("cmd/main.go", "package main\nfunc HealthCheck() {}\n")
        self._put("rust/lib.rs", "pub struct Engine {}\npub fn tick() {}\n")
        self._put("pyproject.toml", "[project]\nname = \"demo\"\n")
        self._put("tests/test_auth.py", "from src.auth import verify_token\n\ndef test_ok():\n    assert verify_token('x')\n")
        upsert_contract(
            self.root,
            rule_id="auth-spec",
            paths=["src/auth.py"],
            title="Auth Spec",
            docs=["docs/auth.md"],
            checks=["pytest tests/test_auth.py"],
        )

    def test_multi_language_graph_api_links_and_exclusions(self):
        with tempfile.TemporaryDirectory() as ext_dir:
            ext_md = Path(ext_dir) / "outside.md"
            ext_md.write_text("# Outside\n\nOUTSIDE_SYMLINK_PROBE\n", encoding="utf-8")
            sym_ok = False
            try:
                os.symlink(ext_md, self.root / "docs/outside_link.md")
                sym_ok = True
            except (OSError, NotImplementedError):
                pass

            s1 = build_or_update_index(self.root)
            self.assertGreater(s1["total_symbols"], 6)
            self.assertEqual(s1["total_issues"], 2)

            conn = sqlite3.connect(s1["db_path"])
            try:
                paths = {r[0] for r in conn.execute("SELECT path FROM files").fetchall()}
            finally:
                conn.close()

            self.assertNotIn("ignored_dir/skip.py", paths)
            self.assertNotIn(".codex/scratch.md", paths)
            self.assertNotIn(".hidden/note.md", paths)
            if sym_ok:
                self.assertNotIn("docs/outside_link.md", paths)

            g_api = query_code_graph(self.root, "/api/v1/login", kind="api")
            api_srcs = {r["src_file"] for r in g_api["api_links"]}
            self.assertEqual(api_srcs, {"src/auth.py", "web/app.ts"})

            g_cs = query_code_graph(self.root, "PlayerMove", kind="symbol")
            self.assertEqual(g_cs["symbols"][0]["qualname"], "Game.PlayerMove")
            g_go = query_code_graph(self.root, "HealthCheck", kind="symbol")
            self.assertEqual(g_go["symbols"][0]["qualname"], "main.HealthCheck")
            g_rs = query_code_graph(self.root, "tick", kind="symbol")
            self.assertEqual(g_rs["symbols"][0]["kind"], "rust_fn")

            brief = get_edit_brief(self.root, ["src/auth.py"])
            self.assertEqual([c["id"] for c in brief["matched_contracts"]], ["auth-spec"])
            self.assertIn("tests/test_auth.py [test_covers]", brief["code_impact"][0]["imported_by"])
            self.assertEqual([i["issue_id"] for i in brief["related_open_issues"]], ["ISSUE-101"])

    def test_tiered_cjk_search_and_config_change_rebuild(self):
        res_act = search_docs(self.root, "授權交換", scope="active")
        act_paths = [r["path"] for r in res_act["results"]]
        self.assertEqual(act_paths, ["docs/auth.md"])

        probe_act = search_docs(self.root, "LEAK_PROBE_TOKEN", scope="active")
        self.assertEqual(probe_act["count"], 0)
        probe_all = search_docs(self.root, "LEAK_PROBE_TOKEN", scope="all")
        self.assertEqual([r["path"] for r in probe_all["results"]], ["stray_note.md"])

        res_hist = search_docs(self.root, "授權交換", scope="history")
        self.assertEqual([r["path"] for r in res_hist["results"]], ["docs/archive/old_auth.md"])

        iss = query_issues(self.root, query="retry", status="open")
        self.assertEqual([i["issue_id"] for i in iss["issues"]], ["ISSUE-101"])

        # Updating active_tiers in config automatically triggers tier re-evaluation
        cfg_file = self.root / ".project-brain.json"
        cfg_data = json.loads(cfg_file.read_text(encoding="utf-8"))
        cfg_data.setdefault("docs", {})["active_globs"] = ["docs/**", "stray_note.md"]
        cfg_file.write_text(json.dumps(cfg_data), encoding="utf-8")

        probe_after = search_docs(self.root, "LEAK_PROBE_TOKEN", scope="active")
        self.assertEqual([r["path"] for r in probe_after["results"]], ["stray_note.md"])

    def test_fenced_headings_historical_demotion_and_budget_cutoff(self):
        self._put(
            "docs/fenced.md",
            "# Service Spec\n\n## Current Rule\n\nUse strict checks.\n\n```bash\n# NOT_A_HEADING_ONE\n## NOT_A_HEADING_TWO\necho ok\n```\n\n# 歷史契約（2026-10-14 以前）\n\nOLD_RULE_MARKER\n\n## Tail Section\n\n"
            + ("A" * 2400)
            + "\n",
        )
        self._put(
            "docs/second.md",
            "# Second Spec\n\n## Core Second\n\nSECOND_CONTRACT_CORE\n",
        )
        upsert_contract(
            self.root,
            rule_id="multi-doc-budget",
            paths=["src/auth.py"],
            title="Multi Doc",
            docs=["docs/fenced.md", "docs/second.md"],
        )
        build_or_update_index(self.root, force=True)

        # Fenced bash comments must not be split into sections
        brief_small = get_edit_brief(self.root, ["src/auth.py"], max_chars=1200)
        headings = [ex["heading"] for ex in brief_small["contract_excerpts"]]
        self.assertNotIn("NOT_A_HEADING_ONE", headings)
        self.assertNotIn("NOT_A_HEADING_TWO", headings)
        # Historical section must be omitted from active contract excerpts
        self.assertNotIn("歷史契約（2026-10-14 以前）", headings)
        self.assertGreaterEqual(brief_small["excerpts_summary"]["omitted_historical_sections"], 1)
        # Second contract doc must not be starved by a huge first doc
        sources = {ex["source"] for ex in brief_small["contract_excerpts"]}
        self.assertIn("docs/second.md", sources)
        # No header-only excerpt entries without body when include_body=True
        for ex in brief_small["contract_excerpts"]:
            self.assertIn("body", ex)

        # search_docs demotes historical sections inside active docs
        srch = search_docs(self.root, "OLD_RULE_MARKER", scope="active")
        self.assertEqual(srch["count"], 1)
        self.assertTrue(srch["results"][0]["is_historical"])

        # query_issues omits detail by default, includes it on include_detail=True or exact ID lookup
        iss_list = query_issues(self.root, status="open")
        self.assertNotIn("detail", iss_list["issues"][0])
        iss_exact = query_issues(self.root, query="ISSUE-101", status="open")
        self.assertIn("detail", iss_exact["issues"][0])
        iss_detail = query_issues(self.root, status="open", include_detail=True)
        self.assertIn("detail", iss_detail["issues"][0])


if __name__ == "__main__":
    unittest.main()
