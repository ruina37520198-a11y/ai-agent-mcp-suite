"""
Optional, disabled-by-default Antigravity local language_server push adapter.

Security & reliability contracts:
- Disabled by default (`enabled: false` in `<room>/state/antigravity_bridge.json`).
- Strict loopback-only host/port validation (`127.0.0.1`, `[::1]`, `localhost`) and
  exact `(LocalAddress, LocalPort, PID)` binding to a single verified trusted
  `language_server` process; prefers literal loopback IP (`127.0.0.1:<port>` or
  `[::1]:<port>`) and NEVER sprays environment tokens across unrelated ports.
- NEVER writes `csrf_token` to disk, logs, or status responses.
- Minimal subprocess environment (whitelisted OS baseline + required LS vars only).
- Dedicated versioned SQLite queue (`state/agy_push_v1.sqlite`) isolated from legacy
  `pending_ag_push.json`.
- Shared `.agy_push_worker.lock` + atomic SQLite `BEGIN IMMEDIATE` claim across both
  manual `agy-flush` and background `AntigravityPushSupervisor`.
- Runs endpoint discovery BEFORE final authorization check and re-checks authorization
  immediately prior to `sending` and prior to every candidate attempt; revocations
  become explicit `skipped`.
- Strict structured delivery confirmation: empty/plain-text/unconfirmed `{}` output
  and timeouts transition immediately to `unknown` (never blindly retried).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Iterator

from ai_roundtable import core
from ai_roundtable.storage import (
    RoomPaths,
    ensure_room,
    file_lock,
    load_json,
    now_iso,
    save_json,
    state_file_lock,
)

QUEUE_SCHEMA_VERSION = 1
SUBPROCESS_TIMEOUT_SEC = 10.0
_VALID_CONV_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{7,127}$")
_CONFIRM_STATUS_VALUES = frozenset({"ok", "sent", "delivered", "accepted", "success"})
_CONFIRM_MESSAGE_ID_KEYS = ("message_id", "messageId")
_MINIMAL_ENV_KEYS = (
    "SYSTEMROOT",
    "COMSPEC",
    "WINDIR",
    "SYSTEMDRIVE",
    "TEMP",
    "TMP",
    "LOCALAPPDATA",
    "USERPROFILE",
    "HOME",
    "PATHEXT",
    "LANG",
    "LC_ALL",
)


def config_path(paths: RoomPaths) -> Path:
    return paths.state_dir / "antigravity_bridge.json"


def queue_db_path(paths: RoomPaths) -> Path:
    return paths.state_dir / "agy_push_v1.sqlite"


def load_agy_config(paths: RoomPaths) -> dict[str, Any]:
    raw = load_json(config_path(paths), {})
    if not isinstance(raw, dict):
        raw = {}
    return {
        "enabled": bool(raw.get("enabled", False)),
        "push_all_agy_targets": bool(raw.get("push_all_agy_targets", True)),
        "last_verified_address": str(raw.get("last_verified_address") or "").strip(),
        "last_verified_at": str(raw.get("last_verified_at") or "").strip(),
    }


def save_agy_config(paths: RoomPaths, cfg: dict[str, Any]) -> dict[str, Any]:
    ensure_room(paths)
    clean = {
        "enabled": bool(cfg.get("enabled", False)),
        "push_all_agy_targets": bool(cfg.get("push_all_agy_targets", True)),
        "last_verified_address": str(cfg.get("last_verified_address") or "").strip(),
        "last_verified_at": str(cfg.get("last_verified_at") or "").strip(),
    }
    with state_file_lock(config_path(paths)):
        save_json(config_path(paths), clean)
    return clean


def _record_verified_address(paths: RoomPaths, addr: str) -> None:
    """Atomically merge ONLY last_verified_address/at without overwriting concurrent enabled/mode edits."""
    ensure_room(paths)
    cpath = config_path(paths)
    with state_file_lock(cpath):
        current = load_agy_config(paths)
        if current.get("last_verified_address") == addr:
            return
        current["last_verified_address"] = addr
        current["last_verified_at"] = now_iso()
        save_json(cpath, current)


def parse_loopback_address(addr: str) -> tuple[str, int] | None:
    """Strictly validate that addr is loopback (127.0.0.1, [::1], localhost) with port 1..65535."""
    s = (addr or "").strip()
    if not s or "://" in s or "/" in s or " " in s:
        return None
    if s.startswith("[::1]:"):
        host = "::1"
        port_s = s[6:]
    elif ":" in s:
        host, port_s = s.rsplit(":", 1)
        host = host.lower()
        if host not in ("localhost", "127.0.0.1"):
            return None
    else:
        return None
    if not port_s.isdigit():
        return None
    port = int(port_s)
    if not (1 <= port <= 65535):
        return None
    return host, port


def format_literal_loopback(ip: str, port: int) -> str:
    return f"[::1]:{port}" if ip == "::1" else f"127.0.0.1:{port}"


def is_valid_conversation_id(conv_id: str) -> bool:
    s = (conv_id or "").strip()
    if not s or s.startswith("-") or s.lower().startswith("subagent:"):
        return False
    return bool(_VALID_CONV_ID_RE.match(s))


def is_trusted_ls_exe(exe_path: str | Path | None) -> bool:
    """Verify the executable is an authentic local Antigravity language_server binary."""
    if not exe_path:
        return False
    try:
        p = Path(exe_path).resolve()
    except Exception:
        return False
    if not p.is_file():
        return False
    expected_name = "language_server.exe" if os.name == "nt" else "language_server"
    if p.name.lower() != expected_name:
        return False

    trusted_roots: list[Path] = []
    if os.name == "nt":
        trusted_roots.append((Path.home() / "AppData" / "Local" / "Programs" / "antigravity").resolve())
        for env_k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            val = os.environ.get(env_k, "").strip()
            if val:
                trusted_roots.append((Path(val) / "Antigravity").resolve())
                trusted_roots.append((Path(val) / "Programs" / "antigravity").resolve())
    else:
        trusted_roots.extend(
            [
                Path("/Applications/Antigravity.app").resolve(),
                (Path.home() / ".local" / "share" / "antigravity").resolve(),
                Path("/usr/share/antigravity").resolve(),
                Path("/opt/antigravity").resolve(),
            ]
        )

    for root in trusted_roots:
        try:
            p.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def detect_running_ls_processes() -> list[dict[str, Any]]:
    """
    Detect all active trusted local language_server processes with exact loopback (LocalAddress, LocalPort) bindings.
    Never persists csrf_token.
    """
    if os.name != "nt":
        return []
    ps_cmd = (
        "$procs = Get-CimInstance Win32_Process -Filter \"name = 'language_server.exe'\" "
        "| Select-Object ProcessId, ExecutablePath, CommandLine; "
        "if (-not $procs) { exit 1 }; "
        "$out = @(); "
        "foreach ($proc in $procs) { "
        "  $eps = Get-NetTCPConnection -OwningProcess $proc.ProcessId -State Listen "
        "    -ErrorAction SilentlyContinue | Select-Object LocalAddress, LocalPort; "
        "  $out += [PSCustomObject]@{ ProcessId=$proc.ProcessId; ExecutablePath=$proc.ExecutablePath; "
        "    CommandLine=$proc.CommandLine; Endpoints=@($eps) }; "
        "}; "
        "$out | ConvertTo-Json -Depth 4 -Compress"
    )
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return []
        raw = json.loads(res.stdout.strip())
        procs = raw if isinstance(raw, list) else [raw]
        found: list[dict[str, Any]] = []
        for data in procs:
            exe = str(data.get("ExecutablePath") or "").strip()
            if not is_trusted_ls_exe(exe):
                continue
            raw_eps = data.get("Endpoints") or []
            ep_list = raw_eps if isinstance(raw_eps, list) else [raw_eps]
            endpoints: list[tuple[str, int]] = []
            seen_ep: set[tuple[str, int]] = set()
            for ep in ep_list:
                if not isinstance(ep, dict):
                    continue
                ip = str(ep.get("LocalAddress") or "").strip().lower()
                port = ep.get("LocalPort")
                if ip not in ("127.0.0.1", "::1") or not port:
                    continue
                port_i = int(port)
                if not (1 <= port_i <= 65535):
                    continue
                pair = (ip, port_i)
                if pair not in seen_ep:
                    seen_ep.add(pair)
                    endpoints.append(pair)
            if not endpoints:
                continue
            endpoints.sort()
            cmdline = str(data.get("CommandLine") or "")
            token_m = re.search(r"--csrf_token\s+([A-Za-z0-9\-_]+)", cmdline)
            found.append(
                {
                    "pid": int(data.get("ProcessId") or 0),
                    "exe": str(Path(exe).resolve()),
                    "endpoints": endpoints,
                    "csrf_token": token_m.group(1) if token_m else "",
                }
            )
        return found
    except Exception:
        return []


def _query_process_image_path_win32(pid: int) -> str:
    """Query the live full executable path for a Windows PID via QueryFullProcessImageNameW."""
    if os.name != "nt" or pid <= 0:
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL

        # PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = k32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return ""
        try:
            buf_len = 1024
            buf = ctypes.create_unicode_buffer(buf_len)
            size = wintypes.DWORD(buf_len)
            if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value
            return ""
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return ""


def _detect_loopback_listeners_for_port_win32(req_host: str, req_port: int) -> list[tuple[int, str, str]] | None:
    """
    Fresh kernel-level loopback listener lookup via Win32 iphlpapi.GetExtendedTcpTable + QueryFullProcessImageNameW.
    Returns:
      - list of (pid, exe_path, literal_loopback_addr) for all matching loopback listeners on req_port
      - None if the Win32 API itself could not be invoked (caller may fall back to PowerShell)
    """
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        import socket
        import struct

        iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)
        iphlpapi.GetExtendedTcpTable.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(wintypes.DWORD),
            wintypes.BOOL,
            wintypes.ULONG,
            wintypes.DWORD,
            wintypes.ULONG,
        ]
        iphlpapi.GetExtendedTcpTable.restype = wintypes.DWORD
    except Exception:
        return None

    def _query_table(af: int) -> bytes | None:
        # TCP_TABLE_OWNER_PID_LISTENER = 3, NO_ERROR = 0, ERROR_INSUFFICIENT_BUFFER = 122
        size = wintypes.DWORD(0)
        rc = iphlpapi.GetExtendedTcpTable(None, ctypes.byref(size), False, af, 3, 0)
        if rc not in (0, 122):
            return None
        if size.value < 4:
            return b"\x00\x00\x00\x00"
        for _ in range(3):
            buf = (ctypes.c_ubyte * size.value)()
            rc = iphlpapi.GetExtendedTcpTable(buf, ctypes.byref(size), False, af, 3, 0)
            if rc == 0:
                return bytes(buf)
            if rc != 122:
                return None
        return None

    raw_listeners: list[tuple[int, str]] = []  # (pid, literal_addr)
    seen_pairs: set[tuple[int, str]] = set()

    if req_host in ("localhost", "127.0.0.1"):
        raw4 = _query_table(2)  # AF_INET
        if raw4 is None:
            return None
        count4 = struct.unpack_from("<I", raw4, 0)[0]
        for idx in range(count4):
            off = 4 + idx * 24
            if off + 24 > len(raw4):
                break
            _state, laddr, lport, _raddr, _rport, pid = struct.unpack_from("<6I", raw4, off)
            if socket.ntohs(lport & 0xFFFF) != req_port:
                continue
            ip = socket.inet_ntoa(struct.pack("<I", laddr))
            if ip == "127.0.0.1":
                pair = (int(pid), format_literal_loopback(ip, req_port))
                if pair not in seen_pairs:
                    seen_pairs.add(pair)
                    raw_listeners.append(pair)

    if req_host in ("localhost", "::1"):
        raw6 = _query_table(23)  # AF_INET6
        if raw6 is None:
            return None
        count6 = struct.unpack_from("<I", raw6, 0)[0]
        loopback6 = b"\x00" * 15 + b"\x01"
        for idx in range(count6):
            off = 4 + idx * 56
            if off + 56 > len(raw6):
                break
            addr16 = raw6[off : off + 16]
            _scope, lport = struct.unpack_from("<II", raw6, off + 16)
            pid = struct.unpack_from("<I", raw6, off + 52)[0]
            if socket.ntohs(lport & 0xFFFF) != req_port:
                continue
            if addr16 == loopback6:
                pair = (int(pid), format_literal_loopback("::1", req_port))
                if pair not in seen_pairs:
                    seen_pairs.add(pair)
                    raw_listeners.append(pair)

    exe_by_pid: dict[int, str] = {}
    matched: list[tuple[int, str, str]] = []
    for pid, lit_addr in raw_listeners:
        if pid not in exe_by_pid:
            exe_by_pid[pid] = _query_process_image_path_win32(pid)
        matched.append((pid, exe_by_pid[pid], lit_addr))
    return matched


def discover_ls_candidates(
    paths: RoomPaths,
    *,
    cfg: dict[str, Any] | None = None,
    procs_override: list[dict[str, Any]] | None = None,
) -> tuple[str | None, list[tuple[str, str]]]:
    """
    Pair credentials strictly with a fresh, unambiguous verified (LocalAddress, LocalPort, PID) listener.
    - When env ANTIGRAVITY_LS_ADDRESS + ANTIGRAVITY_CSRF_TOKEN are present:
      performs a fresh OS-level listener-owner + trusted-executable check (via Win32 GetExtendedTcpTable
      + QueryFullProcessImageNameW on Windows, falling back to PowerShell only if Win32 API fails),
      matching ONLY a single unambiguous trusted PID on literal loopback IP (`127.0.0.1:<port>` or `[::1]:<port>`).
      NEVER caches stale PID/port bindings and NEVER sprays env tokens across unrelated ports or ambiguous PIDs.
    - Otherwise uses a single process's own `--csrf_token` strictly on its own literal loopback endpoints.
    """
    del cfg, paths
    env_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    env_token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()

    if env_addr and env_token:
        parsed = parse_loopback_address(env_addr)
        if parsed is None:
            return None, []
        req_host, req_port = parsed

        # Fast fresh kernel verification on Windows (~3ms, zero stale cache, zero PowerShell spawn).
        # Fail closed on API invocation failure rather than falling back to trusted-only process enumeration.
        if procs_override is None and os.name == "nt":
            win_listeners = _detect_loopback_listeners_for_port_win32(req_host, req_port)
            if not win_listeners:
                return None, []
            # Any multi-PID ambiguity on the requested loopback host/port fails closed immediately
            distinct_pids = {m[0] for m in win_listeners}
            if len(distinct_pids) != 1:
                return None, []
            only_exe = win_listeners[0][1]
            if not is_trusted_ls_exe(only_exe):
                return None, []
            win_listeners.sort(key=lambda item: (0 if item[2].startswith("127.0.0.1:") else 1, item[2]))
            return str(Path(only_exe).resolve()), [(win_listeners[0][2], env_token)]

        procs = procs_override if procs_override is not None else detect_running_ls_processes()
        if not procs:
            return None, []

        matched: list[tuple[int, str, str]] = []  # (pid, exe, literal_addr)
        for proc in procs:
            exe = str(proc.get("exe") or "").strip()
            if procs_override is None and not is_trusted_ls_exe(exe):
                continue
            pid = int(proc.get("pid") or 0)
            for ip, port in proc.get("endpoints") or []:
                if int(port) != req_port:
                    continue
                if req_host == "localhost" and ip in ("127.0.0.1", "::1"):
                    matched.append((pid, exe, format_literal_loopback(ip, req_port)))
                elif req_host == ip:
                    matched.append((pid, exe, format_literal_loopback(ip, req_port)))
        # Must map unambiguously to ONE PID (avoid sending env token to a different PID sharing the port on another family)
        distinct_pids = {m[0] for m in matched}
        if len(distinct_pids) != 1:
            return None, []
        # Prefer IPv4 literal 127.0.0.1 if the single PID listens on both IPv4 & IPv6 for the same port
        matched.sort(key=lambda item: (0 if item[2].startswith("127.0.0.1:") else 1, item[2]))
        _, chosen_exe, chosen_literal = matched[0]
        return chosen_exe, [(chosen_literal, env_token)]

    procs = procs_override if procs_override is not None else detect_running_ls_processes()
    if not procs:
        return None, []

    # Fallback: only if a trusted running process carries its own explicit --csrf_token
    token_procs = [p for p in procs if str(p.get("csrf_token") or "").strip()]
    if len(token_procs) != 1:
        return None, []
    p0 = token_procs[0]
    exe = str(p0.get("exe") or "").strip()
    if procs_override is None and not is_trusted_ls_exe(exe):
        return None, []
    tk = str(p0["csrf_token"]).strip()
    cands = [(format_literal_loopback(ip, int(port)), tk) for ip, port in (p0.get("endpoints") or [])]
    return exe, cands


def build_minimal_ls_env(addr: str, token: str, conv_id: str) -> dict[str, str]:
    """Construct a minimal subprocess environment so unrelated secrets from parent env are not leaked."""
    env: dict[str, str] = {}
    for k in _MINIMAL_ENV_KEYS:
        if k in os.environ:
            env[k] = os.environ[k]
    env["ANTIGRAVITY_LS_ADDRESS"] = addr
    env["ANTIGRAVITY_CSRF_TOKEN"] = token
    env["ANTIGRAVITY_CONVERSATION_ID"] = conv_id
    return env


def evaluate_ls_response(
    returncode: int,
    stdout: str,
    *,
    expected_recipient_id: str | None = None,
    expected_content: str | None = None,
) -> tuple[str, str]:
    """
    Strict structured delivery confirmation:
    - Non-zero exit -> ('rejected', 'ls_exit_<code>')
    - JSON dict with error or ok=false/success=false -> ('rejected', ...)
    - Observed Antigravity language_server receipt:
      `{"response": {"sendMessage": {"recipientId": "<conv_id>", "content": "<content>"}}}`
      with strict recipientId and content correlation -> ('delivered', 'ok_send_message_receipt')
    - Explicit positive confirmation (ok=true, success=true, confirmed status, or explicit message_id/messageId) -> ('delivered', ...)
    - Generic echo-only fields (id, cascadeId, conversationId, conversation_id), empty output,
      unrecognized plain text, or `{}` -> ('unknown', ...) so uncertain results are never reported
      delivered or blindly retried.
    """
    if returncode != 0:
        return "rejected", f"ls_exit_{returncode}"
    text = (stdout or "").strip()
    if not text:
        return "unknown", "ls_unconfirmed_empty_output"
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        return "unknown", "ls_unconfirmed_non_json"
    if not isinstance(obj, dict):
        return "unknown", "ls_unconfirmed_json_type"
    if obj.get("error"):
        return "rejected", "ls_json_error"
    resp = obj.get("response")
    if isinstance(resp, dict) and resp.get("error"):
        return "rejected", "ls_json_error"
    if obj.get("ok") is False or obj.get("success") is False:
        return "rejected", "ls_json_rejected"

    if isinstance(resp, dict):
        sm = resp.get("sendMessage")
        if isinstance(sm, dict):
            rec_id = sm.get("recipientId")
            rec_content = sm.get("content")
            if isinstance(rec_id, str) and rec_id.strip() and isinstance(rec_content, str):
                if expected_recipient_id is not None and rec_id.strip() != expected_recipient_id.strip():
                    return "unknown", "ls_receipt_recipient_mismatch"
                if expected_content is not None:
                    if rec_content != expected_content:
                        return "unknown", "ls_receipt_content_mismatch"
                elif not rec_content:
                    return "unknown", "ls_unconfirmed_empty_receipt_content"
                return "delivered", "ok_send_message_receipt"

    if obj.get("ok") is True or obj.get("success") is True:
        return "delivered", "ok_json"
    status_val = str(obj.get("status") or "").strip().lower()
    if status_val in _CONFIRM_STATUS_VALUES:
        return "delivered", f"ok_status_{status_val}"
    for key in _CONFIRM_MESSAGE_ID_KEYS:
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            return "delivered", f"ok_id_{key}"
    return "unknown", "ls_unconfirmed_json"


def push_to_conversation(
    paths: RoomPaths,
    *,
    conversation_id: str,
    title: str,
    content: str,
    runner: Callable[..., Any] | None = None,
    candidates_override: tuple[str | None, list[tuple[str, str]]] | None = None,
    stop_event: threading.Event | None = None,
    revalidate_fn: Callable[[], str | None] | None = None,
) -> tuple[str, str]:
    """
    Push a message directly into an Antigravity conversation via `language_server agentapi send-message`.
    Returns (outcome, bounded_info):
    - 'delivered': confirmed via structured positive receipt
    - 'skipped': revoked/paused/disabled by revalidate_fn before attempt
    - 'not_attempted': LS unavailable or cancelled before launch
    - 'rejected': explicit non-zero or structured error rejection
    - 'unknown': timeout or unconfirmed exit-0 output (stops immediately, NEVER retries other ports!)
    """
    conv_id = (conversation_id or "").strip()
    if not is_valid_conversation_id(conv_id):
        return "rejected", "invalid_conversation_id"

    ls_exe, candidates = (
        candidates_override if candidates_override is not None else discover_ls_candidates(paths)
    )
    if not ls_exe:
        return "not_attempted", "language_server_unavailable"
    if candidates_override is None and not is_trusted_ls_exe(ls_exe):
        return "not_attempted", "untrusted_language_server_exe"
    if not candidates:
        return "not_attempted", "language_server_no_bound_endpoint"

    safe_title = re.sub(r"[\r\n]+", " ", (title or "AI Roundtable")).strip()[:160]
    safe_content = str(content or "")
    if safe_content.startswith("-"):
        safe_content = "[Roundtable]\n" + safe_content

    run_fn = runner or subprocess.run
    last_err = "push_rejected"
    for addr, token in candidates:
        if stop_event is not None and stop_event.is_set():
            return "not_attempted", "cancelled"
        if revalidate_fn is not None:
            reject_reason = revalidate_fn()
            if reject_reason is not None:
                return "skipped", reject_reason
        if parse_loopback_address(addr) is None:
            continue
        env = build_minimal_ls_env(addr, token, conv_id)
        kwargs: dict[str, Any] = {
            "env": env,
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": SUBPROCESS_TIMEOUT_SEC,
        }
        if os.name == "nt" and runner is None:
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        try:
            proc = run_fn(
                [ls_exe, "agentapi", "send-message", f"--title={safe_title}", conv_id, safe_content],
                **kwargs,
            )
            outcome, info = evaluate_ls_response(
                int(getattr(proc, "returncode", 1)),
                str(getattr(proc, "stdout", "") or ""),
                expected_recipient_id=conv_id,
                expected_content=safe_content,
            )
            if outcome == "delivered":
                _record_verified_address(paths, addr)
                return "delivered", f"delivered:{addr}"
            if outcome == "unknown":
                # Uncertain outcome: stop immediately, do NOT try another port
                return "unknown", info
            last_err = info
        except subprocess.TimeoutExpired:
            return "unknown", "timeout_outcome_unknown"
        except OSError as exc:
            last_err = type(exc).__name__
            continue
        except Exception as exc:
            return "unknown", type(exc).__name__
    return "rejected", last_err


@contextlib.contextmanager
def _open_queue_db(paths: RoomPaths) -> Iterator[sqlite3.Connection]:
    ensure_room(paths)
    conn = sqlite3.connect(queue_db_path(paths), timeout=5.0)
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS agy_push_queue ("
            "id TEXT PRIMARY KEY, schema_version INTEGER NOT NULL, room TEXT NOT NULL, "
            "seq INTEGER NOT NULL, target_name TEXT NOT NULL, conversation_id TEXT NOT NULL, "
            "title TEXT NOT NULL, content TEXT NOT NULL, status TEXT NOT NULL, "
            "error TEXT, created REAL NOT NULL, updated REAL NOT NULL)"
        )
        conn.commit()
        with conn:
            yield conn
    finally:
        conn.close()


def make_delivery_id(room: str, seq: int, conversation_id: str) -> str:
    raw = f"agy:v{QUEUE_SCHEMA_VERSION}:{room}:{seq}:{conversation_id}"
    if len(raw) <= 128:
        return raw
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    return f"agy:v{QUEUE_SCHEMA_VERSION}:{seq}:{digest}"


def enqueue_pending_push(
    paths: RoomPaths,
    *,
    seq: int,
    target_name: str,
    conversation_id: str,
    title: str,
    content: str,
    error: str = "queued",
) -> tuple[str, str]:
    """Idempotently enqueue a pending Antigravity push into versioned state/agy_push_v1.sqlite."""
    did = make_delivery_id(paths.room, seq, conversation_id)
    now = time.time()
    with _open_queue_db(paths) as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute("SELECT status FROM agy_push_queue WHERE id = ?", (did,)).fetchone()
        if existing is not None:
            return did, f"duplicate:{existing[0]}"
        conn.execute(
            "INSERT INTO agy_push_queue VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                did,
                QUEUE_SCHEMA_VERSION,
                paths.room,
                int(seq),
                target_name,
                conversation_id,
                title,
                content,
                "queued",
                error,
                now,
                now,
            ),
        )
    return did, "queued"


def recover_inflight_sending(paths: RoomPaths) -> int:
    """Mark any interrupted 'sending' rows as 'unknown' so uncertain sends are never blindly retried."""
    if not queue_db_path(paths).is_file():
        return 0
    now = time.time()
    with _open_queue_db(paths) as conn:
        cur = conn.execute(
            "UPDATE agy_push_queue SET status = 'unknown', error = 'worker_stopped_during_send', updated = ? "
            "WHERE status = 'sending'",
            (now,),
        )
        return int(cur.rowcount or 0)


def _revalidate_push_target(paths: RoomPaths, target_name: str, conversation_id: str) -> str | None:
    """Re-read fresh config and directory immediately before sending; return reject reason or None."""
    cfg = load_agy_config(paths)
    if not cfg.get("enabled", False):
        return "adapter_disabled"
    sessions = core.load_directory(paths)
    sess = next((v for k, v in sessions.items() if k.lower() == target_name.lower()), None)
    if not sess:
        return "session_not_found"
    if core.normalize_platform(sess.get("platform")) != "Antigravity":
        return "platform_mismatch"
    if not sess.get("standby_enabled", True):
        return "standby_disabled"
    cur_sid = str(sess.get("session_id") or "").strip()
    if cur_sid != conversation_id or not is_valid_conversation_id(cur_sid):
        return "session_id_mismatch"
    if not cfg.get("push_all_agy_targets", True):
        mr = core.get_main_router(paths, sessions_cache=sessions)
        if not mr or mr["name"].lower() != target_name.lower():
            return "router_only_mode"
    return None


def flush_pending_pushes(
    paths: RoomPaths,
    *,
    runner: Callable[..., Any] | None = None,
    candidates_override: tuple[str | None, list[tuple[str, str]]] | None = None,
    discover_fn: Callable[[RoomPaths], tuple[str | None, list[tuple[str, str]]]] | None = None,
    stop_event: threading.Event | None = None,
    lock_wait_sec: float = 2.0,
    already_locked: bool = False,
) -> dict[str, Any]:
    """
    Atomically claim and flush queued Antigravity pushes using `.agy_push_worker.lock`.
    Runs potentially slow endpoint discovery OUTSIDE the SQLite transaction, then performs
    final authorization re-check right before marking `sending` AND before each candidate attempt.
    """
    summary = {"delivered": 0, "skipped": 0, "rejected": 0, "unknown": 0, "remaining": 0, "lock_busy": False}
    if not queue_db_path(paths).is_file():
        return summary

    def _run_flush() -> dict[str, Any]:
        recover_inflight_sending(paths)
        while True:
            if stop_event is not None and stop_event.is_set():
                break

            # Phase 1: peek next queued item (no lock held across discovery subprocess)
            with _open_queue_db(paths) as conn:
                row = conn.execute(
                    "SELECT id, target_name, conversation_id, title, content FROM agy_push_queue "
                    "WHERE status = 'queued' ORDER BY created ASC LIMIT 1"
                ).fetchone()
            if not row:
                break
            did, t_name, conv_id, title, content = row

            # Fast pre-check so revoked items do not even trigger endpoint discovery
            pre_reject = _revalidate_push_target(paths, t_name, conv_id)
            if pre_reject is not None:
                with _open_queue_db(paths) as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    conn.execute(
                        "UPDATE agy_push_queue SET status = 'skipped', error = ?, updated = ? WHERE id = ? AND status = 'queued'",
                        (pre_reject, time.time(), did),
                    )
                summary["skipped"] += 1
                continue

            # Phase 2: endpoint discovery OUTSIDE DB transaction (may take up to 5s)
            if candidates_override is not None:
                ls_exe, candidates = candidates_override
            elif discover_fn is not None:
                ls_exe, candidates = discover_fn(paths)
            else:
                ls_exe, candidates = discover_ls_candidates(paths)

            if stop_event is not None and stop_event.is_set():
                break

            # Phase 3: FINAL post-discovery authorization check right before marking 'sending'
            with _open_queue_db(paths) as conn:
                conn.execute("BEGIN IMMEDIATE")
                post_reject = _revalidate_push_target(paths, t_name, conv_id)
                if post_reject is not None:
                    conn.execute(
                        "UPDATE agy_push_queue SET status = 'skipped', error = ?, updated = ? WHERE id = ? AND status = 'queued'",
                        (post_reject, time.time(), did),
                    )
                    summary["skipped"] += 1
                    continue
                if not ls_exe or not candidates:
                    break
                cur = conn.execute(
                    "UPDATE agy_push_queue SET status = 'sending', updated = ? WHERE id = ? AND status = 'queued'",
                    (time.time(), did),
                )
                if cur.rowcount == 0:
                    continue

            discover_err: str | None = None
            if candidates_override is not None:
                send_candidates = candidates_override
            elif discover_fn is not None:
                try:
                    send_candidates = discover_fn(paths)
                except Exception as exc:
                    send_candidates = None
                    discover_err = f"discover_error:{type(exc).__name__}"
            else:
                send_candidates = None

            if discover_err is not None:
                outcome, info = "not_attempted", discover_err
            else:
                outcome, info = push_to_conversation(
                    paths,
                    conversation_id=conv_id,
                    title=title,
                    content=content,
                    runner=runner,
                    candidates_override=send_candidates,
                    stop_event=stop_event,
                    revalidate_fn=lambda tn=t_name, cid=conv_id: _revalidate_push_target(paths, tn, cid),
                )
            now = time.time()
            with _open_queue_db(paths) as conn:
                if outcome == "delivered":
                    conn.execute(
                        "UPDATE agy_push_queue SET status = 'delivered', error = NULL, updated = ? WHERE id = ?",
                        (now, did),
                    )
                    summary["delivered"] += 1
                elif outcome == "skipped":
                    conn.execute(
                        "UPDATE agy_push_queue SET status = 'skipped', error = ?, updated = ? WHERE id = ?",
                        (info, now, did),
                    )
                    summary["skipped"] += 1
                elif outcome == "not_attempted":
                    conn.execute(
                        "UPDATE agy_push_queue SET status = 'queued', error = ?, updated = ? WHERE id = ?",
                        (info, now, did),
                    )
                    break
                elif outcome == "rejected":
                    conn.execute(
                        "UPDATE agy_push_queue SET status = 'rejected', error = ?, updated = ? WHERE id = ?",
                        (info, now, did),
                    )
                    summary["rejected"] += 1
                else:
                    conn.execute(
                        "UPDATE agy_push_queue SET status = 'unknown', error = ?, updated = ? WHERE id = ?",
                        (info, now, did),
                    )
                    summary["unknown"] += 1

        with _open_queue_db(paths) as conn:
            rem = conn.execute("SELECT COUNT(*) FROM agy_push_queue WHERE status = 'queued'").fetchone()[0]
            summary["remaining"] = int(rem)
        return summary

    if already_locked:
        return _run_flush()

    lock_file = paths.state_dir / ".agy_push_worker.lock"
    with file_lock(
        lock_file,
        blocking=lock_wait_sec > 0,
        timeout_sec=max(0.05, lock_wait_sec),
        raise_on_timeout=False,
    ) as got_lock:
        if not got_lock:
            summary["lock_busy"] = True
            return summary
        return _run_flush()


def resolve_agy_push_targets(
    paths: RoomPaths,
    record: dict[str, Any],
    recipient: dict[str, Any],
    cfg: dict[str, Any],
) -> list[tuple[str, str]]:
    if not cfg.get("enabled", False):
        return []
    sessions = core.load_directory(paths)
    sender_up = str(record.get("from") or "").strip().upper()
    orig_up = str(record.get("original_from") or "").strip().upper()
    exclude = {x for x in (sender_up, orig_up) if x}

    push_all = bool(cfg.get("push_all_agy_targets", True))
    main_router = core.get_main_router(paths, sessions_cache=sessions)

    raw_names: list[str] = list(record.get("recipients") or [])
    if not raw_names:
        t_name = str(recipient.get("name") or record.get("to") or "").strip()
        if t_name.upper() == "ALL" and not record.get("mention_scoped"):
            if push_all:
                raw_names = [
                    k for k, v in sessions.items() if core.normalize_platform(v.get("platform")) == "Antigravity"
                ]
            elif main_router:
                raw_names = [main_router["name"]]
        elif t_name:
            raw_names = [t_name]

    sess_by_low = {k.lower(): (k, v) for k, v in sessions.items()}
    targets: list[tuple[str, str]] = []
    seen: set[str] = set()
    for name in raw_names:
        low = str(name).strip().lower()
        if not low or low.upper() in exclude or low in seen or low not in sess_by_low:
            continue
        canon, info = sess_by_low[low]
        if core.normalize_platform(info.get("platform")) != "Antigravity":
            continue
        if not push_all and (not main_router or main_router["name"].lower() != low):
            continue
        if not info.get("standby_enabled", True):
            continue
        sid = str(info.get("session_id") or "").strip()
        if not is_valid_conversation_id(sid):
            continue
        seen.add(low)
        targets.append((canon, sid))
    return targets


def notify_antigravity_targets(
    paths: RoomPaths,
    record: dict[str, Any],
    recipient: dict[str, Any],
    dropped: list[str],
    *,
    runner: Callable[..., Any] | None = None,
    candidates_override: tuple[str | None, list[tuple[str, str]]] | None = None,
) -> list[str]:
    """Delivery hook registered on core. Enqueues into versioned agy_push_v1.sqlite and attempts locked flush."""
    del dropped
    cfg = load_agy_config(paths)
    if not cfg.get("enabled", False):
        return []
    targets = resolve_agy_push_targets(paths, record, recipient, cfg)
    if not targets:
        return []

    seq = int(record.get("seq", 0))
    sender = str(record.get("from") or "?")
    formatted = core.format_delivery(record, room=paths.room)
    enqueued_names: list[str] = []
    for t_name, conv_id in targets:
        title = f"AI Roundtable ({paths.room}): {sender} -> {t_name}"
        _, status = enqueue_pending_push(
            paths,
            seq=seq,
            target_name=t_name,
            conversation_id=conv_id,
            title=title,
            content=formatted,
            error="pending_flush",
        )
        if status == "queued":
            enqueued_names.append(t_name)

    if not enqueued_names:
        return []

    res = flush_pending_pushes(
        paths,
        runner=runner,
        candidates_override=candidates_override,
        lock_wait_sec=0.2,
    )
    if res["delivered"] > 0:
        return [f"agy_delivered:{res['delivered']}"]
    return [f"agy_queued:{','.join(enqueued_names)}"]


def agy_bridge_status(paths: RoomPaths) -> dict[str, Any]:
    """Safe status summary without ever exposing CSRF tokens."""
    cfg = load_agy_config(paths)
    procs = detect_running_ls_processes()
    _, bound_cands = discover_ls_candidates(paths, cfg=cfg, procs_override=procs)
    env_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    env_ready = bool(parse_loopback_address(env_addr) and os.environ.get("ANTIGRAVITY_CSRF_TOKEN"))
    counts: dict[str, int] = {}
    if queue_db_path(paths).is_file():
        with _open_queue_db(paths) as conn:
            counts = {
                str(k): int(v)
                for k, v in conn.execute("SELECT status, COUNT(*) FROM agy_push_queue GROUP BY status")
            }
    return {
        "enabled": cfg["enabled"],
        "watched_room": paths.room,
        "push_all_agy_targets": cfg["push_all_agy_targets"],
        "ls_running_trusted": bool(procs),
        "trusted_ls_count": len(procs),
        "bound_endpoints": [addr for addr, _ in bound_cands],
        "env_credentials_present": env_ready,
        "env_ls_address": env_addr if parse_loopback_address(env_addr) else None,
        "last_verified_address": cfg["last_verified_address"] or None,
        "last_verified_at": cfg["last_verified_at"] or None,
        "queue_schema_version": QUEUE_SCHEMA_VERSION,
        "queue_counts": counts,
        "pending_push_count": int(counts.get("queued", 0)),
        "config_path": str(config_path(paths)),
        "queue_db_path": str(queue_db_path(paths)),
    }


class AntigravityPushSupervisor:
    """
    Lightweight background flusher attached to an Antigravity-hosted `roundtable-mcp` process.
    Watches the MCP server's configured room (`paths.room`), flushes `agy_push_v1.sqlite`
    using in-memory credentials with `.agy_push_worker.lock`, checks `stop_event` between
    every attempt, and exits cleanly on MCP stdin EOF.
    """

    def __init__(
        self,
        paths: RoomPaths,
        *,
        poll_sec: float = 0.5,
        runner: Callable[..., Any] | None = None,
        candidates_override: tuple[str | None, list[tuple[str, str]]] | None = None,
    ) -> None:
        self.paths = paths
        self.poll_sec = poll_sec
        self.runner = runner
        self.candidates_override = candidates_override
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None

    def _has_credentials(self) -> bool:
        if self.candidates_override is not None:
            return bool(self.candidates_override[0] and self.candidates_override[1])
        env_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
        return bool(parse_loopback_address(env_addr) and os.environ.get("ANTIGRAVITY_CSRF_TOKEN"))

    def _run_loop(self) -> None:
        lock_file = self.paths.state_dir / ".agy_push_worker.lock"
        while not self.stop_event.is_set():
            with file_lock(lock_file, blocking=False, raise_on_timeout=False) as got_lock:
                if not got_lock:
                    if self.stop_event.wait(max(0.1, self.poll_sec)):
                        break
                    continue
                recover_inflight_sending(self.paths)
                while not self.stop_event.is_set():
                    cfg = load_agy_config(self.paths)
                    if cfg.get("enabled", False) and queue_db_path(self.paths).is_file():
                        flush_pending_pushes(
                            self.paths,
                            runner=self.runner,
                            candidates_override=self.candidates_override,
                            stop_event=self.stop_event,
                            already_locked=True,
                        )
                    if self.stop_event.wait(max(0.05, self.poll_sec)):
                        break
                break

    def start(self) -> bool:
        if not self._has_credentials():
            return False
        if self.thread is not None and self.thread.is_alive():
            return True
        self.thread = threading.Thread(
            target=self._run_loop,
            daemon=True,
            name=f"agy-push-{self.paths.room}",
        )
        self.thread.start()
        return True

    def stop(self, timeout_sec: float = SUBPROCESS_TIMEOUT_SEC + 2.0) -> None:
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=timeout_sec)


def run_agy_daemon(
    paths: RoomPaths,
    *,
    poll_sec: float = 0.5,
    stop_event: threading.Event | None = None,
    runner: Callable[..., Any] | None = None,
    candidates_override: tuple[str | None, list[tuple[str, str]]] | None = None,
) -> int:
    """
    Foreground Antigravity push worker daemon intended to run as an official Antigravity
    Plugin Sidecar (`plugins/ai-roundtable/sidecars/push_worker/sidecar.json`), where
    Antigravity injects `ANTIGRAVITY_LS_ADDRESS` and `ANTIGRAVITY_CSRF_TOKEN` in memory.
    Never prints or persists tokens; all diagnostics go to stderr.
    """
    ensure_room(paths)
    ev = stop_event or threading.Event()

    if stop_event is None and threading.current_thread() is threading.main_thread():
        def _handle_signal(_signum: int, _frame: Any) -> None:
            ev.set()

        for sig_name in ("SIGINT", "SIGTERM"):
            sig = getattr(signal, sig_name, None)
            if sig is not None:
                try:
                    signal.signal(sig, _handle_signal)
                except (ValueError, OSError):
                    pass

    lock_file = paths.state_dir / ".agy_push_worker.lock"
    logged_waiting = False
    while not ev.is_set():
        with file_lock(lock_file, blocking=False, raise_on_timeout=False) as got_lock:
            if not got_lock:
                if not logged_waiting:
                    print("[INFO] Antigravity push worker lock busy; standby waiting.", file=sys.stderr, flush=True)
                    logged_waiting = True
                if ev.wait(max(0.1, poll_sec)):
                    break
                continue
            logged_waiting = False
            recovered = recover_inflight_sending(paths)
            print(
                f"[OK] AI Roundtable Antigravity push daemon running (room={paths.room}, recovered_unknown={recovered})",
                file=sys.stderr,
                flush=True,
            )
            while not ev.is_set():
                try:
                    cfg = load_agy_config(paths)
                    if cfg.get("enabled", False) and queue_db_path(paths).is_file():
                        flush_pending_pushes(
                            paths,
                            runner=runner,
                            candidates_override=candidates_override,
                            stop_event=ev,
                            already_locked=True,
                        )
                except Exception as exc:
                    print(f"[WARN] Antigravity push cycle error: {type(exc).__name__}", file=sys.stderr, flush=True)
                if ev.wait(max(0.05, poll_sec)):
                    break
            break
    return 0
