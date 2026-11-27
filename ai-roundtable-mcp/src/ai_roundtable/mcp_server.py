"""Zero-dependency standard MCP stdio server for AI Roundtable."""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import sys
from typing import Any

from ai_roundtable import RoundtableError, __version__
from ai_roundtable import core
from ai_roundtable.storage import DEFAULT_ROOM, get_room_paths, list_rooms, resolve_home

SERVER_INFO = {"name": "ai-roundtable", "version": __version__}

_ROOM_PROP = {
    "type": "string",
    "description": "Optional room name for multi-project isolation (defaults to the server's configured room).",
}
_MAX_CHARS_PROP = {
    "type": "integer",
    "default": 12000,
    "description": "Response JSON character budget (0 = unlimited).",
}

_BASE_TOOLS: list[dict[str, Any]] = [
    {
        "name": "roundtable_register",
        "description": "Register or update this session's name, platform (Antigravity, Claude, Codex, Hermes), duty, and optional session_id in the Roundtable directory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Unique human-readable session name."},
                "platform": {
                    "type": "string",
                    "enum": ["Antigravity", "Claude", "Codex", "Hermes", "Other"],
                    "description": "Host platform for this session.",
                },
                "duty": {"type": "string", "default": "", "description": "Concise description of what this session owns."},
                "session_id": {"type": "string", "default": "", "description": "Optional platform thread/conversation ID."},
                "hermes_profile": {"type": "string", "default": "", "description": "Optional Hermes profile name (e.g. default, gemini)."},
                "hermes_auto_wake": {"type": "boolean", "description": "Optional flag enabling automatic Hermes wakeup for this session."},
                "standby_enabled": {"type": "boolean", "default": True},
                "is_router": {"type": "boolean", "description": "Set true to designate this session as the room's Main Router."},
            },
            "required": ["name", "platform"],
        },
    },
    {
        "name": "roundtable_relay",
        "description": "Main Router forwarding tool: relay a message from one session to another session or group while preserving original sender metadata.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "router": {"type": "string", "description": "Main Router session name."},
                "to": {"type": "string", "description": "Target session name or group name/ID."},
                "original_from": {"type": "string", "default": "", "description": "Original author session name."},
                "original_seq": {"type": "integer", "description": "Optional message seq to quote from room history."},
                "original_message": {"type": "string", "default": "", "description": "Original message body (optional if original_seq is supplied)."},
                "note": {"type": "string", "default": "", "description": "Optional brief routing note."},
                "group": {"type": "string", "default": "", "description": "Optional explicit target group ID or name."},
            },
            "required": ["router", "to"],
        },
    },
    {
        "name": "roundtable_directory",
        "description": "List registered Roundtable sessions, their platforms, duties, and standby status.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "include_paused": {"type": "boolean", "default": False, "description": "Include sessions with standby_enabled=false."},
                "platform": {"type": "string", "default": "", "description": "Optional platform filter."},
            },
        },
    },
    {
        "name": "roundtable_groups",
        "description": "List, create/update, or delete topic groups in the Roundtable room.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "upsert", "delete"], "default": "list"},
                "group_id": {"type": "string", "default": ""},
                "name": {"type": "string", "default": ""},
                "topic": {"type": "string", "default": ""},
                "members": {"type": "array", "items": {"type": "string"}},
                "aliases": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    {
        "name": "roundtable_speak",
        "description": (
            "Send a structured message to a session, group, or ALL. "
            "When to='ALL' and message explicitly mentions @SessionName (without @ALL/@everyone), delivery auto-scopes to mentioned sessions only."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "sender": {"type": "string", "description": "Your registered session name."},
                "message": {"type": "string", "description": "Message body (supports Markdown, multiline, @mentions)."},
                "to": {"type": "string", "default": "ALL", "description": "Target session name, group name/ID, platform, or ALL."},
                "group": {"type": "string", "default": "", "description": "Optional explicit target group ID or name."},
                "sender_platform": {"type": "string", "default": ""},
                "sender_duty": {"type": "string", "default": ""},
                "attachments": {"type": "array", "items": {"type": "string"}, "description": "Optional local file paths to attach."},
                "links": {"type": "array", "items": {"type": "string"}, "description": "Optional URLs to attach."},
            },
            "required": ["sender", "message"],
        },
    },
    {
        "name": "roundtable_inbox",
        "description": "Check unread Roundtable messages for a session (non-blocking) and optionally advance its read cursor.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Session name whose inbox to check."},
                "since_seq": {"type": "integer", "description": "Optional explicit sequence cursor override."},
                "direct_only": {"type": "boolean", "default": False, "description": "Only return direct --to and explicit @mention messages."},
                "mark_read": {"type": "boolean", "default": True, "description": "Advance read cursor to the latest returned message."},
                "limit": {"type": "integer", "default": 20},
            },
            "required": ["name"],
        },
    },
    {
        "name": "roundtable_wait",
        "description": "Wait up to 60 seconds for a new message addressed to this session. For indefinite background standby, run CLI `roundtable listen --timeout 0`.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Session name waiting for replies."},
                "timeout_sec": {"type": "integer", "default": 30, "description": "Wait timeout in seconds (clamped to 1..60)."},
                "since_seq": {"type": "integer", "description": "Optional explicit sequence cursor override."},
                "direct_only": {"type": "boolean", "default": False},
            },
            "required": ["name"],
        },
    },
    {
        "name": "roundtable_history",
        "description": "Inspect recent messages in the Roundtable room.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 15},
                "actor": {"type": "string", "default": "", "description": "Optional filter matching sender or recipient name."},
            },
        },
    },
    {
        "name": "roundtable_standby",
        "description": "Enable or disable standby status for a session (paused sessions are hidden from active rosters and skipped by delivery).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "enabled": {"type": "boolean"},
            },
            "required": ["name", "enabled"],
        },
    },
    {
        "name": "roundtable_status",
        "description": "Inspect Roundtable room health, active/paused session counts, listeners, cursors, and available rooms.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "roundtable_rooms",
        "description": "List available Roundtable rooms under the current data home.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _build_tools() -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = []
    for raw in _BASE_TOOLS:
        t = copy.deepcopy(raw)
        props = t["inputSchema"].setdefault("properties", {})
        if t["name"] != "roundtable_rooms":
            props["room"] = copy.deepcopy(_ROOM_PROP)
        props["max_response_chars"] = copy.deepcopy(_MAX_CHARS_PROP)
        tools.append(t)
    return tools


TOOLS = _build_tools()


def _serialize_with_budget(payload: Any, max_chars: int) -> str:
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    trimmed = text[: max(200, max_chars - 80)]
    return trimmed + "\n... [truncated due to max_response_chars budget]"


def _is_bound_router(paths: Any, bound_identity: str | None) -> bool:
    if not bound_identity:
        return False
    mr = core.get_main_router(paths)
    return bool(mr and mr["name"].lower() == bound_identity.strip().lower())


def _dispatch_tool(
    home: Path,
    default_room: str,
    name: str,
    args: dict[str, Any],
    *,
    bound_identity: str | None = None,
) -> Any:
    room = str(args.get("room") or default_room)
    paths = get_room_paths(home, room)

    if name == "roundtable_rooms":
        return {"home": str(home), "default_room": default_room, "rooms": list_rooms(home)}

    if name == "roundtable_register":
        target_name = str(args["name"]).strip()
        req_router = args.get("is_router")
        existing_router = core.get_main_router(paths)
        if bound_identity:
            is_router_caller = _is_bound_router(paths, bound_identity)
            if target_name.lower() != bound_identity.strip().lower() and not is_router_caller:
                raise RoundtableError(
                    f"Bound caller '{bound_identity}' cannot register or overwrite another session '{target_name}'."
                )
            if req_router is True and existing_router is not None and not is_router_caller:
                raise RoundtableError(
                    f"Only the current Main Router ('{existing_router['name']}') or operator CLI/Dashboard may reassign Main Router."
                )
            if req_router is False and existing_router is not None and existing_router["name"].lower() == target_name.lower() and not is_router_caller:
                raise RoundtableError("Only the current Main Router or operator CLI/Dashboard may unset Main Router.")
        else:
            # Unbound MCP channel cannot claim or change Main Router role; use operator CLI/Dashboard or bound identity
            if req_router is not None:
                raise RoundtableError(
                    "Unbound MCP callers cannot assign or change Main Router; designate the Main Router via CLI (`roundtable set-router`), Dashboard, or a bound MCP server (`--identity`)."
                )
        entry = core.register_session(
            paths,
            name=target_name,
            platform=str(args["platform"]),
            duty=str(args.get("duty") or ""),
            session_id=str(args.get("session_id") or ""),
            hermes_profile=str(args.get("hermes_profile") or "") or None,
            hermes_auto_wake=args.get("hermes_auto_wake"),
            standby_enabled=bool(args.get("standby_enabled", True)),
            is_router=req_router,
        )
        return {"ok": True, "room": paths.room, "caller_verified": bool(bound_identity), "session": entry}

    if name == "roundtable_relay":
        res = core.relay(
            paths,
            router_name=str(args["router"]),
            to=str(args["to"]),
            original_from=str(args.get("original_from") or ""),
            original_seq=args.get("original_seq"),
            original_message=str(args.get("original_message") or "") or None,
            note=str(args.get("note") or ""),
            group=str(args.get("group") or "") or None,
            bound_sender=bound_identity,
        )
        rec = res["record"]
        return {
            "ok": True,
            "room": paths.room,
            "seq": rec["seq"],
            "from": rec["from"],
            "router_verified": bool(rec.get("sender_verified", False)),
            "original_from": rec.get("original_from", ""),
            "source_verified": res["source_verified"],
            "to": rec["to"],
            "effective_recipients": res["effective_recipients"],
            "dropped_count": len(res["dropped"]),
            "adapter_notifications": res["adapter_notifications"],
        }

    if name == "roundtable_directory":
        include_paused = bool(args.get("include_paused", False))
        plat_filter = str(args.get("platform") or "").strip().lower()
        sessions = core.load_directory(paths)
        main_router = core.get_main_router(paths, sessions_cache=sessions)
        out: list[dict[str, Any]] = []
        for s_name, info in sessions.items():
            if not include_paused and info.get("standby_enabled") is False:
                continue
            if plat_filter and str(info.get("platform", "")).lower() != plat_filter:
                continue
            out.append(
                {
                    "name": s_name,
                    "platform": info.get("platform", "Other"),
                    "duty": info.get("duty", ""),
                    "is_router": bool(info.get("is_router", False)),
                    "standby_enabled": bool(info.get("standby_enabled", True)),
                    "updated_at": info.get("updated_at", ""),
                }
            )
        return {
            "room": paths.room,
            "main_router": main_router["name"] if main_router else None,
            "count": len(out),
            "sessions": out,
        }

    if name == "roundtable_groups":
        action = str(args.get("action") or "list").lower()
        if action == "list":
            return {"room": paths.room, "groups": core.load_groups(paths)}
        if not _is_bound_router(paths, bound_identity):
            raise RoundtableError(
                "Managing groups via MCP requires a bound Main Router identity (`--identity <MainRouter>`); "
                "otherwise manage groups via operator CLI or Dashboard."
            )
        if action == "upsert":
            grp = core.upsert_group(
                paths,
                name=str(args.get("name") or ""),
                members=list(args.get("members") or []),
                topic=str(args.get("topic") or ""),
                group_id=str(args.get("group_id") or "") or None,
                aliases=args.get("aliases"),
            )
            return {"ok": True, "room": paths.room, "group": grp}
        if action == "delete":
            gid = str(args.get("group_id") or "")
            if not gid:
                raise RoundtableError("group_id is required for action='delete'.")
            deleted = core.delete_group(paths, gid)
            return {"ok": deleted, "room": paths.room, "group_id": gid}
        raise RoundtableError(f"Unsupported groups action: {action}")

    if name == "roundtable_speak":
        res = core.speak(
            paths,
            sender_name=str(args["sender"]),
            message=str(args["message"]),
            to=str(args.get("to") or "") or None,
            group=str(args.get("group") or "") or None,
            sender_platform=str(args.get("sender_platform") or "") or None,
            sender_duty=str(args.get("sender_duty") or "") or None,
            attachments=list(args.get("attachments") or []),
            links=list(args.get("links") or []),
            bound_sender=bound_identity,
        )
        rec = res["record"]
        return {
            "ok": True,
            "room": paths.room,
            "seq": rec["seq"],
            "from": rec["from"],
            "sender_verified": bool(rec.get("sender_verified", False)),
            "to": rec["to"],
            "mention_scoped": res["mention_scoped"],
            "routed_to_main": res.get("routed_to_main", False),
            "effective_recipients": res["effective_recipients"],
            "dropped_count": len(res["dropped"]),
            "adapter_notifications": res["adapter_notifications"],
        }

    if name == "roundtable_inbox":
        return core.check_inbox(
            paths,
            name=str(args["name"]),
            since_seq=args.get("since_seq"),
            direct_only=bool(args.get("direct_only", False)),
            mark_read=bool(args.get("mark_read", True)),
            limit=int(args.get("limit", 20)),
        )

    if name == "roundtable_wait":
        timeout = max(1, min(60, int(args.get("timeout_sec", 30))))
        return core.wait_for_messages(
            paths,
            name=str(args["name"]),
            since_seq=args.get("since_seq"),
            timeout_sec=timeout,
            direct_only=bool(args.get("direct_only", False)),
        )

    if name == "roundtable_history":
        msgs = core.get_history(
            paths,
            limit=int(args.get("limit", 15)),
            actor=str(args.get("actor") or "") or None,
        )
        return {"room": paths.room, "count": len(msgs), "messages": msgs}

    if name == "roundtable_standby":
        target_name = str(args["name"]).strip()
        is_self = bool(bound_identity and target_name.lower() == bound_identity.strip().lower())
        if not is_self and not _is_bound_router(paths, bound_identity):
            raise RoundtableError(
                "Changing another session's standby via MCP requires a bound Main Router identity (`--identity <MainRouter>`); "
                "otherwise use operator CLI or Dashboard."
            )
        entry = core.set_standby(paths, target_name, bool(args["enabled"]))
        return {"ok": True, "room": paths.room, "session": entry}

    if name == "roundtable_status":
        return core.get_status(paths)

    raise KeyError(f"Unknown tool: {name}")


def handle_message(
    home: Path,
    default_room: str,
    msg: dict[str, Any],
    *,
    bound_identity: str | None = None,
) -> dict[str, Any] | None:
    msg_id = msg.get("id")
    method = msg.get("method", "")
    params = msg.get("params") or {}

    if method == "notifications/initialized":
        return None
    if method == "initialize":
        proto = params.get("protocolVersion") or "2024-11-05"
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        tname = params.get("name", "")
        targs = params.get("arguments") or {}
        try:
            payload = _dispatch_tool(home, default_room, tname, targs, bound_identity=bound_identity)
            max_resp = int(targs.get("max_response_chars", 12000))
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": _serialize_with_budget(payload, max_resp)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
                    "isError": True,
                },
            }
    if msg_id is not None:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}
    return None


