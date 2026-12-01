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

    def test_property_tail_sync_readers_match_full_scan_with_utf8_and_huge_lines(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rp = storage.get_room_paths(Path(td), "default")
            storage.ensure_room(rp)
            # Mix normal UTF-8 CJK/emoji records, one >12 KB giant record, and corrupt trailing lines
            records = []
            with rp.messages_file.open("w", encoding="utf-8") as fh:
                for i in range(1, 65):
                    pad = ("繁體中文🚀" * 900) if i in (10, 50, 64) else ("測試訊息-" + str(i))
                    rec = {"seq": i, "from": "A", "to": "B", "message": pad, "recipients": ["B"]}
                    records.append(rec)
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                fh.write("{corrupt-trailing-line\n\n")

            full = core.read_messages(rp)
            self.assertEqual(full, records)
            self.assertEqual(core.read_last_seq(rp), 64)
            self.assertEqual(core.read_messages_after_seq(rp, 64), [])
            self.assertEqual(core.read_messages_after_seq(rp, 100), [])
            for after_seq in (0, 1, 9, 49, 60, 63):
                self.assertEqual(
                    core.read_messages_after_seq(rp, after_seq),
                    [r for r in full if r["seq"] > after_seq],
                )
            for lim in (1, 5, 20, 64, 100):
                self.assertEqual(core.read_tail_messages(rp, lim), full[-lim:])
            for want in (1, 10, 50, 64):
                self.assertEqual(core.find_message_by_seq(rp, want), records[want - 1])
            self.assertIsNone(core.find_message_by_seq(rp, 999))

            # Status count must exclude corrupt trailing line (exact 64, never 65)
            st = core.get_status(rp)
            self.assertEqual(st["message_count"], 64)
            self.assertEqual(st["last_seq"], 64)

            # Exact chunk-boundary file (>4096 bytes) with LF at exact offset (file_size - 4096) and no trailing newline
            rp2 = storage.get_room_paths(Path(td), "boundary")
            storage.ensure_room(rp2)
            rec_head = {"seq": 1, "from": "A", "to": "B", "message": "head-prefix"}
            rec_mid = {"seq": 20, "from": "A", "to": "B", "message": "x" * 2000}
            rec_last = {"seq": 40, "from": "A", "to": "B", "message": "last-no-nl"}
            head_b = (json.dumps(rec_head) + "\n").encode("utf-8")
            mid_b = (json.dumps(rec_mid) + "\n").encode("utf-8")
            last_b = json.dumps(rec_last).encode("utf-8")  # intentionally no trailing \n
            # Construct tail after the delimiter at exact offset (file_size - 4096) -> len(after_delim) == 4095
            pad_len = 4095 - len(mid_b) - len(last_b)
            rec_pad = {"seq": 19, "from": "A", "to": "B", "message": "p" * (pad_len - len(json.dumps({"seq": 19, "from": "A", "to": "B", "message": ""}) + "\n"))}
            pad_b = (json.dumps(rec_pad) + "\n").encode("utf-8")
            raw_bytes = head_b + pad_b + mid_b + last_b
            self.assertGreater(len(raw_bytes), 4096)
            self.assertEqual(raw_bytes[len(raw_bytes) - 4096 : len(raw_bytes) - 4095], b"\n")
            rp2.messages_file.write_bytes(raw_bytes)
            self.assertEqual(core.read_last_seq(rp2), 40)
            self.assertEqual(core.read_tail_messages(rp2, 1), [rec_last])
            self.assertEqual(core.read_messages_after_seq(rp2, 20), [rec_last])
            self.assertEqual(core.find_message_by_seq(rp2, 40), rec_last)

            # Lone CR separator parity between read_messages and get_status
            rp3 = storage.get_room_paths(Path(td), "cr_only")
            storage.ensure_room(rp3)
            r1 = {"seq": 1, "from": "A", "to": "B", "message": "one"}
            r2 = {"seq": 2, "from": "A", "to": "B", "message": "two"}
            rp3.messages_file.write_bytes((json.dumps(r1) + "\r" + json.dumps(r2)).encode("utf-8"))
            self.assertEqual(len(core.read_messages(rp3)), 2)
            st3 = core.get_status(rp3)
            self.assertEqual((st3["message_count"], st3["last_seq"]), (2, 2))

    def test_win32_is_pid_alive_exit_259_and_fresh_listener_verification(self) -> None:
        import os
        import subprocess
        import sys
        from unittest import mock
        from ai_roundtable.adapters import antigravity as agy

        self.assertTrue(core.is_pid_alive(os.getpid()))
        self.assertFalse(core.is_pid_alive(0))
        self.assertFalse(core.is_pid_alive(-5))
        if os.name == "nt":
            # Guard against 32-bit DWORD wrap-around (2**32 + current_pid must NOT wrap to current_pid)
            self.assertFalse(core.is_pid_alive((1 << 32) + os.getpid()))

        # Terminated child exiting with code 259 (Windows STILL_ACTIVE collision test)
        proc = subprocess.Popen([sys.executable, "-c", "import sys; sys.exit(259)"])
        try:
            proc.wait(timeout=10)
            self.assertFalse(core.is_pid_alive(proc.pid))
        finally:
            if proc.poll() is None:
                proc.kill()

        # Verify discover_ls_candidates performs fresh OS check (rejects untrusted/ambiguous PIDs, fails closed on native error)
        if os.name == "nt":
            with tempfile.TemporaryDirectory() as td:
                rp = storage.get_room_paths(Path(td), "default")
                trusted_exe = str((Path(td) / "language_server.exe").resolve())
                untrusted_exe = str((Path(td) / "evil.exe").resolve())
                Path(trusted_exe).write_bytes(b"")
                Path(untrusted_exe).write_bytes(b"")

                with mock.patch.dict(
                    os.environ,
                    {"ANTIGRAVITY_LS_ADDRESS": "localhost:11671", "ANTIGRAVITY_CSRF_TOKEN": "tok-1"},
                    clear=False,
                ), mock.patch.object(
                    agy, "is_trusted_ls_exe", side_effect=lambda p: str(p).lower().endswith("language_server.exe")
                ):
                    # 1) Single trusted PID -> accepted
                    with mock.patch.object(
                        agy,
                        "_detect_loopback_listeners_for_port_win32",
                        return_value=[(1001, trusted_exe, "127.0.0.1:11671")],
                    ):
                        exe, cands = agy.discover_ls_candidates(rp)
                        self.assertEqual(exe, trusted_exe)
                        self.assertEqual(cands, [("127.0.0.1:11671", "tok-1")])

                    # 2) Port reassigned to untrusted PID (or PID reused by untrusted exe) -> rejected immediately!
                    with mock.patch.object(
                        agy,
                        "_detect_loopback_listeners_for_port_win32",
                        return_value=[(1001, untrusted_exe, "127.0.0.1:11671")],
                    ):
                        self.assertEqual(agy.discover_ls_candidates(rp), (None, []))

                    # 3) Ambiguous multi-PID ownership on IPv4+IPv6 -> rejected immediately!
                    with mock.patch.object(
                        agy,
                        "_detect_loopback_listeners_for_port_win32",
                        return_value=[
                            (1001, trusted_exe, "127.0.0.1:11671"),
                            (2002, untrusted_exe, "[::1]:11671"),
                        ],
                    ):
                        self.assertEqual(agy.discover_ls_candidates(rp), (None, []))

                    # 4) Native lookup API failure -> fails closed (does NOT fall back to weaker trusted-only PS check)
                    with mock.patch.object(
                        agy,
                        "_detect_loopback_listeners_for_port_win32",
                        return_value=None,
                    ), mock.patch.object(
                        agy,
                        "detect_running_ls_processes",
                        side_effect=AssertionError("PowerShell fallback must not run when native lookup fails closed"),
                    ):
                        self.assertEqual(agy.discover_ls_candidates(rp), (None, []))

                    # 5) Token rotation is picked up immediately on next call (no stale cache)
                    os.environ["ANTIGRAVITY_CSRF_TOKEN"] = "tok-2"
                    with mock.patch.object(
                        agy,
                        "_detect_loopback_listeners_for_port_win32",
                        return_value=[(1001, trusted_exe, "127.0.0.1:11671")],
                    ):
                        _, cands2 = agy.discover_ls_candidates(rp)
                        self.assertEqual(cands2, [("127.0.0.1:11671", "tok-2")])

        # Verify flush_pending_pushes uses caller-supplied discover_fn for post-commit lookup & delivers cleanly
        with tempfile.TemporaryDirectory() as td:
            rp = storage.get_room_paths(Path(td), "default")
            storage.ensure_room(rp)
            conv_id = "11111111-2222-3333-4444-555555555555"
            core.register_session(rp, name="Target_AGY", platform="Antigravity", duty="test", session_id=conv_id)
            agy.save_agy_config(rp, {"enabled": True, "push_all_agy_targets": True})
            agy.enqueue_pending_push(
                rp,
                seq=1,
                target_name="Target_AGY",
                conversation_id=conv_id,
                title="Test",
                content="hello via discover_fn",
            )
            fake_exe = str((Path(td) / "language_server.exe").resolve())
            Path(fake_exe).write_bytes(b"")
            discover_calls = 0

            def _custom_discover(_paths):
                nonlocal discover_calls
                discover_calls += 1
                return fake_exe, [("127.0.0.1:11671", "custom-tok")]

            def _fake_runner(cmd, **kwargs):
                self.assertEqual(cmd[0], fake_exe)
                self.assertEqual(kwargs["env"]["ANTIGRAVITY_CSRF_TOKEN"], "custom-tok")
                receipt = {"response": {"sendMessage": {"recipientId": conv_id, "content": "hello via discover_fn"}}}
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(receipt), stderr="")

            with mock.patch.object(
                agy,
                "discover_ls_candidates",
                side_effect=AssertionError("Default discovery must not run when discover_fn is supplied"),
            ):
                res = agy.flush_pending_pushes(rp, runner=_fake_runner, discover_fn=_custom_discover)
            self.assertEqual(res["delivered"], 1)
            self.assertEqual(discover_calls, 2)

            # If post-commit discover_fn raises, item must cleanly requeue (NOT stay stuck in 'sending')
            agy.enqueue_pending_push(
                rp,
                seq=2,
                target_name="Target_AGY",
                conversation_id=conv_id,
                title="Test2",
                content="retryable",
            )
            calls_fail = 0

            def _flaky_discover(_paths):
                nonlocal calls_fail
                calls_fail += 1
                if calls_fail == 1:
                    return fake_exe, [("127.0.0.1:11671", "custom-tok")]
                raise RuntimeError("transient lookup failure")

            res_fail = agy.flush_pending_pushes(rp, runner=_fake_runner, discover_fn=_flaky_discover)
            self.assertEqual(res_fail["delivered"], 0)
            self.assertEqual(res_fail["remaining"], 1)
            with agy._open_queue_db(rp) as conn:
                rows_q = conn.execute("SELECT seq, status, error FROM agy_push_queue WHERE seq = 2").fetchall()
            self.assertEqual(rows_q, [(2, "queued", "discover_error:RuntimeError")])


if __name__ == "__main__":
    unittest.main()
