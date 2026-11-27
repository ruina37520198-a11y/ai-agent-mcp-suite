from __future__ import annotations

import base64
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib import request
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ai_roundtable import core, dashboard
from ai_roundtable.adapters import hermes, register_default_adapters
from ai_roundtable.storage import get_room_paths


class DashboardAndHermesTests(unittest.TestCase):
    def setUp(self) -> None:
        register_default_adapters()
        self.tmpdir = Path(tempfile.mkdtemp(prefix="rt_dash_test_"))
        self.paths = get_room_paths(self.tmpdir, "default")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_dashboard_security_csrf_csp_and_safe_downloads(self) -> None:
        core.register_session(self.paths, name="RouterA", platform="Antigravity", duty="Router", is_router=True)
        core.register_session(self.paths, name="Worker'B", platform="Claude", duty="Worker with quote")

        handler_cls = dashboard.make_handler(self.tmpdir, "default")
        csrf_token = handler_cls.CSRF_TOKEN
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            base = f"http://127.0.0.1:{port}"
            with request.urlopen(f"{base}/") as r:
                self.assertEqual(r.status, 200)
                self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
                csp = r.headers.get("Content-Security-Policy", "")
                self.assertIn("script-src 'nonce-", csp)
                self.assertIn("frame-ancestors 'none'", csp)
                html = r.read().decode("utf-8")
                self.assertIn(csrf_token, html)
                self.assertNotIn("onclick=", html)

            # POST without CSRF token -> 403
            req_no_csrf = request.Request(
                f"{base}/api/send",
                data=json.dumps({"room": "default", "to": "Worker'B", "text": "No token"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(HTTPError) as ctx:
                request.urlopen(req_no_csrf)
            self.assertEqual(ctx.exception.code, 403)

            # POST with cross-origin Origin header -> 403 even with valid token
            req_xorig = request.Request(
                f"{base}/api/send",
                data=json.dumps({"room": "default", "to": "Worker'B", "text": "Evil"}).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "X-Roundtable-Token": csrf_token,
                    "Origin": "http://evil.example.com",
                },
                method="POST",
            )
            with self.assertRaises(HTTPError) as ctx:
                request.urlopen(req_xorig)
            self.assertEqual(ctx.exception.code, 403)

            # POST with non-JSON Content-Type -> 415
            req_plain = request.Request(
                f"{base}/api/send",
                data=b'{"room":"default","to":"Worker\'B","text":"hi"}',
                headers={"Content-Type": "text/plain", "X-Roundtable-Token": csrf_token},
                method="POST",
            )
            with self.assertRaises(HTTPError) as ctx:
                request.urlopen(req_plain)
            self.assertEqual(ctx.exception.code, 415)

            # POST with non-object JSON root -> 400
            req_list = request.Request(
                f"{base}/api/send",
                data=b"[1, 2, 3]",
                headers={"Content-Type": "application/json", "X-Roundtable-Token": csrf_token},
                method="POST",
            )
            with self.assertRaises(HTTPError) as ctx:
                request.urlopen(req_list)
            self.assertEqual(ctx.exception.code, 400)

            # Valid POST with CSRF token & same-origin succeeds
            valid_headers = {
                "Content-Type": "application/json",
                "X-Roundtable-Token": csrf_token,
                "Origin": base,
            }
            req_ok = request.Request(
                f"{base}/api/send",
                data=json.dumps({"room": "default", "to": "Worker'B", "text": "Hello from User"}).encode("utf-8"),
                headers=valid_headers,
                method="POST",
            )
            with request.urlopen(req_ok) as r:
                sent = json.loads(r.read().decode("utf-8"))
                self.assertEqual(sent["record"]["kind"], "user")

            # Upload an HTML file and confirm download forces attachment + octet-stream + nosniff
            up_req = request.Request(
                f"{base}/api/upload",
                data=json.dumps({
                    "room": "default",
                    "name": "poc.html",
                    "data": base64.b64encode(b"<script>alert(1)</script>").decode("ascii"),
                }).encode("utf-8"),
                headers=valid_headers,
                method="POST",
            )
            with request.urlopen(up_req) as r:
                up = json.loads(r.read().decode("utf-8"))
            with request.urlopen(f"{base}{up['url']}") as dl:
                self.assertEqual(dl.headers.get("Content-Type"), "application/octet-stream")
                self.assertIn("attachment;", dl.headers.get("Content-Disposition", ""))
                self.assertEqual(dl.headers.get("X-Content-Type-Options"), "nosniff")

            # Non-localhost Host header rejected with 403
            req_bad = request.Request(f"{base}/api/state", headers={"Host": "evil.example.com"})
            with self.assertRaises(HTTPError) as ctx:
                request.urlopen(req_bad)
            self.assertEqual(ctx.exception.code, 403)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_hermes_adapter_lease_error_and_failed_receipt(self) -> None:
        fake_hermes = self.tmpdir / "hermes_home"
        prof_dir = fake_hermes / "profiles" / "gemini"
        prof_dir.mkdir(parents=True)
        db = prof_dir / "state.db"

        # Corrupt SQLite file -> inspect_turn_lease must report 'error', NOT 'idle'
        db.write_text("not a valid sqlite database", encoding="utf-8")
        core.register_session(
            self.paths,
            name="HermesWorker",
            platform="Hermes",
            session_id="local-sess-1",
            hermes_profile="gemini",
            hermes_auto_wake=True,
        )
        res = core.speak(self.paths, sender_name="SenderX", to="HermesWorker", message="Ping Hermes")
        self.assertIn("HermesWorker", res["adapter_notifications"])

        out_err = hermes.process_target_once(self.paths, "HermesWorker", hermes_home=fake_hermes, dry_run=True)
        self.assertEqual(out_err["status"], "lease_check_error")

        # Replace with valid SQLite DB with active lease -> defers with lease_active
        db.unlink()
        conn = sqlite3.connect(db)
        conn.execute("CREATE TABLE session_turn_leases (session_id TEXT, expires_at REAL)")
        conn.execute("INSERT INTO session_turn_leases VALUES (?, ?)", ("local-sess-1", time.time() + 120))
        conn.commit()
        conn.close()
        out_busy = hermes.process_target_once(self.paths, "HermesWorker", hermes_home=fake_hermes, dry_run=True)
        self.assertEqual(out_busy["status"], "lease_active")

        # Expire lease and simulate non-zero exit -> status='failed' + receipt persisted, queue remains empty (no blind retry)
        conn = sqlite3.connect(db)
        conn.execute("UPDATE session_turn_leases SET expires_at = ?", (time.time() - 10,))
        conn.commit()
        conn.close()

        fake_proc = mock.MagicMock(returncode=2, stderr="boom error")
        with mock.patch.object(hermes, "detect_hermes_exe", return_value="fake-hermes"), \
             mock.patch.object(hermes.subprocess, "run", return_value=fake_proc):
            out_fail = hermes.process_target_once(self.paths, "HermesWorker", hermes_home=fake_hermes, dry_run=False)
        self.assertEqual(out_fail["status"], "failed")
        self.assertEqual(out_fail["returncode"], 2)
        receipt = Path(out_fail["receipt_file"])
        self.assertTrue(receipt.is_file())
        receipt_data = json.loads(receipt.read_text(encoding="utf-8"))
        self.assertEqual(receipt_data["reason"], "nonzero_exit")
        self.assertEqual(len(receipt_data["claimed_batch"]), 1)
        # Queue is now empty (strict at-most-once, no automatic retry)
        self.assertEqual(hermes.process_target_once(self.paths, "HermesWorker", hermes_home=fake_hermes, dry_run=True)["status"], "empty")


if __name__ == "__main__":
    unittest.main()
