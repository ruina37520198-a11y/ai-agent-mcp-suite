"""Unified CLI for AI Roundtable MCP (Antigravity, Claude Code, Codex, Hermes)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from ai_roundtable import RoundtableError, __version__
from ai_roundtable import core
from ai_roundtable.adapters import register_default_adapters
from ai_roundtable.adapters.antigravity import (
    agy_bridge_status,
    flush_pending_pushes,
    load_agy_config,
    run_agy_daemon,
    save_agy_config,
)
from ai_roundtable.adapters.codex import codex_bridge_status, load_codex_config, run_codex_daemon, save_codex_config
from ai_roundtable.adapters.hermes import process_target_once, run_daemon
from ai_roundtable.storage import DEFAULT_ROOM, ensure_room, get_room_paths, list_rooms, resolve_home


def _read_message(args: argparse.Namespace) -> str:
    if getattr(args, "file", None):
        return Path(args.file).read_text(encoding="utf-8").strip()
    if getattr(args, "stdin", False):
        return sys.stdin.read().strip()
    if getattr(args, "message", None):
        return str(args.message).strip()
    raise RoundtableError("Provide --message, --file, or --stdin.")


def _paths_from_args(args: argparse.Namespace):
    return get_room_paths(getattr(args, "home", None), getattr(args, "room", DEFAULT_ROOM))


def cmd_init(args: argparse.Namespace) -> int:
    paths = _paths_from_args(args)
    ensure_room(paths)
    print(f"[OK] Initialized AI Roundtable room '{paths.room}' at: {paths.root}")
    return 0


def cmd_register(args: argparse.Namespace) -> int:
    paths = _paths_from_args(args)
    entry = core.register_session(
        paths,
        name=args.name,
        platform=args.platform,
        duty=args.duty or "",
        session_id=args.session_id or "",
        inbox=args.inbox,
        hermes_profile=args.hermes_profile,
        hermes_auto_wake=args.hermes_auto_wake,
        standby_enabled=not args.paused,
        is_router=True if args.router else None,
    )
    if args.json:
        print(json.dumps(entry, ensure_ascii=False, indent=2))
    else:
        role_str = " [Main Router]" if entry.get("is_router") else ""
        print(f"[OK] Registered session '{entry['name']}' ({entry['platform']}){role_str} in room '{paths.room}'.")
    return 0


def cmd_set_router(args: argparse.Namespace) -> int:
    paths = _paths_from_args(args)
    entry = core.set_main_router(paths, args.name)
    print(f"[OK] Main Router for room '{paths.room}' set to '{entry['name']}' ({entry['platform']}).")
    return 0


def cmd_relay(args: argparse.Namespace) -> int:
    paths = _paths_from_args(args)
    orig_msg = None
    if args.original_file:
        orig_msg = Path(args.original_file).read_text(encoding="utf-8").strip()
    elif args.original_message:
        orig_msg = args.original_message
    res = core.relay(
        paths,
        router_name=args.router,
        to=args.to,
        original_from=args.original_from or "",
        original_seq=args.original_seq,
        original_message=orig_msg,
        note=args.note or "",
        group=args.group,
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        rec = res["record"]
        print(f"[OK] Relayed seq #{rec['seq']} ({rec.get('original_from')} -> {rec['to']} via {rec['from']})")
    return 0


def cmd_directory(args: argparse.Namespace) -> int:
    paths = _paths_from_args(args)
    sessions = core.load_directory(paths)
    if args.json:
        print(json.dumps(sessions, ensure_ascii=False, indent=2))
        return 0
    print(f"=== AI Roundtable Directory (room: {paths.room}) ===")
    if not sessions:
        print("(no sessions registered)")
        return 0
    for name, info in sessions.items():
        paused = info.get("standby_enabled") is False
        if paused and not args.all:
            continue
        tag = " [PAUSED]" if paused else ""
        print(f"- {name}{tag} ({info.get('platform', 'Other')})")
        if info.get("duty"):
            print(f"    duty: {info['duty']}")
    return 0


def cmd_groups(args: argparse.Namespace) -> int:
    paths = _paths_from_args(args)
    if args.action == "upsert":
        members = [m.strip() for m in (args.members or "").split(",") if m.strip()]
        grp = core.upsert_group(
            paths,
            name=args.group_name or "",
            members=members,
            topic=args.topic or "",
            group_id=args.group_id,
        )
        print(json.dumps(grp, ensure_ascii=False, indent=2))
        return 0
    if args.action == "delete":
        ok = core.delete_group(paths, args.group_id or "")
        print(f"[{'OK' if ok else 'WARN'}] delete group '{args.group_id}': {ok}")
        return 0 if ok else 1

    groups = core.load_groups(paths)
    if args.json:
        print(json.dumps(groups, ensure_ascii=False, indent=2))
        return 0
    print(f"=== AI Roundtable Groups (room: {paths.room}) ===")
    if not groups:
        print("(no groups)")
        return 0
    for g in groups:
        print(f"- {g.get('name')} ({g.get('id')}): {', '.join(g.get('members', []))}")
    return 0


def cmd_speak(args: argparse.Namespace) -> int:
    paths = _paths_from_args(args)
    text = _read_message(args)
    res = core.speak(
        paths,
        sender_name=args.name,
        message=text,
        to=args.to,
        group=args.group,
        sender_platform=args.platform,
        sender_duty=args.duty,
        attachments=args.attach,
        links=args.link,
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        rec = res["record"]
        scope = f" [mention-scoped -> {res['effective_recipients']}]" if res["mention_scoped"] else ""
        print(f"[OK] Sent seq #{rec['seq']} ({rec['from']} -> {rec['to']}{scope})")
    if args.wait:
        wait_res = core.wait_for_messages(
            paths,
            name=args.name,
            since_seq=int(res["record"]["seq"]),
            timeout_sec=args.timeout,
            direct_only=args.direct_only,
        )
        for m in wait_res.get("messages") or []:
            print(core.format_delivery(m, room=paths.room))
    return 0


def cmd_inbox(args: argparse.Namespace) -> int:
    paths = _paths_from_args(args)
    res = core.check_inbox(
        paths,
        name=args.name,
        since_seq=args.since,
        direct_only=args.direct_only,
        mark_read=not args.peek,
        limit=args.limit,
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if not res["messages"]:
        print(f"(no unread messages for '{res['actor']}' in room '{paths.room}')")
        return 0
    for m in res["messages"]:
        print(core.format_delivery(m, room=paths.room))
        print()
    return 0


def cmd_listen(args: argparse.Namespace) -> int:
    paths = _paths_from_args(args)
    mode = ", direct-only=True" if args.direct_only else ""
    print(f"[LISTEN] {args.name} watching room '{paths.room}' (timeout={args.timeout}s{mode})...", flush=True)
    res = core.wait_for_messages(
        paths,
        name=args.name,
        since_seq=args.since,
        timeout_sec=args.timeout,
        direct_only=args.direct_only,
    )
    if res["status"] == "standby_disabled":
        print(f"[STANDBY_DISABLED] Session '{args.name}' is paused.")
        return 0
    if res["status"] == "timeout":
        print(f"[WAITING_TIMEOUT] No new messages within {args.timeout}s.")
        return 0
    for m in res.get("messages") or []:
        print(core.format_delivery(m, room=paths.room))
        print()
    return 0


def cmd_standby(args: argparse.Namespace) -> int:
    paths = _paths_from_args(args)
    enabled = args.state.lower() == "on"
    entry = core.set_standby(paths, args.name, enabled)
    print(f"[OK] Standby for '{entry['name']}' set to {entry['standby_enabled']}.")
    return 0


def cmd_history(args: argparse.Namespace) -> int:
    paths = _paths_from_args(args)
    msgs = core.get_history(paths, limit=args.last, actor=args.actor)
    if args.json:
        print(json.dumps(msgs, ensure_ascii=False, indent=2))
        return 0
    for m in msgs:
        print(core.format_delivery(m, room=paths.room))
        print()
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    paths = _paths_from_args(args)
    st = core.get_status(paths)
    if args.json:
        print(json.dumps(st, ensure_ascii=False, indent=2))
        return 0
    print(f"=== AI Roundtable Status (room: {st['room']}) ===")
    print(f"Home            : {st['home']}")
    print(f"Rooms           : {', '.join(st['rooms'])}")
    print(f"Active sessions : {st['active_session_count']} (paused: {st['paused_session_count']})")
    print(f"Groups          : {st['group_count']}")
    print(f"Messages        : {st['message_count']} (last seq: {st['last_seq']})")
    print(f"Hermes queue    : {st['hermes_queue_count']}")
    return 0


def cmd_rooms(args: argparse.Namespace) -> int:
    home = resolve_home(args.home)
    rooms = list_rooms(home)
    if args.json:
        print(json.dumps({"home": str(home), "rooms": rooms}, ensure_ascii=False, indent=2))
    else:
        print(f"Home: {home}")
        for r in rooms:
            print(f"- {r}")
    return 0


def cmd_install(args: argparse.Namespace) -> int:
    from ai_roundtable.installer import install_platforms

    paths = _paths_from_args(args)
    platforms = [p.strip().lower() for p in args.platforms.split(",") if p.strip()]
    report = install_platforms(
        paths,
        platforms=platforms,
        dry_run=args.dry_run,
        mcp_command=args.mcp_command,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def cmd_uninstall(args: argparse.Namespace) -> int:
    from ai_roundtable.installer import uninstall_platforms

    platforms = [p.strip().lower() for p in args.platforms.split(",") if p.strip()]
    report = uninstall_platforms(platforms=platforms, dry_run=args.dry_run)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def cmd_sync_skills(args: argparse.Namespace) -> int:
    from ai_roundtable.installer import sync_all_skills

    paths = _paths_from_args(args)
    updated = sync_all_skills(paths)
    print(json.dumps({"room": paths.room, "updated": updated}, ensure_ascii=False, indent=2))
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    from ai_roundtable.installer import run_doctor

    paths = _paths_from_args(args)
    report = run_doctor(paths)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def cmd_ui(args: argparse.Namespace) -> int:
    from ai_roundtable.dashboard import run_dashboard

    paths = _paths_from_args(args)
    return run_dashboard(paths.home, default_room=paths.room, port=args.port, open_browser=args.open)


def cmd_hermes_daemon(args: argparse.Namespace) -> int:
    paths = _paths_from_args(args)
    return run_daemon(paths, poll_sec=args.poll)


def cmd_hermes_wake(args: argparse.Namespace) -> int:
    paths = _paths_from_args(args)
    res = process_target_once(paths, args.name, dry_run=args.dry_run)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_codex_status(args: argparse.Namespace) -> int:
    paths = _paths_from_args(args)
    print(json.dumps(codex_bridge_status(paths), ensure_ascii=False, indent=2))
    return 0


def cmd_codex_daemon(args: argparse.Namespace) -> int:
    paths = _paths_from_args(args)
    return run_codex_daemon(
        paths,
        poll_sec=args.poll,
        parent_pid=args.parent_pid,
        lock_wait_sec=args.lock_wait,
    )


def cmd_codex_config(args: argparse.Namespace) -> int:
    paths = _paths_from_args(args)
    cfg = load_codex_config(paths)
    if args.enable:
        cfg["enabled"] = True
    if args.disable:
        cfg["enabled"] = False
    if args.caller_thread_id is not None:
        cfg["caller_thread_id"] = args.caller_thread_id.strip()
    if args.authorize:
        for pair in args.authorize:
            if "=" not in pair:
                raise RoundtableError(f"Expected NAME=THREAD_ID for --authorize, got: {pair}")
            k, v = pair.split("=", 1)
            cfg["targets"][k.strip()] = v.strip()
    if args.revoke:
        for name in args.revoke:
            cfg["targets"].pop(name.strip(), None)
    saved = save_codex_config(paths, cfg)
    print(json.dumps(saved, ensure_ascii=False, indent=2))
    return 0


def cmd_agy_status(args: argparse.Namespace) -> int:
    paths = _paths_from_args(args)
    print(json.dumps(agy_bridge_status(paths), ensure_ascii=False, indent=2))
    return 0


def cmd_agy_config(args: argparse.Namespace) -> int:
    paths = _paths_from_args(args)
    cfg = load_agy_config(paths)
    if args.enable:
        cfg["enabled"] = True
    if args.disable:
        cfg["enabled"] = False
    if args.router_only:
        cfg["push_all_agy_targets"] = False
    if args.all_targets:
        cfg["push_all_agy_targets"] = True
    saved = save_agy_config(paths, cfg)
    print(json.dumps(saved, ensure_ascii=False, indent=2))
    return 0


def cmd_agy_flush(args: argparse.Namespace) -> int:
    paths = _paths_from_args(args)
    print(json.dumps(flush_pending_pushes(paths), ensure_ascii=False, indent=2))
    return 0


def cmd_agy_daemon(args: argparse.Namespace) -> int:
    paths = _paths_from_args(args)
    return run_agy_daemon(paths, poll_sec=args.poll)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="roundtable", description="AI Roundtable MCP & Multi-Platform CLI")
    p.add_argument("--version", action="version", version=f"ai-roundtable-mcp {__version__}")
    p.add_argument("--home", type=Path, default=None, help="Roundtable data home directory (default: ~/.roundtable)")
    p.add_argument("--room", default=DEFAULT_ROOM, help="Room name (default: default)")

    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("init", help="Initialize a Roundtable room")
    sp.set_defaults(func=cmd_init)

    sp = sub.add_parser("install", help="Install MCP config & skills for Antigravity, Claude Code, Codex, and Hermes")
    sp.add_argument("--platforms", default="auto", help="Comma-separated: auto, all, antigravity, claude, codex, hermes")
    sp.add_argument("--mcp-command", default=None, help="Override MCP launcher command (default: roundtable-mcp or python -m)")
    sp.add_argument("--dry-run", action="store_true", help="Preview changes without modifying files")
    sp.set_defaults(func=cmd_install)

    sp = sub.add_parser("uninstall", help="Remove Roundtable MCP config & skills from selected platforms")
    sp.add_argument("--platforms", default="all", help="Comma-separated: all, antigravity, claude, codex, hermes")
    sp.add_argument("--dry-run", action="store_true")
    sp.set_defaults(func=cmd_uninstall)

    sp = sub.add_parser("sync-skills", help="Sync updated room roster into installed platform SKILL.md files")
    sp.set_defaults(func=cmd_sync_skills)

    sp = sub.add_parser("doctor", help="Check installation, room state, and platform readiness")
    sp.set_defaults(func=cmd_doctor)

    sp = sub.add_parser("register", help="Register or update a session")
    sp.add_argument("--name", required=True)
    sp.add_argument("--platform", required=True)
    sp.add_argument("--duty", default="")
    sp.add_argument("--session-id", default="")
    sp.add_argument("--inbox", default=None)
    sp.add_argument("--hermes-profile", default=None)
    sp.add_argument("--hermes-auto-wake", action="store_true", default=None)
    sp.add_argument("--router", action="store_true", help="Designate this session as the room's Main Router")
    sp.add_argument("--paused", action="store_true")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_register)

    sp = sub.add_parser("set-router", help="Set an existing session as the room's Main Router")
    sp.add_argument("--name", required=True)
    sp.set_defaults(func=cmd_set_router)

    sp = sub.add_parser("relay", help="[Main Router] Forward a message to another session or group")
    sp.add_argument("--router", required=True, help="Main Router session name")
    sp.add_argument("--to", required=True)
    sp.add_argument("--group", default=None)
    sp.add_argument("--original-from", default="")
    sp.add_argument("--original-seq", type=int, default=None)
    sp.add_argument("--original-message", default=None)
    sp.add_argument("--original-file", default=None)
    sp.add_argument("--note", default="")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_relay)

    sp = sub.add_parser("directory", help="List sessions")
    sp.add_argument("--all", action="store_true", help="Include paused sessions")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_directory)

    sp = sub.add_parser("groups", help="List or manage groups")
    sp.add_argument("action", nargs="?", default="list", choices=["list", "upsert", "delete"])
    sp.add_argument("--id", dest="group_id", default=None)
    sp.add_argument("--group-name", default=None)
    sp.add_argument("--topic", default="")
    sp.add_argument("--members", default="")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_groups)

    sp = sub.add_parser("speak", help="Send a message")
    sp.add_argument("--name", required=True)
    sp.add_argument("--platform", default=None)
    sp.add_argument("--duty", default=None)
    sp.add_argument("--to", default=None)
    sp.add_argument("--group", default=None)
    sp.add_argument("-m", "--message", default=None)
    sp.add_argument("-f", "--file", default=None)
    sp.add_argument("--stdin", action="store_true")
    sp.add_argument("--attach", action="append", default=[])
    sp.add_argument("--link", action="append", default=[])
    sp.add_argument("--wait", action="store_true")
    sp.add_argument("--timeout", type=int, default=240)
    sp.add_argument("--direct-only", action="store_true")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_speak)

    sp = sub.add_parser("inbox", help="Check unread messages (non-blocking)")
    sp.add_argument("--name", required=True)
    sp.add_argument("--since", type=int, default=None)
    sp.add_argument("--direct-only", action="store_true")
    sp.add_argument("--peek", action="store_true", help="Do not advance read cursor")
    sp.add_argument("--limit", type=int, default=20)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_inbox)

    sp = sub.add_parser("listen", help="Wait for new messages addressed to a session")
    sp.add_argument("--name", required=True)
    sp.add_argument("--since", type=int, default=None)
    sp.add_argument("--timeout", type=int, default=0, help="Seconds (0 = indefinite)")
    sp.add_argument("--direct-only", action="store_true")
    sp.set_defaults(func=cmd_listen)

    sp = sub.add_parser("standby", help="Enable or pause standby for a session")
    sp.add_argument("--name", required=True)
    sp.add_argument("state", choices=["on", "off"])
    sp.set_defaults(func=cmd_standby)

    sp = sub.add_parser("history", help="Show recent room messages")
    sp.add_argument("--last", type=int, default=15)
    sp.add_argument("--actor", default=None)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_history)

    sp = sub.add_parser("status", help="Show room status")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_status)

    sp = sub.add_parser("rooms", help="List available rooms")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_rooms)

    sp = sub.add_parser("ui", help="Start the local Web Dashboard")
    sp.add_argument("--port", type=int, default=18991)
    sp.add_argument("--open", action="store_true")
    sp.set_defaults(func=cmd_ui)

    sp = sub.add_parser("hermes-daemon", help="Run the non-blocking Hermes delivery daemon")
    sp.add_argument("--poll", type=float, default=1.0)
    sp.set_defaults(func=cmd_hermes_daemon)

    sp = sub.add_parser("hermes-wake", help="Trigger one dispatch cycle for a Hermes session")
    sp.add_argument("--name", required=True)
    sp.add_argument("--dry-run", action="store_true")
    sp.set_defaults(func=cmd_hermes_wake)

    sp = sub.add_parser("codex-status", help="Inspect optional Codex auto-wake adapter health and queue counts")
    sp.set_defaults(func=cmd_codex_status)

    sp = sub.add_parser("codex-daemon", help="Run the optional Codex auto-wake worker daemon (disabled by default)")
    sp.add_argument("--poll", type=float, default=1.0)
    sp.add_argument("--parent-pid", type=int, default=None, help="Exit cleanly when this parent host PID terminates")
    sp.add_argument("--lock-wait", type=float, default=6.0, help="Seconds to wait for outgoing worker lock during host handoff")
    sp.set_defaults(func=cmd_codex_daemon)

    sp = sub.add_parser("codex-config", help="Configure optional Codex auto-wake targets and enabled flag")
    sp.add_argument("--enable", action="store_true")
    sp.add_argument("--disable", action="store_true")
    sp.add_argument("--caller-thread-id", default=None)
    sp.add_argument("--authorize", action="append", default=[], help="Authorize target as NAME=THREAD_ID (repeatable)")
    sp.add_argument("--revoke", action="append", default=[], help="Revoke target by session name (repeatable)")
    sp.set_defaults(func=cmd_codex_config)

    sp = sub.add_parser("agy-status", help="Inspect optional Antigravity language_server push status (tokens masked)")
    sp.set_defaults(func=cmd_agy_status)

    sp = sub.add_parser("agy-config", help="Configure optional Antigravity language_server push adapter")
    sp.add_argument("--enable", action="store_true")
    sp.add_argument("--disable", action="store_true")
    sp.add_argument("--router-only", action="store_true", help="Only push to the room's Main Router")
    sp.add_argument("--all-targets", action="store_true", help="Push directly to any registered Antigravity session with a session_id")
    sp.set_defaults(func=cmd_agy_config)

    sp = sub.add_parser("agy-flush", help="Replay any queued pending Antigravity language_server pushes")
    sp.set_defaults(func=cmd_agy_flush)

    sp = sub.add_parser("agy-daemon", help="Run the Antigravity push worker daemon (intended for Antigravity Plugin Sidecar)")
    sp.add_argument("--poll", type=float, default=0.5)
    sp.set_defaults(func=cmd_agy_daemon)

    return p


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    register_default_adapters()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except RoundtableError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
