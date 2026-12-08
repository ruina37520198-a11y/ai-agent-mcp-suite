"""Zero-dependency standard MCP stdio Server for Project Brain."""
from __future__ import annotations

import argparse
from concurrent.futures import Future, ThreadPoolExecutor
import copy
import json
import os
from pathlib import Path
import sys
import threading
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
    search_code,
    search_docs,
)
from project_brain.config import list_presets, load_config, resolve_root
from project_brain.guard import run_guard
from project_brain.handoff import clear_handoff, list_handoffs, load_handoff, save_handoff
from project_brain.indexer import build_or_update_index

SERVER_INFO = {"name": "project-brain", "version": __version__}


def _default_refresh_ttl() -> float:
    raw = os.environ.get("PROJECT_BRAIN_REFRESH_TTL", "3.0").strip()
    try:
        return max(0.0, float(raw))
    except ValueError:
        return 3.0


def _default_mcp_workers() -> int:
    raw = os.environ.get("PROJECT_BRAIN_MCP_WORKERS", "8").strip()
    try:
        return max(1, min(16, int(raw)))
    except ValueError:
        return 8


_MCP_REFRESH_TTL_SEC = _default_refresh_ttl()
_MCP_MAX_WORKERS = _default_mcp_workers()

_ROOT_PROP = {
    "type": "string",
    "description": "Optional project root directory path. Pass the active workspace root when working outside the server's default root.",
}
_MAX_RESPONSE_CHARS_PROP = {
    "type": "integer",
    "default": 10000,
    "description": "Global JSON response character budget (0 = unlimited). Excess large arrays/excerpts are trimmed safely.",
}

