from __future__ import annotations

import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ai_roundtable import RoundtableError, installer, mcp_server
from ai_roundtable.storage import get_room_paths


class McpAndInstallerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = Path(tempfile.mkdtemp(prefix="rt_mcp_test_"))
        self.rt_home = self.tmpdir / "rt_home"
        self.fake_user_home = self.tmpdir / "user_home"
        self.fake_user_home.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_mcp_protocol_tools_and_bound_identity(self) -> None:
        init_resp = mcp_server.handle_message(
            self.rt_home,
            "default",
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        )
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "ai-roundtable")

        list_resp = mcp_server.handle_message(
            self.rt_home,
            "default",
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        tool_names = {t["name"] for t in list_resp["result"]["tools"]}
        self.assertTrue({"roundtable_register", "roundtable_speak", "roundtable_relay", "roundtable_inbox", "roundtable_directory"}.issubset(tool_names))

        def call(tool: str, arguments: dict, bound: str | None = None, expect_err: bool = False) -> dict | str:
            resp = mcp_server.handle_message(
                self.rt_home,
                "default",
                {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": tool, "arguments": arguments}},
                bound_identity=bound,
            )
            if expect_err:
                self.assertTrue(resp["result"]["isError"], msg=resp)
                return resp["result"]["content"][0]["text"]
            self.assertFalse(resp["result"]["isError"], msg=resp)
            return json.loads(resp["result"]["content"][0]["text"])

        # Unbound MCP cannot claim Main Router, upsert groups, or pause other sessions
        call("roundtable_register", {"name": "MainRouter", "platform": "Antigravity", "is_router": True}, expect_err=True)

        # Operator bootstraps MainRouter via bound identity (or CLI/Dashboard)
        r1 = call("roundtable_register", {"name": "MainRouter", "platform": "Antigravity", "duty": "Coordinator", "is_router": True}, bound="MainRouter")
        self.assertTrue(r1["session"]["is_router"])
        self.assertTrue(r1["caller_verified"])
        call("roundtable_register", {"name": "Coder_Claude", "platform": "Claude", "duty": "Core code"}, bound="Coder_Claude")
        call("roundtable_register", {"name": "Trainer_Hermes", "platform": "Hermes", "duty": "Training", "hermes_profile": "gemini"}, bound="Trainer_Hermes")

        # Bound non-router cannot overwrite another session, hijack MainRouter, manage groups, or pause others
        call("roundtable_register", {"name": "Trainer_Hermes", "platform": "Claude"}, bound="Coder_Claude", expect_err=True)
        call("roundtable_register", {"name": "Coder_Claude", "platform": "Claude", "is_router": True}, bound="Coder_Claude", expect_err=True)
        call("roundtable_groups", {"action": "upsert", "name": "Hack", "members": ["Coder_Claude"]}, bound="Coder_Claude", expect_err=True)
        call("roundtable_groups", {"action": "upsert", "name": "Hack", "members": ["Coder_Claude"]}, expect_err=True)
        call("roundtable_standby", {"name": "Trainer_Hermes", "enabled": False}, bound="Coder_Claude", expect_err=True)
        call("roundtable_standby", {"name": "Trainer_Hermes", "enabled": False}, expect_err=True)

        d = call("roundtable_directory", {})
        self.assertEqual(d["main_router"], "MainRouter")
        self.assertEqual(d["count"], 3)

        # Bound MainRouter CAN manage groups and standby
        g = call("roundtable_groups", {"action": "upsert", "name": "DevTeam", "members": ["MainRouter", "Coder_Claude"]}, bound="MainRouter")
        self.assertEqual(g["group"]["name"], "DevTeam")

        # Bound identity rejects spoofed sender AND ignores caller-supplied spoofed platform
        call("roundtable_speak", {"sender": "MainRouter", "to": "Trainer_Hermes", "message": "Spoof"}, bound="Coder_Claude", expect_err=True)
        sp = call(
            "roundtable_speak",
            {"sender": "Coder_Claude", "sender_platform": "Codex", "to": "Trainer_Hermes", "message": "Status check?"},
            bound="Coder_Claude",
        )
        self.assertTrue(sp["ok"])
        self.assertTrue(sp["sender_verified"])
        # Authoritative platform from directory ('Claude') was NOT overwritten by spoofed 'Codex'
        hist = call("roundtable_history", {"limit": 5})
        self.assertEqual(hist["messages"][-1]["from_platform"], "Claude")

        ib = call("roundtable_inbox", {"name": "Trainer_Hermes"})
        self.assertEqual(ib["unread_count"], 1)

        # Authoritative relay by bound MainRouter reports router_verified=True; unbound reports router_verified=False
        rl = call("roundtable_relay", {"router": "MainRouter", "to": "Coder_Claude", "original_seq": sp["seq"], "note": "Relayed"}, bound="MainRouter")
        self.assertTrue(rl["source_verified"])
        self.assertTrue(rl["router_verified"])
        self.assertEqual(rl["original_from"], "Coder_Claude")

        rl_unb = call("roundtable_relay", {"router": "MainRouter", "to": "Coder_Claude", "original_seq": sp["seq"]})
        self.assertFalse(rl_unb["router_verified"])

        # Non-router relay rejected
        call("roundtable_relay", {"router": "Coder_Claude", "to": "Trainer_Hermes", "original_seq": sp["seq"]}, expect_err=True)

        # Self-standby works for bound session; MainRouter can pause others
        call("roundtable_standby", {"name": "Coder_Claude", "enabled": False}, bound="Coder_Claude")
        call("roundtable_standby", {"name": "Coder_Claude", "enabled": True}, bound="Coder_Claude")
        call("roundtable_standby", {"name": "Trainer_Hermes", "enabled": False}, bound="MainRouter")
        self.assertEqual(call("roundtable_directory", {})["count"], 2)
        self.assertEqual(call("roundtable_directory", {"include_paused": True})["count"], 3)

    def test_mcp_framing_ndjson_and_lsp(self) -> None:
        ndjson_in = io.BytesIO(b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
        msg, mode = mcp_server._read_next_message(ndjson_in)
        self.assertEqual(mode, "ndjson")
        self.assertEqual(msg["method"], "ping")

        body = b'{"jsonrpc":"2.0","id":2,"method":"ping"}'
        lsp_in = io.BytesIO(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body)
        msg2, mode2 = mcp_server._read_next_message(lsp_in)
        self.assertEqual(mode2, "lsp")
        self.assertEqual(msg2["id"], 2)

    def test_four_platform_install_preserves_existing_and_uninstalls_cleanly(self) -> None:
        (self.fake_user_home / ".gemini").mkdir()
        claude_json = self.fake_user_home / ".claude.json"
        claude_json.write_text(json.dumps({"mcpServers": {"keep-me": {"command": "echo"}}}), encoding="utf-8")
        codex_toml = self.fake_user_home / ".codex" / "config.toml"
        codex_toml.parent.mkdir(parents=True)
        codex_toml.write_text('[mcp_servers.other_tool]\ncommand = "other"\n', encoding="utf-8")

        hermes_home = installer.detect_hermes_home(user_home=self.fake_user_home)
        (hermes_home / "profiles" / "gemini").mkdir(parents=True)
        hermes_cfg = hermes_home / "config.yaml"
        hermes_cfg.write_text(
            "model: demo\nmcp_servers:\n  existing_srv:\n    command: keep\n    enabled: true\nvertex: false\n",
            encoding="utf-8",
        )

        paths = get_room_paths(self.rt_home, "default")
        has_tomllib = installer.tomllib is not None
        target_platforms = ["all"] if has_tomllib else ["antigravity", "claude", "hermes"]
        expected_keys = {"antigravity", "claude", "codex", "hermes"} if has_tomllib else {"antigravity", "claude", "hermes"}

        before_claude = claude_json.read_text(encoding="utf-8")
        before_codex = codex_toml.read_text(encoding="utf-8")
        installer.install_platforms(paths, platforms=target_platforms, dry_run=True, user_home=self.fake_user_home)
        self.assertEqual(claude_json.read_text(encoding="utf-8"), before_claude)

        rep = installer.install_platforms(paths, platforms=target_platforms, dry_run=False, user_home=self.fake_user_home)
        self.assertEqual(set(rep["installed"].keys()), expected_keys)

        c_data = json.loads(claude_json.read_text(encoding="utf-8"))
        self.assertIn("keep-me", c_data["mcpServers"])
        self.assertIn("ai-roundtable", c_data["mcpServers"])

        if has_tomllib:
            cx_text = codex_toml.read_text(encoding="utf-8")
            self.assertIn("[mcp_servers.other_tool]", cx_text)
            self.assertIn("[mcp_servers.ai_roundtable]", cx_text)
        else:
            with self.assertRaises(RoundtableError):
                installer.install_platforms(paths, platforms=["codex"], dry_run=False, user_home=self.fake_user_home)
            self.assertEqual(codex_toml.read_text(encoding="utf-8"), before_codex)

        h_text = hermes_cfg.read_text(encoding="utf-8")
        self.assertIn("existing_srv:", h_text)
        self.assertIn("ai-roundtable:", h_text)
        self.assertIn("vertex: false", h_text)
        self.assertTrue((hermes_home / "skills/roundtable/SKILL.md").is_file())
        self.assertTrue((hermes_home / "profiles/gemini/skills/roundtable/SKILL.md").is_file())

        installer.uninstall_platforms(platforms=target_platforms, dry_run=False, user_home=self.fake_user_home)
        self.assertFalse((self.fake_user_home / ".gemini/config/plugins/ai-roundtable").exists())
        c_after = json.loads(claude_json.read_text(encoding="utf-8"))
        self.assertIn("keep-me", c_after["mcpServers"])
        self.assertNotIn("ai-roundtable", c_after["mcpServers"])
        if has_tomllib:
            self.assertIn("[mcp_servers.other_tool]", codex_toml.read_text(encoding="utf-8"))
            self.assertNotIn("[mcp_servers.ai_roundtable]", codex_toml.read_text(encoding="utf-8"))
        h_after = hermes_cfg.read_text(encoding="utf-8")
        self.assertIn("existing_srv:", h_after)
        self.assertNotIn("ai-roundtable:", h_after)

    def test_installer_aborts_on_malformed_or_unowned_configs(self) -> None:
        paths = get_room_paths(self.rt_home, "default")

        # 1. Invalid JSON must NOT be overwritten
        bad_claude = self.fake_user_home / ".claude.json"
        bad_claude.write_text("{broken json", encoding="utf-8")
        with self.assertRaises(RoundtableError):
            installer.install_platforms(paths, platforms=["claude"], user_home=self.fake_user_home)
        self.assertEqual(bad_claude.read_text(encoding="utf-8"), "{broken json")

        # 2. Unowned ai-roundtable entry in JSON must NOT be overwritten or removed
        bad_claude.write_text(json.dumps({"mcpServers": {"ai-roundtable": {"command": "custom-other-tool"}}}), encoding="utf-8")
        with self.assertRaises(RoundtableError):
            installer.install_platforms(paths, platforms=["claude"], user_home=self.fake_user_home)
        un = installer.uninstall_platforms(platforms=["claude"], user_home=self.fake_user_home)
        self.assertEqual(un["uninstalled"]["claude"]["mcp"]["action"], "skipped_unowned")

        # 3. Invalid TOML must NOT be overwritten
        bad_codex = self.fake_user_home / ".codex" / "config.toml"
        bad_codex.parent.mkdir(parents=True)
        bad_codex.write_text("not = [valid toml\n", encoding="utf-8")
        with self.assertRaises(RoundtableError):
            installer.install_platforms(paths, platforms=["codex"], user_home=self.fake_user_home)
        self.assertEqual(bad_codex.read_text(encoding="utf-8"), "not = [valid toml\n")

        # 4. Inline flow YAML or tab indentation under mcp_servers must abort
        hermes_home = installer.detect_hermes_home(user_home=self.fake_user_home)
        hermes_home.mkdir(parents=True, exist_ok=True)
        bad_yaml = hermes_home / "config.yaml"
        bad_yaml.write_text("mcp_servers: {foo: {command: bar}}\n", encoding="utf-8")
        with self.assertRaises(RoundtableError):
            installer.install_platforms(paths, platforms=["hermes"], user_home=self.fake_user_home)
        self.assertEqual(bad_yaml.read_text(encoding="utf-8"), "mcp_servers: {foo: {command: bar}}\n")

        # 5. Missing tomllib (Python 3.10) must fail safely without touching valid config.toml
        valid_toml = '[mcp_servers.other_tool]\ncommand = "other"\n'
        bad_codex.write_text(valid_toml, encoding="utf-8")
        orig_tomllib = installer.tomllib
        try:
            installer.tomllib = None
            with self.assertRaises(RoundtableError):
                installer.install_platforms(paths, platforms=["codex"], user_home=self.fake_user_home)
            self.assertEqual(bad_codex.read_text(encoding="utf-8"), valid_toml)
        finally:
            installer.tomllib = orig_tomllib


if __name__ == "__main__":
    unittest.main()
