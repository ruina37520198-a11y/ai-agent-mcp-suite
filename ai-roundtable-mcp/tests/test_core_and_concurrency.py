from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ai_roundtable import LockTimeoutError, RoundtableError, core
from ai_roundtable.storage import file_lock, get_room_paths, list_rooms


class CoreRoutingAndConcurrencyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = Path(tempfile.mkdtemp(prefix="rt_core_test_"))
        self.paths = get_room_paths(self.tmpdir, "default")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_main_router_authority_and_relay_derivation(self) -> None:
        core.register_session(self.paths, name="Router_AGY", platform="Antigravity", duty="Main Router", is_router=True)
        core.register_session(self.paths, name="Backend_Claude", platform="Claude", duty="Backend work")
        core.register_session(self.paths, name="UI_Codex", platform="Codex", duty="UI work")

        # Sending to 'router' or unknown session routes to Main Router
        res1 = core.speak(self.paths, sender_name="Backend_Claude", to="router", message="Need routing help")
        self.assertTrue(res1["routed_to_main"])
        self.assertEqual(res1["record"]["to"], "Router_AGY")

        res2 = core.speak(self.paths, sender_name="Backend_Claude", to="NonExistentSession", message="Who owns audio?")
        self.assertTrue(res2["routed_to_main"])
        self.assertEqual(res2["record"]["to"], "Router_AGY")

        # Non-router cannot relay
        with self.assertRaises(RoundtableError):
            core.relay(
                self.paths,
                router_name="Backend_Claude",
                to="UI_Codex",
                original_from="Backend_Claude",
                original_seq=res1["record"]["seq"],
            )

        # Relay with original_seq MUST derive authoritative original_from & message, ignoring spoofed params
        rel = core.relay(
            self.paths,
            router_name="Router_AGY",
            to="UI_Codex",
            original_from="SpoofedUser",
            original_seq=res1["record"]["seq"],
            original_message="Spoofed body",
            note="Please inspect",
        )
        self.assertTrue(rel["source_verified"])
        self.assertEqual(rel["record"]["kind"], "relay")
        self.assertEqual(rel["record"]["original_from"], "Backend_Claude")
        self.assertIn("Need routing help", rel["record"]["message"])
        self.assertNotIn("Spoofed body", rel["record"]["message"])

        # Manual quote without original_seq is explicitly marked unverified
        manual = core.relay(
            self.paths,
            router_name="Router_AGY",
            to="UI_Codex",
            original_from="Backend_Claude",
            original_message="Manual summary",
        )
        self.assertFalse(manual["source_verified"])
        self.assertIn("[Unverified Manual Quote]", manual["record"]["message"])

        # Bound sender enforcement
        with self.assertRaises(RoundtableError):
            core.speak(self.paths, sender_name="UI_Codex", to="Router_AGY", message="Spoof", bound_sender="Backend_Claude")
        verified_sp = core.speak(self.paths, sender_name="Backend_Claude", to="Router_AGY", message="Legit", bound_sender="Backend_Claude")
        self.assertTrue(verified_sp["record"]["sender_verified"])

    def test_mention_scoping_and_direct_only(self) -> None:
        core.register_session(self.paths, name="Sender_AGY", platform="Antigravity")
        core.register_session(self.paths, name="Viewer 3D Codex", platform="Codex")
        core.register_session(self.paths, name="Perf_AGY", platform="Antigravity")
        core.register_session(self.paths, name="Unrelated_Claude", platform="Claude")

        res = core.speak(
            self.paths,
            sender_name="Sender_AGY",
            to="ALL",
            message="@Viewer 3D Codex and `@Perf_AGY` please review (contact test@ALL.com)",
        )
        self.assertTrue(res["mention_scoped"])
        self.assertEqual(set(res["effective_recipients"]), {"Viewer 3D Codex", "Perf_AGY"})

        self.assertEqual(core.check_inbox(self.paths, name="Viewer 3D Codex")["unread_count"], 1)
        self.assertEqual(core.check_inbox(self.paths, name="Perf_AGY")["unread_count"], 1)
        self.assertEqual(core.check_inbox(self.paths, name="Unrelated_Claude")["unread_count"], 0)

        core.speak(self.paths, sender_name="Sender_AGY", to="ALL", message="@ALL general notice")
        self.assertEqual(core.check_inbox(self.paths, name="Unrelated_Claude", direct_only=True, mark_read=False)["unread_count"], 0)
        self.assertEqual(core.check_inbox(self.paths, name="Unrelated_Claude", direct_only=False, mark_read=True)["unread_count"], 1)

    def test_room_isolation(self) -> None:
        room_a = get_room_paths(self.tmpdir, "project-a")
        room_b = get_room_paths(self.tmpdir, "project-b")
        core.register_session(room_a, name="WorkerA", platform="Claude")
        core.register_session(room_b, name="WorkerB", platform="Codex")
        self.assertIn("project-a", list_rooms(self.tmpdir))
        self.assertIn("project-b", list_rooms(self.tmpdir))
        self.assertIn("WorkerA", core.load_directory(room_a))
        self.assertNotIn("WorkerA", core.load_directory(room_b))

    def test_blocking_lock_raises_lock_timeout_error(self) -> None:
        lock_file = self.tmpdir / "contended.lock"
        src_dir = str(Path(__file__).resolve().parents[1] / "src")
        holder_code = (
            f"import sys, time\n"
            f"sys.path.insert(0, {src_dir!r})\n"
            f"from pathlib import Path\n"
            f"from ai_roundtable.storage import file_lock\n"
            f"p = Path(sys.argv[1])\n"
            f"with file_lock(p, blocking=True, timeout_sec=5.0):\n"
            f"    print('LOCKED', flush=True)\n"
            f"    time.sleep(1.2)\n"
        )
        with subprocess.Popen(
            [sys.executable, "-c", holder_code, str(lock_file)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ) as proc:
            try:
                assert proc.stdout is not None
                line = proc.stdout.readline().strip()
                self.assertEqual(line, "LOCKED")
                with self.assertRaises(LockTimeoutError):
                    with file_lock(lock_file, blocking=True, timeout_sec=0.15):
                        pass
                # Non-blocking returns False without raising
                with file_lock(lock_file, blocking=False) as got:
                    self.assertFalse(got)
            finally:
                proc.wait(timeout=10)

    def test_multiprocess_concurrent_writes(self) -> None:
        src_dir = str(Path(__file__).resolve().parents[1] / "src")
        worker = (
            f"import sys; sys.path.insert(0, {src_dir!r}); "
            "from ai_roundtable import core; from ai_roundtable.storage import get_room_paths; "
            "p = get_room_paths(sys.argv[1], 'stress'); idx = int(sys.argv[2]); "
            "[(core.set_cursor(p, f'A_{idx}', s), core.update_listener(p, f'A_{idx}', True, f's{s}')) for s in range(1, 21)]; "
            "core.append_message(p, {'kind':'speak','from':f'A_{idx}','from_platform':'Claude','to':'ALL','message':f'm{idx}'})"
        )
        procs = [
            subprocess.Popen(
                [sys.executable, "-c", worker, str(self.tmpdir), str(i)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for i in range(10)
        ]
        for p in procs:
            _, err = p.communicate(timeout=60)
            self.assertEqual(p.returncode, 0, msg=err)

        stress_paths = get_room_paths(self.tmpdir, "stress")
        cursors = json.loads(stress_paths.cursors_file.read_text(encoding="utf-8"))
        listeners = json.loads(stress_paths.listeners_file.read_text(encoding="utf-8"))
        msgs = core.read_messages(stress_paths)
        self.assertEqual(len(cursors), 10)
        self.assertTrue(all(cursors[f"A_{i}"] == 20 for i in range(10)))
        self.assertEqual(len(listeners), 10)
        self.assertEqual(sorted(int(m["seq"]) for m in msgs), list(range(1, 11)))
        self.assertEqual(list(stress_paths.state_dir.glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
