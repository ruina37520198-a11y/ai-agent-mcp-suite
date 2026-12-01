"""Executable contract guardrails, staged blob inspection, custom regex rules, and config health audit."""
from __future__ import annotations

from pathlib import Path, PurePosixPath
import re
import subprocess
from typing import Any

from project_brain.claims import find_overlaps, list_claims
from project_brain.config import load_config, match_any_glob, resolve_root
from project_brain.indexer import _iter_repo_files, classify_tier

# Assembled from pieces so this module never triggers self-matches.
PERSONAL_PATH_RE = re.compile(
    r"(?:"
    + r"[A-Za-z]:" + r"[/\\]{1,2}Users[/\\]{1,2}" + r"[A-Za-z0-9._-]+"
    + r"|/Users/[A-Za-z0-9._-]+/"
    + r"|/home/[A-Za-z0-9._-]+/"
    + r")"
)
SECRET_RE = re.compile(
    r"(?:"
    + r"AIza" + r"[0-9A-Za-z_-]{35}"
    + r"|ghp_" + r"[A-Za-z0-9]{20,}"
    + r"|github_pat_" + r"[A-Za-z0-9_]{20,}"
    + r"|sk-(?:proj-|ant-)?[A-Za-z0-9_-]{24,}"
    + r"|xox[baprs]-" + r"[A-Za-z0-9-]{10,}"
    + r"|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"
    + r")"
)


def _git_changed_paths(root: Path, staged_only: bool = False) -> tuple[list[str], str | None]:
    cmd = [
        "git",
        "-c",
        "core.quotepath=false",
        "-C",
        str(root),
        "diff",
        "-z",
        "--name-only",
        "--diff-filter=ACMR",
    ]
    if staged_only:
        cmd.append("--cached")
    try:
        res = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    except Exception as exc:
        return [], f"Failed to run git diff: {exc}"
    if res.returncode != 0:
        err = res.stderr.decode("utf-8", errors="replace").strip() or f"git diff exited with code {res.returncode}"
        return [], err
    items = [
        chunk.decode("utf-8", errors="surrogateescape").replace("\\", "/").strip()
        for chunk in res.stdout.split(b"\x00")
        if chunk
    ]
    return [p for p in items if p], None


def _git_head_blob_size(root: Path, rel_posix: str) -> int | None:
    """Return byte size of rel_posix at HEAD, or None if untracked/new/unavailable."""
    cmd = ["git", "-c", "core.quotepath=false", "-C", str(root), "cat-file", "-s", f"HEAD:{rel_posix}"]
    try:
        res = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
    except Exception:
        return None
    if res.returncode != 0:
        return None
    try:
        return int(res.stdout.decode("ascii", errors="replace").strip())
    except ValueError:
        return None


def _git_staged_bytes(root: Path, rel_posix: str) -> tuple[bytes | None, str | None]:
    cmd = ["git", "-c", "core.quotepath=false", "-C", str(root), "show", f":{rel_posix}"]
    try:
        res = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    except Exception as exc:
        return None, f"Failed to run git show for '{rel_posix}': {exc}"
    if res.returncode != 0:
        err = res.stderr.decode("utf-8", errors="replace").strip() or f"git show exited with code {res.returncode}"
        return None, f"Unable to read staged blob '{rel_posix}': {err}"
    return res.stdout, None


def audit_health(root: Path | str | None = None) -> dict[str, Any]:
    """Read-only config, contract-doc existence, and doc tier health check."""
    root_p = resolve_root(root)
    errors: list[str] = []
    try:
        cfg = load_config(root_p, validate=True)
    except Exception as exc:
        return {"ok": False, "errors": [str(exc)], "doc_tiers": {}}

    for cid, rule in cfg.get("contracts", {}).items():
        if not isinstance(rule, dict):
            continue
        for doc_rel in rule.get("docs", []):
            doc_path = (root_p / doc_rel).resolve()
            if not doc_path.is_relative_to(root_p) or not doc_path.is_file():
                errors.append(f"Contract '{cid}' references missing doc: {doc_rel}")

    tiers: dict[str, int] = {}
    for rel, _full, _mtime, _size in _iter_repo_files(root_p, cfg):
        if rel.casefold().endswith(".md"):
            t = classify_tier(rel, cfg)
            tiers[t] = tiers.get(t, 0) + 1

    return {"ok": len(errors) == 0, "errors": errors, "doc_tiers": tiers}


