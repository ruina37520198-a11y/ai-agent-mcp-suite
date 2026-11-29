"""Layered configuration loader, validator, glob matcher, and rule mutation helpers."""
from __future__ import annotations

import copy
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any

from project_brain import (
    BrainError,
    DEFAULT_CONFIG_NAME,
    DEFAULT_DB_REL,
    LOCAL_CONFIG_NAME,
    PRESETS_DIR,
)

PRESET_DESCRIPTIONS = {
    "default": "Universal sensible defaults for code, docs, skills, and staged safety guardrails.",
    "python-web": "Python backend + JS/TS/HTML frontend with API cross-link reminders.",
    "unity-csharp": "Unity C# projects excluding Library/Temp/Obj/Builds folders.",
    "docs-heavy": "Spec/ADR/RFC-first repos separating active contracts from plans, logs, and archives.",
}


def resolve_root(root: Path | str | None = None) -> Path:
    return (Path(root) if root else Path.cwd()).resolve()


def _external_cache_db_path(root: Path) -> Path:
    env_dir = os.environ.get("PROJECT_BRAIN_CACHE_DIR", "").strip()
    if env_dir:
        base = Path(env_dir).expanduser().resolve()
    else:
        base = (Path.home() / ".cache" / "project-brain" / "repos").resolve()
    raw_name = root.name or "repo"
    safe_slug = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_name).strip("._-")[:40] or "repo"
    digest = hashlib.sha256(str(root.resolve()).casefold().encode("utf-8")).hexdigest()[:12]
    return (base / f"{safe_slug}-{digest}" / "brain.db").resolve()


def resolve_db_path(root: Path, db_path: Path | str | None = None) -> Path:
    root_r = root.resolve()
    if db_path is not None:
        p = Path(db_path)
        return p.resolve() if p.is_absolute() else (root_r / p).resolve()
    is_initialized = (
        (root_r / DEFAULT_CONFIG_NAME).is_file()
        or (root_r / LOCAL_CONFIG_NAME).is_file()
        or (root_r / DEFAULT_DB_REL).is_file()
    )
    if is_initialized:
        return (root_r / DEFAULT_DB_REL).resolve()
    return _external_cache_db_path(root_r)


@lru_cache(maxsize=512)
def glob_to_regex(pattern: str) -> re.Pattern[str]:
    norm = pattern.replace("\\", "/").strip().lstrip("/")
    if not norm:
        return re.compile(r"^$")
    parts = norm.split("/")
    out = ["^"]
    idx = 0
    while idx < len(parts):
        part = parts[idx]
        if part == "**":
            if len(parts) == 1:
                out.append(".*")
            elif idx == len(parts) - 1:
                out.append("(?:/.*)?")
            elif idx == 0:
                out.append("(?:.*/)?")
            else:
                out.append("/(?:.*/)?")
            idx += 1
            continue
        if idx > 0 and parts[idx - 1] != "**":
            out.append("/")
        out.append(_glob_segment_to_regex(part))
        idx += 1
    out.append("$")
    return re.compile("".join(out), re.IGNORECASE)


def _glob_segment_to_regex(seg: str) -> str:
    buf: list[str] = []
    for ch in seg:
        if ch == "*":
            buf.append("[^/]*")
        elif ch == "?":
            buf.append("[^/]")
        else:
            buf.append(re.escape(ch))
    return "".join(buf)


def match_glob(rel_posix: str, pattern: str) -> bool:
    clean = rel_posix.replace("\\", "/").strip("/")
    return bool(glob_to_regex(pattern).match(clean))


def match_any_glob(rel_posix: str, patterns: list[str] | tuple[str, ...]) -> bool:
    clean = rel_posix.replace("\\", "/").strip("/")
    return any(bool(glob_to_regex(pat).match(clean)) for pat in patterns if pat)


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = copy.deepcopy(v)
    return result


def list_presets() -> dict[str, dict[str, Any]]:
    """Return all built-in presets keyed by preset name."""
    out: dict[str, dict[str, Any]] = {}
    if not PRESETS_DIR.is_dir():
        return out
    for p in sorted(PRESETS_DIR.glob("*.json")):
        name = p.stem
        out[name] = {
            "name": name,
            "description": PRESET_DESCRIPTIONS.get(name, ""),
            "path": str(p),
        }
    return out


