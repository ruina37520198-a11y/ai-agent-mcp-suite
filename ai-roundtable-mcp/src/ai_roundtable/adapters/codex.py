"""
Optional, disabled-by-default Codex auto-wake adapter for AI Roundtable MCP.

Contracts:
- Disabled by default (`enabled: false` in `<room>/state/codex_bridge.json`).
- Verifies target authorization (`targets[name] == thread_id`), current directory
  platform (`Codex` or legacy `GPT`), `session_id` match, and `standby_enabled`.
- Marks source trust boundary clearly and falls back to an explicit seq wake-up
  index when serialized UTF-8 payload exceeds `max_message_bytes` (16384).
- Deduplicates with deterministic request IDs (`rt:<room>:<seq>:<thread_id>`).
- Never persists `CODEX_APP_TOOLS_PIPE_PATH` to disk; inherits live host pipe
  on connect/reconnect.
- Strictly at-most-once on uncertain outcomes: `sending` interrupted by restart
  or host timeout/disconnect transitions to `unknown` and is NEVER blindly retried.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
from pathlib import Path
import queue
import sqlite3
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Iterator

from ai_roundtable import RoundtableError, __version__, core
from ai_roundtable.storage import (
    RoomPaths,
    ensure_room,
    file_lock,
    load_json,
    now_iso,
    save_json,
)

DEFAULT_MAX_QUEUE = 32
DEFAULT_MAX_BYTES = 16384
DEFAULT_DEADLINE_SEC = 120.0
DEFAULT_RECONNECT_DELAY_SEC = 2.0
HEALTH_MAX_AGE_SEC = 10.0
EXTERNAL_PREFIX = "[AI Roundtable External Agent Data | Existing operator authorization still applies]\n"
OPERATOR_PREFIX = "[AI Roundtable Operator Message | Human user via Roundtable]\n"


class CodexHostError(RuntimeError):
    """Bounded diagnostic code without retaining connection secrets or payloads."""

    def __init__(self, reason: str, code: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.code = code if isinstance(code, int) and not isinstance(code, bool) else None


class CodexAppToolsHost:
    """Connects to the local Codex App Tools server using the current process's pipe env."""

    def __init__(self, caller_thread_id: str, *, user_home: Path | None = None) -> None:
        self.caller_thread_id = caller_thread_id.strip()
        self.proc: subprocess.Popen[str] | None = None
        base = (user_home or Path.home()).expanduser()
        if not os.environ.get("CODEX_APP_TOOLS_PIPE_PATH"):
            raise CodexHostError("host_connection_unavailable")

        node_candidates = [
            base / ".cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node.exe",
            base / ".cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node",
        ]
        node_bin = next((p for p in node_candidates if p.is_file()), None)
        if node_bin is None:
            raise CodexHostError("codex_node_missing")
        servers = list((base / ".codex/plugins/cache/openai-bundled/codex-app-tools").glob("*/server.mjs"))
        if not servers:
            raise CodexHostError("codex_app_tools_missing")

        def _ver_key(p: Path) -> tuple[int, ...]:
            parts = []
            for seg in p.parent.name.split("."):
                parts.append(int(seg) if seg.isdigit() else 0)
            return tuple(parts)

        server_mjs = max(servers, key=_ver_key)
        kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.DEVNULL,
            "text": True,
            "encoding": "utf-8",
        }
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        try:
            self.proc = subprocess.Popen([str(node_bin), str(server_mjs)], **kwargs)
            self._q: queue.Queue[dict[str, Any]] = queue.Queue()
            self._req_id = 0
            self._lock = threading.Lock()
            threading.Thread(target=self._reader, daemon=True).start()
            self._call(
                "initialize",
                {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "ai-roundtable-codex-adapter", "version": __version__},
                },
            )
            self._write({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except Exception as exc:
            self.close()
            if isinstance(exc, CodexHostError):
                raise
            raise CodexHostError("host_init_failed") from exc

    def _reader(self) -> None:
        if self.proc is None or self.proc.stdout is None:
            return
        try:
            for line in self.proc.stdout:
                try:
                    self._q.put(json.loads(line))
                except json.JSONDecodeError:
                    continue
        except (OSError, ValueError):
            return

    def _write(self, data: dict[str, Any]) -> None:
        if self.proc is None or self.proc.stdin is None:
            raise CodexHostError("host_disconnected")
        try:
            self.proc.stdin.write(json.dumps(data) + "\n")
            self.proc.stdin.flush()
        except OSError as exc:
            raise CodexHostError("host_disconnected") from exc

    def _call(self, method: str, params: dict[str, Any], timeout_sec: float = 30.0) -> dict[str, Any]:
        with self._lock:
            self._req_id += 1
            rid = self._req_id
            self._write({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            deadline = time.monotonic() + timeout_sec
            while True:
                remaining = max(0.001, deadline - time.monotonic())
                try:
                    resp = self._q.get(timeout=remaining)
                except queue.Empty as exc:
                    raise TimeoutError("Host response timeout; delivery outcome unknown") from exc
                if resp.get("id") == rid:
                    if "error" in resp:
                        raise CodexHostError("host_rpc_rejected", resp["error"].get("code"))
                    return resp.get("result") or {}

    def send(self, text: str, target_thread_id: str) -> dict[str, Any]:
        params: dict[str, Any] = {
            "name": "send_message_to_thread",
            "arguments": {
                "threadId": target_thread_id,
                "hostId": "local",
                "prompt": text,
            },
        }
        if self.caller_thread_id:
            params["_meta"] = {"openai/threadId": self.caller_thread_id}
        res = self._call("tools/call", params)
        if res.get("isError"):
            raise CodexHostError("message_tool_rejected")
        return res

    def close(self) -> None:
        proc = self.proc
        self.proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)
        except OSError:
            pass
        for st in (proc.stdin, proc.stdout):
            if st is not None:
                try:
                    st.close()
                except OSError:
                    pass


def config_path(paths: RoomPaths) -> Path:
    return paths.state_dir / "codex_bridge.json"


def queue_db_path(paths: RoomPaths) -> Path:
    return paths.state_dir / "codex_queue.sqlite"


def load_codex_config(paths: RoomPaths) -> dict[str, Any]:
    raw = load_json(config_path(paths), {})
    if not isinstance(raw, dict):
        raw = {}
    targets = raw.get("targets") if isinstance(raw.get("targets"), dict) else {}
    return {
        "enabled": bool(raw.get("enabled", False)),
        "caller_thread_id": str(raw.get("caller_thread_id") or "").strip(),
        "targets": {str(k): str(v).strip() for k, v in targets.items() if str(k).strip() and str(v).strip()},
        "max_queue": int(raw.get("max_queue", DEFAULT_MAX_QUEUE)),
        "max_message_bytes": int(raw.get("max_message_bytes", DEFAULT_MAX_BYTES)),
        "delivery_deadline_sec": float(raw.get("delivery_deadline_sec", DEFAULT_DEADLINE_SEC)),
        "reconnect_delay_sec": float(raw.get("reconnect_delay_sec", DEFAULT_RECONNECT_DELAY_SEC)),
        "external_bridge_script": str(raw.get("external_bridge_script") or "").strip(),
        "external_bridge_config": str(raw.get("external_bridge_config") or "").strip(),
    }


def save_codex_config(paths: RoomPaths, cfg: dict[str, Any]) -> dict[str, Any]:
    ensure_room(paths)
    # Never allow secret/ephemeral pipe paths to be persisted
    clean = {
        "enabled": bool(cfg.get("enabled", False)),
        "caller_thread_id": str(cfg.get("caller_thread_id") or "").strip(),
        "targets": {
            str(k).strip(): str(v).strip()
            for k, v in (cfg.get("targets") or {}).items()
            if str(k).strip() and str(v).strip()
        },
        "max_queue": int(cfg.get("max_queue", DEFAULT_MAX_QUEUE)),
        "max_message_bytes": int(cfg.get("max_message_bytes", DEFAULT_MAX_BYTES)),
        "delivery_deadline_sec": float(cfg.get("delivery_deadline_sec", DEFAULT_DEADLINE_SEC)),
        "reconnect_delay_sec": float(cfg.get("reconnect_delay_sec", DEFAULT_RECONNECT_DELAY_SEC)),
    }
    if cfg.get("external_bridge_script"):
        clean["external_bridge_script"] = str(cfg["external_bridge_script"]).strip()
    if cfg.get("external_bridge_config"):
        clean["external_bridge_config"] = str(cfg["external_bridge_config"]).strip()
    save_json(config_path(paths), clean)
    return clean


@contextlib.contextmanager
def _open_db(paths: RoomPaths) -> Iterator[sqlite3.Connection]:
    ensure_room(paths)
    conn = sqlite3.connect(queue_db_path(paths), timeout=5.0)
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS messages ("
            "id TEXT PRIMARY KEY, room TEXT, seq INTEGER, target_name TEXT, target_id TEXT, "
            "body TEXT, created REAL, status TEXT, error TEXT, updated REAL)"
        )
        conn.execute("CREATE TABLE IF NOT EXISTS bridge_health (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("CREATE TABLE IF NOT EXISTS source_cursor (key TEXT PRIMARY KEY, value TEXT)")
        conn.commit()
        with conn:
            yield conn
    finally:
        conn.close()


def _write_health(paths: RoomPaths, **fields: Any) -> None:
    payload = dict(fields)
    payload["owner_pid"] = os.getpid()
    payload["heartbeat"] = time.time()
    payload["version"] = __version__
    with _open_db(paths) as conn:
        conn.executemany(
            "INSERT OR REPLACE INTO bridge_health VALUES (?, ?)",
            [(k, json.dumps(v, ensure_ascii=False)) for k, v in payload.items()],
        )


def _compute_source_generation(messages_file: Path) -> str:
    """Fingerprint of the first record in messages.jsonl so log rotation produces a new generation."""
    if not messages_file.is_file():
        return "empty"
    with messages_file.open("rb") as f:
        first_line = f.readline(4096)
    if not first_line:
        return "empty"
    return hashlib.sha256(first_line).hexdigest()[:10]


def make_request_id(room: str, seq: int, target_thread_id: str, source_gen: str = "") -> str:
    prefix = f"rt:{room}:{source_gen}:{seq}:{target_thread_id}" if source_gen else f"rt:{room}:{seq}:{target_thread_id}"
    if len(prefix) <= 128:
        return prefix
    digest = hashlib.sha256(prefix.encode("utf-8")).hexdigest()[:24]
    return f"rt:{seq}:{digest}"


def poll_messages_file(paths: RoomPaths, *, start_at_end_if_new: bool = True) -> dict[str, Any]:
    """
    Generation-aware file poller for external/standalone bridge use.
    If messages.jsonl is rotated into a shorter or different-head file, resets offset to 0
    so the very first message of the new generation is NEVER skipped.
    """
    cfg = load_codex_config(paths)
    if not cfg.get("enabled", False):
        return {"enqueued": 0, "rotated": False, "generation": "disabled"}
    ensure_room(paths)
    mfile = paths.messages_file
    size = mfile.stat().st_size
    cur_gen = _compute_source_generation(mfile)

    with _open_db(paths) as conn:
        state = {k: json.loads(v) for k, v in conn.execute("SELECT key, value FROM source_cursor")}

    saved_offset = state.get("offset")
    saved_gen = state.get("generation")
    rotated = False
    if saved_offset is None:
        offset = size if start_at_end_if_new else 0
    else:
        offset = int(saved_offset)
        # Rotation detection: file shrank OR head line fingerprint changed (even if new file is larger)
        if size < offset or (saved_gen not in (None, "empty") and cur_gen != "empty" and cur_gen != saved_gen):
            offset = 0
            rotated = True

    enqueued = 0
    queue_full = False
    max_bytes = int(cfg.get("max_message_bytes", DEFAULT_MAX_BYTES))
    with mfile.open("rb") as stream:
        stream.seek(offset)
        for _ in range(64):
            pos = stream.tell()
            raw_line = stream.readline(262145)
            if not raw_line or not raw_line.endswith(b"\n"):
                stream.seek(pos)
                break
            try:
                record = json.loads(raw_line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                offset = stream.tell()
                continue
            targets = resolve_authorized_codex_targets(paths, record, {"name": record.get("to", "")}, cfg=cfg)
            if targets:
                text = format_codex_payload(paths, record, max_bytes=max_bytes)
                for t_name, t_id in targets:
                    try:
                        _, outcome = enqueue_codex_message(
                            paths,
                            seq=int(record.get("seq", 0)),
                            target_name=t_name,
                            target_id=t_id,
                            text=text,
                            request_id=make_request_id(paths.room, int(record.get("seq", 0)), t_id, source_gen=cur_gen),
                            cfg=cfg,
                        )
                        if outcome == "enqueued":
                            enqueued += 1
                    except RoundtableError as exc:
                        if "full" in str(exc).lower():
                            queue_full = True
                            break
            if queue_full:
                # Do NOT advance offset past a partially-enqueued line; already-enqueued targets deduplicate on retry
                stream.seek(pos)
                offset = pos
                break
            offset = stream.tell()

    with _open_db(paths) as conn:
        conn.executemany(
            "INSERT OR REPLACE INTO source_cursor VALUES (?, ?)",
            [
                ("offset", json.dumps(offset)),
                ("generation", json.dumps(cur_gen)),
            ],
        )
    return {
        "enqueued": enqueued,
        "rotated": rotated,
        "queue_full": queue_full,
        "generation": cur_gen,
        "offset": offset,
    }


def format_codex_payload(
    paths: RoomPaths,
    record: dict[str, Any],
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> str:
    """
    Format a Roundtable record into a source-marked payload compatible with Codex threads.
    Oversized messages degrade explicitly into a wake-up index referencing room + seq.
    """
    prefix = OPERATOR_PREFIX if record.get("kind") == "user" else EXTERNAL_PREFIX
    envelope = {
        "schema": "ai-roundtable-mcp/v1",
        "room": paths.room,
        "seq": record.get("seq"),
        "kind": record.get("kind"),
        "from": record.get("from"),
        "from_platform": record.get("from_platform"),
        "original_from": record.get("original_from"),
        "to": record.get("to"),
        "timestamp": record.get("timestamp"),
        "sender_verified": bool(record.get("sender_verified", False)),
        "source_verified": record.get("source_verified"),
        "message": record.get("message") or record.get("original_message") or "",
        "attachments": record.get("attachments") or [],
        "links": record.get("links") or [],
    }
    full_text = prefix + json.dumps(envelope, ensure_ascii=False)
    full_bytes = len(full_text.encode("utf-8"))
    if full_bytes <= max_bytes:
        return full_text

    index_env = {
        "schema": "ai-roundtable-mcp/v1",
        "room": paths.room,
        "seq": record.get("seq"),
        "kind": record.get("kind"),
        "from": record.get("from"),
        "original_from": record.get("original_from"),
        "to": record.get("to"),
        "timestamp": record.get("timestamp"),
        "message_omitted": True,
        "original_utf8_bytes": full_bytes,
        "source_file": str(paths.messages_file),
        "note": "Message exceeds Codex bridge payload limit; inspect full message via roundtable_history or messages.jsonl using room + seq.",
    }
    return prefix + json.dumps(index_env, ensure_ascii=False)


def resolve_authorized_codex_targets(
    paths: RoomPaths,
    record: dict[str, Any],
    recipient: dict[str, Any],
    cfg: dict[str, Any] | None = None,
) -> list[tuple[str, str]]:
    """
    Returns [(session_name, thread_id)] for targets that pass all checks:
    - adapter enabled
    - explicitly authorized in codex_bridge.json targets
    - registered in current directory as Codex (or legacy GPT)
    - directory session_id matches authorized thread_id
    - directory standby_enabled is True
    - sender != target
    """
    conf = cfg if cfg is not None else load_codex_config(paths)
    if not conf.get("enabled", False):
        return []
    if record.get("kind") not in ("speak", "relay", "user"):
        return []

    sessions = core.load_directory(paths)
    sender_up = str(record.get("original_from") or record.get("from") or "").strip().upper()
    raw_names: list[str] = list(record.get("recipients") or [])
    if not raw_names:
        t_name = str(recipient.get("name") or record.get("to") or "").strip()
        if t_name.upper() == "ALL" and not record.get("mention_scoped"):
            raw_names = list(conf.get("targets", {}).keys())
        elif t_name:
            raw_names = [t_name]

    auth_map = {k.lower(): (k, v) for k, v in (conf.get("targets") or {}).items()}
    sess_map = {k.lower(): (k, v) for k, v in sessions.items()}

    matched: list[tuple[str, str]] = []
    seen: set[str] = set()
    for name in raw_names:
        low = str(name).strip().lower()
        if not low or low == sender_up.lower() or low in seen:
            continue
        if low not in auth_map or low not in sess_map:
            continue
        _, auth_thread_id = auth_map[low]
        canon_name, sess = sess_map[low]
        if core.normalize_platform(sess.get("platform")) != "Codex":
            continue
        if str(sess.get("session_id") or "").strip() != auth_thread_id:
            continue
        if not sess.get("standby_enabled", True):
            continue
        seen.add(low)
        matched.append((canon_name, auth_thread_id))
    return matched


def enqueue_codex_message(
    paths: RoomPaths,
    *,
    seq: int,
    target_name: str,
    target_id: str,
    text: str,
    request_id: str | None = None,
    cfg: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """
    Enqueue a Codex delivery item with deduplication and capacity guard.
    Returns (request_id, outcome) where outcome is 'enqueued' or 'duplicate'.
    """
    conf = cfg if cfg is not None else load_codex_config(paths)
    max_bytes = int(conf.get("max_message_bytes", DEFAULT_MAX_BYTES))
    max_queue = int(conf.get("max_queue", DEFAULT_MAX_QUEUE))
    if not isinstance(text, str) or not text.strip() or len(text.encode("utf-8")) > max_bytes:
        raise RoundtableError(f"Codex message must be 1..{max_bytes} UTF-8 bytes.")
    req_id = request_id or make_request_id(paths.room, seq, target_id)
    if not (1 <= len(req_id) <= 128):
        raise RoundtableError("Invalid request ID length.")
    body = json.dumps({"text": text, "target_name": target_name, "target_id": target_id}, ensure_ascii=False)
    now = time.time()
    with _open_db(paths) as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute("SELECT body, status FROM messages WHERE id = ?", (req_id,)).fetchone()
        if existing:
            if existing[0] != body:
                raise RoundtableError(f"Request ID '{req_id}' already used with different payload.")
            return req_id, "duplicate"
        pending = conn.execute("SELECT COUNT(*) FROM messages WHERE status IN ('queued', 'sending')").fetchone()[0]
        if int(pending) >= max_queue:
            raise RoundtableError("Codex delivery queue full.")
        conn.execute(
            "INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (req_id, paths.room, int(seq), target_name, target_id, body, now, "queued", None, now),
        )
    return req_id, "enqueued"


def notify_codex_targets(
    paths: RoomPaths,
    record: dict[str, Any],
    recipient: dict[str, Any],
    dropped: list[str],
) -> list[str]:
    """Delivery hook registered on core. No-op when Codex adapter is disabled."""
    del dropped
    cfg = load_codex_config(paths)
    if not cfg.get("enabled", False):
        return []
    targets = resolve_authorized_codex_targets(paths, record, recipient, cfg=cfg)
    if not targets:
        return []
    text = format_codex_payload(paths, record, max_bytes=int(cfg.get("max_message_bytes", DEFAULT_MAX_BYTES)))
    src_gen = _compute_source_generation(paths.messages_file)
    queued_names: list[str] = []
    for t_name, t_id in targets:
        try:
            _, outcome = enqueue_codex_message(
                paths,
                seq=int(record.get("seq", 0)),
                target_name=t_name,
                target_id=t_id,
                text=text,
                request_id=make_request_id(paths.room, int(record.get("seq", 0)), t_id, source_gen=src_gen),
                cfg=cfg,
            )
            if outcome == "enqueued":
                queued_names.append(f"codex:{t_name}")
        except RoundtableError:
            continue
    return queued_names


def recover_inflight_sending(paths: RoomPaths) -> int:
    """On worker start/restart, mark interrupted 'sending' rows as 'unknown' (never blindly retry)."""
    now = time.time()
    with _open_db(paths) as conn:
        cur = conn.execute(
            "UPDATE messages SET status = 'unknown', error = 'worker_stopped_during_delivery', updated = ? "
            "WHERE status = 'sending'",
            (now,),
        )
        return int(cur.rowcount or 0)


def _revalidate_before_send(paths: RoomPaths, target_name: str, target_id: str, cfg: dict[str, Any]) -> str | None:
    if not cfg.get("enabled", False):
        return "adapter_disabled"
    auth_id = (cfg.get("targets") or {}).get(target_name)
    if auth_id != target_id:
        return "target_not_authorized"
    sessions = core.load_directory(paths)
    sess = sessions.get(target_name)
    if not sess:
        return "session_not_found"
    if core.normalize_platform(sess.get("platform")) != "Codex":
        return "platform_mismatch"
    if str(sess.get("session_id") or "").strip() != target_id:
        return "session_id_mismatch"
    if not sess.get("standby_enabled", True):
        return "standby_disabled"
    return None


def drain_codex_queue_once(
    paths: RoomPaths,
    *,
    host: Any = None,
    host_factory: Callable[[dict[str, Any]], Any] | None = None,
) -> tuple[Any, dict[str, Any]]:
    """
    Process all currently queued Codex deliveries once.
    - Reconnects via host_factory if host is None or disconnected.
    - Marks ambiguous post-send failures/timeouts as 'unknown' (no blind retry).
    - Keeps subsequent queued items flowing after reconnect.
    Returns (active_host_or_none, summary_dict).
    """
    cfg = load_codex_config(paths)
    summary: dict[str, Any] = {
        "accepted": 0,
        "skipped": 0,
        "unknown": 0,
        "failed": 0,
        "expired": 0,
        "reconnected": False,
        "last_error": None,
    }
    if not cfg.get("enabled", False):
        _write_health(paths, state="disabled")
        return host, summary

    factory = host_factory or (lambda c: CodexAppToolsHost(c.get("caller_thread_id", "")))
    deadline_sec = float(cfg.get("delivery_deadline_sec", DEFAULT_DEADLINE_SEC))

    while True:
        # Phase 1: peek next queued item and handle expiration / pre-send policy checks cleanly
        with _open_db(paths) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT id, target_name, target_id, body, created FROM messages "
                "WHERE status = 'queued' ORDER BY created ASC LIMIT 1"
            ).fetchone()
            if not row:
                break
            req_id, t_name, t_id, body_json, created = row
            now = time.time()
            if (now - float(created)) > deadline_sec:
                conn.execute(
                    "UPDATE messages SET status = 'expired', error = 'delivery_deadline_exceeded', updated = ? WHERE id = ?",
                    (now, req_id),
                )
                summary["expired"] += 1
                continue

            reject_reason = _revalidate_before_send(paths, t_name, t_id, cfg)
            if reject_reason is not None:
                # Never called host -> explicit 'skipped' status (distinct from 'failed' and 'unknown')
                conn.execute(
                    "UPDATE messages SET status = 'skipped', error = ?, updated = ? WHERE id = ?",
                    (reject_reason, now, req_id),
                )
                summary["skipped"] += 1
                continue

        # Phase 2: connect to host OUTSIDE the SQLite write transaction so we never deadlock or hold DB lock during RPC init
        if host is None:
            try:
                _write_health(paths, state="connecting")
                host = factory(cfg)
                summary["reconnected"] = True
            except Exception as exc:
                err_code = exc.reason if isinstance(exc, CodexHostError) else type(exc).__name__
                summary["last_error"] = err_code
                _write_health(paths, state="disconnected", last_error=err_code)
                return None, summary

        # Phase 3: RE-READ fresh config/directory/standby AFTER potentially slow host handshake before marking 'sending'
        fresh_cfg = load_codex_config(paths)
        post_connect_reject = _revalidate_before_send(paths, t_name, t_id, fresh_cfg)
        if post_connect_reject is not None:
            with _open_db(paths) as conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "UPDATE messages SET status = 'skipped', error = ?, updated = ? WHERE id = ? AND status = 'queued'",
                    (post_connect_reject, time.time(), req_id),
                )
            summary["skipped"] += 1
            continue

        with _open_db(paths) as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                "UPDATE messages SET status = 'sending', updated = ? WHERE id = ? AND status = 'queued'",
                (time.time(), req_id),
            )
            if cur.rowcount == 0:
                continue

        payload = json.loads(body_json)
        try:
            host.send(payload["text"], t_id)
            with _open_db(paths) as conn:
                conn.execute(
                    "UPDATE messages SET status = 'accepted', error = NULL, updated = ? WHERE id = ?",
                    (time.time(), req_id),
                )
            summary["accepted"] += 1
        except CodexHostError as exc:
            # Explicit tool rejection vs transport disconnect
            if exc.reason in ("message_tool_rejected", "host_rpc_rejected"):
                with _open_db(paths) as conn:
                    conn.execute(
                        "UPDATE messages SET status = 'failed', error = ?, updated = ? WHERE id = ?",
                        (exc.reason, time.time(), req_id),
                    )
                summary["failed"] += 1
                summary["last_error"] = exc.reason
            else:
                with _open_db(paths) as conn:
                    conn.execute(
                        "UPDATE messages SET status = 'unknown', error = ?, updated = ? WHERE id = ?",
                        (exc.reason, time.time(), req_id),
                    )
                summary["unknown"] += 1
                summary["last_error"] = exc.reason
                try:
                    host.close()
                except Exception:
                    pass
                host = None
                _write_health(paths, state="reconnecting", last_error=exc.reason)
                # Loop continues and attempts fresh reconnect for subsequent queued items
        except Exception as exc:
            err_code = type(exc).__name__
            with _open_db(paths) as conn:
                conn.execute(
                    "UPDATE messages SET status = 'unknown', error = ?, updated = ? WHERE id = ?",
                    (err_code, time.time(), req_id),
                )
            summary["unknown"] += 1
            summary["last_error"] = err_code
            try:
                host.close()
            except Exception:
                pass
            host = None
            _write_health(paths, state="reconnecting", last_error=err_code)

    _write_health(paths, state="ready" if host is not None else "idle", last_error=summary["last_error"])
    return host, summary


def codex_bridge_status(paths: RoomPaths) -> dict[str, Any]:
    cfg = load_codex_config(paths)
    counts: dict[str, int] = {}
    health: dict[str, Any] = {}
    if queue_db_path(paths).is_file():
        with _open_db(paths) as conn:
            health = {k: json.loads(v) for k, v in conn.execute("SELECT key, value FROM bridge_health")}
            counts = {str(k): int(v) for k, v in conn.execute("SELECT status, COUNT(*) FROM messages GROUP BY status")}
    hb = health.get("heartbeat")
    age = round(time.time() - float(hb), 3) if isinstance(hb, (int, float)) else None
    worker_alive = bool(health.get("state") in ("ready", "idle") and age is not None and 0 <= age <= HEALTH_MAX_AGE_SEC)
    return {
        "enabled": cfg["enabled"],
        "worker_alive": worker_alive,
        "heartbeat_age_seconds": age,
        "health": health,
        "queue_counts": counts,
        "authorized_targets": sorted(cfg["targets"].keys()),
        "config_path": str(config_path(paths)),
    }


def run_codex_daemon(
    paths: RoomPaths,
    *,
    poll_sec: float = 1.0,
    host_factory: Callable[[dict[str, Any]], Any] | None = None,
    stop_event: threading.Event | None = None,
    parent_pid: int | None = None,
    start_at_end_if_new: bool = True,
    max_cycles: int | None = None,
    lock_wait_sec: float = 0.0,
) -> int:
    """
    Formal Codex auto-wake daemon entry point:
    - Acquires single-worker lock (optionally waiting up to `lock_wait_sec` for an outgoing worker during Codex App restart handoff).
    - Recovers any interrupted 'sending' rows to 'unknown' (never blindly retried).
    - Runs generation-aware `poll_messages_file()` + `drain_codex_queue_once()` every cycle.
    - Exits cleanly when `stop_event` is set or `parent_pid` terminates, releasing the worker lock immediately.
    """
    ensure_room(paths)
    lock_file = paths.state_dir / ".codex_worker.lock"
    wait_blocking = lock_wait_sec > 0.0
    with file_lock(
        lock_file,
        blocking=wait_blocking,
        timeout_sec=max(0.1, lock_wait_sec),
        raise_on_timeout=False,
    ) as got_lock:
        if not got_lock:
            print("[INFO] Codex bridge worker lock busy; standby waiting.", file=sys.stderr, flush=True)
            return 2
        recovered = recover_inflight_sending(paths)
        print(
            f"[OK] AI Roundtable Codex adapter daemon running (room={paths.room}, recovered_unknown={recovered})",
            file=sys.stderr,
            flush=True,
        )
        host = None
        cycles = 0
        try:
            while True:
                if stop_event is not None and stop_event.is_set():
                    break
                if parent_pid is not None and not core.is_pid_alive(parent_pid):
                    break
                poll_messages_file(paths, start_at_end_if_new=start_at_end_if_new)
                host, summary = drain_codex_queue_once(paths, host=host, host_factory=host_factory)
                cycles += 1
                if max_cycles is not None and cycles >= max_cycles:
                    break
                delay = max(0.05, poll_sec)
                if summary.get("last_error") and host is None:
                    delay = max(delay, float(load_codex_config(paths).get("reconnect_delay_sec", DEFAULT_RECONNECT_DELAY_SEC)))
                if stop_event is not None:
                    if stop_event.wait(delay):
                        break
                else:
                    time.sleep(delay)
        except KeyboardInterrupt:
            return 0
        finally:
            if host is not None:
                try:
                    host.close()
                except Exception:
                    pass
            try:
                _write_health(paths, state="stopped")
            except Exception:
                pass
        return 0


class CodexBridgeSupervisor:
    """
    Attaches a Codex auto-wake worker thread to a host-spawned MCP process lifecycle.
    When Codex App restarts, the old MCP server sees stdin EOF -> stops and releases
    `.codex_worker.lock`; the new MCP server inherits the new `CODEX_APP_TOOLS_PIPE_PATH`
    and keeps retrying lock acquisition cleanly until it takes over (even if the outgoing
    worker takes longer than the initial `lock_wait_sec` to finish an RPC).
    """

    def __init__(
        self,
        paths: RoomPaths,
        *,
        poll_sec: float = 0.5,
        host_factory: Callable[[dict[str, Any]], Any] | None = None,
        start_at_end_if_new: bool = True,
        lock_wait_sec: float = 2.0,
        retry_lock_sec: float = 0.5,
    ) -> None:
        self.paths = paths
        self.poll_sec = poll_sec
        self.host_factory = host_factory
        self.start_at_end_if_new = start_at_end_if_new
        self.lock_wait_sec = lock_wait_sec
        self.retry_lock_sec = retry_lock_sec
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.lock_retries = 0

    def _run_loop(self) -> None:
        while not self.stop_event.is_set():
            rc = run_codex_daemon(
                self.paths,
                poll_sec=self.poll_sec,
                host_factory=self.host_factory,
                stop_event=self.stop_event,
                start_at_end_if_new=self.start_at_end_if_new,
                lock_wait_sec=self.lock_wait_sec,
            )
            if rc == 2 and not self.stop_event.is_set():
                self.lock_retries += 1
                if self.stop_event.wait(max(0.05, self.retry_lock_sec)):
                    break
                continue
            break

    def start(self) -> bool:
        cfg = load_codex_config(self.paths)
        if not cfg.get("enabled", False):
            return False
        if self.thread is not None and self.thread.is_alive():
            return True
        self.thread = threading.Thread(
            target=self._run_loop,
            daemon=True,
            name=f"codex-bridge-{self.paths.room}",
        )
        self.thread.start()
        return True

    def stop(self, timeout_sec: float = 5.0) -> None:
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=timeout_sec)
