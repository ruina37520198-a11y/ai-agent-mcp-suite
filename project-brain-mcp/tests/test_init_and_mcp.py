"""Tests for init wizard, multi-client safe merging, MCP stdio framing, and plugin bundles."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from project_brain.briefing import get_coordination_status  # noqa: E402
from project_brain.init_wizard import detect_project_profile, init_project  # noqa: E402


class InitAndMcpTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_auto_detection_presets_and_safe_client_merging(self):
        # Unity detection
        u_dir = self.root / "unity_proj"
        (u_dir / "Assets").mkdir(parents=True)
        (u_dir / "ProjectSettings").mkdir(parents=True)
        self.assertEqual(detect_project_profile(u_dir)["recommended_preset"], "unity-csharp")

        # Python-web detection + pre-existing client configs must be preserved
        pw_dir = self.root / "web_proj"
        pw_dir.mkdir(parents=True)
        (pw_dir / "app.py").write_text("ROUTE = '/api/ping'\n", encoding="utf-8")
        (pw_dir / "main.ts").write_text("fetch('/api/ping');\n", encoding="utf-8")
        (pw_dir / ".mcp.json").write_text(json.dumps({"mcpServers": {"other": {"command": "other-bin"}}}), encoding="utf-8")
        (pw_dir / ".codex").mkdir()
        (pw_dir / ".codex/config.toml").write_text('[mcp_servers.existing]\ncommand = "foo"\n', encoding="utf-8")
        fake_agy = self.root / "agy_mcp.json"
        fake_agy.write_text(json.dumps({"mcpServers": {"unityMCP": {"command": "uv"}}}), encoding="utf-8")

        res = init_project(
            pw_dir,
            preset="auto",
            clients=["claude", "codex", "cursor", "agy"],
            write_agents_snippet=True,
            agy_config_path=fake_agy,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["preset"], "python-web")
        self.assertTrue((pw_dir / ".project-brain.json").is_file())
        self.assertIn(".project-brain/", (pw_dir / ".gitignore").read_text(encoding="utf-8"))
        self.assertIn("brain_edit_brief", (pw_dir / "AGENTS.md").read_text(encoding="utf-8"))

        claude_cfg = json.loads((pw_dir / ".mcp.json").read_text(encoding="utf-8"))
        self.assertIn("other", claude_cfg["mcpServers"])
        self.assertIn("project-brain", claude_cfg["mcpServers"])

        codex_toml = (pw_dir / ".codex/config.toml").read_text(encoding="utf-8")
        self.assertIn("[mcp_servers.existing]", codex_toml)
        self.assertIn("[mcp_servers.project-brain]", codex_toml)

        agy_cfg = json.loads(fake_agy.read_text(encoding="utf-8"))
        self.assertIn("unityMCP", agy_cfg["mcpServers"])
        self.assertIn("project-brain", agy_cfg["mcpServers"])

    def test_mcp_stdio_ndjson_and_content_length(self):
        (self.root / "docs").mkdir()
        (self.root / "docs/guide.md").write_text("# Guide\n\n## Caching\n\nUse WAL mode.\n", encoding="utf-8")
        init_project(self.root, preset="default")

        msgs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "brain_config_summary", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "brain_search_docs", "arguments": {"query": "WAL", "scope": "active"}}},
        ]
        nd_in = "".join(json.dumps(m) + "\n" for m in msgs).encode("utf-8")
        env = dict(os.environ)
        env["PYTHONPATH"] = str(SRC)
        res = subprocess.run(
            [sys.executable, "-B", "-m", "project_brain.mcp_server", "--root", str(self.root)],
            input=nd_in,
            env=env,
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(res.returncode, 0, res.stderr.decode("utf-8", errors="replace"))
        lines = [json.loads(ln) for ln in res.stdout.decode("utf-8").splitlines() if ln.strip()]
        self.assertEqual([ln["id"] for ln in lines], [1, 2, 3, 4])
        tool_names = {t["name"] for t in lines[1]["result"]["tools"]}
        self.assertIn("brain_config_summary", tool_names)
        summary = json.loads(lines[2]["result"]["content"][0]["text"])
        self.assertEqual(summary["preset"], "default")
        srch = json.loads(lines[3]["result"]["content"][0]["text"])
        self.assertEqual(srch["count"], 1)

        def lsp(obj: dict) -> bytes:
            b = json.dumps(obj).encode("utf-8")
            return f"Content-Length: {len(b)}\r\n\r\n".encode("ascii") + b

        res_lsp = subprocess.run(
            [sys.executable, "-B", "-m", "project_brain.mcp_server", "--root", str(self.root)],
            input=lsp(msgs[0]) + lsp({"jsonrpc": "2.0", "id": 9, "method": "ping"}),
            env=env,
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(res_lsp.returncode, 0)
        self.assertTrue(res_lsp.stdout.startswith(b"Content-Length: "))

    def test_optional_external_roster_and_plugin_manifests(self):
        roster = self.root / "roster.json"
        roster.write_text(
            json.dumps({
                "sessions": {
                    "WorkerA": {"name": "WorkerA", "platform": "Claude", "duty": "API", "standby_enabled": True},
                    "WorkerB": {"name": "WorkerB", "platform": "Codex", "duty": "Idle", "standby_enabled": False},
                }
            }),
            encoding="utf-8",
        )
        coord = get_coordination_status(self.root, roster_file_override=roster)
        self.assertTrue(coord["external_roster_found"])
        self.assertEqual(coord["external_active_count"], 1)
        self.assertEqual(coord["external_members"][0]["name"], "WorkerA")

        coord_quiet = get_coordination_status(self.root, roster_file_override=roster, include_external_members=False)
        self.assertEqual(coord_quiet["external_active_count"], 1)
        self.assertEqual(coord_quiet["external_members"], [])

        agy_plugin = json.loads((ROOT / "plugins/antigravity/project-brain/plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(agy_plugin["name"], "project-brain")
        claude_plugin = json.loads((ROOT / "plugins/claude-code/project-brain/.claude-plugin/plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(claude_plugin["name"], "project-brain")

    def test_mcp_per_call_root_switches_between_projects(self):
        proj_a = self.root / "proj_a"
        proj_b = self.root / "proj_b"
        (proj_a / "docs").mkdir(parents=True)
        (proj_b / "docs").mkdir(parents=True)
        (proj_a / "docs/alpha.md").write_text("# Alpha Doc\n\nALPHA_UNIQUE_KEYWORD\n", encoding="utf-8")
        (proj_b / "docs/beta.md").write_text("# Beta Doc\n\nBETA_UNIQUE_KEYWORD\n", encoding="utf-8")
        init_project(proj_a, preset="default")
        init_project(proj_b, preset="unity-csharp")

        missing_dir = self.root / "does_not_exist"
        msgs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                "name": "brain_config_summary", "arguments": {},
            }},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
                "name": "brain_config_summary", "arguments": {"root": str(proj_b)},
            }},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {
                "name": "brain_search_docs", "arguments": {"query": "BETA_UNIQUE_KEYWORD", "scope": "active", "root": str(proj_b)},
            }},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {
                "name": "brain_search_docs", "arguments": {"query": "BETA_UNIQUE_KEYWORD", "scope": "active"},
            }},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {
                "name": "brain_config_summary", "arguments": {"root": str(missing_dir)},
            }},
        ]
        nd_in = "".join(json.dumps(m) + "\n" for m in msgs).encode("utf-8")
        env = dict(os.environ)
        env["PYTHONPATH"] = str(SRC)
        res = subprocess.run(
            [sys.executable, "-B", "-m", "project_brain.mcp_server", "--root", str(proj_a)],
            input=nd_in,
            env=env,
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(res.returncode, 0, res.stderr.decode("utf-8", errors="replace"))
        lines = [json.loads(ln) for ln in res.stdout.decode("utf-8").splitlines() if ln.strip()]
        by_id = {ln["id"]: ln for ln in lines}
        self.assertEqual(set(by_id.keys()), {1, 2, 3, 4, 5, 6})

        sum_a = json.loads(by_id[2]["result"]["content"][0]["text"])
        sum_b = json.loads(by_id[3]["result"]["content"][0]["text"])
        self.assertEqual(sum_a["preset"], "default")
        self.assertEqual(sum_b["preset"], "unity-csharp")

        srch_b = json.loads(by_id[4]["result"]["content"][0]["text"])
        srch_a = json.loads(by_id[5]["result"]["content"][0]["text"])
        self.assertEqual([r["path"] for r in srch_b["results"]], ["docs/beta.md"])
        self.assertEqual(srch_a["count"], 0)
        self.assertTrue(by_id[6]["result"]["isError"])

    def test_mcp_compact_json_and_max_response_chars_budget(self):
        from project_brain.mcp_server import handle_message

        (self.root / "docs").mkdir()
        big_body = "\n".join(f"line_{i}: " + ("X" * 120) for i in range(40))
        (self.root / "docs/big.md").write_text(f"# Big Doc\n\n## BigSec\n\n{big_body}\n", encoding="utf-8")
        init_project(self.root, preset="default")

        resp = handle_message(
            self.root,
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "brain_search_docs",
                    "arguments": {"query": "line_1", "scope": "active", "max_response_chars": 450},
                },
            },
        )
        txt = resp["result"]["content"][0]["text"]
        self.assertNotIn("\n  \"", txt)  # compact JSON, not indent=2
        self.assertLessEqual(len(txt), 450)
        parsed = json.loads(txt)
        self.assertIn("_truncated", parsed)
        self.assertEqual(parsed["_truncated"]["reason"], "max_response_chars")

    def test_uninitialized_external_repo_uses_user_cache_without_dirtying_repo(self):
        from project_brain.config import resolve_db_path
        from project_brain.mcp_server import handle_message

        default_repo = self.root / "default_repo"
        ext_repo = self.root / "external_uninitialized"
        cache_dir = self.root / "custom_cache"
        custom_default_db = self.root / "explicit_default.db"
        (default_repo / "docs").mkdir(parents=True)
        (ext_repo / "src").mkdir(parents=True)
        (ext_repo / "README.md").write_text("# External Repo\n\nEXTERNAL_CACHE_MARKER\n", encoding="utf-8")
        (ext_repo / "src/worker.py").write_text(
            "def run_job(x):\n    return x + 1\n",
            encoding="utf-8",
        )
        init_project(default_repo, preset="default")

        old_cache_env = os.environ.get("PROJECT_BRAIN_CACHE_DIR")
        os.environ["PROJECT_BRAIN_CACHE_DIR"] = str(cache_dir)
        try:
            # 1) Uninitialized external repo resolves into user cache, NOT ext_repo/.project-brain
            ext_db = resolve_db_path(ext_repo)
            self.assertTrue(ext_db.is_relative_to(cache_dir.resolve()))
            self.assertFalse((ext_repo / ".project-brain").exists())

            # 2) Querying external repo via MCP root="..." succeeds and leaves ext_repo clean
            resp = handle_message(
                default_repo,
                {
                    "jsonrpc": "2.0",
                    "id": 8,
                    "method": "tools/call",
                    "params": {
                        "name": "brain_edit_brief",
                        "arguments": {
                            "paths": ["src/worker.py"],
                            "symbols": ["run_job"],
                            "root": str(ext_repo),
                        },
                    },
                },
                db_path=custom_default_db,
            )
            self.assertFalse(resp["result"]["isError"])
            brief = json.loads(resp["result"]["content"][0]["text"])
            self.assertEqual(brief["symbol_details"][0]["query"], "run_job")
            self.assertIn("return x + 1", brief["symbol_details"][0]["definitions"][0]["body"])
            self.assertFalse((ext_repo / ".project-brain").exists())
            self.assertTrue(ext_db.is_file())

            # 3) Echoing default_repo in root="..." preserves explicit default_db
            r_echo = handle_message(
                default_repo,
                {
                    "jsonrpc": "2.0",
                    "id": 9,
                    "method": "tools/call",
                    "params": {
                        "name": "brain_reindex",
                        "arguments": {"root": str(default_repo)},
                    },
                },
                db_path=custom_default_db,
            )
            self.assertFalse(r_echo["result"]["isError"])
            reidx = json.loads(r_echo["result"]["content"][0]["text"])
            self.assertEqual(Path(reidx["db_path"]).resolve(), custom_default_db.resolve())
        finally:
            if old_cache_env is None:
                os.environ.pop("PROJECT_BRAIN_CACHE_DIR", None)
            else:
                os.environ["PROJECT_BRAIN_CACHE_DIR"] = old_cache_env


if __name__ == "__main__":
    unittest.main()
