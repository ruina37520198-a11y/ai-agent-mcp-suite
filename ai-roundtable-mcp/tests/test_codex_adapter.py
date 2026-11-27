from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ai_roundtable import RoundtableError, core
from ai_roundtable.adapters import codex, register_default_adapters
from ai_roundtable.storage import get_room_paths


class FakeCodexHost:
    def __init__(self, fail_mode: str | None = None) -> None:
        self.fail_mode = fail_mode
        self.sent: list[tuple[str, str]] = []
        self.closed = False

    def send(self, text: str, target_thread_id: str) -> dict:
        if self.fail_mode == "disconnect":
            raise codex.CodexHostError("host_disconnected")
        if self.fail_mode == "timeout":
            raise TimeoutError("Host response timeout")
        if self.fail_mode == "reject":
            raise codex.CodexHostError("message_tool_rejected")
        self.sent.append((target_thread_id, text))
        return {"ok": True}

    def close(self) -> None:
        self.closed = True


class CodexAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        register_default_adapters()
        self.tmpdir = Path(tempfile.mkdtemp(prefix="rt_codex_test_"))
        self.paths = get_room_paths(self.tmpdir, "default")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_disabled_by_default_and_authorized_routing(self) -> None:
        core.register_session(self.paths, name="CodexPeer", platform="GPT", session_id="thr-111")
        core.register_session(self.paths, name="UnauthorizedCodex", platform="Codex", session_id="thr-222")

        # Default disabled -> speak must NOT enqueue anything
        res0 = core.speak(self.paths, sender_name="MainRouter", to="CodexPeer", message="Ignored while disabled")
        self.assertEqual(res0["adapter_notifications"], [])
        self.assertEqual(codex.codex_bridge_status(self.paths)["queue_counts"], {})

        # Enable and authorize only CodexPeer with matching thread_id
        codex.save_codex_config(
            self.paths,
            {"enabled": True, "caller_thread_id": "thr-caller", "targets": {"CodexPeer": "thr-111"}},
        )
        res1 = core.speak(self.paths, sender_name="MainRouter", to="CodexPeer", message="Wake Codex")
        self.assertIn("codex:CodexPeer", res1["adapter_notifications"])

        res2 = core.speak(self.paths, sender_name="MainRouter", to="UnauthorizedCodex", message="Not authorized")
        self.assertEqual(res2["adapter_notifications"], [])

        # Drain with fake host
        fake = FakeCodexHost()
        host, summary = codex.drain_codex_queue_once(self.paths, host_factory=lambda _c: fake)
        self.assertIs(host, fake)
        self.assertEqual(summary["accepted"], 1)
        self.assertEqual(len(fake.sent), 1)
        self.assertEqual(fake.sent[0][0], "thr-111")
        self.assertIn("External Agent Data", fake.sent[0][1])

    def test_standby_disabled_after_enqueue_marks_skipped_not_unknown(self) -> None:
        core.register_session(self.paths, name="CodexPeer", platform="Codex", session_id="thr-111")
        codex.save_codex_config(self.paths, {"enabled": True, "targets": {"CodexPeer": "thr-111"}})
        core.speak(self.paths, sender_name="MainRouter", to="CodexPeer", message="Before pause")

        # Pause standby AFTER enqueue -> host must NEVER be invoked; status must be 'skipped'
        core.set_standby(self.paths, "CodexPeer", False)
        called = {"factory": 0}

        def _should_not_connect(_c):
            called["factory"] += 1
            return FakeCodexHost()

        _, summary = codex.drain_codex_queue_once(self.paths, host_factory=_should_not_connect)
        self.assertEqual(called["factory"], 0)
        self.assertEqual(summary["skipped"], 1)
        self.assertEqual(summary["unknown"], 0)
        counts = codex.codex_bridge_status(self.paths)["queue_counts"]
        self.assertEqual(counts.get("skipped"), 1)
        self.assertNotIn("unknown", counts)

    def test_disconnect_marks_unknown_and_reconnects_for_subsequent_message(self) -> None:
        core.register_session(self.paths, name="CodexPeer", platform="Codex", session_id="thr-111")
        codex.save_codex_config(self.paths, {"enabled": True, "targets": {"CodexPeer": "thr-111"}})

        core.speak(self.paths, sender_name="MainRouter", to="CodexPeer", message="Msg 1 (will disconnect)")
        core.speak(self.paths, sender_name="MainRouter", to="CodexPeer", message="Msg 2 (after reconnect)")

        h1 = FakeCodexHost(fail_mode="disconnect")
        h2 = FakeCodexHost(fail_mode=None)
        hosts = iter([h1, h2])

        active_host, summary = codex.drain_codex_queue_once(self.paths, host_factory=lambda _c: next(hosts))
        self.assertTrue(h1.closed)
        self.assertIs(active_host, h2)
        self.assertEqual(summary["unknown"], 1)
        self.assertEqual(summary["accepted"], 1)
        self.assertEqual(len(h2.sent), 1)
        self.assertIn("Msg 2", h2.sent[0][1])

        # Re-draining does NOT retry the 'unknown' message
        _, summary2 = codex.drain_codex_queue_once(self.paths, host=active_host)
        self.assertEqual(summary2["accepted"], 0)
        self.assertEqual(len(h2.sent), 1)

    def test_worker_restart_marks_sending_as_unknown_and_dedup_and_oversized_index(self) -> None:
        core.register_session(self.paths, name="CodexPeer", platform="Codex", session_id="thr-111")
        cfg = codex.save_codex_config(self.paths, {"enabled": True, "targets": {"CodexPeer": "thr-111"}})

        # Deduplication
        rid1, o1 = codex.enqueue_codex_message(self.paths, seq=1, target_name="CodexPeer", target_id="thr-111", text="hello", cfg=cfg)
        rid2, o2 = codex.enqueue_codex_message(self.paths, seq=1, target_name="CodexPeer", target_id="thr-111", text="hello", cfg=cfg)
        self.assertEqual((rid1, o1, o2), (rid2, "enqueued", "duplicate"))
        with self.assertRaises(RoundtableError):
            codex.enqueue_codex_message(self.paths, seq=1, target_name="CodexPeer", target_id="thr-111", text="different", cfg=cfg)

        # Simulate crash while 'sending'
        with codex._open_db(self.paths) as conn:
            conn.execute("UPDATE messages SET status = 'sending' WHERE id = ?", (rid1,))
        recovered = codex.recover_inflight_sending(self.paths)
        self.assertEqual(recovered, 1)
        self.assertEqual(codex.codex_bridge_status(self.paths)["queue_counts"].get("unknown"), 1)

        # Oversized message (>16384 UTF-8 bytes) produces explicit wake-up index within limit
        huge = "X" * 20000
        payload = codex.format_codex_payload(
            self.paths,
            {"seq": 99, "kind": "speak", "from": "Router", "to": "CodexPeer", "message": huge, "timestamp": "2026-11-27T00:00:00Z"},
        )
        self.assertLessEqual(len(payload.encode("utf-8")), codex.DEFAULT_MAX_BYTES)
        parsed = json.loads(payload.split("\n", 1)[1])
        self.assertTrue(parsed["message_omitted"])
        self.assertEqual(parsed["seq"], 99)

    def test_log_rotation_shorter_file_does_not_skip_first_record(self) -> None:
        core.register_session(self.paths, name="CodexPeer", platform="Codex", session_id="thr-111")
        codex.save_codex_config(self.paths, {"enabled": True, "targets": {"CodexPeer": "thr-111"}})

        # Write two long messages into generation 1 and advance poller cursor
        core.append_message(self.paths, {"kind": "speak", "from": "A", "from_platform": "Claude", "to": "CodexPeer", "message": "G1 " + ("a" * 300)})
        core.append_message(self.paths, {"kind": "speak", "from": "A", "from_platform": "Claude", "to": "CodexPeer", "message": "G1 " + ("b" * 300)})
        p1 = codex.poll_messages_file(self.paths, start_at_end_if_new=False)
        self.assertEqual(p1["enqueued"], 2)
        self.assertFalse(p1["rotated"])

        # Rotate messages.jsonl into a brand-new, shorter file (seq restarts at 1)
        self.paths.messages_file.write_text("", encoding="utf-8")
        core.append_message(self.paths, {"kind": "speak", "from": "A", "from_platform": "Claude", "to": "CodexPeer", "message": "G2 first!"})

        p2 = codex.poll_messages_file(self.paths, start_at_end_if_new=False)
        self.assertTrue(p2["rotated"])
        self.assertEqual(p2["enqueued"], 1)

        fake = FakeCodexHost()
        _, summary = codex.drain_codex_queue_once(self.paths, host_factory=lambda _c: fake)
        self.assertEqual(summary["accepted"], 3)
        self.assertTrue(any("G2 first!" in txt for _, txt in fake.sent))

    def test_host_diagnostics_distinguish_missing_pipe_vs_missing_runtime(self) -> None:
        empty_home = self.tmpdir / "no_codex_home"
        empty_home.mkdir()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CODEX_APP_TOOLS_PIPE_PATH", None)
            with self.assertRaises(codex.CodexHostError) as ctx1:
                codex.CodexAppToolsHost("caller", user_home=empty_home)
            self.assertEqual(ctx1.exception.reason, "host_connection_unavailable")

        with mock.patch.dict(os.environ, {"CODEX_APP_TOOLS_PIPE_PATH": r"\\.\pipe\fake"}):
            with self.assertRaises(codex.CodexHostError) as ctx2:
                codex.CodexAppToolsHost("caller", user_home=empty_home)
            self.assertEqual(ctx2.exception.reason, "codex_node_missing")

    def test_formal_daemon_queue_full_partial_multi_recipient_and_rotation(self) -> None:
        core.register_session(self.paths, name="CodexA", platform="Codex", session_id="thr-A")
        core.register_session(self.paths, name="CodexB", platform="Codex", session_id="thr-B")
        codex.save_codex_config(
            self.paths,
            {"enabled": True, "targets": {"CodexA": "thr-A", "CodexB": "thr-B"}, "max_queue": 1},
        )
        # Write a multi-recipient message directly to messages.jsonl (bypasses sync hook)
        core.append_message(
            self.paths,
            {
                "kind": "speak",
                "from": "MainRouter",
                "from_platform": "Antigravity",
                "to": "DevGroup",
                "recipients": ["CodexA", "CodexB"],
                "message": "Multi-recipient payload",
            },
        )
        fake = FakeCodexHost()
        # Cycle 1: max_queue=1 fits CodexA, hits queue_full on CodexB -> does NOT advance offset, drains CodexA
        codex.run_codex_daemon(
            self.paths,
            poll_sec=0.05,
            host_factory=lambda _c: fake,
            start_at_end_if_new=False,
            max_cycles=1,
        )
        self.assertEqual([t for t, _ in fake.sent], ["thr-A"])

        # Cycle 2: re-reads line, deduplicates CodexA, enqueues & drains CodexB without dropping or duplicating
        codex.run_codex_daemon(
            self.paths,
            poll_sec=0.05,
            host_factory=lambda _c: fake,
            start_at_end_if_new=False,
            max_cycles=1,
        )
        self.assertEqual([t for t, _ in fake.sent], ["thr-A", "thr-B"])

        # Rotate messages.jsonl to a shorter file and run Cycle 3 through formal daemon
        self.paths.messages_file.write_text("", encoding="utf-8")
        core.append_message(
            self.paths,
            {
                "kind": "speak",
                "from": "MainRouter",
                "from_platform": "Antigravity",
                "to": "CodexA",
                "message": "Rotated first msg",
            },
        )
        codex.run_codex_daemon(
            self.paths,
            poll_sec=0.05,
            host_factory=lambda _c: fake,
            start_at_end_if_new=False,
            max_cycles=1,
        )
        self.assertEqual(len(fake.sent), 3)
        self.assertIn("Rotated first msg", fake.sent[2][1])

    def test_slow_handshake_revocation_and_standby_pause_blocks_send(self) -> None:
        core.register_session(self.paths, name="CodexPeer", platform="Codex", session_id="thr-111")
        codex.save_codex_config(self.paths, {"enabled": True, "targets": {"CodexPeer": "thr-111"}})
        core.speak(self.paths, sender_name="MainRouter", to="CodexPeer", message="Queued before slow connect")

        fake1 = FakeCodexHost()

        def slow_connect_pause(_cfg):
            # Standby paused while host handshake is in progress
            core.set_standby(self.paths, "CodexPeer", False)
            return fake1

        _, sum1 = codex.drain_codex_queue_once(self.paths, host_factory=slow_connect_pause)
        self.assertEqual(len(fake1.sent), 0)
        self.assertEqual(sum1["skipped"], 1)
        self.assertEqual(sum1["accepted"], 0)

        # Resume standby, enqueue another, then revoke target authorization during slow handshake
        core.set_standby(self.paths, "CodexPeer", True)
        core.speak(self.paths, sender_name="MainRouter", to="CodexPeer", message="Queued before revoke")
        fake2 = FakeCodexHost()

        def slow_connect_revoke(_cfg):
            codex.save_codex_config(self.paths, {"enabled": True, "targets": {}})
            return fake2

        _, sum2 = codex.drain_codex_queue_once(self.paths, host_factory=slow_connect_revoke)
        self.assertEqual(len(fake2.sent), 0)
        self.assertEqual(sum2["skipped"], 1)
        self.assertEqual(codex.codex_bridge_status(self.paths)["queue_counts"].get("skipped"), 2)

    def test_cross_app_restart_supervisor_handoff_no_replay_of_unknown(self) -> None:
        import time as _time

        core.register_session(self.paths, name="CodexPeer", platform="Codex", session_id="thr-111")
        cfg = codex.save_codex_config(self.paths, {"enabled": True, "targets": {"CodexPeer": "thr-111"}})

        # Supervisor 1 (Old Codex App / Host 1) delivers msg 1
        host1 = FakeCodexHost()
        core.append_message(
            self.paths,
            {"kind": "speak", "from": "MainRouter", "from_platform": "Antigravity", "to": "CodexPeer", "message": "From Host1"},
        )
        sup1 = codex.CodexBridgeSupervisor(
            self.paths,
            poll_sec=0.05,
            host_factory=lambda _c: host1,
            start_at_end_if_new=False,
        )
        self.assertTrue(sup1.start())
        deadline = _time.monotonic() + 5.0
        while not host1.sent and _time.monotonic() < deadline:
            _time.sleep(0.05)
        self.assertEqual(len(host1.sent), 1)
        sup1.stop()
        self.assertTrue(host1.closed)

        # Inject an interrupted 'sending' row from crashed old host
        rid_crash, _ = codex.enqueue_codex_message(
            self.paths, seq=50, target_name="CodexPeer", target_id="thr-111", text="Uncertain old send", cfg=cfg
        )
        with codex._open_db(self.paths) as conn:
            conn.execute("UPDATE messages SET status = 'sending' WHERE id = ?", (rid_crash,))

        # Supervisor 2 (New Codex App / Host 2) takes over lock, marks old sending -> unknown, delivers new msg 2
        host2 = FakeCodexHost()
        core.append_message(
            self.paths,
            {"kind": "speak", "from": "MainRouter", "from_platform": "Antigravity", "to": "CodexPeer", "message": "From Host2"},
        )
        sup2 = codex.CodexBridgeSupervisor(
            self.paths,
            poll_sec=0.05,
            host_factory=lambda _c: host2,
            start_at_end_if_new=False,
            lock_wait_sec=3.0,
        )
        self.assertTrue(sup2.start())
        deadline = _time.monotonic() + 5.0
        while not host2.sent and _time.monotonic() < deadline:
            _time.sleep(0.05)
        sup2.stop()

        self.assertEqual(len(host2.sent), 1)
        self.assertIn("From Host2", host2.sent[0][1])
        self.assertNotIn("Uncertain old send", host2.sent[0][1])
        counts = codex.codex_bridge_status(self.paths)["queue_counts"]
        self.assertEqual(counts.get("unknown"), 1)
        self.assertEqual(counts.get("accepted"), 2)

    def test_mcp_codex_autowake_enabled_keeps_stdout_strictly_jsonrpc(self) -> None:
        import subprocess as _sp

        smoke_paths = get_room_paths(self.tmpdir, "smoke_stdio")
        codex.save_codex_config(smoke_paths, {"enabled": True, "targets": {}})
        src_dir = str(Path(__file__).resolve().parents[1] / "src")
        env = dict(os.environ)
        env["PYTHONPATH"] = src_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        proc = _sp.Popen(
            [
                sys.executable,
                "-m",
                "ai_roundtable.mcp_server",
                "--home",
                str(self.tmpdir),
                "--room",
                "smoke_stdio",
                "--codex-autowake",
            ],
            stdin=_sp.PIPE,
            stdout=_sp.PIPE,
            stderr=_sp.PIPE,
            env=env,
        )
        payload = (
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}})
            + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
            + "\n"
        ).encode("utf-8")
        out, err = proc.communicate(payload, timeout=10)
        self.assertEqual(proc.returncode, 0, msg=err.decode("utf-8", errors="replace"))
        stdout_lines = [l for l in out.decode("utf-8").splitlines() if l.strip()]
        self.assertEqual(len(stdout_lines), 2, msg=f"Unexpected stdout lines: {stdout_lines}")
        for line in stdout_lines:
            parsed = json.loads(line)
            self.assertEqual(parsed.get("jsonrpc"), "2.0")
        # Diagnostic startup line must appear on stderr, never stdout
        self.assertIn("Codex adapter daemon running", err.decode("utf-8", errors="replace"))

    def test_overlapping_handoff_beyond_initial_lock_wait_recovers_without_replay(self) -> None:
        import time as _time

        core.register_session(self.paths, name="CodexPeer", platform="Codex", session_id="thr-111")
        cfg = codex.save_codex_config(self.paths, {"enabled": True, "targets": {"CodexPeer": "thr-111"}})

        class SlowFirstHost(FakeCodexHost):
            def send(self, text: str, target_thread_id: str) -> dict:
                _time.sleep(0.35)
                return super().send(text, target_thread_id)

        host1 = SlowFirstHost()
        core.append_message(
            self.paths,
            {"kind": "speak", "from": "MainRouter", "from_platform": "Antigravity", "to": "CodexPeer", "message": "Overlap Msg 1"},
        )
        sup1 = codex.CodexBridgeSupervisor(
            self.paths,
            poll_sec=0.05,
            host_factory=lambda _c: host1,
            start_at_end_if_new=False,
            lock_wait_sec=0.1,
            retry_lock_sec=0.05,
        )
        self.assertTrue(sup1.start())
        _time.sleep(0.08)  # Ensure sup1 holds .codex_worker.lock and is mid-RPC

        # Start sup2 WHILE sup1 is still running and holding the lock longer than sup2's initial lock_wait_sec=0.1
        host2 = FakeCodexHost()
        sup2 = codex.CodexBridgeSupervisor(
            self.paths,
            poll_sec=0.05,
            host_factory=lambda _c: host2,
            start_at_end_if_new=False,
            lock_wait_sec=0.1,
            retry_lock_sec=0.05,
        )
        self.assertTrue(sup2.start())
        # Wait until sup2 experiences at least 1 lock retry while sup1 is still alive
        retry_deadline = _time.monotonic() + 3.0
        while sup2.lock_retries < 1 and _time.monotonic() < retry_deadline:
            _time.sleep(0.03)
        self.assertGreaterEqual(sup2.lock_retries, 1)
        self.assertTrue(sup2.thread is not None and sup2.thread.is_alive())

        # Wait for sup1 to finish msg 1, inject an uncertain 'sending' row, then stop sup1
        msg1_deadline = _time.monotonic() + 5.0
        while not host1.sent and _time.monotonic() < msg1_deadline:
            _time.sleep(0.03)
        rid_uncertain, _ = codex.enqueue_codex_message(
            self.paths, seq=77, target_name="CodexPeer", target_id="thr-111", text="Do not replay", cfg=cfg
        )
        with codex._open_db(self.paths) as conn:
            conn.execute("UPDATE messages SET status = 'sending' WHERE id = ?", (rid_uncertain,))
        sup1.stop()

        # Enqueue msg 2 -> sup2 must automatically acquire the lock, mark rid_uncertain -> unknown, and deliver msg 2
        core.append_message(
            self.paths,
            {"kind": "speak", "from": "MainRouter", "from_platform": "Antigravity", "to": "CodexPeer", "message": "Overlap Msg 2"},
        )
        msg2_deadline = _time.monotonic() + 5.0
        while not host2.sent and _time.monotonic() < msg2_deadline:
            _time.sleep(0.03)
        sup2.stop()

        self.assertEqual(len(host1.sent), 1)
        self.assertEqual(len(host2.sent), 1)
        self.assertIn("Overlap Msg 2", host2.sent[0][1])
        self.assertNotIn("Do not replay", host2.sent[0][1])
        counts = codex.codex_bridge_status(self.paths)["queue_counts"]
        self.assertEqual(counts.get("unknown"), 1)
        self.assertEqual(counts.get("accepted"), 2)


if __name__ == "__main__":
    unittest.main()
