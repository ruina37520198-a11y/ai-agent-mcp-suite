"""Targeted edit briefing, cross-language code graph queries, tiered FTS5 search, issues, and coordination view."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import sqlite3
from typing import Any

from project_brain import BrainError
from project_brain.claims import find_overlaps, list_claims
from project_brain.config import match_any_glob, resolve_root
from project_brain.indexer import open_readonly_or_refresh

TIER_WEIGHTS = {
    "constitution": 5.0,
    "active_contract": 4.0,
    "issue_tracker": 3.5,
    "skill": 3.0,
    "module_readme": 2.8,
    "doc": 1.0,
    "planning": 0.9,
    "update_log": 0.7,
    "debug_log": 0.7,
    "unclassified_doc": 0.5,
    "history": 0.4,
    "generated_rule": 0.3,
}
HISTORICAL_TIERS = frozenset({"history", "debug_log", "update_log", "planning"})
_HISTORICAL_HEADING_RE = re.compile(
    r"(舊版本交付紀錄|歷史契約|已取代的歷史|已取代|修復前歷史|\b(?:historical|deprecated|superseded|archive|legacy record)\b)",
    re.IGNORECASE,
)


def _is_historical_heading(heading: str) -> bool:
    return bool(_HISTORICAL_HEADING_RE.search(heading or ""))


def _compact_newlines(text: str) -> str:
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _normalize_targets(root_p: Path, cfg: dict[str, Any], paths: list[str]) -> list[str]:
    if not paths:
        raise BrainError("At least one repo-relative path is required.")
    forbidden = cfg.get("guard", {}).get("forbidden_paths", [])
    cleaned: list[str] = []
    for raw in paths:
        if not isinstance(raw, str) or "\x00" in raw:
            raise BrainError("Target path contains invalid null character.")
        try:
            p = Path(raw)
            full = p.resolve() if p.is_absolute() else (root_p / raw).resolve()
        except (OSError, ValueError) as exc:
            raise BrainError(f"Invalid target path '{raw}': {exc}") from exc
        if not full.is_relative_to(root_p):
            raise BrainError(f"Target path escapes project root: {raw}")
        rel = full.relative_to(root_p).as_posix()
        if rel in ("", "."):
            raise BrainError("Target cannot be empty root; pass specific folders or files.")
        if match_any_glob(rel, forbidden):
            raise BrainError(f"Refusing forbidden/private path '{rel}' in Project Brain queries.")
        cleaned.append(rel)
    return cleaned


def _fts_query_terms(query: str) -> tuple[str, str]:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff\u3040-\u30ff-]+", " ", query).strip()
    tokens = [t for t in cleaned.split() if t]
    if not tokens:
        return "", ""
    quoted_tok = " OR ".join(f'"{t}"' for t in tokens[:8])
    cjk_or_long = [t for t in tokens if len(t) >= 3]
    quoted_tri = " OR ".join(f'"{t}"' for t in cjk_or_long[:8])
    return quoted_tri, quoted_tok


def _is_closed_status(status_text: str, closed_statuses: list[str]) -> bool:
    low = status_text.casefold()
    return any(str(c).casefold() in low for c in closed_statuses if str(c).strip())


def get_coordination_status(
    root: Path | str | None,
    paths: list[str] | None = None,
    *,
    roster_file_override: Path | None = None,
    include_external_members: bool = True,
) -> dict[str, Any]:
    root_p = resolve_root(root)
    cfg = __import__("project_brain.config", fromlist=["load_config"]).load_config(root_p)
    active = list_claims(root_p)
    overlaps = find_overlaps(active, paths) if paths else []

    roster_raw = str(roster_file_override or cfg.get("coordination", {}).get("external_roster_file") or "").strip()
    roster_members: list[dict[str, str]] = []
    roster_present = False
    if roster_raw:
        rp = Path(roster_raw)
        if not rp.is_absolute():
            rp = (root_p / rp).resolve()
        roster_present = rp.is_file()
        if roster_present:
            try:
                data = json.loads(rp.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("sessions"), dict):
                    for name, info in data["sessions"].items():
                        if isinstance(info, dict) and info.get("standby_enabled", True) is not False and not info.get("paused"):
                            roster_members.append({
                                "name": str(info.get("name", name)),
                                "platform": str(info.get("platform", "")),
                                "duty": str(info.get("duty", ""))[:100],
                            })
                elif isinstance(data, dict) and isinstance(data.get("members"), list):
                    for m in data["members"]:
                        if isinstance(m, dict) and m.get("standby_enabled", True) is not False and not m.get("paused"):
                            roster_members.append({
                                "name": str(m.get("name", "")),
                                "platform": str(m.get("platform", "")),
                                "duty": str(m.get("duty", ""))[:100],
                            })
            except (OSError, json.JSONDecodeError):
                roster_members = []

    show_members = include_external_members or bool(overlaps)
    return {
        "active_claims": active,
        "overlapping_claims": overlaps,
        "external_roster_configured": bool(roster_raw),
        "external_roster_found": roster_present,
        "external_active_count": len(roster_members),
        "external_members": roster_members[:15] if show_members else [],
    }


def get_edit_brief(
    root: Path | str | None,
    paths: list[str],
    *,
    include_body: bool = True,
    max_chars: int = 5000,
    max_symbols: int = 15,
    max_edges: int = 15,
    include_roster: bool = False,
    symbols: list[str] | None = None,
    symbol_max_body_lines: int = 80,
    max_symbol_refs: int = 15,
    ttl_sec: float = 0.0,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Return matched contracts, cross-language code impact, covering tests, open issues, optional symbol bundles, and claims."""
    root_p, cfg, conn = open_readonly_or_refresh(root, db_path, ttl_sec=ttl_sec, check_paths=paths)
    try:
        targets = _normalize_targets(root_p, cfg, paths)
        contracts = cfg.get("contracts", {})
        matched_contracts: list[dict[str, Any]] = []
        checks: set[str] = set()
        doc_paths: list[str] = []

        for cid, rule in contracts.items():
            if not isinstance(rule, dict):
                continue
            pats = rule.get("paths", [])
            if any(match_any_glob(t, pats) for t in targets):
                matched_contracts.append({
                    "id": cid,
                    "title": rule.get("title", cid),
                    "paths": pats,
                    "docs": rule.get("docs", []),
                    "checks": rule.get("checks", []),
                    "notes": rule.get("notes", ""),
                })
                for ck in rule.get("checks", []):
                    checks.add(str(ck))
                for dp in rule.get("docs", []):
                    if dp not in doc_paths:
                        doc_paths.append(dp)

        # Protected file warnings
        protected_notices: list[str] = []
        for pf in cfg.get("guard", {}).get("protected_files", []):
            if isinstance(pf, dict) and any(match_any_glob(t, pf.get("paths", [])) for t in targets):
                protected_notices.append(str(pf.get("message", "Protected path")))

        # Doc excerpts with fair per-doc budgeting and strict cutoff (no header-only tails)
        excerpts: list[dict[str, Any]] = []
        used_chars = 0
        omitted_sections = 0
        omitted_historical = 0
        total_docs = len(doc_paths)

        for doc_idx, dp in enumerate(doc_paths):
            secs = conn.execute(
                "SELECT heading, lineno, body, sha256 FROM doc_sections WHERE file_path=? ORDER BY lineno",
                (dp,),
            ).fetchall()

            active_rows: list[dict[str, Any]] = []
            if secs:
                for row in secs:
                    if _is_historical_heading(row["heading"]):
                        omitted_historical += 1
                        continue
                    active_rows.append({
                        "heading": row["heading"],
                        "lineno": row["lineno"],
                        "body": _compact_newlines(row["body"]),
                        "sha256": row["sha256"][:12],
                    })
            else:
                fp = (root_p / dp).resolve()
                if fp.is_file() and fp.is_relative_to(root_p):
                    raw = fp.read_text(encoding="utf-8-sig", errors="replace")
                    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
                    active_rows.append({
                        "heading": "(file)",
                        "lineno": 1,
                        "body": _compact_newlines(raw),
                        "sha256": digest,
                    })

            if not include_body:
                for row in active_rows:
                    excerpts.append({
                        "source": dp,
                        "heading": row["heading"],
                        "lineno": row["lineno"],
                        "sha256": row["sha256"],
                    })
                continue

            remaining_total = max_chars - used_chars
            if remaining_total <= 40:
                omitted_sections += len(active_rows)
                continue

            remaining_docs = max(1, total_docs - doc_idx)
            doc_budget = min(remaining_total, max(900, remaining_total // remaining_docs))
            doc_used = 0

            for sec_idx, row in enumerate(active_rows):
                avail = min(doc_budget - doc_used, max_chars - used_chars)
                if avail <= 40:
                    omitted_sections += len(active_rows) - sec_idx
                    break
                body_txt = row["body"]
                take = min(len(body_txt), avail)
                snippet = body_txt[:take]
                if take < len(body_txt):
                    snippet += "\n...[truncated]"
                excerpts.append({
                    "source": dp,
                    "heading": row["heading"],
                    "lineno": row["lineno"],
                    "sha256": row["sha256"],
                    "body": snippet,
                })
                used_chars += len(snippet)
                doc_used += len(snippet)

        excerpts_summary = {
            "returned_sections": len(excerpts),
            "omitted_sections": omitted_sections,
            "omitted_historical_sections": omitted_historical,
            "used_chars": used_chars,
            "max_chars": max_chars,
        }

        # Code Graph Impact (bounded per target, preserving test_covers first)
        code_impact: list[dict[str, Any]] = []
        keywords: set[str] = set()
        sym_cap = max(1, max_symbols)
        edge_cap = max(1, max_edges)
        api_cap = 15
        peer_cap = 12

        for rel in targets:
            keywords.add(PurePosixPath(rel).stem)
            for part in PurePosixPath(rel).parts[:-1]:
                if len(part) >= 3:
                    keywords.add(part)

            sym_total = conn.execute(
                "SELECT COUNT(*) FROM symbols WHERE file_path=? OR file_path LIKE ?",
                (rel, f"{rel}/%"),
            ).fetchone()[0]
            syms = conn.execute(
                "SELECT file_path, name, qualname, kind, lineno, signature FROM symbols WHERE file_path=? OR file_path LIKE ? ORDER BY file_path, lineno LIMIT ?",
                (rel, f"{rel}/%", sym_cap),
            ).fetchall()

            all_depends = conn.execute(
                "SELECT DISTINCT dst_target, kind FROM edges WHERE (src_file=? OR src_file LIKE ?) AND kind NOT IN ('api_route', 'api_call', 'i18n_key') ORDER BY kind, dst_target LIMIT 200",
                (rel, f"{rel}/%"),
            ).fetchall()
            all_imported = conn.execute(
                "SELECT DISTINCT src_file, kind FROM edges WHERE (dst_target=? OR dst_target LIKE ?) AND src_file != ? ORDER BY CASE WHEN kind='test_covers' THEN 0 ELSE 1 END, src_file LIMIT 200",
                (rel, f"{rel}/%", rel),
            ).fetchall()
            all_api_routes = [
                r["dst_target"]
                for r in conn.execute(
                    "SELECT DISTINCT dst_target FROM edges WHERE (src_file=? OR src_file LIKE ?) AND kind IN ('api_route', 'api_call') ORDER BY dst_target LIMIT 60",
                    (rel, f"{rel}/%"),
                ).fetchall()
            ]

            cross_peers_all: list[str] = []
            if all_api_routes:
                marks = ",".join("?" for _ in all_api_routes)
                peer_rows = conn.execute(
                    f"SELECT DISTINCT src_file, dst_target, kind FROM edges WHERE kind IN ('api_route','api_call') AND dst_target IN ({marks}) ORDER BY dst_target, src_file LIMIT 60",
                    all_api_routes,
                ).fetchall()
                cross_peers_all = [f"{r['src_file']} ({r['kind']} {r['dst_target']})" for r in peer_rows]

            trunc_meta: dict[str, int] = {}
            if sym_total > len(syms):
                trunc_meta["symbols_total"] = int(sym_total)
            if len(all_depends) > edge_cap:
                trunc_meta["depends_on_total"] = len(all_depends)
            if len(all_imported) > edge_cap:
                trunc_meta["imported_by_total"] = len(all_imported)
            if len(all_api_routes) > api_cap:
                trunc_meta["api_endpoints_total"] = len(all_api_routes)
            if len(cross_peers_all) > peer_cap:
                trunc_meta["cross_language_api_peers_total"] = len(cross_peers_all)

            imp_item: dict[str, Any] = {
                "target": rel,
                "symbols": [f"{r['kind']} {r['qualname']} ({r['file_path']}:{r['lineno']})" for r in syms],
                "depends_on": [f"{r['dst_target']} [{r['kind']}]" for r in all_depends[:edge_cap]],
                "imported_by": [f"{r['src_file']} [{r['kind']}]" for r in all_imported[:edge_cap]],
                "api_endpoints": all_api_routes[:api_cap],
                "cross_language_api_peers": cross_peers_all[:peer_cap],
            }
            if trunc_meta:
                imp_item["truncated"] = trunc_meta
            code_impact.append(imp_item)

        # Open issues (bounded compact summary)
        closed_statuses = [str(s) for s in cfg.get("issues", {}).get("closed_statuses", [])]
        related_issues: list[dict[str, Any]] = []
        if keywords:
            all_issues = conn.execute("SELECT issue_id, title, status, category, next_step FROM issues ORDER BY issue_id").fetchall()
            low_kws = [k.casefold() for k in keywords if len(k) >= 3]
            for r in all_issues:
                if _is_closed_status(r["status"], closed_statuses):
                    continue
                blob = f"{r['title']} {r['category']} {r['next_step']}".casefold()
                if any(kw in blob for kw in low_kws):
                    item = dict(r)
                    nxt = str(item.get("next_step") or "")
                    if len(nxt) > 120:
                        item["next_step"] = nxt[:117] + "..."
                    related_issues.append(item)
                    if len(related_issues) >= 5:
                        break

        # Optional one-shot symbol bundles (definition + body slice + ranked cross-file callers)
        symbol_details: list[dict[str, Any]] = []
        req_syms = [str(s).strip() for s in (symbols or []) if str(s).strip()]
        if req_syms:
            scope_rel = targets[0] if len(targets) == 1 else ""
            for sp in req_syms[:5]:
                sym_res = _find_symbol_in_conn(
                    root_p,
                    cfg,
                    conn,
                    sp,
                    relative_path=scope_rel,
                    include_body=True,
                    max_body_lines=symbol_max_body_lines,
                    limit=3,
                )
                def_file = sym_res["matches"][0]["file_path"] if sym_res["matches"] else scope_rel
                ref_res = _find_references_in_conn(
                    root_p,
                    cfg,
                    conn,
                    sp,
                    definition_file=def_file,
                    include_snippets=True,
                    limit=max_symbol_refs,
                )
                symbol_details.append({
                    "query": sp,
                    "definitions": sym_res["matches"],
                    "total_references": ref_res["total_matches"],
                    "references": ref_res["references"],
                })

        coord = get_coordination_status(root_p, targets, include_external_members=include_roster)
        out: dict[str, Any] = {
            "targets": targets,
            "matched_contracts": matched_contracts,
            "protected_notices": protected_notices,
            "recommended_checks": sorted(checks),
            "excerpts_summary": excerpts_summary,
            "contract_excerpts": excerpts,
            "code_impact": code_impact,
            "related_open_issues": related_issues,
            "coordination": coord,
        }
        if symbol_details:
            out["symbol_details"] = symbol_details
        return out
    finally:
        conn.close()


def _query_code_graph_in_conn(
    root_p: Path,
    cfg: dict[str, Any],
    conn: sqlite3.Connection,
    q: str,
    *,
    kind: str = "auto",
    limit: int = 15,
    include_body: bool = False,
    include_refs: bool = False,
    max_body_lines: int = 60,
    max_refs: int = 10,
) -> dict[str, Any]:
    like_q = f"%{q}%"
    bucket_limit = max(5, min(limit, 10)) if kind == "auto" else limit
    sym_rows: list[dict[str, Any]] = []
    edge_rows: list[dict[str, Any]] = []
    api_rows: list[dict[str, Any]] = []

    if kind in ("auto", "symbol", "file"):
        rows = conn.execute(
            "SELECT file_path, name, qualname, kind, lineno, end_lineno, signature, doc_summary FROM symbols "
            "WHERE name LIKE ? OR qualname LIKE ? OR file_path LIKE ? "
            "ORDER BY CASE WHEN name=? OR qualname=? OR qualname LIKE ? THEN 0 ELSE 1 END, file_path, lineno LIMIT ?",
            (like_q, like_q, like_q, q, q, f"%.{q}", bucket_limit),
        ).fetchall()
        sym_rows = [dict(r) for r in rows]

    if kind in ("auto", "dependents", "file", "tests"):
        sql = "SELECT src_file, dst_target, kind, lineno FROM edges WHERE dst_target LIKE ? OR src_file LIKE ?"
        params: list[Any] = [like_q, like_q]
        if kind == "tests":
            sql += " AND kind='test_covers'"
        sql += " ORDER BY src_file, lineno LIMIT ?"
        params.append(bucket_limit)
        edge_rows = [dict(r) for r in conn.execute(sql, params).fetchall()]

    if kind in ("auto", "api") or q.startswith("/"):
        api_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT src_file, dst_target, kind, lineno FROM edges "
                "WHERE kind IN ('api_route','api_call') AND (dst_target LIKE ? OR src_file LIKE ?) "
                "ORDER BY dst_target, kind, src_file LIMIT ?",
                (like_q, like_q, bucket_limit),
            ).fetchall()
        ]

    if include_body and sym_rows:
        body_cap = max(10, min(int(max_body_lines), 120))
        for item in sym_rows[:3]:
            s_ln = int(item.get("lineno") or 1)
            e_ln = int(item.get("end_lineno") or s_ln)
            body, trunc = _read_safe_lines(root_p, cfg, item["file_path"], s_ln, e_ln, max_lines=body_cap)
            if body is not None:
                item["body"] = body
                if trunc:
                    item["body_truncated"] = True

    out: dict[str, Any] = {
        "query": q,
        "kind": kind,
        "symbols": sym_rows,
        "edges": edge_rows,
        "api_links": api_rows,
    }

    if include_refs and q and not q.startswith("/"):
        exact_files = {s["file_path"] for s in sym_rows if s["name"] == q or s["qualname"] == q or s["qualname"].endswith(f".{q}")}
        def_f = next(iter(exact_files)) if len(exact_files) == 1 else ""
        ref_res = _find_references_in_conn(
            root_p,
            cfg,
            conn,
            q,
            definition_file=def_f,
            include_snippets=True,
            limit=max(1, min(int(max_refs), 30)),
        )
        out["total_references"] = ref_res["total_matches"]
        out["references"] = ref_res["references"]
        if ref_res.get("truncated"):
            out["references_truncated"] = True

    return out