_BASE_TOOLS = [
    {
        "name": "brain_edit_brief",
        "description": (
            "[PRIMARY: Before editing/researching known files] Call BEFORE editing or researching files. "
            "Returns path-matched contracts, doc excerpts, checks, cross-language code graph impact, covering tests, open issues, and active work claims. "
            "Pass optional `symbols` (e.g. ['MyClass.run']) to bundle target symbol bodies and ranked cross-file callers in ONE call. "
            "Note for subagents: built-in MCP-less research subagents cannot call brain_*; spawn MCP-enabled subagents instead."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "paths": {"type": "array", "items": {"type": "string"}, "description": "Repo-relative target paths."},
                "include_body": {"type": "boolean", "default": True},
                "max_chars": {"type": "integer", "default": 5000},
                "max_symbols": {"type": "integer", "default": 15},
                "max_edges": {"type": "integer", "default": 15},
                "include_roster": {"type": "boolean", "default": False},
                "symbols": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional target symbol names or Class.method paths to bundle definitions, body slices, and ranked cross-file callers in one call.",
                },
                "symbol_max_body_lines": {"type": "integer", "default": 80},
                "max_symbol_refs": {"type": "integer", "default": 15},
            },
            "required": ["paths"],
        },
    },
    {
        "name": "brain_code_graph",
        "description": (
            "[PRIMARY: Symbol / route / impact lookup] Start here whenever you know a symbol, class, method, constant, enum, interface, re-export, or API route name. "
            "Pass `queries=[...]` with `include_body=true` and `include_refs=true` for a 1-shot compound lookup (definitions + source bodies + ranked cross-file callers in one round-trip)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "default": ""},
                "queries": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Batch list of symbol/file/route queries to look up in ONE call.",
                },
                "kind": {"type": "string", "enum": ["auto", "symbol", "file", "dependents", "tests", "api"], "default": "auto"},
                "limit": {"type": "integer", "default": 15},
                "include_body": {
                    "type": "boolean",
                    "default": False,
                    "description": "Attach source body slices for top matched symbols in the same call.",
                },
                "include_refs": {
                    "type": "boolean",
                    "default": False,
                    "description": "Attach ranked cross-file caller references for each query in the same call.",
                },
                "max_body_lines": {"type": "integer", "default": 60},
                "max_refs": {"type": "integer", "default": 10},
            },
            "required": [],
        },
    },
    {
        "name": "brain_symbols_overview",
        "description": (
            "[FOLLOW-UP: Large file outline] Zero-LSP compact structural symbol outline (qualname, kind, line spans) for a known large file or folder before reading full code. "
            "Sets truncated=true when symbols exceed limit. Pass include_signature=true only when full signatures or docstrings are needed."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Repo-relative source file or directory path."},
                "depth": {"type": "integer", "default": 2, "description": "1 = top-level classes/functions only; 2 = include methods."},
                "limit": {"type": "integer", "default": 80},
                "include_signature": {
                    "type": "boolean",
                    "default": False,
                    "description": "Include full signature and docstring preview (default False for compact token-saving output).",
                },
            },
            "required": ["path"],
        },
    },
    {
        "name": "brain_find_symbol",
        "description": (
            "[FOLLOW-UP: Exact symbol body slice] Narrow follow-up to locate exact Class.method definitions/bodies (for Turn-1 discovery, prefer brain_code_graph with include_body=true). "
            "Use `name_paths` array to batch-lookup multiple symbols in ONE call."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name_path": {"type": "string", "default": "", "description": "Single symbol name or qualified path (e.g. 'MyClass.run' or 'MyClass/run')."},
                "name_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Batch list of symbol names or Class.method paths to look up in ONE call.",
                },
                "relative_path": {"type": "string", "default": "", "description": "Optional repo-relative file or folder scope."},
                "kind": {"type": "string", "default": "", "description": "Optional kind filter (function, method, class, cs_type, cs_method, js_function, etc.)."},
                "include_body": {"type": "boolean", "default": False},
                "substring_matching": {"type": "boolean", "default": False},
                "max_body_lines": {"type": "integer", "default": 120},
                "limit": {"type": "integer", "default": 10},
            },
            "required": [],
        },
    },
    {
        "name": "brain_find_references",
        "description": (
            "[FOLLOW-UP: Deep caller scan] Narrow follow-up for caller-qualified references with optional `definition_file` (for Turn-1 discovery, prefer brain_code_graph with include_refs=true). "
            "Catches dynamic string refs (patch.object/monkeypatch/getattr), Go/TS types, JSX, and 2-hop barrel re-exports. Use `name_paths` for batch calls."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name_path": {"type": "string", "default": "", "description": "Single target symbol name or Class.method path."},
                "name_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Batch list of symbol names or Class.method paths to find references for in ONE call.",
                },
                "definition_file": {"type": "string", "default": "", "description": "Optional defining file to sharpen import-graph confidence."},
                "relative_path": {"type": "string", "default": "", "description": "Optional search scope file or folder."},
                "include_snippets": {"type": "boolean", "default": True},
                "limit": {"type": "integer", "default": 20},
            },
            "required": [],
        },
    },
    {
        "name": "brain_search_code",
        "description": (
            "[PRIMARY: Literal / regex / error-string search] Start here when searching non-symbol text (error messages, event/socket strings, UI labels, config keys, or comments). "
            "Low-RAM streaming search across indexed source files that annotates every hit with its enclosing `Class.method` caller. "
            "Filter by folder/file with `relative_path` (not `scope`)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "default": "", "description": "Literal text or regex pattern to search in source code."},
                "queries": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Batch list of up to 6 patterns to search in ONE call.",
                },
                "regex": {"type": "boolean", "default": False, "description": "Treat query as regex (default False = fast literal substring)."},
                "case_sensitive": {"type": "boolean", "default": False},
                "relative_path": {"type": "string", "default": "", "description": "Optional repo-relative file or folder scope."},
                "lang": {"type": "string", "default": "", "description": "Optional extension filter (e.g. 'py', 'ts', 'tsx', 'go', 'js')."},
                "limit": {"type": "integer", "default": 25, "description": "Max hits per query (single default 25; batch default 20, explicit up to 100)."},
            },
            "required": [],
        },
    },
    {
        "name": "brain_search_docs",
        "description": (
            "Search repository docs with CJK+English FTS5 ranking. Defaults to scope='active' "
            "(constitution, active docs, issues, skills, READMEs) while isolating archive/logs/plans."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "scope": {"type": "string", "enum": ["active", "issues", "skills", "history", "all"], "default": "active"},
                "limit": {"type": "integer", "default": 8},
                "excerpt_chars": {"type": "integer", "default": 320},
            },
            "required": ["query"],
        },
    },
    {
        "name": "brain_issues",
        "description": (
            "Query structured issues parsed from Markdown issue trackers. "
            "Pass `keywords` array to OR-match multiple related topics in ONE call instead of looping single queries."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "default": ""},
                "keywords": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of OR-matched keywords to query multiple topics in a single call.",
                },
                "status": {"type": "string", "default": "open"},
                "limit": {"type": "integer", "default": 15},
                "include_detail": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "brain_guard",
        "description": "Run security, path-boundary, config-health, and custom regex guardrails on paths or staged blobs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "paths": {"type": "array", "items": {"type": "string"}},
                "staged_only": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "brain_coordination",
        "description": "Inspect local work claims and optional external collaborator roster.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "paths": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    {
        "name": "brain_reindex",
        "description": "Incrementally update or rebuild the local SQLite FTS5 & code graph index.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "force": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "brain_config_summary",
        "description": "Inspect active preset, configured contracts, custom guard rules, and available presets.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "brain_handoff",
        "description": "Save, load, list, or clear a compact per-conversation structured handoff checkpoint (goal, verified facts, dead ends, next steps, constraints) to survive context compaction or cross-session handovers. Always use each conversation's own fixed slot (e.g. conv-xxxxxxxxxx from Pre-Compaction Notice) so concurrent conversations never mix or overwrite each other.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["save", "load", "list", "clear"],
                    "default": "load",
                    "description": "Operation to perform on the handoff store.",
                },
                "slot": {
                    "type": "string",
                    "default": "default",
                    "description": "Fixed per-conversation slot name (e.g. conv-xxxxxxxxxx; never share 'default' across concurrent conversations).",
                },
                "conversation_id": {
                    "type": "string",
                    "description": "Optional owning conversation ID stored for strict per-conversation ownership verification on post-compaction recovery.",
                },
                "goal": {"type": "string", "description": "Active goal and hard scope boundaries (for save)."},
                "verified": {"type": "array", "items": {"type": "string"}, "description": "Completed and verified edits/tests/facts (for save)."},
                "in_progress": {"type": "array", "items": {"type": "string"}, "description": "Unverified or ongoing work and current blockers (for save)."},
                "dead_ends": {"type": "array", "items": {"type": "string"}, "description": "Disproven paths or traps not to retry after compaction (for save)."},
                "next_steps": {"type": "array", "items": {"type": "string"}, "description": "Exact next action, command, or file:line to resume immediately (for save)."},
                "constraints": {"type": "array", "items": {"type": "string"}, "description": "User preferences, formatting rules, or safety redlines (for save)."},
                "files": {"type": "array", "items": {"type": "string"}, "description": "Key repo-relative file paths touched or under investigation (for save)."},
                "note": {"type": "string", "description": "Optional brief extra note (for save)."},
                "include_git": {"type": "boolean", "default": False, "description": "Optionally attach git branch/status/diff-stat snapshot on save (default False for fast pure-JSON write and to avoid cross-repo dirty noise)."},
                "fallback_default": {"type": "boolean", "default": False, "description": "On load, fall back to 'default' slot if requested slot is missing."},
                "include_live_git": {"type": "boolean", "default": False, "description": "On load, also capture current live git status alongside saved snapshot."},
                "limit": {"type": "integer", "default": 20, "description": "Maximum slots to return on list."},
            },
        },
    },
]


