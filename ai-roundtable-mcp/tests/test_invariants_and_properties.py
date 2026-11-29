"""Deterministic property-based & invariant tests for ai-roundtable-mcp (stdlib only)."""
from __future__ import annotations

import io
import json
from pathlib import Path
import random
import tempfile
import unittest

from ai_roundtable import RoundtableError, core, mcp_server, storage


class RoundtableInvariantTests(unittest.TestCase):
    def test_property_mention_scoping_boundaries_metachars_and_emails(self) -> None:
        sessions = {
            "dev": {"name": "Dev", "platform": "Codex"},
            "dev_pro": {"name": "Dev_Pro", "platform": "Claude"},
            "c++_bot": {"name": "C++_Bot", "platform": "Hermes"},
            "qa [v2]": {"name": "QA [v2]", "platform": "Antigravity"},
            "ops.team": {"name": "Ops.Team", "platform": "Codex"},
            "主路由": {"name": "主路由", "platform": "Antigravity"},
            "主路由_備援": {"name": "主路由_備援", "platform": "Claude"},
        }
        cases = [
            ("Hello @Dev_Pro please check", False, ["Dev_Pro"]),
            ("Email user@Dev.com and test@ALL.com must not match", False, []),
            ("Check @Dev-extra and @Dev.ops (non-mentions)", False, []),
            ("Sentence-ending @Dev. and @Dev, and @Dev! and @主路由。", False, ["Dev", "主路由"]),
            ("Ping @C++_Bot and @QA [v2] now!", False, ["C++_Bot", "QA [v2]"]),
            ("Check @Ops.Team please", False, ["Ops.Team"]),
            ("找 @主路由_備援 幫忙，不要吵別人", False, ["主路由_備援"]),
            ("Backticks `@Dev_Pro` and `@C++_Bot`", False, ["Dev_Pro", "C++_Bot"]),
            ("Hey @ALL and @Dev_Pro", True, ["Dev_Pro"]),
        ]
        for text, exp_all, exp_targets in cases:
            has_all, got = core.extract_mentioned_targets(text, sessions)
            self.assertEqual(has_all, exp_all, f"has_all mismatch for {text!r}")
            self.assertEqual(sorted(got), sorted(exp_targets), f"targets mismatch for {text!r}")

        # Randomized property check: email forms NEVER trigger mention, exact mentions ALWAYS match
        rng = random.Random(20261129)
        names = [v["name"] for v in sessions.values()]
        for _ in range(60):
            chosen = rng.choice(names)
            # Email form must not trigger ASCII names
            if chosen.isascii() and " " not in chosen:
                _, got_email = core.extract_mentioned_targets(f"contact_user@{chosen}.example.com", sessions)
                self.assertEqual(got_email, [])
            # Standalone mention with random surrounding whitespace/punctuation must match chosen
            prefix = rng.choice(["", "hi ", "請幫忙 ", "`"])
            suffix = rng.choice(["", " ", ".", ",", "!", "。", "`"])
            _, got_ok = core.extract_mentioned_targets(f"{prefix}@{chosen}{suffix}", sessions)
            self.assertIn(chosen, got_ok)

    def test_property_main_router_authority_state_machine_150_steps(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            rp = storage.get_room_paths(base, "prop")
            storage.ensure_room(rp)
            core.register_session(rp, name="RouterA", platform="Antigravity", duty="router", is_router=True)
            core.register_session(rp, name="WorkerB", platform="Codex", duty="worker")
            core.register_session(rp, name="WorkerC", platform="Claude", duty="worker")

            rng = random.Random(1337)
            identities = [None, "RouterA", "WorkerB", "WorkerC"]
            for step in range(150):
                cur_router_obj = core.get_main_router(rp)
                cur_router = cur_router_obj["name"] if cur_router_obj else None
                identity = rng.choice(identities)
                is_cur_router = (
                    identity is not None and cur_router is not None and identity.lower() == cur_router.lower()
                )
                action = rng.choice(["reg_router_true", "reg_other", "groups_upsert", "standby_other", "speak_spoof"])

                if action == "reg_router_true":
                    target = rng.choice(["RouterA", "WorkerB", "WorkerC"])
                    resp = mcp_server.handle_message(
                        base,
                        "prop",
                        {
                            "jsonrpc": "2.0",
                            "id": step,
                            "method": "tools/call",
                            "params": {
                                "name": "roundtable_register",
                                "arguments": {"name": target, "platform": "Codex", "is_router": True},
                            },
                        },
                        bound_identity=identity,
                    )
                    if not is_cur_router:
                        self.assertTrue(resp["result"]["isError"], f"step={step} non-router escalated is_router")
                elif action == "reg_other" and identity is not None:
                    other = rng.choice([x for x in ("RouterA", "WorkerB", "WorkerC") if x != identity])
                    resp = mcp_server.handle_message(
                        base,
                        "prop",
                        {
                            "jsonrpc": "2.0",
                            "id": step,
                            "method": "tools/call",
                            "params": {
                                "name": "roundtable_register",
                                "arguments": {"name": other, "platform": "Codex", "duty": "hijacked"},
                            },
                        },
                        bound_identity=identity,
                    )
                    if not is_cur_router:
                        self.assertTrue(resp["result"]["isError"], f"step={step} non-router overwrote {other}")
                elif action == "groups_upsert":
                    resp = mcp_server.handle_message(
                        base,
                        "prop",
                        {
                            "jsonrpc": "2.0",
                            "id": step,
                            "method": "tools/call",
                            "params": {
                                "name": "roundtable_groups",
                                "arguments": {"action": "upsert", "name": "g1", "members": ["WorkerB"]},
                            },
                        },
                        bound_identity=identity,
                    )
                    if not is_cur_router:
                        self.assertTrue(resp["result"]["isError"], f"step={step} non-router modified group")
                elif action == "standby_other":
                    resp = mcp_server.handle_message(
                        base,
                        "prop",
                        {
                            "jsonrpc": "2.0",
                            "id": step,
                            "method": "tools/call",
                            "params": {
                                "name": "roundtable_standby",
                                "arguments": {"name": "WorkerC", "enabled": False},
                            },
                        },
                        bound_identity=identity,
                    )
                    if not is_cur_router and identity != "WorkerC":
                        self.assertTrue(resp["result"]["isError"], f"step={step} unauthorized standby toggle")
                elif action == "speak_spoof" and identity is not None:
                    other = "RouterA" if identity != "RouterA" else "WorkerB"
                    resp = mcp_server.handle_message(
                        base,
                        "prop",
                        {
                            "jsonrpc": "2.0",
                            "id": step,
                            "method": "tools/call",
                            "params": {
                                "name": "roundtable_speak",
                                "arguments": {"from": other, "to": "ALL", "message": "spoof"},
                            },
                        },
                        bound_identity=identity,
                    )
                    self.assertTrue(resp["result"]["isError"], f"step={step} bound sender spoofed {other}")

                # Global invariant after EVERY single operation: at most one Main Router!
                directory = core.load_directory(rp)
                routers = [k for k, v in directory.items() if v.get("is_router")]
                self.assertLessEqual(len(routers), 1, f"step={step} multiple routers: {routers}")

    def test_property_room_id_and_session_name_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            rooms_root = (base / "rooms").resolve()
            for bad_room in ["../escape", "../../etc", "a/b\\c", "", "   ", "...", ".", "..", "room\x00bad"]:
                try:
                    rp = storage.get_room_paths(base, bad_room)
                    resolved = rp.root.resolve()
                    self.assertTrue(resolved.is_relative_to(rooms_root) and resolved != rooms_root)
                except (RoundtableError, ValueError):
                    pass

            rp = storage.get_room_paths(base, "default")
            storage.ensure_room(rp)
            for hostile_name in ["../../pwned", "..\\..\\pwned", "a/b", "name\x00evil", "line\nbreak", ".", "..", "   "]:
                with self.assertRaises(RoundtableError):
                    core.register_session(rp, name=hostile_name, platform="Codex", duty="test")

    def test_property_mcp_utf8_multibyte_framing_roundtrip(self) -> None:
        rng = random.Random(888)
        glyphs = list("abcXYZ0123繁體中文日本語🚀🔥✅\n\t\"\\")
        for i in range(30):
            text = "".join(rng.choices(glyphs, k=rng.randint(10, 120)))
            msg = {"jsonrpc": "2.0", "id": i, "method": "ping", "params": {"text": text}}
            for mode in ("lsp", "ndjson"):
                buf = io.BytesIO()
                mcp_server._write_message(buf, msg, mode)
                raw = buf.getvalue()
                if mode == "lsp":
                    hdr, body = raw.split(b"\r\n\r\n", 1)
                    cl = int(hdr.decode("ascii").split(":", 1)[1].strip())
                    self.assertEqual(cl, len(body))
                got_msg, got_mode = mcp_server._read_next_message(io.BytesIO(raw))
                self.assertEqual(got_mode, mode)
                self.assertEqual(got_msg, msg)


if __name__ == "__main__":
    unittest.main()
