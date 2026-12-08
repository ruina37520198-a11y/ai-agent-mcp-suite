"""Structured, per-session work-handoff store for compaction recovery and cross-session continuity."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any

from project_brain import BrainError
from project_brain.claims import list_claims
from project_brain.config import resolve_db_path

_SLOT_RE = re.compile(r"^[A-Za-z0-9._-]{1,48}$")
_MAX_GOAL_CHARS = 800
_MAX_NOTE_CHARS = 500
_MAX_LIST_ITEMS = 12
_MAX_FILES_ITEMS = 24
_MAX_ITEM_CHARS = 240
_MAX_GIT_LINES = 25


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def resolve_handoffs_dir(root: Path) -> Path:
    """Resolve per-repo handoffs dir (.project-brain/handoffs or external cache dir)."""
    return resolve_db_path(root).parent / "handoffs"


def sanitize_slot(slot: str | None) -> str:
    """Validate and normalize a handoff slot identifier (safe filename stem)."""
    raw = "default" if slot is None else str(slot).strip()
    if not raw:
        raw = "default"
    if "\x00" in raw or "/" in raw or "\\" in raw or raw in (".", "..") or ".." in raw:
        raise BrainError("Invalid handoff slot: path separators, '..', and NUL bytes are forbidden.")
    if any(ord(ch) < 32 for ch in raw):
        raise BrainError("Invalid handoff slot: control characters are forbidden.")
    if not _SLOT_RE.match(raw):
        raise BrainError("Invalid handoff slot: use 1-48 characters of [A-Za-z0-9._-].")
    return raw


def slot_from_conversation_id(conversation_id: str) -> str:
    """Derive a deterministic, non-reversible short slot key from a conversation ID."""
    clean = str(conversation_id or "").strip()
    if not clean:
        return "default"
    digest = hashlib.sha256(clean.encode("utf-8")).hexdigest()[:10]
    return f"conv-{digest}"


def _clean_text(value: Any, max_chars: int) -> str:
    if value is None:
        return ""
    text = str(value).replace("\x00", "").strip()
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 3].rstrip() + "..."


def _clean_list(values: Any, max_items: int = _MAX_LIST_ITEMS, max_chars: int = _MAX_ITEM_CHARS) -> list[str]:
    if not values:
        return []
    if isinstance(values, str):
        items = [values]
    elif isinstance(values, (list, tuple)):
        items = list(values)
    else:
        items = [str(values)]
    out: list[str] = []
    seen: set[str] = set()
    for raw in items:
        item = _clean_text(raw, max_chars)
        if not item or item in seen:
            continue
        seen.add(item)
        out.append(item)
        if len(out) >= max_items:
            break
    return out


def capture_git_snapshot(root: Path, timeout_sec: float = 2.0) -> dict[str, Any]:
    """Capture a lightweight, bounded git branch/status/diff-stat snapshot (fail-safe, non-hanging on Windows)."""
    def _run(args: list[str]) -> str:
        proc: subprocess.Popen[bytes] | None = None
        try:
            kwargs: dict[str, Any] = {
                "stdin": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
            }
            if os.name == "nt":
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
            # Redirect stdout to a temporary file instead of a PIPE so a spawned grandchild
            # (e.g. git fsmonitor) inheriting handles can NEVER hang wait()/communicate() past timeout_sec.
            with tempfile.TemporaryFile() as out_fh:
                proc = subprocess.Popen(
                    ["git", "--no-optional-locks", "-C", str(root), *args],
                    stdout=out_fh,
                    **kwargs,
                )
                try:
                    rc = proc.wait(timeout=timeout_sec)
                except subprocess.TimeoutExpired:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                    try:
                        proc.wait(timeout=0.5)
                    except Exception:
                        pass
                    return ""
                if rc != 0:
                    return ""
                out_fh.seek(0)
                return out_fh.read(65536).decode("utf-8", errors="replace").strip()
        except Exception:
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                except Exception:
                    pass
            return ""

    branch = _run(["rev-parse", "--abbrev-ref", "HEAD"])
    if not branch:
        return {}
    status_raw = _run(["status", "--short"])
    diff_raw = _run(["diff", "--stat"])
    status_lines = [ln for ln in status_raw.splitlines() if ln.strip()]
    diff_lines = [ln for ln in diff_raw.splitlines() if ln.strip()]
    return {
        "branch": _clean_text(branch, 80),
        "dirty_count": len(status_lines),
        "status_short": [_clean_text(ln, 160) for ln in status_lines[:_MAX_GIT_LINES]],
        "status_truncated": len(status_lines) > _MAX_GIT_LINES,
        "diff_stat": [_clean_text(ln, 160) for ln in diff_lines[-12:]],
    }


def _capture_active_claims(root: Path) -> list[dict[str, Any]]:
    try:
        claims = list_claims(root)
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    for c in claims[:10]:
        out.append({
            "owner": _clean_text(c.get("owner", ""), 64),
            "paths": _clean_list(c.get("paths") or [], max_items=8, max_chars=120),
        })
    return out


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw_bytes = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8", errors="replace")
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        tmp.write_bytes(raw_bytes)
        os.replace(tmp, path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _read_json_file(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def save_handoff(
    root: Path,
    *,
    slot: str = "default",
    goal: str = "",
    verified: list[str] | str | None = None,
    in_progress: list[str] | str | None = None,
    dead_ends: list[str] | str | None = None,
    next_steps: list[str] | str | None = None,
    constraints: list[str] | str | None = None,
    files: list[str] | str | None = None,
    note: str = "",
    kind: str = "manual",
    include_git: bool = False,
    checkpoint_step: int | None = None,
    conversation_id: str = "",
) -> dict[str, Any]:
    """Save a structured, size-bounded handoff checkpoint for this repository and slot."""
    safe_slot = sanitize_slot(slot)
    clean_kind = "auto_fallback" if str(kind).strip() == "auto_fallback" else "manual"
    clean_conv_id = _clean_text(conversation_id, 128)
    record: dict[str, Any] = {
        "schema_version": 1,
        "slot": safe_slot,
        "kind": clean_kind,
        "saved_at": _now_iso(),
        "goal": _clean_text(goal, _MAX_GOAL_CHARS),
        "verified": _clean_list(verified),
        "in_progress": _clean_list(in_progress),
        "dead_ends": _clean_list(dead_ends),
        "next_steps": _clean_list(next_steps, max_items=8),
        "constraints": _clean_list(constraints),
        "files": _clean_list(files, max_items=_MAX_FILES_ITEMS, max_chars=180),
        "note": _clean_text(note, _MAX_NOTE_CHARS),
        "git_snapshot": capture_git_snapshot(root) if include_git else {},
        "active_claims": _capture_active_claims(root),
    }
    if clean_conv_id:
        record["conversation_id"] = clean_conv_id
    if checkpoint_step is not None:
        record["checkpoint_step"] = int(checkpoint_step)

    if clean_kind == "manual" and not any(
        [
            record["goal"],
            record["verified"],
            record["in_progress"],
            record["dead_ends"],
            record["next_steps"],
            record["constraints"],
            record["files"],
            record["note"],
        ]
    ):
        raise BrainError("Manual handoff requires at least one non-empty field (goal, verified, in_progress, dead_ends, next_steps, constraints, files, or note).")

    target = resolve_handoffs_dir(root) / f"{safe_slot}.json"
    _atomic_write_json(target, record)
    return {
        "ok": True,
        "action": "save",
        "slot": safe_slot,
        "kind": clean_kind,
        "saved_at": record["saved_at"],
        "path": str(target),
        "summary_chars": len(format_handoff_markdown(record)),
    }


def load_handoff(
    root: Path,
    *,
    slot: str = "default",
    fallback_default: bool = False,
    include_live_git: bool = False,
) -> dict[str, Any]:
    """Load the saved handoff checkpoint for a slot (optionally falling back to 'default')."""
    safe_slot = sanitize_slot(slot)
    hdir = resolve_handoffs_dir(root)
    resolved_slot = safe_slot
    data = _read_json_file(hdir / f"{safe_slot}.json")
    if data is None and fallback_default and safe_slot != "default":
        data = _read_json_file(hdir / "default.json")
        if data is not None:
            resolved_slot = "default"
    if data is None:
        return {"found": False, "slot": safe_slot, "handoff": None, "markdown": ""}
    res: dict[str, Any] = {
        "found": True,
        "slot": resolved_slot,
        "requested_slot": safe_slot,
        "handoff": data,
        "markdown": format_handoff_markdown(data),
    }
    if include_live_git:
        res["live_git"] = capture_git_snapshot(root)
    return res


def list_handoffs(root: Path, *, limit: int = 20) -> dict[str, Any]:
    """List saved handoff slots for this repository, newest first."""
    hdir = resolve_handoffs_dir(root)
    if not hdir.is_dir():
        return {"count": 0, "slots": []}
    rows: list[dict[str, Any]] = []
    for fp in hdir.glob("*.json"):
        if fp.name.startswith("."):
            continue
        data = _read_json_file(fp)
        if not data:
            continue
        rows.append({
            "slot": str(data.get("slot") or fp.stem),
            "kind": str(data.get("kind") or "manual"),
            "saved_at": str(data.get("saved_at") or ""),
            "goal": _clean_text(data.get("goal", ""), 140),
            "next_steps_count": len(data.get("next_steps") or []),
            "files_count": len(data.get("files") or []),
        })
    rows.sort(key=lambda r: r["saved_at"], reverse=True)
    lim = max(1, min(int(limit), 50))
    return {"count": len(rows), "slots": rows[:lim]}


def clear_handoff(root: Path, *, slot: str = "default") -> dict[str, Any]:
    """Remove a saved handoff checkpoint for the specified slot."""
    safe_slot = sanitize_slot(slot)
    target = resolve_handoffs_dir(root) / f"{safe_slot}.json"
    removed = False
    if target.is_file():
        target.unlink()
        removed = True
    return {"ok": True, "action": "clear", "slot": safe_slot, "removed": removed}


def format_handoff_markdown(record: dict[str, Any], *, live_git: dict[str, Any] | None = None) -> str:
    """Render a compact, high-signal markdown summary suitable for prompt injection."""
    lines: list[str] = []
    slot = record.get("slot", "default")
    kind = record.get("kind", "manual")
    saved_at = record.get("saved_at", "")
    lines.append(f"## Project Brain Handoff (`{slot}`, {kind}, {saved_at})")
    if record.get("goal"):
        lines.append(f"- **Goal**: {record['goal']}")

    def _add_section(title: str, items: list[str]) -> None:
        if not items:
            return
        lines.append(f"- **{title}**:")
        for it in items:
            lines.append(f"  - {it}")

    _add_section("Verified", list(record.get("verified") or []))
    _add_section("In Progress", list(record.get("in_progress") or []))
    _add_section("Dead Ends (Do Not Retry)", list(record.get("dead_ends") or []))
    _add_section("Next Steps", list(record.get("next_steps") or []))
    _add_section("Constraints", list(record.get("constraints") or []))
    if record.get("files"):
        lines.append(f"- **Key Files**: {', '.join(record['files'])}")
    if record.get("note"):
        lines.append(f"- **Note**: {record['note']}")

    git_info = live_git if live_git is not None else (record.get("git_snapshot") or {})
    if git_info and git_info.get("branch"):
        label = "Live Git State" if live_git is not None else "Git Snapshot"
        dirty = git_info.get("dirty_count", 0)
        lines.append(f"- **{label}**: branch `{git_info['branch']}`, dirty={dirty}")
        for st in (git_info.get("status_short") or [])[:12]:
            lines.append(f"  - `{st}`")
        if git_info.get("status_truncated"):
            lines.append("  - *(additional modified files omitted)*")

    claims = record.get("active_claims") or []
    if claims:
        formatted = "; ".join(f"{c.get('owner', '?')}: {', '.join(c.get('paths') or [])}" for c in claims[:5])
        lines.append(f"- **Active Claims**: {formatted}")

    return "\n".join(lines)
