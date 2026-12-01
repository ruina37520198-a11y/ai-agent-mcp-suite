"""Local-only (127.0.0.1) Web Dashboard for AI Roundtable MCP with CSRF, Origin, CSP, and safe downloads."""

from __future__ import annotations

import argparse
import base64
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import time
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse
import uuid
import webbrowser

from ai_roundtable import RoundtableError, core
from ai_roundtable.adapters import register_default_adapters
from ai_roundtable.storage import (
    DEFAULT_ROOM,
    RoomPaths,
    ensure_room,
    get_room_paths,
    list_rooms,
    load_json,
    resolve_home,
    sanitize_filename,
)

STATIC_HTML = Path(__file__).resolve().parent / "static" / "index.html"
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_BODY_BYTES = 30 * 1024 * 1024
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]"})


def collect_state(home: Path, room: str) -> dict[str, Any]:
    paths = get_room_paths(home, room)
    ensure_room(paths)
    status = core.get_status(paths)
    return {
        "home": str(paths.home),
        "room": paths.room,
        "rooms": list_rooms(paths.home),
        "main_router": status["main_router"],
        "directory": core.load_directory(paths),
        "groups": core.load_groups(paths),
        "messages": core.read_tail_messages(paths, 300),
        "cursors": load_json(paths.cursors_file, {}),
        "listeners": status["listeners"],
    }


def save_upload(paths: RoomPaths, name: str, data_b64: str) -> dict[str, str]:
    raw = base64.b64decode(data_b64.split(",", 1)[-1])
    if len(raw) > MAX_UPLOAD_BYTES:
        raise RoundtableError(f"File exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit.")
    safe = sanitize_filename(Path(name).name, fallback="upload")
    day_dir = paths.uploads_dir / time.strftime("%Y%m%d")
    day_dir.mkdir(parents=True, exist_ok=True)
    target = day_dir / f"{time.strftime('%H%M%S')}-{uuid.uuid4().hex[:6]}-{safe}"
    target.write_bytes(raw)
    rel = target.relative_to(paths.uploads_dir).as_posix()
    return {"name": safe, "path": str(target), "url": f"/uploads/{paths.room}/{rel}"}


def _parse_host_header(raw_host: str) -> tuple[str, int | None]:
    h = (raw_host or "").strip().lower()
    if h.startswith("[::1]"):
        rest = h[5:]
        if rest.startswith(":") and rest[1:].isdigit():
            return "[::1]", int(rest[1:])
        return "[::1]", None
    if ":" in h:
        host_part, port_part = h.rsplit(":", 1)
        if port_part.isdigit():
            return host_part, int(port_part)
    return h, None


def _is_same_local_origin(raw_url: str, server_port: int | None) -> bool:
    try:
        parsed = urlparse(raw_url.strip())
    except Exception:
        return False
    if parsed.scheme != "http":
        return False
    host = (parsed.hostname or "").lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        return False
    if server_port is not None and parsed.port != server_port:
        return False
    return True