def _load_preset_dict(name: str) -> dict[str, Any]:
    path = PRESETS_DIR / f"{name}.json"
    if not path.is_file():
        avail = ", ".join(sorted(list_presets()))
        raise BrainError(f"Unknown preset '{name}'. Available presets: {avail}")
    return json.loads(path.read_text(encoding="utf-8"))


def _read_json_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BrainError(f"Invalid JSON in {path.name}: {exc}") from exc
    if not isinstance(data, dict):
        raise BrainError(f"{path.name} must contain a JSON object at root")
    return data


def _normalize_preset_list(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        return [raw.strip()] if raw.strip() else []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    raise BrainError("'preset' must be a string or array of strings")


def load_config(root: Path | str | None = None, *, validate: bool = True) -> dict[str, Any]:
    """Load layered config: default preset -> requested presets -> .project-brain.json -> .project-brain.local.json."""
    root_p = resolve_root(root)
    base_raw = _read_json_file(root_p / DEFAULT_CONFIG_NAME)
    local_raw = _read_json_file(root_p / LOCAL_CONFIG_NAME)

    requested_presets = _normalize_preset_list(local_raw.get("preset", base_raw.get("preset")))
    cfg = _load_preset_dict("default")
    for p_name in requested_presets:
        if p_name != "default":
            cfg = _deep_merge(cfg, _load_preset_dict(p_name))

    if base_raw:
        cfg = _deep_merge(cfg, {k: v for k, v in base_raw.items() if k != "$schema"})
    if local_raw:
        cfg = _deep_merge(cfg, {k: v for k, v in local_raw.items() if k != "$schema"})

    if validate:
        errs = validate_config(cfg)
        if errs:
            raise BrainError("Configuration validation failed: " + "; ".join(errs))
    return cfg


def validate_config(cfg: dict[str, Any]) -> list[str]:
    """Validate merged Project Brain config structure, preset names, and regexes."""
    errors: list[str] = []
    available = set(list_presets())
    try:
        presets = _normalize_preset_list(cfg.get("preset"))
        for name in presets:
            if name not in available:
                errors.append(f"Unknown preset '{name}'")
    except BrainError as exc:
        errors.append(str(exc))

    contracts = cfg.get("contracts", {})
    if not isinstance(contracts, dict):
        errors.append("'contracts' must be an object")
    else:
        for cid, rule in contracts.items():
            if not isinstance(rule, dict):
                errors.append(f"contracts.{cid} must be an object")
                continue
            paths = rule.get("paths")
            if not isinstance(paths, list) or not all(isinstance(x, str) and x.strip() for x in paths):
                errors.append(f"contracts.{cid}.paths must be a non-empty string list")

    guard = cfg.get("guard", {})
    if not isinstance(guard, dict):
        errors.append("'guard' must be an object")
    else:
        custom_rules = guard.get("custom_rules", [])
        if not isinstance(custom_rules, list):
            errors.append("'guard.custom_rules' must be an array")
        else:
            for idx, r in enumerate(custom_rules):
                if not isinstance(r, dict):
                    errors.append(f"guard.custom_rules[{idx}] must be an object")
                    continue
                rid = str(r.get("id") or f"#{idx}")
                pat = r.get("pattern")
                if not isinstance(pat, str) or not pat:
                    errors.append(f"guard.custom_rules[{rid}].pattern must be a non-empty regex string")
                else:
                    try:
                        re.compile(pat)
                    except re.error as exc:
                        errors.append(f"guard.custom_rules[{rid}].pattern invalid regex: {exc}")
                sev = r.get("severity", "error")
                if sev not in ("error", "warning"):
                    errors.append(f"guard.custom_rules[{rid}].severity must be 'error' or 'warning'")

    issues = cfg.get("issues", {})
    if isinstance(issues, dict) and issues.get("id_regex"):
        try:
            re.compile(str(issues["id_regex"]))
        except re.error as exc:
            errors.append(f"issues.id_regex invalid regex: {exc}")

    return errors


def config_fingerprint(cfg: dict[str, Any]) -> str:
    relevant = {
        "index": cfg.get("index", {}),
        "docs": cfg.get("docs", {}),
        "issues": cfg.get("issues", {}),
    }
    raw = json.dumps(relevant, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _target_config_path(root_p: Path, local: bool = False) -> Path:
    return root_p / (LOCAL_CONFIG_NAME if local else DEFAULT_CONFIG_NAME)


def _save_raw_config(path: Path, data: dict[str, Any]) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def upsert_contract(
    root: Path | str | None,
    *,
    rule_id: str,
    paths: list[str],
    title: str = "",
    docs: list[str] | None = None,
    checks: list[str] | None = None,
    notes: str = "",
    local: bool = False,
) -> dict[str, Any]:
    """Create or update a path-scoped contract rule in .project-brain(.local).json."""
    if not rule_id.strip():
        raise BrainError("rule_id is required")
    if not paths:
        raise BrainError("At least one path glob is required")
    root_p = resolve_root(root)
    cfg_path = _target_config_path(root_p, local=local)
    raw = _read_json_file(cfg_path)
    contracts = raw.setdefault("contracts", {})
    if not isinstance(contracts, dict):
        raise BrainError(f"{cfg_path.name} 'contracts' must be a JSON object")
    entry: dict[str, Any] = {
        "title": title or rule_id,
        "paths": [p.replace("\\", "/").strip() for p in paths if p.strip()],
        "docs": [d.replace("\\", "/").strip() for d in (docs or []) if d.strip()],
        "checks": [c.strip() for c in (checks or []) if c.strip()],
    }
    if notes:
        entry["notes"] = notes
    contracts[rule_id.strip()] = entry

    # Validate merged config before persisting
    preview = _deep_merge(load_config(root_p, validate=False), raw)
    errs = validate_config(preview)
    if errs:
        raise BrainError("; ".join(errs))
    _save_raw_config(cfg_path, raw)
    return {"ok": True, "file": cfg_path.name, "rule_id": rule_id.strip(), "entry": entry}


def upsert_guard_rule(
    root: Path | str | None,
    *,
    rule_id: str,
    pattern: str,
    message: str,
    severity: str = "error",
    paths: list[str] | None = None,
    exclude_paths: list[str] | None = None,
    local: bool = False,
) -> dict[str, Any]:
    """Add or update a custom regex rule under guard.custom_rules."""
    if not rule_id.strip():
        raise BrainError("rule_id is required")
    try:
        re.compile(pattern)
    except re.error as exc:
        raise BrainError(f"Invalid regex pattern: {exc}") from exc
    if severity not in ("error", "warning"):
        raise BrainError("severity must be 'error' or 'warning'")

    root_p = resolve_root(root)
    cfg_path = _target_config_path(root_p, local=local)
    raw = _read_json_file(cfg_path)
    guard = raw.setdefault("guard", {})
    rules = guard.setdefault("custom_rules", [])
    if not isinstance(rules, list):
        raise BrainError(f"{cfg_path.name} 'guard.custom_rules' must be a JSON array")

    entry: dict[str, Any] = {
        "id": rule_id.strip(),
        "pattern": pattern,
        "message": message or f"Matched custom guard rule '{rule_id.strip()}'",
        "severity": severity,
    }
    if paths:
        entry["paths"] = [p.replace("\\", "/").strip() for p in paths if p.strip()]
    if exclude_paths:
        entry["exclude_paths"] = [p.replace("\\", "/").strip() for p in exclude_paths if p.strip()]

    replaced = False
    for idx, existing in enumerate(rules):
        if isinstance(existing, dict) and existing.get("id") == entry["id"]:
            rules[idx] = entry
            replaced = True
            break
    if not replaced:
        rules.append(entry)

    _save_raw_config(cfg_path, raw)
    return {"ok": True, "file": cfg_path.name, "rule": entry}


def add_protected_file(
    root: Path | str | None,
    *,
    paths: list[str],
    message: str,
    local: bool = False,
) -> dict[str, Any]:
    """Add a protected_files warning rule in .project-brain(.local).json."""
    clean_paths = [p.replace("\\", "/").strip() for p in paths if p.strip()]
    if not clean_paths:
        raise BrainError("At least one protected path glob is required")
    root_p = resolve_root(root)
    cfg_path = _target_config_path(root_p, local=local)
    raw = _read_json_file(cfg_path)
    guard = raw.setdefault("guard", {})
    prot = guard.setdefault("protected_files", [])
    if not isinstance(prot, list):
        raise BrainError(f"{cfg_path.name} 'guard.protected_files' must be a JSON array")
    entry = {"paths": clean_paths, "message": message or "Protected file modified; verify before committing."}
    prot.append(entry)
    _save_raw_config(cfg_path, raw)
    return {"ok": True, "file": cfg_path.name, "entry": entry}