def _run_batch(
    items: list[str],
    max_items: int,
    fn: Any,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    sliced = items[:max_items]
    results = [fn(item) for item in sliced]
    resp: dict[str, Any] = {"queries": sliced, **(extra or {}), "count": len(results), "results": results}
    if len(items) > max_items:
        resp["truncated_queries"] = len(items) - max_items
    return resp


def query_code_graph(
    root: Path | str | None,
    query: str = "",
    *,
    queries: list[str] | None = None,
    kind: str = "auto",
    limit: int = 15,
    include_body: bool = False,
    include_refs: bool = False,
    max_body_lines: int = 60,
    max_refs: int = 10,
    ttl_sec: float = 0.0,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Query symbols, reverse dependents, tests, or API route links in the code graph (supports batch & 1-shot compound mode)."""
    batch = [str(x).strip() for x in (queries or []) if str(x).strip()]
    q = (query or "").strip()
    if not batch and not q:
        raise BrainError("query or queries must not be empty")
    root_p, cfg, conn = open_readonly_or_refresh(root, db_path, ttl_sec=ttl_sec)
    try:
        if batch:
            per_lim, per_refs = max(3, min(limit, 8)), max(3, min(max_refs, 8))
            return _run_batch(
                batch,
                12,
                lambda item: _query_code_graph_in_conn(
                    root_p, cfg, conn, item, kind=kind, limit=per_lim,
                    include_body=include_body, include_refs=include_refs,
                    max_body_lines=max_body_lines, max_refs=per_refs,
                ),
                extra={"kind": kind},
            )
        return _query_code_graph_in_conn(
            root_p, cfg, conn, q, kind=kind, limit=limit,
            include_body=include_body, include_refs=include_refs,
            max_body_lines=max_body_lines, max_refs=max_refs,
        )
    finally:
        conn.close()


def search_docs(
    root: Path | str | None,
    query: str,
    *,
    scope: str = "active",
    limit: int = 8,
    excerpt_chars: int = 320,
    ttl_sec: float = 0.0,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Tiered CJK + multi-language FTS5 search over project documentation."""
    q = query.strip()
    if not q:
        raise BrainError("query must not be empty")
    _, cfg, conn = open_readonly_or_refresh(root, db_path, ttl_sec=ttl_sec)
    try:
        active_tiers = tuple(cfg.get("docs", {}).get("active_tiers", []))
        if scope == "active":
            tiers = active_tiers
        elif scope == "issues":
            tiers = ("issue_tracker",)
        elif scope == "skills":
            tiers = ("skill",)
        elif scope == "history":
            tiers = ("history", "debug_log", "update_log", "planning")
        elif scope == "all":
            tiers = ()
        else:
            raise BrainError(f"Invalid scope '{scope}'.")

        q_tri, q_tok = _fts_query_terms(q)
        tier_filter = f"AND d.tier IN ({','.join('?' for _ in tiers)})" if tiers else ""
        candidates: dict[tuple[str, int], dict[str, Any]] = {}
        snip_len = max(80, int(excerpt_chars))

        def _absorb(rows: list[sqlite3.Row], weight_mul: float) -> None:
            for r in rows:
                key = (r["path"], int(r["lineno"]))
                w = TIER_WEIGHTS.get(r["tier"], 1.0)
                hist_heading = _is_historical_heading(r["heading"])
                if hist_heading:
                    w *= 0.25
                score = (-float(r["rank"])) * w * weight_mul
                cur = candidates.get(key)
                if cur is None or score > cur["score"]:
                    is_hist = (r["tier"] in HISTORICAL_TIERS) or hist_heading
                    notice = ""
                    if r["tier"] in HISTORICAL_TIERS:
                        notice = "Historical/log/planning doc; prefer active contracts unless investigating past context."
                    elif hist_heading:
                        notice = "Historical/superseded section inside doc; prefer current sections."
                    candidates[key] = {
                        "path": r["path"],
                        "tier": r["tier"],
                        "heading": r["heading"],
                        "lineno": int(r["lineno"]),
                        "score": round(score, 4),
                        "excerpt": _compact_newlines(r["body"])[:snip_len],
                        "is_historical": is_hist,
                        "notice": notice,
                    }

        if q_tri:
            sql_tri = (
                "SELECT f.path, f.tier, f.heading, d.lineno, f.body, bm25(docs_fts, 2.0, 0.5, 4.0, 1.0) AS rank "
                "FROM docs_fts f JOIN doc_sections d ON d.file_path = f.path AND d.heading = f.heading "
                f"WHERE docs_fts MATCH ? {tier_filter} ORDER BY rank LIMIT ?"
            )
            _absorb(conn.execute(sql_tri, (q_tri, *tiers, limit * 4)).fetchall(), 1.2)

        if q_tok:
            sql_tok = (
                "SELECT f.path, f.tier, f.heading, d.lineno, f.body, bm25(docs_tok_fts, 2.0, 0.5, 4.0, 1.0) AS rank "
                "FROM docs_tok_fts f JOIN doc_sections d ON d.file_path = f.path AND d.heading = f.heading "
                f"WHERE docs_tok_fts MATCH ? {tier_filter} ORDER BY rank LIMIT ?"
            )
            _absorb(conn.execute(sql_tok, (q_tok, *tiers, limit * 4)).fetchall(), 1.0)

        if not candidates:
            like_q = f"%{q}%"
            sql_fb = (
                f"SELECT file_path AS path, tier, heading, lineno, body, -1.0 AS rank "
                f"FROM doc_sections d WHERE (heading LIKE ? OR body LIKE ?) {tier_filter} LIMIT ?"
            )
            _absorb(conn.execute(sql_fb, (like_q, like_q, *tiers, limit * 2)).fetchall(), 0.5)

        ranked = sorted(candidates.values(), key=lambda x: (-x["score"], x["path"], x["lineno"]))[:limit]
        return {"query": q, "scope": scope, "count": len(ranked), "results": ranked}
    finally:
        conn.close()


def query_issues(
    root: Path | str | None,
    *,
    query: str = "",
    keywords: list[str] | None = None,
    status: str = "open",
    limit: int = 15,
    include_detail: bool = False,
    ttl_sec: float = 0.0,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Query structured issues parsed from configured issue trackers. Supports single query or OR keywords list."""
    _, cfg, conn = open_readonly_or_refresh(root, db_path, ttl_sec=ttl_sec)
    try:
        closed_statuses = [str(s) for s in cfg.get("issues", {}).get("closed_statuses", [])]
        q_clean = query.strip()
        kw_list = [str(k).strip() for k in (keywords or []) if str(k).strip()]
        if q_clean and q_clean not in kw_list:
            kw_list.insert(0, q_clean)
        want_detail = bool(include_detail) or (len(kw_list) == 1 and bool(re.fullmatch(r"[A-Za-z]+-\d+", kw_list[0])))
        clauses: list[str] = []
        params: list[Any] = []
        if status not in ("open", "all"):
            clauses.append("status LIKE ?")
            params.append(f"%{status}%")
        if kw_list:
            or_parts: list[str] = []
            for kw in kw_list[:12]:
                lq = f"%{kw}%"
                or_parts.append("(issue_id LIKE ? OR title LIKE ? OR category LIKE ? OR next_step LIKE ? OR body LIKE ?)")
                params.extend([lq, lq, lq, lq, lq])
            clauses.append("(" + " OR ".join(or_parts) + ")")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        detail_col = "substr(body, 1, 500) AS detail, " if want_detail else ""
        rows = conn.execute(
            f"SELECT issue_id, title, status, category, next_step, {detail_col}source_file, lineno "
            f"FROM issues {where} ORDER BY issue_id",
            params,
        ).fetchall()

        filtered: list[dict[str, Any]] = []
        for r in rows:
            if status == "open" and _is_closed_status(r["status"], closed_statuses):
                continue
            filtered.append(dict(r))
            if len(filtered) >= limit:
                break

        total = conn.execute("SELECT COUNT(*) FROM issues").fetchone()[0]
        return {"total_tracked": total, "status_filter": status, "count": len(filtered), "issues": filtered}
    finally:
        conn.close()


def _read_safe_lines(
    root_p: Path,
    cfg: dict[str, Any],
    rel_path: str,
    start_line: int,
    end_line: int,
    max_lines: int = 120,
) -> tuple[str, bool]:
    """Read bounded source lines only if rel_path is inside root_p, non-symlink, and non-forbidden."""
    forbidden = cfg.get("guard", {}).get("forbidden_paths", [])
    if match_any_glob(rel_path, forbidden):
        return "", False
    fp = root_p / rel_path
    try:
        if fp.is_symlink():
            return "", False
        resolved = fp.resolve()
        if not resolved.is_relative_to(root_p) or not resolved.is_file():
            return "", False
        lines = resolved.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return "", False
    s_idx = max(0, int(start_line) - 1)
    e_idx = min(len(lines), max(s_idx + 1, int(end_line)))
    span = e_idx - s_idx
    cap = max(1, int(max_lines))
    truncated = span > cap
    chunk = lines[s_idx : s_idx + min(span, cap)]
    body = "\n".join(chunk)
    if truncated:
        body += f"\n...[{span - cap} more lines truncated]"
    return body, truncated


def get_symbols_overview(
    root: Path | str | None,
    path: str,
    *,
    depth: int = 2,
    limit: int = 80,
    include_signature: bool = False,
    ttl_sec: float = 0.0,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """List structured class/function/method outline for a file or folder without reading full source."""
    root_p, cfg, conn = open_readonly_or_refresh(root, db_path, ttl_sec=ttl_sec, check_paths=[path])
    try:
        rel = _normalize_targets(root_p, cfg, [path])[0]
        rows = conn.execute(
            "SELECT file_path, name, qualname, kind, lineno, end_lineno, signature, doc_summary "
            "FROM symbols WHERE file_path=? OR file_path LIKE ? ORDER BY file_path, lineno",
            (rel, f"{rel}/%"),
        ).fetchall()
        filtered = [
            r for r in rows
            if depth > 1 or r["kind"] not in ("method", "cs_method", "js_method")
        ]
        cap = max(1, int(limit))
        sliced = filtered[:cap]
        multi_file = len({r["file_path"] for r in sliced}) > 1
        items: list[dict[str, Any]] = []
        for r in sliced:
            entry: dict[str, Any] = {
                "qualname": r["qualname"],
                "kind": r["kind"],
                "lines": f"{r['lineno']}-{r['end_lineno']}",
            }
            if multi_file:
                entry["file_path"] = r["file_path"]
            if include_signature:
                entry["name"] = r["name"]
                entry["file_path"] = r["file_path"]
                entry["signature"] = r["signature"]
                if r["doc_summary"]:
                    entry["doc"] = r["doc_summary"]
            items.append(entry)
        result: dict[str, Any] = {
            "path": rel,
            "depth": int(depth),
            "total": len(filtered),
            "count": len(items),
            "symbols": items,
        }
        if len(filtered) > len(items):
            result["truncated"] = True
        return result
    finally:
        conn.close()


def _find_symbol_in_conn(
    root_p: Path,
    cfg: dict[str, Any],
    conn: sqlite3.Connection,
    name_path: str,
    *,
    relative_path: str = "",
    kind: str = "",
    include_body: bool = False,
    substring_matching: bool = False,
    max_body_lines: int = 120,
    limit: int = 10,
) -> dict[str, Any]:
    norm = name_path.strip().replace("/", ".")
    if not norm:
        raise BrainError("name_path must not be empty")
    clauses: list[str] = []
    params: list[Any] = []
    if relative_path.strip():
        rel_scope = _normalize_targets(root_p, cfg, [relative_path])[0]
        clauses.append("(file_path=? OR file_path LIKE ?)")
        params.extend([rel_scope, f"{rel_scope}/%"])
    if kind.strip():
        clauses.append("kind=?")
        params.append(kind.strip())

    base_where = (" AND ".join(clauses)) if clauses else "1=1"
    sql_exact = (
        "SELECT file_path, name, qualname, kind, lineno, end_lineno, signature, doc_summary "
        f"FROM symbols WHERE {base_where} AND (qualname=? OR qualname LIKE ? OR name=? OR LOWER(qualname)=LOWER(?)) "
        "ORDER BY file_path, lineno LIMIT 200"
    )
    rows = conn.execute(sql_exact, [*params, norm, f"%.{norm}", norm, norm]).fetchall()
    match_mode = "exact"
    if (not rows) or substring_matching:
        like_q = f"%{norm}%"
        sql_sub = (
            "SELECT file_path, name, qualname, kind, lineno, end_lineno, signature, doc_summary "
            f"FROM symbols WHERE {base_where} AND (qualname LIKE ? OR name LIKE ?) "
            "ORDER BY file_path, lineno LIMIT 200"
        )
        sub_rows = conn.execute(sql_sub, [*params, like_q, like_q]).fetchall()
        if not rows:
            rows = sub_rows
            match_mode = "substring" if substring_matching else "substring_fallback"
        else:
            seen_k = {(r["file_path"], r["qualname"], r["lineno"]) for r in rows}
            rows = list(rows) + [r for r in sub_rows if (r["file_path"], r["qualname"], r["lineno"]) not in seen_k]

    def _score_row(r: sqlite3.Row) -> tuple[int, str, int]:
        qn = r["qualname"]
        nm = r["name"]
        if qn == norm:
            rank = 0
        elif qn.casefold() == norm.casefold():
            rank = 1
        elif qn.endswith(f".{norm}"):
            rank = 2
        elif nm == norm:
            rank = 3
        else:
            rank = 4
        return (rank, r["file_path"], int(r["lineno"]))

    ranked = sorted(rows, key=_score_row)
    cap = max(1, int(limit))
    matches: list[dict[str, Any]] = []
    for r in ranked[:cap]:
        item: dict[str, Any] = {
            "file_path": r["file_path"],
            "name": r["name"],
            "qualname": r["qualname"],
            "kind": r["kind"],
            "lineno": int(r["lineno"]),
            "end_lineno": int(r["end_lineno"]),
            "signature": r["signature"],
        }
        if r["doc_summary"]:
            item["doc"] = r["doc_summary"]
        if include_body:
            body, b_trunc = _read_safe_lines(
                root_p,
                cfg,
                r["file_path"],
                int(r["lineno"]),
                int(r["end_lineno"]),
                max_lines=max_body_lines,
            )
            item["body"] = body
            if b_trunc:
                item["body_truncated"] = True
        matches.append(item)

    return {
        "query": name_path,
        "normalized_query": norm,
        "match_mode": match_mode,
        "total": len(ranked),
        "count": len(matches),
        "matches": matches,
    }


def find_symbol(
    root: Path | str | None,
    name_path: str = "",
    *,
    name_paths: list[str] | None = None,
    relative_path: str = "",
    kind: str = "",
    include_body: bool = False,
    substring_matching: bool = False,
    max_body_lines: int = 120,
    limit: int = 10,
    ttl_sec: float = 0.0,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Locate one or multiple symbol definitions in a single call and optionally read body slices."""
    batch = [str(n).strip() for n in (name_paths or []) if str(n).strip()]
    if name_path.strip() and name_path.strip() not in batch:
        batch.insert(0, name_path.strip())
    if not batch:
        raise BrainError("name_path or name_paths must not be empty")

    chk = [relative_path] if relative_path.strip() else None
    root_p, cfg, conn = open_readonly_or_refresh(root, db_path, ttl_sec=ttl_sec, check_paths=chk)
    try:
        if len(batch) == 1 and not name_paths:
            return _find_symbol_in_conn(
                root_p,
                cfg,
                conn,
                batch[0],
                relative_path=relative_path,
                kind=kind,
                include_body=include_body,
                substring_matching=substring_matching,
                max_body_lines=max_body_lines,
                limit=limit,
            )
        results: list[dict[str, Any]] = []
        total_matches = 0
        for q in batch[:12]:
            res = _find_symbol_in_conn(
                root_p,
                cfg,
                conn,
                q,
                relative_path=relative_path,
                kind=kind,
                include_body=include_body,
                substring_matching=substring_matching,
                max_body_lines=max_body_lines,
                limit=limit,
            )
            results.append(res)
            total_matches += int(res["count"])
        return {
            "queries": batch[:12],
            "count": total_matches,
            "results": results,
        }
    finally:
        conn.close()


def _find_references_in_conn(
    root_p: Path,
    cfg: dict[str, Any],
    conn: sqlite3.Connection,
    name_path: str,
    *,
    definition_file: str = "",
    relative_path: str = "",
    include_snippets: bool = True,
    limit: int = 20,
) -> dict[str, Any]:
    norm = name_path.strip().replace("/", ".")
    if not norm:
        raise BrainError("name_path must not be empty")
    leaf = norm.rsplit(".", 1)[-1]
    owner_hint = norm.rsplit(".", 1)[0] if "." in norm else ""

    def_clauses = ["(qualname=? OR qualname LIKE ? OR name=?)"]
    def_params: list[Any] = [norm, f"%.{norm}", leaf]
    if definition_file.strip():
        def_rel = _normalize_targets(root_p, cfg, [definition_file])[0]
        def_clauses.append("(file_path=? OR file_path LIKE ?)")
        def_params.extend([def_rel, f"{def_rel}/%"])

    def_rows = conn.execute(
        "SELECT file_path, name, qualname, kind, lineno FROM symbols "
        f"WHERE {' AND '.join(def_clauses)} ORDER BY file_path, lineno LIMIT 20",
        def_params,
    ).fetchall()
    if owner_hint:
        exact_defs = [
            d for d in def_rows
            if d["qualname"] == norm or d["qualname"].endswith(f".{norm}")
        ]
        if exact_defs:
            def_rows = exact_defs

    def_files = {d["file_path"] for d in def_rows}
    def_quals = {d["qualname"] for d in def_rows}
    def_sites = {(d["file_path"], int(d["lineno"])) for d in def_rows}

    importing_files: set[str] = set()
    if def_files:
        marks = ",".join("?" for _ in def_files)
        barrel_files: set[str] = set()
        for er in conn.execute(
            f"SELECT DISTINCT src_file, kind FROM edges WHERE dst_target IN ({marks})",
            tuple(sorted(def_files)),
        ).fetchall():
            importing_files.add(er["src_file"])
            if er["kind"] == "js_reexport":
                barrel_files.add(er["src_file"])
        # 2-hop expansion through barrel `re-export` files (e.g. index.ts -> consumer.tsx)
        if barrel_files:
            b_marks = ",".join("?" for _ in barrel_files)
            for er2 in conn.execute(
                f"SELECT DISTINCT src_file FROM edges WHERE dst_target IN ({b_marks})",
                tuple(sorted(barrel_files)),
            ).fetchall():
                importing_files.add(er2["src_file"])
        # C# cross-namespace `using <Namespace>;` & same-namespace sibling resolution
        cs_def_files = [f for f in def_files if f.casefold().endswith(".cs")]
        if cs_def_files:
            cs_marks = ",".join("?" for _ in cs_def_files)
            cs_namespaces: set[str] = set()
            for row_ns in conn.execute(
                f"SELECT DISTINCT title FROM files WHERE lang='cs' AND path IN ({cs_marks})",
                tuple(sorted(cs_def_files)),
            ).fetchall():
                ns_val = str(row_ns["title"] or "").strip()
                if ns_val and not ns_val.casefold().endswith(".cs"):
                    cs_namespaces.add(ns_val)
            for dq in def_quals:
                if "." in dq:
                    cs_namespaces.add(dq.rsplit(".", 1)[0])
            if cs_namespaces:
                ns_list = sorted(cs_namespaces)
                ns_marks = ",".join("?" for _ in ns_list)
                for er_cs in conn.execute(
                    f"SELECT DISTINCT src_file FROM edges WHERE kind='using' AND dst_target IN ({ns_marks})",
                    tuple(ns_list),
                ).fetchall():
                    importing_files.add(er_cs["src_file"])
                for sib_cs in conn.execute(
                    f"SELECT DISTINCT path FROM files WHERE lang='cs' AND title IN ({ns_marks})",
                    tuple(ns_list),
                ).fetchall():
                    importing_files.add(sib_cs["path"])

    ref_clauses = ["target_name=?"]
    ref_params: list[Any] = [leaf]
    if relative_path.strip():
        rel_scope = _normalize_targets(root_p, cfg, [relative_path])[0]
        ref_clauses.append("(src_file=? OR src_file LIKE ?)")
        ref_params.extend([rel_scope, f"{rel_scope}/%"])

    ref_rows = conn.execute(
        "SELECT src_file, caller_qualname, target_name, target_qual, ref_kind, lineno "
        f"FROM symbol_refs WHERE {' AND '.join(ref_clauses)} ORDER BY src_file, lineno LIMIT 400",
        ref_params,
    ).fetchall()

    scored: list[tuple[int, str, int, dict[str, Any]]] = []
    for r in ref_rows:
        sf = r["src_file"]
        ln = int(r["lineno"])
        if (sf, ln) in def_sites:
            continue
        tq = r["target_qual"]
        rk = r["ref_kind"]
        owner_match = (tq == norm) or any(tq == dq or dq.endswith(f".{tq}") for dq in def_quals)
        tq_prefix = tq.split(".", 1)[0] if "." in tq else ""
        explicit_other_owner = False
        if owner_hint and "." in tq and tq != norm and not tq.endswith(f".{norm}"):
            if rk == "method_call" or (tq_prefix and tq_prefix[0].isupper() and tq_prefix != owner_hint):
                explicit_other_owner = True
        if rk == "dynamic_attr":
            if (sf in def_files or sf in importing_files or owner_match) and not explicit_other_owner:
                conf, c_rank = "dynamic", 1
            else:
                conf, c_rank = "dynamic", 3
        elif owner_match and not explicit_other_owner:
            conf, c_rank = "high", 0
        elif (sf in def_files or sf in importing_files) and not explicit_other_owner:
            conf, c_rank = "high", 1
        elif rk in ("import_ref", "inherit", "decorator", "type_ref", "jsx_ref") and not explicit_other_owner:
            conf, c_rank = "medium", 2
        elif explicit_other_owner:
            conf, c_rank = "other_owner", 4
        else:
            conf, c_rank = "name_match", 3

        entry: dict[str, Any] = {
            "file_path": sf,
            "lineno": ln,
            "caller": r["caller_qualname"],
            "target_qual": tq,
            "ref_kind": rk,
            "confidence": conf,
        }
        scored.append((c_rank, sf, ln, entry))

    scored.sort(key=lambda x: (x[0], x[1], x[2]))
    cap = max(1, int(limit))
    refs_out: list[dict[str, Any]] = []
    for _, _, _, entry in scored[:cap]:
        if include_snippets:
            snip, _ = _read_safe_lines(root_p, cfg, entry["file_path"], entry["lineno"], entry["lineno"], max_lines=1)
            if snip:
                s_clean = snip.strip()
                entry["snippet"] = s_clean[:157] + "..." if len(s_clean) > 160 else s_clean
        refs_out.append(entry)

    defs_compact = [
        {"file_path": d["file_path"], "qualname": d["qualname"], "kind": d["kind"], "lineno": int(d["lineno"])}
        for d in def_rows[:5]
    ]
    out: dict[str, Any] = {
        "query": name_path,
        "definitions": defs_compact,
        "total_matches": len(scored),
        "count": len(refs_out),
        "references": refs_out,
    }
    if len(scored) > len(refs_out):
        out["truncated"] = True
    return out


def find_references(
    root: Path | str | None,
    name_path: str = "",
    *,
    name_paths: list[str] | None = None,
    definition_file: str = "",
    relative_path: str = "",
    include_snippets: bool = True,
    limit: int | None = None,
    ttl_sec: float = 0.0,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Find caller-qualified references to one or more symbols (supports batch name_paths and dynamic/type refs)."""
    batch = [str(x).strip() for x in (name_paths or []) if str(x).strip()]
    single = (name_path or "").strip()
    if not batch and not single:
        raise BrainError("name_path or name_paths must not be empty")
    chk = [p for p in (definition_file, relative_path) if p.strip()] or None
    root_p, cfg, conn = open_readonly_or_refresh(root, db_path, ttl_sec=ttl_sec, check_paths=chk)
    try:
        if batch:
            per_lim = 12 if limit is None else max(1, min(int(limit), 100))
            return _run_batch(
                batch,
                10,
                lambda item: _find_references_in_conn(
                    root_p, cfg, conn, item,
                    definition_file=definition_file, relative_path=relative_path,
                    include_snippets=include_snippets, limit=per_lim,
                ),
            )
        single_lim = 20 if limit is None else max(1, min(int(limit), 200))
        return _find_references_in_conn(
            root_p, cfg, conn, single,
            definition_file=definition_file, relative_path=relative_path,
            include_snippets=include_snippets, limit=single_lim,
        )
    finally:
        conn.close()


def _enclosing_symbol_for_line(conn: sqlite3.Connection, rel_path: str, lineno: int) -> str:
    row = conn.execute(
        "SELECT qualname FROM symbols "
        "WHERE file_path=? AND lineno<=? AND end_lineno>=? "
        "ORDER BY (end_lineno - lineno) ASC, lineno DESC LIMIT 1",
        (rel_path, lineno, lineno),
    ).fetchone()
    return str(row["qualname"]) if row else "<module>"


def _search_code_in_conn(
    root_p: Path,
    conn: sqlite3.Connection,
    candidate_paths: list[str],
    q: str,
    *,
    regex: bool = False,
    case_sensitive: bool = False,
    limit: int = 25,
) -> dict[str, Any]:
    cap = max(1, min(int(limit), 100))
    per_file_cap = cap if len(candidate_paths) <= 5 else min(cap, max(12, cap // 2))
    if regex:
        flags = 0 if case_sensitive else re.IGNORECASE
        try:
            rx = re.compile(q, flags)
        except re.error as exc:
            raise BrainError(f"Invalid regex '{q}': {exc}") from exc
        needle = ""
        ascii_needle_bytes: bytes | None = None
    else:
        rx = None
        needle = q if case_sensitive else q.casefold()
        ascii_needle_bytes = needle.encode("ascii") if q.isascii() else None

    def _scan_one(rel: str) -> tuple[list[tuple[str, int, str]], bool]:
        fp = root_p / rel
        try:
            raw = fp.read_bytes()
        except OSError:
            return [], False
        if b"\x00" in raw[:1024]:
            return [], False
        # Fast C-level raw-byte pre-filter for ASCII literal queries before UTF-8 decoding
        # (case-insensitive byte check is only exact when file bytes are pure ASCII; non-ASCII falls through to casefold())
        if ascii_needle_bytes is not None:
            if case_sensitive:
                if ascii_needle_bytes not in raw:
                    return [], False
            elif raw.isascii() and ascii_needle_bytes not in raw.lower():
                return [], False
        text = raw.decode("utf-8-sig", errors="replace")
        # Fast whole-file pre-check before splitting lines
        if rx is None:
            if ascii_needle_bytes is None:
                hay = text if case_sensitive else text.casefold()
                if needle not in hay:
                    return [], False
        elif not rx.search(text):
            return [], False
        hits: list[tuple[str, int, str]] = []
        file_trunc = False
        for idx, line in enumerate(text.splitlines(), 1):
            matched = bool(rx.search(line)) if rx is not None else (needle in (line if case_sensitive else line.casefold()))
            if matched:
                if len(hits) >= per_file_cap:
                    file_trunc = True
                    break
                snip = line.strip()
                if len(snip) > 160:
                    snip = snip[:157] + "..."
                hits.append((rel, idx, snip))
        return hits, file_trunc

    raw_hits: list[tuple[str, int, str]] = []
    truncated = False
    scanned = 0
    # Stream in small bounded chunks (<=4 I/O threads only for >100 files) and early-stop at cap -> <2MB peak RAM
    if len(candidate_paths) > 100:
        batch_sz = 32
        with ThreadPoolExecutor(max_workers=4) as ex:
            for start in range(0, len(candidate_paths), batch_sz):
                chunk = candidate_paths[start : start + batch_sz]
                for file_hits, f_trunc in ex.map(_scan_one, chunk):
                    scanned += 1
                    if f_trunc:
                        truncated = True
                    if file_hits:
                        raw_hits.extend(file_hits)
                if len(raw_hits) >= cap:
                    truncated = True
                    break
    else:
        for rel in candidate_paths:
            scanned += 1
            file_hits, f_trunc = _scan_one(rel)
            if f_trunc:
                truncated = True
            if file_hits:
                raw_hits.extend(file_hits)
                if len(raw_hits) >= cap:
                    truncated = True
                    break

    matches = [
        {
            "file_path": rel,
            "lineno": ln,
            "caller": _enclosing_symbol_for_line(conn, rel, ln),
            "snippet": snip,
        }
        for rel, ln, snip in raw_hits[:cap]
    ]
    out: dict[str, Any] = {
        "query": q,
        "count": len(matches),
        "scanned_files": scanned,
        "matches": matches,
    }
    if truncated or len(raw_hits) > cap:
        out["truncated"] = True
    return out


def search_code(
    root: Path | str | None,
    query: str = "",
    *,
    queries: list[str] | None = None,
    regex: bool = False,
    case_sensitive: bool = False,
    relative_path: str = "",
    lang: str = "",
    limit: int | None = None,
    ttl_sec: float = 0.0,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Low-RAM streaming literal/regex code search annotated with enclosing symbol callers (zero SQLite FTS bloat)."""
    batch = [str(x).strip() for x in (queries or []) if str(x).strip()]
    single = (query or "").strip()
    if not batch and not single:
        raise BrainError("query or queries must not be empty")
    chk = [relative_path] if relative_path.strip() else None
    root_p, cfg, conn = open_readonly_or_refresh(root, db_path, ttl_sec=ttl_sec, check_paths=chk)
    try:
        clauses = ["lang != 'md'"]
        params: list[Any] = []
        if relative_path.strip():
            rel_scope = _normalize_targets(root_p, cfg, [relative_path])[0]
            clauses.append("(path=? OR path LIKE ?)")
            params.extend([rel_scope, f"{rel_scope}/%"])
        if lang.strip():
            langs = [part.strip().lstrip(".").casefold() for part in lang.split(",") if part.strip()]
            if len(langs) == 1:
                clauses.append("lang=?")
                params.append(langs[0])
            elif langs:
                l_marks = ",".join("?" for _ in langs)
                clauses.append(f"lang IN ({l_marks})")
                params.extend(langs)
        candidate_paths = [
            str(r["path"])
            for r in conn.execute(
                f"SELECT path FROM files WHERE {' AND '.join(clauses)} ORDER BY path",
                params,
            ).fetchall()
        ]
        if batch:
            per_lim = 20 if limit is None else max(3, min(int(limit), 100))
            return _run_batch(
                batch,
                6,
                lambda item: _search_code_in_conn(
                    root_p, conn, candidate_paths, item,
                    regex=regex, case_sensitive=case_sensitive, limit=per_lim,
                ),
            )
        single_lim = 25 if limit is None else max(1, int(limit))
        return _search_code_in_conn(
            root_p, conn, candidate_paths, single,
            regex=regex, case_sensitive=case_sensitive, limit=single_lim,
        )
    finally:
        conn.close()