TOOLS = [
    {
        **tool,
        "inputSchema": {
            **tool["inputSchema"],
            "properties": {
                **tool["inputSchema"].get("properties", {}),
                "root": _ROOT_PROP,
                "max_response_chars": _MAX_RESPONSE_CHARS_PROP,
            },
        },
    }
    for tool in _BASE_TOOLS
]


def _dump_compact(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _serialize_with_budget(payload: dict[str, Any], max_response_chars: int) -> str:
    """Serialize compactly and progressively trim oversized arrays/excerpts to obey max_response_chars."""
    text = _dump_compact(payload)
    if max_response_chars <= 0 or len(text) <= max_response_chars:
        return text

    orig_len = len(text)
    trimmed = copy.deepcopy(payload)
    trunc_info = {
        "reason": "max_response_chars",
        "limit": max_response_chars,
        "original_chars": orig_len,
        "hint": "Narrow paths/query, pass specific kind, or raise max_response_chars.",
    }
    trimmed["_truncated"] = trunc_info

    def _over() -> bool:
        return len(_dump_compact(trimmed)) > max_response_chars

    def _trim_body(obj: Any, cap: int = 240, keep: int = 200) -> None:
        if isinstance(obj, dict) and isinstance(obj.get("body"), str) and len(obj["body"]) > cap:
            obj["body"] = obj["body"][:keep] + "\n...[budget-trimmed]"

    def _pop_until_fit(lst: Any, min_keep: int = 1) -> None:
        if isinstance(lst, list):
            while len(lst) > min_keep and _over():
                lst.pop()

    # 1) Shrink contract_excerpts, code_impact, and bundled symbol_details
    excerpts = trimmed.get("contract_excerpts")
    if isinstance(excerpts, list) and excerpts:
        for ex in excerpts:
            _trim_body(ex)
        _pop_until_fit(excerpts, 1)
        if len(excerpts) == 1 and _over() and isinstance(excerpts[0], dict) and "body" in excerpts[0]:
            excerpts[0]["body"] = str(excerpts[0]["body"])[:120] + "...[budget-trimmed]"

    impacts = trimmed.get("code_impact")
    if isinstance(impacts, list) and _over():
        for cap in (8, 4, 2):
            if not _over():
                break
            for item in impacts:
                if isinstance(item, dict):
                    for k in ("symbols", "depends_on", "imported_by", "cross_language_api_peers", "api_endpoints"):
                        if isinstance(item.get(k), list) and len(item[k]) > cap:
                            item[k] = item[k][:cap]

    sym_details = trimmed.get("symbol_details")
    if isinstance(sym_details, list) and _over():
        for sd in sym_details:
            if isinstance(sd, dict):
                for m in sd.get("definitions") or []:
                    _trim_body(m)
                if isinstance(sd.get("references"), list) and len(sd["references"]) > 5:
                    sd["references"] = sd["references"][:5]
        _pop_until_fit(sym_details, 1)

    # 2) Shrink search/issues/graph/batch-symbol result lists
    if isinstance(trimmed.get("results"), list):
        for r in trimmed["results"]:
            if isinstance(r, dict):
                if isinstance(r.get("excerpt"), str) and len(r["excerpt"]) > 160:
                    r["excerpt"] = r["excerpt"][:140] + "..."
                for m in r.get("matches") or []:
                    _trim_body(m)
        _pop_until_fit(trimmed["results"], 1)

    if isinstance(trimmed.get("issues"), list):
        for r in trimmed["issues"]:
            if isinstance(r, dict):
                r.pop("detail", None)
        _pop_until_fit(trimmed["issues"], 1)

    for list_key in ("symbols", "edges", "api_links", "references"):
        _pop_until_fit(trimmed.get(list_key), 2)

    if isinstance(trimmed.get("matches"), list):
        for m in trimmed["matches"]:
            _trim_body(m)
        _pop_until_fit(trimmed["matches"], 1)

    out = _dump_compact(trimmed)
    if len(out) <= max_response_chars:
        return out

    # Final safe JSON fallback: fit strictly inside max_response_chars even after JSON escaping
    fallback: dict[str, Any] = {"_truncated": trunc_info, "keys": list(payload.keys())}
    base_len = len(_dump_compact(fallback))
    if base_len < max_response_chars - 24:
        lo, hi = 0, min(len(out), max_response_chars - base_len)
        best = ""
        while lo <= hi:
            mid = (lo + hi) // 2
            cand = _dump_compact({**fallback, "preview": out[:mid]})
            if len(cand) <= max_response_chars:
                best = cand
                lo = mid + 1
            else:
                hi = mid - 1
        if best:
            return best
    if base_len <= max_response_chars:
        return _dump_compact(fallback)
    stub = _dump_compact({"_truncated": {"reason": "max_response_chars", "limit": max_response_chars, "original_chars": orig_len}})
    if len(stub) <= max_response_chars:
        return stub
    tiny = _dump_compact({"_truncated": True})
    return tiny if len(tiny) <= max_response_chars else stub


def _resolve_call_root(default_root: Path, default_db: Path | None, args: dict[str, Any]) -> tuple[Path, Path | None]:
    raw_root = str(args.get("root") or "").strip()
    if not raw_root:
        return default_root, default_db
    target = Path(raw_root).expanduser().resolve()
    if not target.is_dir():
        raise BrainError(f"Requested project root does not exist: {raw_root}")
    if target == default_root.resolve():
        return default_root, default_db
    return target, None


def _dispatch_tool(root: Path, db_path: Path | None, name: str, args: dict[str, Any]) -> dict[str, Any]:
    target_root, target_db = _resolve_call_root(root, db_path, args)
    ttl_sec = _MCP_REFRESH_TTL_SEC
    if name == "brain_edit_brief":
        return get_edit_brief(
            target_root,
            args.get("paths") or [],
            include_body=bool(args.get("include_body", True)),
            max_chars=int(args.get("max_chars", 5000)),
            max_symbols=int(args.get("max_symbols", 15)),
            max_edges=int(args.get("max_edges", 15)),
            include_roster=bool(args.get("include_roster", False)),
            symbols=args.get("symbols") or None,
            symbol_max_body_lines=int(args.get("symbol_max_body_lines", 80)),
            max_symbol_refs=int(args.get("max_symbol_refs", 15)),
            db_path=target_db,
            ttl_sec=ttl_sec,
        )
    if name == "brain_code_graph":
        return query_code_graph(
            target_root,
            str(args.get("query", "")),
            queries=args.get("queries") or None,
            kind=str(args.get("kind", "auto")),
            limit=int(args.get("limit", 15)),
            include_body=bool(args.get("include_body", False)),
            include_refs=bool(args.get("include_refs", False)),
            max_body_lines=int(args.get("max_body_lines", 60)),
            max_refs=int(args.get("max_refs", 10)),
            db_path=target_db,
            ttl_sec=ttl_sec,
        )
    if name == "brain_symbols_overview":
        return get_symbols_overview(
            target_root,
            str(args.get("path", "")),
            depth=int(args.get("depth", 2)),
            limit=int(args.get("limit", 80)),
            include_signature=bool(args.get("include_signature", False)),
            db_path=target_db,
            ttl_sec=ttl_sec,
        )
    if name == "brain_find_symbol":
        return find_symbol(
            target_root,
            str(args.get("name_path", "")),
            relative_path=str(args.get("relative_path", "")),
            kind=str(args.get("kind", "")),
            include_body=bool(args.get("include_body", False)),
            substring_matching=bool(args.get("substring_matching", False)),
            max_body_lines=int(args.get("max_body_lines", 120)),
            limit=int(args.get("limit", 10)),
            name_paths=args.get("name_paths") or None,
            db_path=target_db,
            ttl_sec=ttl_sec,
        )
    if name == "brain_find_references":
        raw_lim = args.get("limit")
        return find_references(
            target_root,
            str(args.get("name_path", "")),
            name_paths=args.get("name_paths") or None,
            definition_file=str(args.get("definition_file", "")),
            relative_path=str(args.get("relative_path", "")),
            include_snippets=bool(args.get("include_snippets", True)),
            limit=(int(raw_lim) if raw_lim is not None else None),
            db_path=target_db,
            ttl_sec=ttl_sec,
        )
    if name == "brain_search_code":
        raw_lim = args.get("limit")
        out = search_code(
            target_root,
            str(args.get("query", "")),
            queries=args.get("queries") or None,
            regex=bool(args.get("regex", False)),
            case_sensitive=bool(args.get("case_sensitive", False)),
            relative_path=str(args.get("relative_path", "")),
            lang=str(args.get("lang", "")),
            limit=(int(raw_lim) if raw_lim is not None else None),
            db_path=target_db,
            ttl_sec=ttl_sec,
        )
        if "scope" in args and not str(args.get("relative_path", "")).strip():
            out["hint"] = "Ignored unsupported parameter 'scope'; pass 'relative_path' to filter by folder/file."
        return out
    if name == "brain_search_docs":
        return search_docs(
            target_root,
            str(args.get("query", "")),
            scope=str(args.get("scope", "active")),
            limit=int(args.get("limit", 8)),
            excerpt_chars=int(args.get("excerpt_chars", 320)),
            db_path=target_db,
            ttl_sec=ttl_sec,
        )
    if name == "brain_issues":
        return query_issues(
            target_root,
            query=str(args.get("query", "")),
            keywords=args.get("keywords") or None,
            status=str(args.get("status", "open")),
            limit=int(args.get("limit", 15)),
            include_detail=bool(args.get("include_detail", False)),
            db_path=target_db,
            ttl_sec=ttl_sec,
        )
    if name == "brain_guard":
        return run_guard(target_root, paths=args.get("paths") or None, staged_only=bool(args.get("staged_only", False)))
    if name == "brain_coordination":
        return get_coordination_status(target_root, paths=args.get("paths") or None)
    if name == "brain_reindex":
        return build_or_update_index(target_root, db_path=target_db, force=bool(args.get("force", False)))
    if name == "brain_config_summary":
        cfg = load_config(target_root)
        return {
            "root": str(target_root),
            "preset": cfg.get("preset", "default"),
            "available_presets": sorted(list_presets()),
            "contract_ids": sorted(cfg.get("contracts", {})),
            "custom_guard_rule_ids": [r.get("id") for r in cfg.get("guard", {}).get("custom_rules", []) if isinstance(r, dict)],
            "active_tiers": cfg.get("docs", {}).get("active_tiers", []),
        }
    if name == "brain_handoff":
        action = str(args.get("action") or "load").strip().lower()
        slot = str(args.get("slot") or "default")
        if action == "save":
            return save_handoff(
                target_root,
                slot=slot,
                goal=str(args.get("goal") or ""),
                verified=args.get("verified"),
                in_progress=args.get("in_progress"),
                dead_ends=args.get("dead_ends"),
                next_steps=args.get("next_steps"),
                constraints=args.get("constraints"),
                files=args.get("files"),
                note=str(args.get("note") or ""),
                include_git=bool(args.get("include_git", False)),
                conversation_id=str(args.get("conversation_id") or ""),
            )
        if action == "load":
            return load_handoff(
                target_root,
                slot=slot,
                fallback_default=bool(args.get("fallback_default", False)),
                include_live_git=bool(args.get("include_live_git", False)),
            )
        if action == "list":
            return list_handoffs(target_root, limit=int(args.get("limit", 20)))
        if action == "clear":
            return clear_handoff(target_root, slot=slot)
        raise BrainError(f"Unsupported brain_handoff action: {action!r} (expected save|load|list|clear)")
    raise KeyError(f"Unknown tool: {name}")


def handle_message(root: Path, msg: dict[str, Any], *, db_path: Path | None = None) -> dict[str, Any] | None:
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
            payload = _dispatch_tool(root, db_path, tname, targs)
            is_batch_call = (
                tname in ("brain_code_graph", "brain_find_references", "brain_find_symbol", "brain_search_code")
                and len(targs.get("queries") or targs.get("name_paths") or []) >= 2
            )
            is_compound_graph = tname == "brain_code_graph" and (targs.get("include_body") or targs.get("include_refs"))
            if tname == "brain_edit_brief" and targs.get("symbols"):
                default_budget = 14000
            elif is_batch_call or is_compound_graph:
                default_budget = 16000
            else:
                default_budget = 10000
            max_resp = int(targs.get("max_response_chars", default_budget))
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


def _read_next_message(stream) -> tuple[dict[str, Any] | None, str]:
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


def _write_message(stream, payload: dict[str, Any], mode: str) -> None:
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if mode == "lsp":
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        stream.write(header + encoded)
    else:
        stream.write(encoded + b"\n")
    stream.flush()


def serve_stdio(root: Path | None = None, *, db_path: Path | None = None) -> int:
    root_p = resolve_root(root)
    stdin_buf = sys.stdin.buffer
    stdout_buf = sys.stdout.buffer
    write_lock = threading.Lock()
    workers = _MCP_MAX_WORKERS

    def _emit(resp: dict[str, Any] | None, mode: str) -> None:
        if resp is None:
            return
        with write_lock:
            _write_message(stdout_buf, resp, mode)

    def _run_and_emit(msg_obj: dict[str, Any], mode: str) -> None:
        try:
            resp = handle_message(root_p, msg_obj, db_path=db_path)
            _emit(resp, mode)
        except Exception as exc:
            mid = msg_obj.get("id")
            if mid is not None:
                _emit(
                    {
                        "jsonrpc": "2.0",
                        "id": mid,
                        "error": {"code": -32603, "message": f"Internal error: {type(exc).__name__}"},
                    },
                    mode,
                )

    pending: list[Future[None]] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while True:
            try:
                msg, mode = _read_next_message(stdin_buf)
            except Exception as exc:
                print(f"[project-brain-mcp] read error: {exc}", file=sys.stderr, flush=True)
                break
            if msg is None:
                break
            method = msg.get("method", "")
            # Keep handshake / notifications synchronous; dispatch tool calls concurrently
            if workers <= 1 or method in ("initialize", "notifications/initialized"):
                _run_and_emit(msg, mode)
            else:
                pending = [f for f in pending if not f.done()]
                pending.append(pool.submit(_run_and_emit, msg, mode))
        for fut in pending:
            fut.result()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Project Brain MCP stdio server")
    parser.add_argument("--root", type=Path, default=None, help="Target repository root (defaults to CWD)")
    parser.add_argument("--db", type=Path, default=None, help="Optional SQLite index path override")
    args = parser.parse_args(argv)
    return serve_stdio(args.root, db_path=args.db)


if __name__ == "__main__":
    raise SystemExit(main())
