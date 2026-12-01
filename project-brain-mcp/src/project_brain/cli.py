"""Unified CLI entry point for project-brain-mcp."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from project_brain import BrainError, __version__
from project_brain.briefing import (
    find_references,
    find_symbol,
    get_coordination_status,
    get_edit_brief,
    get_symbols_overview,
    query_code_graph,
    query_issues,
    search_docs,
)
from project_brain.claims import check_scope, claim_scope, release_claim
from project_brain.config import (
    add_protected_file,
    list_presets,
    load_config,
    resolve_root,
    upsert_contract,
    upsert_guard_rule,
    validate_config,
)
from project_brain.guard import audit_health, run_guard
from project_brain.handoff import clear_handoff, list_handoffs, load_handoff, save_handoff
from project_brain.indexer import build_or_update_index
from project_brain.init_wizard import init_project
from project_brain.mcp_server import serve_stdio


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="project-brain", description="Zero-dependency Project Brain CLI & MCP server.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--root", type=Path, default=None, help="Project root directory (defaults to CWD)")
    parser.add_argument("--db", type=Path, default=None, help="Optional SQLite DB path override")
    sub = parser.add_subparsers(dest="cmd", required=True)

    # init
    p_init = sub.add_parser("init", help="Initialize .project-brain.json, .gitignore, and AI MCP client configs")
    p_init.add_argument("--preset", default="auto", help="Preset name or 'auto' (default: auto)")
    p_init.add_argument("--clients", nargs="*", default=[], help="Clients to configure: claude codex cursor agy windsurf all")
    p_init.add_argument("--agents-md", action="store_true", help="Append Project Brain workflow instructions to AGENTS.md")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing .project-brain.json")
    p_init.add_argument("--json", action="store_true")

    # config (easy rule management)
    p_cfg = sub.add_parser("config", help="Inspect, validate, and edit custom Project Brain rules cleanly")
    cfg_sub = p_cfg.add_subparsers(dest="cfg_cmd", required=True)

    p_cp = cfg_sub.add_parser("presets", help="List built-in configuration presets")
    p_cp.add_argument("--json", action="store_true")

    p_cs = cfg_sub.add_parser("show", help="Show effective merged configuration")
    p_cs.add_argument("--json", action="store_true")

    cfg_sub.add_parser("validate", help="Validate .project-brain.json and .project-brain.local.json")

    p_cc = cfg_sub.add_parser("add-contract", help="Add or update a path-scoped contract rule")
    p_cc.add_argument("--id", required=True, dest="rule_id", help="Unique contract ID (e.g. 'payments-safety')")
    p_cc.add_argument("--paths", nargs="+", required=True, help="Glob pattern(s) matching code paths")
    p_cc.add_argument("--title", default="", help="Human-readable contract title")
    p_cc.add_argument("--docs", nargs="*", default=[], help="Related contract Markdown files")
    p_cc.add_argument("--checks", nargs="*", default=[], help="Recommended verification commands")
    p_cc.add_argument("--notes", default="", help="Inline rule reminders returned in brief")
    p_cc.add_argument("--local", action="store_true", help="Write into gitignored .project-brain.local.json")

    p_cg = cfg_sub.add_parser("add-guard-rule", help="Add or update a custom regex guard rule")
    p_cg.add_argument("--id", required=True, dest="rule_id")
    p_cg.add_argument("--pattern", required=True, help="Regular expression to match")
    p_cg.add_argument("--message", required=True, help="Violation or warning explanation")
    p_cg.add_argument("--severity", default="error", choices=["error", "warning"])
    p_cg.add_argument("--paths", nargs="*", default=[])
    p_cg.add_argument("--exclude-paths", nargs="*", default=[])
    p_cg.add_argument("--local", action="store_true")

    p_cprot = cfg_sub.add_parser("add-protected", help="Add a protected file warning rule")
    p_cprot.add_argument("--paths", nargs="+", required=True)
    p_cprot.add_argument("--message", required=True)
    p_cprot.add_argument("--local", action="store_true")

    # Core operations
    p_re = sub.add_parser("reindex", help="Build or incrementally update the local index")
    p_re.add_argument("--force", action="store_true")

    p_br = sub.add_parser("brief", help="Get targeted edit brief for paths")
    p_br.add_argument("paths", nargs="+")
    p_br.add_argument("--no-body", action="store_true")
    p_br.add_argument("--max-chars", type=int, default=5000)
    p_br.add_argument("--json", action="store_true")

    p_gr = sub.add_parser("graph", help="Query cross-language code graph")
    p_gr.add_argument("query")
    p_gr.add_argument("--kind", default="auto", choices=["auto", "symbol", "file", "dependents", "tests", "api"])
    p_gr.add_argument("--limit", type=int, default=15)
    p_gr.add_argument("--json", action="store_true")

    p_ol = sub.add_parser("outline", help="Show structured symbol overview for a file or folder")
    p_ol.add_argument("path")
    p_ol.add_argument("--depth", type=int, default=2)
    p_ol.add_argument("--limit", type=int, default=80)
    p_ol.add_argument("--json", action="store_true")

    p_sy = sub.add_parser("symbol", help="Find symbol definitions and optional source body")
    p_sy.add_argument("name_path")
    p_sy.add_argument("--path", default="", dest="relative_path")
    p_sy.add_argument("--kind", default="")
    p_sy.add_argument("--body", action="store_true", dest="include_body")
    p_sy.add_argument("--substring", action="store_true", dest="substring_matching")
    p_sy.add_argument("--max-lines", type=int, default=120, dest="max_body_lines")
    p_sy.add_argument("--limit", type=int, default=10)
    p_sy.add_argument("--json", action="store_true")

    p_rf = sub.add_parser("refs", help="Find caller-qualified symbol references across the codebase")
    p_rf.add_argument("name_path")
    p_rf.add_argument("--def-file", default="", dest="definition_file")
    p_rf.add_argument("--path", default="", dest="relative_path")
    p_rf.add_argument("--no-snippets", action="store_true")
    p_rf.add_argument("--limit", type=int, default=20)
    p_rf.add_argument("--json", action="store_true")

    p_se = sub.add_parser("search", help="Tiered CJK + English FTS5 search over docs")
    p_se.add_argument("query")
    p_se.add_argument("--scope", default="active", choices=["active", "issues", "skills", "history", "all"])
    p_se.add_argument("--limit", type=int, default=8)
    p_se.add_argument("--json", action="store_true")

    p_is = sub.add_parser("issues", help="Query structured issue trackers")
    p_is.add_argument("--query", default="")
    p_is.add_argument("--status", default="open")
    p_is.add_argument("--limit", type=int, default=15)
    p_is.add_argument("--include-detail", action="store_true")
    p_is.add_argument("--json", action="store_true")

    p_gu = sub.add_parser("guard", help="Run executable guardrails on paths or staged git blobs")
    p_gu.add_argument("paths", nargs="*")
    p_gu.add_argument("--staged", action="store_true")
    p_gu.add_argument("--json", action="store_true")

    p_cl = sub.add_parser("claim", help="Manage local agent work-scope claims")
    cl_sub = p_cl.add_subparsers(dest="cl_cmd", required=True)
    cl_sub.add_parser("status", help="Show active claims")
    for act in ("claim", "check"):
        pa = cl_sub.add_parser(act, help=f"{act.title()} work scope")
        pa.add_argument("--owner", required=True)
        pa.add_argument("--paths", nargs="+", required=True)
        if act == "claim":
            pa.add_argument("--docs", nargs="*", default=[])
    pr = cl_sub.add_parser("release", help="Release claim by exact ID")
    pr.add_argument("--owner", required=True)
    pr.add_argument("--claim-id", required=True)

    p_ho = sub.add_parser("handoff", help="Save, load, list, or clear structured compaction handoff checkpoints")
    ho_sub = p_ho.add_subparsers(dest="ho_cmd", required=True)
    p_hs = ho_sub.add_parser("save", help="Save a handoff checkpoint")
    p_hs.add_argument("--slot", default="default")
    p_hs.add_argument("--goal", default="")
    p_hs.add_argument("--verified", action="append", default=[])
    p_hs.add_argument("--in-progress", action="append", default=[], dest="in_progress")
    p_hs.add_argument("--dead-end", action="append", default=[], dest="dead_ends")
    p_hs.add_argument("--next", action="append", default=[], dest="next_steps")
    p_hs.add_argument("--constraint", action="append", default=[], dest="constraints")
    p_hs.add_argument("--file", action="append", default=[], dest="files")
    p_hs.add_argument("--note", default="")
    p_hs.add_argument("--no-git", action="store_true")

    p_hl = ho_sub.add_parser("load", help="Load a handoff checkpoint")
    p_hl.add_argument("--slot", default="default")
    p_hl.add_argument("--fallback-default", action="store_true")
    p_hl.add_argument("--live-git", action="store_true")
    p_hl.add_argument("--json", action="store_true")

    p_hls = ho_sub.add_parser("list", help="List saved handoff slots")
    p_hls.add_argument("--limit", type=int, default=20)

    p_hc = ho_sub.add_parser("clear", help="Clear a saved handoff slot")
    p_hc.add_argument("--slot", default="default")

    p_st = sub.add_parser("status", help="Show config health, doc tiers, and active coordination")
    p_st.add_argument("--json", action="store_true")

    sub.add_parser("check", help="Fast read-only health check (suitable for CI)")
    sub.add_parser("serve", help="Start MCP stdio server")

    args = parser.parse_args(argv)
    root = resolve_root(args.root)
    db_path = args.db

    try:
        if args.cmd == "init":
            _print_json(init_project(root, preset=args.preset, clients=args.clients, write_agents_snippet=args.agents_md, force=args.force))
            return 0

        if args.cmd == "config":
            if args.cfg_cmd == "presets":
                _print_json(list_presets())
                return 0
            if args.cfg_cmd == "show":
                _print_json(load_config(root))
                return 0
            if args.cfg_cmd == "validate":
                cfg = load_config(root, validate=False)
                errs = validate_config(cfg)
                _print_json({"ok": len(errs) == 0, "errors": errs})
                return 0 if not errs else 1
            if args.cfg_cmd == "add-contract":
                _print_json(
                    upsert_contract(
                        root,
                        rule_id=args.rule_id,
                        paths=args.paths,
                        title=args.title,
                        docs=args.docs,
                        checks=args.checks,
                        notes=args.notes,
                        local=args.local,
                    )
                )
                return 0
            if args.cfg_cmd == "add-guard-rule":
                _print_json(
                    upsert_guard_rule(
                        root,
                        rule_id=args.rule_id,
                        pattern=args.pattern,
                        message=args.message,
                        severity=args.severity,
                        paths=args.paths or None,
                        exclude_paths=args.exclude_paths or None,
                        local=args.local,
                    )
                )
                return 0
            if args.cfg_cmd == "add-protected":
                _print_json(add_protected_file(root, paths=args.paths, message=args.message, local=args.local))
                return 0

        if args.cmd == "reindex":
            _print_json(build_or_update_index(root, db_path=db_path, force=args.force))
            return 0

        if args.cmd == "brief":
            res = get_edit_brief(root, args.paths, include_body=not args.no_body, max_chars=args.max_chars, db_path=db_path)
            if args.json:
                _print_json(res)
            else:
                print(f"=== Edit Brief: {', '.join(res['targets'])} ===")
                print("Matched contracts:", ", ".join(c["id"] for c in res["matched_contracts"]) or "(none)")
                print("Recommended checks:", " | ".join(res["recommended_checks"]) or "(none)")
                for pn in res["protected_notices"]:
                    print(f"[PROTECTED] {pn}")
                for imp in res["code_impact"]:
                    print(f"Impact [{imp['target']}]: {len(imp['symbols'])} symbols, {len(imp['imported_by'])} callers, API={imp['api_endpoints']}")
            return 0

        if args.cmd == "graph":
            _print_json(query_code_graph(root, args.query, kind=args.kind, limit=args.limit, db_path=db_path))
            return 0

        if args.cmd == "outline":
            _print_json(get_symbols_overview(root, args.path, depth=args.depth, limit=args.limit, db_path=db_path))
            return 0

        if args.cmd == "symbol":
            _print_json(
                find_symbol(
                    root,
                    args.name_path,
                    relative_path=args.relative_path,
                    kind=args.kind,
                    include_body=args.include_body,
                    substring_matching=args.substring_matching,
                    max_body_lines=args.max_body_lines,
                    limit=args.limit,
                    db_path=db_path,
                )
            )
            return 0

        if args.cmd == "refs":
            _print_json(
                find_references(
                    root,
                    args.name_path,
                    definition_file=args.definition_file,
                    relative_path=args.relative_path,
                    include_snippets=not args.no_snippets,
                    limit=args.limit,
                    db_path=db_path,
                )
            )
            return 0

        if args.cmd == "search":
            res = search_docs(root, args.query, scope=args.scope, limit=args.limit, db_path=db_path)
            if args.json:
                _print_json(res)
            else:
                print(f"=== Search '{res['query']}' [scope={res['scope']}, count={res['count']}] ===")
                for r in res["results"]:
                    flag = f" ({r['notice']})" if r["notice"] else ""
                    print(f"\n[{r['tier']}] {r['path']} :: {r['heading']} (score={r['score']}){flag}\n{r['excerpt']}")
            return 0

        if args.cmd == "issues":
            _print_json(query_issues(root, query=args.query, status=args.status, limit=args.limit, include_detail=args.include_detail, db_path=db_path))
            return 0

        if args.cmd == "guard":
            res = run_guard(root, paths=args.paths or None, staged_only=args.staged)
            _print_json(res)
            return 0 if res["ok"] else 1

        if args.cmd == "claim":
            if args.cl_cmd == "status":
                _print_json(get_coordination_status(root))
                return 0
            if args.cl_cmd == "claim":
                res = claim_scope(root, owner=args.owner, paths=args.paths, docs=args.docs)
                _print_json(res)
                return 0 if res["ok"] else 1
            if args.cl_cmd == "check":
                res = check_scope(root, owner=args.owner, paths=args.paths)
                _print_json(res)
                return 0 if res["ok"] else 1
            if args.cl_cmd == "release":
                res = release_claim(root, owner=args.owner, claim_id=args.claim_id)
                _print_json(res)
                return 0 if res["ok"] else 1

        if args.cmd == "handoff":
            if args.ho_cmd == "save":
                _print_json(
                    save_handoff(
                        root,
                        slot=args.slot,
                        goal=args.goal,
                        verified=args.verified,
                        in_progress=args.in_progress,
                        dead_ends=args.dead_ends,
                        next_steps=args.next_steps,
                        constraints=args.constraints,
                        files=args.files,
                        note=args.note,
                        include_git=not args.no_git,
                    )
                )
                return 0
            if args.ho_cmd == "load":
                res = load_handoff(
                    root,
                    slot=args.slot,
                    fallback_default=args.fallback_default,
                    include_live_git=args.live_git,
                )
                if args.json:
                    _print_json(res)
                elif res["found"]:
                    print(res["markdown"])
                else:
                    print(f"(no handoff found for slot '{res['slot']}')")
                return 0
            if args.ho_cmd == "list":
                _print_json(list_handoffs(root, limit=args.limit))
                return 0
            if args.ho_cmd == "clear":
                _print_json(clear_handoff(root, slot=args.slot))
                return 0

        if args.cmd == "status":
            health = audit_health(root)
            coord = get_coordination_status(root)
            _print_json({"health": health, "coordination": coord})
            return 0 if health["ok"] else 1

        if args.cmd == "check":
            health = audit_health(root)
            if not health["ok"]:
                print("FAIL:", "; ".join(health["errors"]))
                return 1
            print(f"PASS: Project Brain healthy (doc_tiers={json.dumps(health['doc_tiers'], ensure_ascii=False)})")
            return 0

        if args.cmd == "serve":
            return serve_stdio(root, db_path=db_path)

    except BrainError as exc:
        print(f"BrainError: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
