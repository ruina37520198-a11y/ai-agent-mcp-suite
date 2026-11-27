from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ai_roundtable import core
from ai_roundtable.adapters import antigravity, register_default_adapters
from ai_roundtable.storage import file_lock, get_room_paths


class AntigravityAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        register_default_adapters()
        self.tmpdir = Path(tempfile.mkdtemp(prefix="rt_agy_test_"))
        self.paths = get_room_paths(self.tmpdir, "default")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_exact_endpoint_pid_literal_ip_binding_and_no_token_spraying(self) -> None:
        # Strict loopback validation
        self.assertEqual(antigravity.parse_loopback_address("localhost:5411"), ("localhost", 5411))
        self.assertEqual(antigravity.parse_loopback_address("127.0.0.1:5411"), ("127.0.0.1", 5411))
        self.assertEqual(antigravity.parse_loopback_address("[::1]:5411"), ("::1", 5411))
        self.assertIsNone(antigravity.parse_loopback_address("evil.example.com:5411"))
        self.assertIsNone(antigravity.parse_loopback_address("http://localhost:5411"))

        # Strict conversation_id validation
        self.assertTrue(antigravity.is_valid_conversation_id("11111111-2222-4333-8444-555555555555"))
        self.assertFalse(antigravity.is_valid_conversation_id("--title=evil"))
        self.assertFalse(antigravity.is_valid_conversation_id("subagent:foo"))

        # Env token MUST bind ONLY to the exact requested port as literal IP (127.0.0.1:5411), NEVER spraying to port 5410!
        proc1 = {
            "pid": 1001,
            "exe": "trusted-ls.exe",
            "endpoints": [("127.0.0.1", 5410), ("127.0.0.1", 5411)],
            "csrf_token": "",
        }
        with mock.patch.dict(
            os.environ,
            {"ANTIGRAVITY_LS_ADDRESS": "localhost:5411", "ANTIGRAVITY_CSRF_TOKEN": "tok-1"},
            clear=False,
        ):
            exe, cands = antigravity.discover_ls_candidates(self.paths, procs_override=[proc1])
            self.assertEqual(exe, "trusted-ls.exe")
            self.assertEqual(cands, [("127.0.0.1:5411", "tok-1")])

        # Ambiguous multi-PID port collision across IPv4/IPv6 MUST be rejected (empty candidates)
        proc2 = {
            "pid": 2002,
            "exe": "trusted-ls-other.exe",
            "endpoints": [("::1", 5411)],
            "csrf_token": "",
        }
        with mock.patch.dict(
            os.environ,
            {"ANTIGRAVITY_LS_ADDRESS": "localhost:5411", "ANTIGRAVITY_CSRF_TOKEN": "tok-1"},
            clear=False,
        ):
            _, cands_ambig = antigravity.discover_ls_candidates(self.paths, procs_override=[proc1, proc2])
            self.assertEqual(cands_ambig, [])

        # Non-loopback or unowned port rejected completely
        with mock.patch.dict(
            os.environ,
            {"ANTIGRAVITY_LS_ADDRESS": "localhost:9999", "ANTIGRAVITY_CSRF_TOKEN": "tok-1"},
            clear=False,
        ):
            _, cands_unowned = antigravity.discover_ls_candidates(self.paths, procs_override=[proc1])
            self.assertEqual(cands_unowned, [])

        # Minimal subprocess env excludes unrelated parent secrets
        with mock.patch.dict(os.environ, {"UNRELATED_SECRET_API_KEY": "do-not-leak"}, clear=False):
            min_env = antigravity.build_minimal_ls_env("127.0.0.1:5411", "tok-1", "conv-12345678")
            self.assertNotIn("UNRELATED_SECRET_API_KEY", min_env)
            self.assertEqual(min_env["ANTIGRAVITY_LS_ADDRESS"], "127.0.0.1:5411")

        # Token & arbitrary binary path are NEVER persisted to antigravity_bridge.json
        antigravity.save_agy_config(
            self.paths,
            {"enabled": True, "csrf_token": "SECRET-TOKEN", "language_server_exe": "C:/evil/fake.exe"},
        )
        raw_cfg = antigravity.config_path(self.paths).read_text(encoding="utf-8")
        self.assertNotIn("SECRET-TOKEN", raw_cfg)
        self.assertNotIn("csrf_token", raw_cfg)
        self.assertNotIn("fake.exe", raw_cfg)

    def test_post_discovery_revocation_and_id_change_blocks_send(self) -> None:
        core.register_session(
            self.paths, name="MainRouter", platform="Antigravity", session_id="conv-router-111", is_router=True
        )
        core.register_session(
            self.paths, name="PeerAGY", platform="Antigravity", session_id="conv-peer-222"
        )
        antigravity.save_agy_config(self.paths, {"enabled": True, "push_all_agy_targets": True})
        called = {"n": 0}

        def never_call(cmd, **kwargs):
            called["n"] += 1
            return mock.MagicMock(returncode=0, stdout='{"ok": true}')

        # Case 1: Adapter disabled DURING slow endpoint discovery -> skipped without sending
        antigravity.enqueue_pending_push(
            self.paths, seq=1, target_name="PeerAGY", conversation_id="conv-peer-222", title="t1", content="m1"
        )

        def slow_discover_disable(_p):
            antigravity.save_agy_config(self.paths, {"enabled": False, "push_all_agy_targets": True})
            return "fake-ls.exe", [("127.0.0.1:5411", "tok")]

        res1 = antigravity.flush_pending_pushes(self.paths, runner=never_call, discover_fn=slow_discover_disable)
        self.assertEqual(called["n"], 0)
        self.assertEqual(res1["skipped"], 1)

        # Case 2: Target standby paused DURING slow endpoint discovery -> skipped without sending
        antigravity.save_agy_config(self.paths, {"enabled": True, "push_all_agy_targets": True})
        antigravity.enqueue_pending_push(
            self.paths, seq=2, target_name="PeerAGY", conversation_id="conv-peer-222", title="t2", content="m2"
        )

        def slow_discover_pause(_p):
            core.set_standby(self.paths, "PeerAGY", False)
            return "fake-ls.exe", [("127.0.0.1:5411", "tok")]

        res2 = antigravity.flush_pending_pushes(self.paths, runner=never_call, discover_fn=slow_discover_pause)
        self.assertEqual(called["n"], 0)
        self.assertEqual(res2["skipped"], 1)

        # Case 3: Target session_id rotated DURING slow endpoint discovery -> skipped without sending
        core.set_standby(self.paths, "PeerAGY", True)
        antigravity.enqueue_pending_push(
            self.paths, seq=3, target_name="PeerAGY", conversation_id="conv-peer-222", title="t3", content="m3"
        )

        def slow_discover_rebind(_p):
            core.register_session(self.paths, name="PeerAGY", platform="Antigravity", session_id="conv-peer-NEW999")
            return "fake-ls.exe", [("127.0.0.1:5411", "tok")]

        res3 = antigravity.flush_pending_pushes(self.paths, runner=never_call, discover_fn=slow_discover_rebind)
        self.assertEqual(called["n"], 0)
        self.assertEqual(res3["skipped"], 1)

        # Partial address update must NOT clobber enabled=False
        antigravity.save_agy_config(self.paths, {"enabled": False, "push_all_agy_targets": True})
        antigravity._record_verified_address(self.paths, "127.0.0.1:5411")
        self.assertFalse(antigravity.load_agy_config(self.paths)["enabled"])

    def test_strict_structured_receipt_evaluation_and_timeout_unknown(self) -> None:
        # Pure receipt evaluation checks
        self.assertEqual(antigravity.evaluate_ls_response(0, "")[0], "unknown")
        self.assertEqual(antigravity.evaluate_ls_response(0, "ok")[0], "unknown")
        self.assertEqual(antigravity.evaluate_ls_response(0, "{}")[0], "unknown")
        # Generic id/conversationId/cascadeId echo alone MUST NOT confirm delivery
        self.assertEqual(antigravity.evaluate_ls_response(0, '{"id": "conv-1"}')[0], "unknown")
        self.assertEqual(antigravity.evaluate_ls_response(0, '{"conversationId": "conv-1"}')[0], "unknown")
        self.assertEqual(antigravity.evaluate_ls_response(0, '{"conversation_id": "conv-1"}')[0], "unknown")
        self.assertEqual(antigravity.evaluate_ls_response(0, '{"cascadeId": "conv-1"}')[0], "unknown")
        self.assertEqual(antigravity.evaluate_ls_response(0, '{"error": "bad"}')[0], "rejected")
        self.assertEqual(antigravity.evaluate_ls_response(0, '{"response": {"error": "bad"}}')[0], "rejected")
        self.assertEqual(antigravity.evaluate_ls_response(0, '{"ok": false}')[0], "rejected")
        self.assertEqual(antigravity.evaluate_ls_response(1, '{"ok": true}')[0], "rejected")
        self.assertEqual(antigravity.evaluate_ls_response(0, '{"ok": true}')[0], "delivered")
        self.assertEqual(antigravity.evaluate_ls_response(0, '{"status": "sent"}')[0], "delivered")
        self.assertEqual(antigravity.evaluate_ls_response(0, '{"messageId": "m-1"}')[0], "delivered")
        # Real observed language_server `agentapi send-message` receipt format with correlation checks
        real_receipt = json.dumps(
            {"response": {"sendMessage": {"recipientId": "conv-router-111", "content": "hello\nworld"}}}
        )
        self.assertEqual(
            antigravity.evaluate_ls_response(
                0, real_receipt, expected_recipient_id="conv-router-111", expected_content="hello\nworld"
            ),
            ("delivered", "ok_send_message_receipt"),
        )
        self.assertEqual(
            antigravity.evaluate_ls_response(
                0, real_receipt, expected_recipient_id="conv-other-999", expected_content="hello\nworld"
            ),
            ("unknown", "ls_receipt_recipient_mismatch"),
        )
        self.assertEqual(
            antigravity.evaluate_ls_response(
                0, real_receipt, expected_recipient_id="conv-router-111", expected_content="different"
            ),
            ("unknown", "ls_receipt_content_mismatch"),
        )

        core.register_session(
            self.paths, name="MainRouter", platform="Antigravity", session_id="conv-router-111", is_router=True
        )
        antigravity.save_agy_config(self.paths, {"enabled": True, "push_all_agy_targets": True})

        # Legacy pending_ag_push.json untouched
        legacy_file = self.paths.state_dir / "pending_ag_push.json"
        legacy_file.write_text('[{"seq": 999, "prompt": "legacy"}]', encoding="utf-8")

        # Unconfirmed empty stdout on port 1 MUST stop immediately (never try port 2) and mark unknown
        antigravity.enqueue_pending_push(
            self.paths, seq=10, target_name="MainRouter", conversation_id="conv-router-111", title="t", content="-leading"
        )
        attempts: list[list[str]] = []

        def empty_stdout_runner(cmd, **kwargs):
            attempts.append(cmd)
            return mock.MagicMock(returncode=0, stdout="")

        two_ports = ("fake-ls.exe", [("127.0.0.1:5411", "tok"), ("127.0.0.1:5412", "tok")])
        res = antigravity.flush_pending_pushes(self.paths, runner=empty_stdout_runner, candidates_override=two_ports)
        self.assertEqual(len(attempts), 1)
        self.assertFalse(attempts[0][5].startswith("-"))
        self.assertEqual(res["unknown"], 1)
        self.assertEqual(res["delivered"], 0)

        # Timeout on port 1 MUST stop immediately and mark unknown
        antigravity.enqueue_pending_push(
            self.paths, seq=11, target_name="MainRouter", conversation_id="conv-router-111", title="t", content="hello"
        )
        timeout_calls = {"n": 0}

        def timeout_runner(cmd, **kwargs):
            timeout_calls["n"] += 1
            raise subprocess.TimeoutExpired(cmd, 10)

        res_to = antigravity.flush_pending_pushes(self.paths, runner=timeout_runner, candidates_override=two_ports)
        self.assertEqual(timeout_calls["n"], 1)
        self.assertEqual(res_to["unknown"], 1)
        self.assertEqual(legacy_file.read_text(encoding="utf-8"), '[{"seq": 999, "prompt": "legacy"}]')

    def test_shared_lock_cancellation_and_supervisor_eof_recovery(self) -> None:
        core.register_session(
            self.paths, name="MainRouter", platform="Antigravity", session_id="conv-router-111", is_router=True
        )
        antigravity.save_agy_config(self.paths, {"enabled": True, "push_all_agy_targets": True})

        antigravity.enqueue_pending_push(
            self.paths, seq=20, target_name="MainRouter", conversation_id="conv-router-111", title="t", content="m20"
        )
        lock_file = self.paths.state_dir / ".agy_push_worker.lock"
        with file_lock(lock_file, blocking=True, timeout_sec=2.0):
            busy_res = antigravity.flush_pending_pushes(
                self.paths,
                runner=lambda cmd, **kw: mock.MagicMock(returncode=0, stdout='{"ok": true}'),
                candidates_override=("fake-ls.exe", [("127.0.0.1:5411", "tok")]),
                lock_wait_sec=0.05,
            )
            self.assertTrue(busy_res["lock_busy"])

        antigravity.enqueue_pending_push(
            self.paths, seq=21, target_name="MainRouter", conversation_id="conv-router-111", title="t", content="m21"
        )
        stop_ev = threading.Event()
        sent_contents: list[str] = []

        def cancel_after_first(cmd, **kwargs):
            sent_contents.append(cmd[5])
            stop_ev.set()
            return mock.MagicMock(returncode=0, stdout='{"ok": true}')

        res_c = antigravity.flush_pending_pushes(
            self.paths,
            runner=cancel_after_first,
            candidates_override=("fake-ls.exe", [("127.0.0.1:5411", "tok")]),
            stop_event=stop_ev,
        )
        self.assertEqual(res_c["delivered"], 1)
        self.assertEqual(res_c["remaining"], 1)

        did_crash, _ = antigravity.enqueue_pending_push(
            self.paths, seq=22, target_name="MainRouter", conversation_id="conv-router-111", title="t", content="crashed"
        )
        with antigravity._open_queue_db(self.paths) as conn:
            conn.execute("UPDATE agy_push_queue SET status = 'sending' WHERE id = ?", (did_crash,))

        sup_sent: list[str] = []
        sup = antigravity.AntigravityPushSupervisor(
            self.paths,
            poll_sec=0.05,
            runner=lambda cmd, **kw: (sup_sent.append(cmd[5]), mock.MagicMock(returncode=0, stdout='{"ok": true}'))[1],
            candidates_override=("fake-ls.exe", [("127.0.0.1:5411", "tok")]),
        )
        self.assertTrue(sup.start())
        deadline = time.monotonic() + 3.0
        while not sup_sent and time.monotonic() < deadline:
            time.sleep(0.03)
        sup.stop()

        self.assertEqual(sup_sent, ["m21"])
        counts = antigravity.agy_bridge_status(self.paths)["queue_counts"]
        self.assertEqual(counts.get("unknown"), 1)
        self.assertEqual(counts.get("delivered"), 2)
        with file_lock(lock_file, blocking=False, raise_on_timeout=False) as got:
            self.assertTrue(got)

    def test_mcp_stdout_stays_strictly_jsonrpc_and_clean_eof_shutdown(self) -> None:
        smoke = get_room_paths(self.tmpdir, "smoke_agy")
        core.register_session(smoke, name="MainRouter", platform="Antigravity", session_id="conv-12345678", is_router=True)
        antigravity.save_agy_config(smoke, {"enabled": True})

        src_dir = str(Path(__file__).resolve().parents[1] / "src")
        env = dict(os.environ)
        env["PYTHONPATH"] = src_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        proc = subprocess.Popen(
            [sys.executable, "-m", "ai_roundtable.mcp_server", "--home", str(self.tmpdir), "--room", "smoke_agy"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        payload = (
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}})
            + "\n"
            + json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "roundtable_speak",
                        "arguments": {"sender": "PeerClaude", "to": "MainRouter", "message": "Test push"},
                    },
                }
            )
            + "\n"
        ).encode("utf-8")
        out, err = proc.communicate(payload, timeout=15)
        self.assertEqual(proc.returncode, 0, msg=err.decode("utf-8", errors="replace"))
        lines = [l for l in out.decode("utf-8").splitlines() if l.strip()]
        self.assertEqual(len(lines), 2, msg=f"Unexpected stdout lines: {lines}")
        for l in lines:
            self.assertEqual(json.loads(l)["jsonrpc"], "2.0")
        lock_file = smoke.state_dir / ".agy_push_worker.lock"
        with file_lock(lock_file, blocking=False, raise_on_timeout=False) as got:
            self.assertTrue(got)

    def test_agy_daemon_standby_handoff_and_delivery(self) -> None:
        core.register_session(
            self.paths, name="MainRouter", platform="Antigravity", session_id="conv-router-111", is_router=True
        )
        antigravity.save_agy_config(self.paths, {"enabled": True, "push_all_agy_targets": True})
        antigravity.enqueue_pending_push(
            self.paths, seq=30, target_name="MainRouter", conversation_id="conv-router-111", title="t", content="daemon-msg"
        )
        lock_file = self.paths.state_dir / ".agy_push_worker.lock"
        delivered: list[str] = []
        stop_ev = threading.Event()

        def fake_runner(cmd, **kwargs):
            delivered.append(cmd[5])
            stop_ev.set()
            return mock.MagicMock(
                returncode=0,
                stdout=json.dumps({"response": {"sendMessage": {"recipientId": "conv-router-111", "content": cmd[5]}}}),
            )

        with file_lock(lock_file, blocking=True, timeout_sec=2.0):
            t = threading.Thread(
                target=antigravity.run_agy_daemon,
                args=(self.paths,),
                kwargs={
                    "poll_sec": 0.05,
                    "stop_event": stop_ev,
                    "runner": fake_runner,
                    "candidates_override": ("fake-ls.exe", [("127.0.0.1:5411", "tok")]),
                },
                daemon=True,
            )
            t.start()
            time.sleep(0.15)
            # While lock is held, daemon MUST wait without delivering
            self.assertEqual(delivered, [])
        # Once lock is released, daemon takes over and delivers cleanly
        t.join(timeout=3.0)
        self.assertFalse(t.is_alive())
        self.assertEqual(delivered, ["daemon-msg"])
        counts = antigravity.agy_bridge_status(self.paths)["queue_counts"]
        self.assertEqual(counts.get("delivered"), 1)


if __name__ == "__main__":
    unittest.main()
