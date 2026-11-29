"""Atomic local work-scope claim ledger for multi-agent coordination."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any
import uuid

from project_brain import BrainError
from project_brain.config import load_config, match_any_glob, resolve_root


def _resolve_claims_path(root_p: Path, cfg: dict[str, Any], claims_file: Path | str | None = None) -> Path:
    raw = str(claims_file or cfg.get("coordination", {}).get("claims_file") or ".project-brain/claims.json")
    p = Path(raw)
    return p.resolve() if p.is_absolute() else (root_p / p).resolve()


def _normalize_scope(rel_path: str) -> str:
    if not isinstance(rel_path, str) or "\x00" in rel_path:
        raise BrainError("Invalid claim scope path: contains null character.")
    clean = rel_path.replace("\\", "/").strip().strip("/")
    if not clean or clean == "." or ".." in Path(clean).parts:
        raise BrainError(f"Invalid claim scope path: '{rel_path}'")
    return clean.casefold()


def _glob_prefix(scope: str) -> str:
    for ch in ("*", "?", "["):
        if ch in scope:
            return scope.split(ch, 1)[0].rstrip("/")
    return scope


def _scopes_overlap(a: str, b: str) -> bool:
    if a == b or a.startswith(b + "/") or b.startswith(a + "/"):
        return True
    if match_any_glob(a, [b]) or match_any_glob(b, [a]):
        return True
    pa, pb = _glob_prefix(a), _glob_prefix(b)
    has_rec = "**" in a or "**" in b
    both_glob = (pa != a) and (pb != b)
    if has_rec or both_glob:
        if not pa or not pb:
            return True
        if pa == pb or pa.startswith(pb + "/") or pb.startswith(pa + "/"):
            return True
    return False


def read_ledger(claims_path: Path) -> list[dict[str, Any]]:
    if not claims_path.is_file():
        return []
    try:
        data = json.loads(claims_path.read_text(encoding="utf-8"))
        rows = data.get("claims", data) if isinstance(data, dict) else data
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    except (OSError, json.JSONDecodeError) as exc:
        raise BrainError(f"Corrupt claims ledger {claims_path}: {exc}") from exc


def _write_ledger(claims_path: Path, rows: list[dict[str, Any]]) -> None:
    claims_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = claims_path.with_suffix(f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps({"claims": rows}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, claims_path)


def find_overlaps(rows: list[dict[str, Any]], paths: list[str], *, exclude_owner: str | None = None) -> list[dict[str, Any]]:
    norm_targets = [_normalize_scope(p) for p in paths if p.strip()]
    out: list[dict[str, Any]] = []
    for row in rows:
        if exclude_owner and row.get("owner") == exclude_owner:
            continue
        c_paths = [str(cp).replace("\\", "/").strip("/").casefold() for cp in row.get("paths", [])]
        if any(_scopes_overlap(t, c) for t in norm_targets for c in c_paths):
            out.append({"owner": row.get("owner", ""), "id": row.get("id", ""), "paths": row.get("paths", [])})
    return out


def claim_scope(
    root: Path | str | None,
    *,
    owner: str,
    paths: list[str],
    docs: list[str] | None = None,
    claims_file: Path | str | None = None,
) -> dict[str, Any]:
    if not owner.strip():
        raise BrainError("owner is required")
    scopes = sorted({_normalize_scope(p) for p in paths})
    if not scopes:
        raise BrainError("At least one path is required")

    root_p = resolve_root(root)
    cfg = load_config(root_p)
    claims_path = _resolve_claims_path(root_p, cfg, claims_file)
    rows = read_ledger(claims_path)

    conflicts = find_overlaps(rows, scopes, exclude_owner=owner.strip())
    if conflicts:
        return {"ok": False, "error": "Scope overlaps existing claim", "conflicts": conflicts}

    now_iso = datetime.now(timezone.utc).isoformat()
    for row in rows:
        if row.get("owner") == owner.strip():
            merged_paths = sorted(set(row.get("paths", [])) | set(scopes))
            merged_docs = sorted(set(row.get("docs", [])) | set(docs or []))
            row["paths"] = merged_paths
            row["docs"] = merged_docs
            row["updated_at"] = now_iso
            _write_ledger(claims_path, rows)
            return {"ok": True, "claim": row}

    entry = {
        "id": uuid.uuid4().hex,
        "owner": owner.strip(),
        "paths": scopes,
        "docs": sorted(set(docs or [])),
        "updated_at": now_iso,
    }
    rows.append(entry)
    _write_ledger(claims_path, rows)
    return {"ok": True, "claim": entry}


def check_scope(
    root: Path | str | None,
    *,
    owner: str,
    paths: list[str],
    claims_file: Path | str | None = None,
) -> dict[str, Any]:
    scopes = [_normalize_scope(p) for p in paths]
    root_p = resolve_root(root)
    cfg = load_config(root_p)
    claims_path = _resolve_claims_path(root_p, cfg, claims_file)
    rows = read_ledger(claims_path)

    conflicts = find_overlaps(rows, scopes, exclude_owner=owner.strip())
    if conflicts:
        return {"ok": False, "error": "Scope overlaps another owner's claim", "conflicts": conflicts}

    for row in rows:
        if row.get("owner") == owner.strip():
            held = [str(p).casefold() for p in row.get("paths", [])]
            if all(any(_scopes_overlap(s, h) and (s == h or s.startswith(h + "/")) for h in held) for s in scopes):
                return {"ok": True, "claim": row}
    return {"ok": False, "error": "Owner does not currently hold a claim covering all target paths"}


def release_claim(
    root: Path | str | None,
    *,
    owner: str,
    claim_id: str,
    claims_file: Path | str | None = None,
) -> dict[str, Any]:
    root_p = resolve_root(root)
    cfg = load_config(root_p)
    claims_path = _resolve_claims_path(root_p, cfg, claims_file)
    rows = read_ledger(claims_path)
    kept: list[dict[str, Any]] = []
    removed = None
    for row in rows:
        if row.get("id") == claim_id and row.get("owner") == owner.strip():
            removed = row
        else:
            kept.append(row)
    if removed is None:
        return {"ok": False, "error": f"Claim '{claim_id}' for owner '{owner.strip()}' not found"}
    _write_ledger(claims_path, kept)
    return {"ok": True, "released": claim_id}


def list_claims(root: Path | str | None, *, claims_file: Path | str | None = None) -> list[dict[str, Any]]:
    root_p = resolve_root(root)
    cfg = load_config(root_p)
    claims_path = _resolve_claims_path(root_p, cfg, claims_file)
    return read_ledger(claims_path)