def make_handler(home: Path, default_room: str, *, csrf_token: str | None = None):
    token = csrf_token or secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(18)

    class DashboardHandler(BaseHTTPRequestHandler):
        CSRF_TOKEN = token

        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _server_port(self) -> int | None:
            try:
                return int(self.server.server_address[1])
            except Exception:
                return None

        def _send(
            self,
            code: int,
            body: bytes,
            ctype: str,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj: Any) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _local_only(self) -> bool:
            host, port = _parse_host_header(self.headers.get("Host") or "")
            srv_port = self._server_port()
            if host not in LOCAL_HOSTS:
                self._json(403, {"error": "local only"})
                return False
            if port is not None and srv_port is not None and port != srv_port:
                self._json(403, {"error": "host port mismatch"})
                return False
            return True

        def _authorize_post(self) -> bool:
            srv_port = self._server_port()
            origin = (self.headers.get("Origin") or "").strip()
            referer = (self.headers.get("Referer") or "").strip()
            if origin and not _is_same_local_origin(origin, srv_port):
                self._json(403, {"error": "cross-origin request blocked"})
                return False
            if not origin and referer and not _is_same_local_origin(referer, srv_port):
                self._json(403, {"error": "cross-origin referer blocked"})
                return False

            provided = (self.headers.get("X-Roundtable-Token") or "").strip()
            if not provided or not hmac.compare_digest(provided, token):
                self._json(403, {"error": "missing or invalid X-Roundtable-Token"})
                return False

            ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                self._json(415, {"error": "Content-Type must be application/json"})
                return False
            return True

        def do_GET(self) -> None:
            if not self._local_only():
                return
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            room = (qs.get("room") or [default_room])[0]

            if parsed.path in ("/", "/index.html"):
                html = STATIC_HTML.read_text(encoding="utf-8")
                html = html.replace("__RT_CSRF__", token).replace("__RT_NONCE__", nonce)
                csp = (
                    f"default-src 'self'; "
                    f"script-src 'nonce-{nonce}'; "
                    f"style-src 'unsafe-inline'; "
                    f"connect-src 'self'; "
                    f"img-src 'self' data:; "
                    f"object-src 'none'; "
                    f"base-uri 'none'; "
                    f"frame-ancestors 'none'"
                )
                self._send(
                    200,
                    html.encode("utf-8"),
                    "text/html; charset=utf-8",
                    extra_headers={"Content-Security-Policy": csp},
                )
            elif parsed.path == "/api/state":
                self._json(200, collect_state(home, room))
            elif parsed.path.startswith("/uploads/"):
                rest = unquote(parsed.path[len("/uploads/") :])
                parts = rest.split("/", 1)
                if len(parts) != 2:
                    self._json(404, {"error": "not found"})
                    return
                up_paths = get_room_paths(home, parts[0])
                target = (up_paths.uploads_dir / parts[1]).resolve()
                if up_paths.uploads_dir.resolve() not in target.parents or not target.is_file():
                    self._json(404, {"error": "not found"})
                    return
                safe_dl = sanitize_filename(target.name, fallback="download.bin")
                self._send(
                    200,
                    target.read_bytes(),
                    "application/octet-stream",
                    extra_headers={
                        "Content-Disposition": f'attachment; filename="{safe_dl}"',
                        "Content-Security-Policy": "default-src 'none'; sandbox",
                    },
                )
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self) -> None:
            if not self._local_only():
                return
            if not self._authorize_post():
                return
            raw_len = (self.headers.get("Content-Length") or "").strip()
            if not raw_len.isdigit():
                self._json(400, {"error": "invalid Content-Length"})
                return
            length = int(raw_len)
            if length > MAX_BODY_BYTES:
                self._json(413, {"error": "request too large"})
                return
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            except Exception:
                self._json(400, {"error": "invalid json"})
                return
            if not isinstance(payload, dict):
                self._json(400, {"error": "json body must be an object"})
                return

            parsed = urlparse(self.path)
            room = str(payload.get("room") or default_room)
            paths = get_room_paths(home, room)

            try:
                if parsed.path == "/api/send":
                    res = core.deliver_user_message(
                        paths,
                        text=str(payload.get("text") or ""),
                        to=payload.get("to") or None,
                        group_id=payload.get("group_id") or None,
                        attachments=payload.get("attachments") or [],
                        links=payload.get("links") or [],
                    )
                    self._json(200, res)
                elif parsed.path == "/api/upload":
                    self._json(200, save_upload(paths, str(payload["name"]), str(payload["data"])))
                elif parsed.path == "/api/standby":
                    entry = core.set_standby(paths, str(payload["name"]), bool(payload["enabled"]))
                    self._json(200, {"ok": True, "session": entry})
                elif parsed.path == "/api/router":
                    entry = core.set_main_router(paths, str(payload["name"]))
                    self._json(200, {"ok": True, "router": entry})
                elif parsed.path == "/api/group":
                    grp = core.upsert_group(
                        paths,
                        name=str(payload.get("name") or ""),
                        members=list(payload.get("members") or []),
                        topic=str(payload.get("topic") or ""),
                        group_id=payload.get("id") or None,
                    )
                    self._json(200, grp)
                elif parsed.path == "/api/group/delete":
                    ok = core.delete_group(paths, str(payload["id"]))
                    self._json(200, {"ok": ok})
                else:
                    self._json(404, {"error": "not found"})
            except (KeyError, ValueError, TypeError, RoundtableError) as exc:
                self._json(400, {"error": str(exc)})

    return DashboardHandler


def is_port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def run_dashboard(
    home: Path | None = None,
    *,
    default_room: str = DEFAULT_ROOM,
    port: int = 18991,
    open_browser: bool = False,
) -> int:
    register_default_adapters()
    home_p = resolve_home(home)
    ensure_room(get_room_paths(home_p, default_room))
    url = f"http://127.0.0.1:{port}"
    if is_port_in_use(port):
        print(f"[INFO] Dashboard port {port} already active: {url}", flush=True)
        if open_browser:
            webbrowser.open(url)
        return 0

    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(home_p, default_room))
    print(f"[OK] AI Roundtable Dashboard started: {url} (home={home_p}, room={default_room})", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        server.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI Roundtable Local Web Dashboard")
    parser.add_argument("--home", type=Path, default=None)
    parser.add_argument("--room", default=DEFAULT_ROOM)
    parser.add_argument("--port", type=int, default=int(os.environ.get("ROUNDTABLE_UI_PORT", "18991")))
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args(argv)
    return run_dashboard(args.home, default_room=args.room, port=args.port, open_browser=args.open)


if __name__ == "__main__":
    raise SystemExit(main())
