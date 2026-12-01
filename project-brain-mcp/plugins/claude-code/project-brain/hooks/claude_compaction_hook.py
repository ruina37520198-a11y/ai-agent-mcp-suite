#!/usr/bin/env python3
"""Lightweight, zero-dependency Claude Code PreCompact / SessionStart(compact) hook for Project Brain.

- On PreCompact: persists a quiet objective fallback snapshot if no recent manual handoff exists.
- On SessionStart (compact): prints the saved structured handoff markdown to stdout for automatic context recovery.
- Fail-open: never exits non-zero or blocks Claude Code.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_iso_ts(value: str) -> float:
    text = str(value or "").strip()
    if not text:
        return 0.0
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        return datetime.fromisoformat(text).timestamp()
    except Exception:
        return 0.0


def _slot_from_session_id(session_id: str) -> str:
    clean = str(session_id or "").strip()
    if not clean:
        return "default"
    return "conv-" + hashlib.sha256(clean.encode("utf-8")).hexdigest()[:10]


def _resolve_handoffs_dir(root: Path) -> Path:
    root_r = root.resolve()
    is_initialized = (
        (root_r / ".project-brain.json").is_file()
        or (root_r / ".project-brain.local.json").is_file()
        or (root_r / ".project-brain" / "brain.db").is_file()
    )
    if is_initialized:
        return (root_r / ".project-brain" / "handoffs").resolve()
    env_dir = os.environ.get("PROJECT_BRAIN_CACHE_DIR", "").strip()
    base = Path(env_dir).expanduser().resolve() if env_dir else (Path.home() / ".cache" / "project-brain" / "repos").resolve()
    raw_name = root_r.name or "repo"
    safe_slug = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_name).strip("._-")[:40] or "repo"
    digest = hashlib.sha256(str(root_r).casefold().encode("utf-8")).hexdigest()[:12]
    return (base / f"{safe_slug}-{digest}" / "handoffs").resolve()


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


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


def _capture_git_snapshot(root: Path) -> dict[str, Any]:
    import subprocess

    def _run(args: list[str]) -> str:
        try:
            proc = subprocess.run(
                ["git", "-C", str(root), *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=1.5,
            )
            return proc.stdout.strip() if proc.returncode == 0 else ""
        except Exception:
            return ""

    branch = _run(["rev-parse", "--abbrev-ref", "HEAD"])
    if not branch:
        return {}
    status_lines = [ln for ln in _run(["status", "--short"]).splitlines() if ln.strip()]
    diff_lines = [ln for ln in _run(["diff", "--stat"]).splitlines() if ln.strip()]
    return {
        "branch": branch[:80],
        "dirty_count": len(status_lines),
        "status_short": [ln[:160] for ln in status_lines[:20]],
        "status_truncated": len(status_lines) > 20,
        "diff_stat": [ln[:160] for ln in diff_lines[-10:]],
    }


def _format_markdown(record: dict[str, Any], live_git: dict[str, Any] | None = None) -> str:
    lines = [f"## Project Brain Handoff (`{record.get('slot', 'default')}`, {record.get('kind', 'manual')}, {record.get('saved_at', '')})"]
    if record.get("goal"):
        lines.append(f"- **Goal**: {record['goal']}")
    for title, key in (
        ("Verified", "verified"),
        ("In Progress", "in_progress"),
        ("Dead Ends (Do Not Retry)", "dead_ends"),
        ("Next Steps", "next_steps"),
        ("Constraints", "constraints"),
    ):
        items = record.get(key) or []
        if items:
            lines.append(f"- **{title}**:")
            for it in items:
                lines.append(f"  - {it}")
    if record.get("files"):
        lines.append(f"- **Key Files**: {', '.join(record['files'])}")
    git_info = live_git if live_git else (record.get("git_snapshot") or {})
    if git_info and git_info.get("branch"):
        lines.append(f"- **Git State**: branch `{git_info['branch']}`, dirty={git_info.get('dirty_count', 0)}")
        for st in (git_info.get("status_short") or [])[:12]:
            lines.append(f"  - `{st}`")
    return "\n".join(lines)


def handle_claude_event(payload: dict[str, Any], mode: str) -> str:
    if os.environ.get("PROJECT_BRAIN_COMPACT_GUARD", "1").strip() in ("0", "false", "False", "off"):
        return ""
    raw_cwd = str(payload.get("cwd") or "").strip()
    if not raw_cwd:
        return ""
    root = Path(raw_cwd).expanduser().resolve()
    if not root.is_dir():
        return ""
    slot = _slot_from_session_id(str(payload.get("session_id") or ""))
    hdir = _resolve_handoffs_dir(root)
    handoff_path = hdir / f"{slot}.json"

    if mode == "pre-compact":
        existing = _read_json(handoff_path)
        existing_ts = _parse_iso_ts(existing.get("saved_at", "")) if existing else 0.0
        if existing and existing.get("kind") == "manual" and (time.time() - existing_ts) <= 1800.0:
            return ""
        record = {
            "schema_version": 1,
            "slot": slot,
            "kind": "auto_fallback",
            "saved_at": _now_iso(),
            "goal": "Auto-captured objective repo state right before Claude Code compaction.",
            "verified": [],
            "in_progress": [],
            "dead_ends": [],
            "next_steps": ["Review git state and resume active task."],
            "constraints": [],
            "files": [],
            "note": "Use brain_handoff(action='save') before manual /compact for richer handoffs.",
            "git_snapshot": _capture_git_snapshot(root),
            "active_claims": [],
        }
        _atomic_write_json(handoff_path, record)
        return ""

    if mode == "post-compact":
        handoff = _read_json(handoff_path) or _read_json(hdir / "default.json")
        if not handoff:
            return ""
        return (
            "[Project Brain Post-Compaction Recovery]\n"
            + _format_markdown(handoff, live_git=_capture_git_snapshot(root) or None)
            + "\n"
        )
    return ""


def main() -> int:
    try:
        mode = sys.argv[1] if len(sys.argv) > 1 else ""
        raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
        out = handle_claude_event(payload, mode)
        if out:
            sys.stdout.buffer.write(out.encode("utf-8", errors="replace"))
            sys.stdout.buffer.flush()
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