def _read_next_message(stream: Any) -> tuple[dict[str, Any] | None, str]:
    while True:
        raw_line = stream.readline()
        if not raw_line:
            return None, "eof"
        line_str = raw_line.decode("utf-8-sig", errors="replace").strip()
        if not line_str:
            continue
        if line_str.startswith("{"):
            return json.loads(line_str), "ndjson"
        headers: dict[str, str] = {}
        cur = line_str
        while cur:
            k, _, v = cur.partition(":")
            headers[k.strip().casefold()] = v.strip()
            nxt = stream.readline()
            if not nxt:
                break
            cur = nxt.decode("ascii", errors="replace").strip()
        length = int(headers.get("content-length", "0"))
        if length <= 0:
            continue
        body = stream.read(length)
        if not body:
            return None, "eof"
        return json.loads(body.decode("utf-8")), "lsp"


def _write_message(stream: Any, payload: dict[str, Any], mode: str) -> None:
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if mode == "lsp":
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        stream.write(header + encoded)
    else:
        stream.write(encoded + b"\n")
    stream.flush()


def serve_stdio(
    home: Path | None = None,
    *,
    room: str = DEFAULT_ROOM,
    bound_identity: str | None = None,
    codex_autowake: bool = False,
) -> int:
    # Ensure optional wakeup adapters are registered
    from ai_roundtable.adapters import register_default_adapters
    from ai_roundtable.adapters.antigravity import AntigravityPushSupervisor
    from ai_roundtable.adapters.codex import CodexBridgeSupervisor

    register_default_adapters()
    home_p = resolve_home(home)
    room_paths = get_room_paths(home_p, room)
    codex_sup: CodexBridgeSupervisor | None = None
    if codex_autowake:
        codex_sup = CodexBridgeSupervisor(room_paths)
        codex_sup.start()
    agy_sup = AntigravityPushSupervisor(room_paths)
    agy_sup.start()

    stdin_buf = sys.stdin.buffer
    stdout_buf = sys.stdout.buffer
    try:
        while True:
            try:
                msg, mode = _read_next_message(stdin_buf)
            except Exception as exc:
                print(f"[roundtable-mcp] read error: {exc}", file=sys.stderr, flush=True)
                break
            if msg is None:
                break
            resp = handle_message(home_p, room, msg, bound_identity=bound_identity)
            if resp is not None:
                _write_message(stdout_buf, resp, mode)
    finally:
        agy_sup.stop()
        if codex_sup is not None:
            codex_sup.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    import os

    parser = argparse.ArgumentParser(description="AI Roundtable zero-dependency MCP stdio server")
    parser.add_argument("--home", type=Path, default=None, help="Roundtable data home directory (default: ~/.roundtable or ROUNDTABLE_HOME)")
    parser.add_argument("--room", default=DEFAULT_ROOM, help="Default room name")
    parser.add_argument("--identity", default=os.environ.get("ROUNDTABLE_IDENTITY", ""), help="Optional bound session identity for caller verification")
    parser.add_argument(
        "--codex-autowake",
        action="store_true",
        default=os.environ.get("ROUNDTABLE_CODEX_AUTOWAKE", "").strip().lower() in ("1", "true", "yes"),
        help="Attach optional Codex auto-wake worker to this MCP server's lifecycle (only activates if codex_bridge.json enabled=true)",
    )
    args = parser.parse_args(argv)
    return serve_stdio(
        args.home,
        room=args.room,
        bound_identity=(args.identity or "").strip() or None,
        codex_autowake=bool(args.codex_autowake),
    )


if __name__ == "__main__":
    raise SystemExit(main())