def run_guard(
    root: Path | str | None = None,
    paths: list[str] | None = None,
    *,
    staged_only: bool = False,
) -> dict[str, Any]:
    """Run offline executable contract and security guardrails across target paths or git diff."""
    root_p = resolve_root(root)
    cfg = load_config(root_p, validate=True)
    guard_cfg = cfg.get("guard", {})

    checked_paths = [p.replace("\\", "/").strip() for p in (paths or []) if p.strip()]
    violations: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []

    if not checked_paths:
        checked_paths, git_err = _git_changed_paths(root_p, staged_only=staged_only)
        if git_err:
            violations.append({"path": ".", "rule": "git_error", "detail": git_err})

    forbidden_globs = [str(g) for g in guard_cfg.get("forbidden_paths", [])]
    protected_rules = guard_cfg.get("protected_files", [])
    personal_exempt = [str(g) for g in guard_cfg.get("personal_path_exempt_globs", [])]
    custom_rules = guard_cfg.get("custom_rules", [])
    scan_secrets = bool(guard_cfg.get("scan_secrets", True))
    scan_personal = bool(guard_cfg.get("scan_personal_paths", True))
    max_bytes = int(guard_cfg.get("max_file_kb", 1024)) * 1024
    max_file_kb_ignore = [str(g) for g in guard_cfg.get("max_file_kb_ignore", [])]
    text_exts = {str(e).casefold() for e in guard_cfg.get("text_extensions", [])}
    active_claims = list_claims(root_p)

    for rel in checked_paths:
        if ".." in PurePosixPath(rel).parts or rel.startswith("/") or (len(rel) >= 2 and rel[1] == ":"):
            violations.append({"path": rel, "rule": "outside_repo", "detail": "Path escapes project root"})
            continue
        fp = (root_p / rel).resolve()
        if not fp.is_relative_to(root_p):
            violations.append({"path": rel, "rule": "outside_repo", "detail": "Path escapes project root"})
            continue
        rel_posix = fp.relative_to(root_p).as_posix()

        if match_any_glob(rel_posix, forbidden_globs):
            violations.append({
                "path": rel_posix,
                "rule": "forbidden_path",
                "detail": "Matches guard.forbidden_paths; do not commit private/secret/scratch files.",
            })

        for pf in protected_rules:
            if isinstance(pf, dict) and match_any_glob(rel_posix, pf.get("paths", [])):
                warnings.append({
                    "path": rel_posix,
                    "rule": "protected_file",
                    "detail": str(pf.get("message", "Protected file changed; verify carefully.")),
                })

        for ov in find_overlaps(active_claims, [rel_posix]):
            warnings.append({
                "path": rel_posix,
                "rule": "claimed_scope",
                "detail": f"Active work claim by '{ov['owner']}' (id={ov['id']})",
            })

        ext = PurePosixPath(rel_posix).suffix.casefold()
        is_named_env = PurePosixPath(rel_posix).name.casefold().startswith(".env")
        if text_exts and ext not in text_exts and not is_named_env:
            continue

        if staged_only:
            raw, blob_err = _git_staged_bytes(root_p, rel)
            if blob_err is not None or raw is None:
                violations.append({"path": rel_posix, "rule": "git_error", "detail": blob_err or "Failed to read staged blob"})
                continue
        else:
            if fp.is_symlink() or not fp.is_file():
                continue
            try:
                raw = fp.read_bytes()
            except OSError:
                continue

        if len(raw) > max_bytes:
            if match_any_glob(rel_posix, max_file_kb_ignore):
                pass
            elif staged_only:
                head_size = _git_head_blob_size(root_p, rel_posix)
                delta = (len(raw) - head_size) if head_size is not None else None
                inc_tolerance = max(65536, max_bytes // 10)
                if head_size is not None and head_size > max_bytes and delta is not None and delta <= inc_tolerance:
                    warnings.append({
                        "path": rel_posix,
                        "rule": "max_file_kb_preexisting",
                        "detail": (
                            f"Pre-existing large file ({len(raw) // 1024} KB; HEAD was {head_size // 1024} KB, "
                            f"delta {delta:+d} B) exceeds guard.max_file_kb ({max_bytes // 1024} KB); "
                            "downgraded to warning for small incremental diff."
                        ),
                    })
                else:
                    violations.append({
                        "path": rel_posix,
                        "rule": "max_file_kb",
                        "detail": f"File size {len(raw) // 1024} KB exceeds guard.max_file_kb ({max_bytes // 1024} KB).",
                    })
                    continue
            else:
                violations.append({
                    "path": rel_posix,
                    "rule": "max_file_kb",
                    "detail": f"File size {len(raw) // 1024} KB exceeds guard.max_file_kb ({max_bytes // 1024} KB).",
                })
                continue
            # Avoid regex-scanning huge multi-megabyte ignored/grandfathered blobs.
            if len(raw) > 4 * 1024 * 1024:
                continue

        text = raw.decode("utf-8-sig", errors="ignore")

        if scan_personal and not match_any_glob(rel_posix, personal_exempt) and PERSONAL_PATH_RE.search(text):
            violations.append({
                "path": rel_posix,
                "rule": "hardcoded_personal_path",
                "detail": "Hardcoded local user home directory path detected.",
            })

        if scan_secrets and SECRET_RE.search(text):
            violations.append({
                "path": rel_posix,
                "rule": "credential_pattern",
                "detail": "Potential API key, token, or private key literal detected.",
            })

        for crule in custom_rules:
            if not isinstance(crule, dict):
                continue
            c_paths = crule.get("paths") or ["**"]
            c_ex = crule.get("exclude_paths") or []
            if not match_any_glob(rel_posix, c_paths) or (c_ex and match_any_glob(rel_posix, c_ex)):
                continue
            rx = re.compile(str(crule["pattern"]))
            if rx.search(text):
                rec = {
                    "path": rel_posix,
                    "rule": str(crule.get("id", "custom_rule")),
                    "detail": str(crule.get("message", "Matched custom guard rule.")),
                }
                if crule.get("severity", "error") == "warning":
                    warnings.append(rec)
                else:
                    violations.append(rec)

    health = audit_health(root_p)
    for err in health["errors"]:
        violations.append({"path": ".project-brain.json", "rule": "config_health", "detail": err})

    return {
        "ok": len(violations) == 0,
        "checked_count": len(checked_paths),
        "violations": violations,
        "warnings": warnings,
        "health": health,
    }
