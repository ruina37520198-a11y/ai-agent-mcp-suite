#!/usr/bin/env python3
"""Lightweight, zero-dependency Antigravity PreInvocation compaction guard for Project Brain.

Design invariants:
- Fast path (normal turns): stdlib-only, reads <=128 KB tail of transcript.jsonl, zero SQLite/git calls.
- Fail-open: any unexpected error returns `{}` with exit code 0 so the agent loop is never disrupted.
- Zero workspace pollution: uses `<repo>/.project-brain/handoffs/` when initialized, else
  `~/.cache/project-brain/repos/<slug>-<hash>/handoffs/`.
- Strict per-conversation slot isolation (`conv-<10-hex>`) so concurrent conversations never collide.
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

_TAIL_BYTES = 131_072
_DEFAULT_WARN_RATIO = 0.82
_DEFAULT_FALLBACK_RATIO = 0.93
_MIN_LEARNABLE_TOKENS = 80_000
_RECENT_MANUAL_GRACE_SEC = 180.0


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


def _slot_from_conversation_id(conversation_id: str) -> str:
    clean = str(conversation_id or "").strip()
    if not clean:
        return "default"
    return "conv-" + hashlib.sha256(clean.encode("utf-8")).hexdigest()[:10]


def _resolve_handoffs_dir(root: Path) -> Path:
    """Match project_brain.config.resolve_db_path(root).parent / 'handoffs' exactly."""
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


def _resolve_workspace_root(payload: dict[str, Any]) -> Path | None:
    candidates: list[str] = []
    ws = payload.get("workspacePaths")
    if isinstance(ws, list):
        candidates.extend(str(p) for p in ws if p)
    cwd = payload.get("cwd")
    if cwd:
        candidates.append(str(cwd))
    for raw in candidates:
        try:
            p = Path(raw).expanduser().resolve()
            if p.is_dir():
                return p
        except Exception:
            continue
    return None


def _default_threshold_for_model(model: str) -> int:
    env_override = os.environ.get("PROJECT_BRAIN_COMPACT_THRESHOLD", "").strip()
    if env_override:
        try:
            val = int(env_override)
            if val >= 20_000:
                return val
        except ValueError:
            pass
    m = (model or "").lower()
    if any(tok in m for tok in ("claude-opus-5-5", "claude-sonnet-5-5", "claude-5")):
        return 800_000
    if "claude" in m:
        return 180_000
    if any(tok in m for tok in ("gpt", "o1", "o3", "o4", "codex")):
        return 200_000
    if "gemini" in m:
        return 500_000
    return 250_000


def _ratio_env(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        val = float(raw)
        if 0.30 <= val <= 0.99:
            return val
    except ValueError:
        pass
    return default


def _scan_transcript_tail(transcript_path: Path, tail_bytes: int = _TAIL_BYTES) -> dict[str, Any]:
    """Read only the tail of transcript.jsonl and extract latest planner/checkpoint metrics."""
    out: dict[str, Any] = {
        "latest_planner_step": None,
        "latest_model": "",
        "prompt_tokens": 0,
        "latest_checkpoint_step": None,
        "latest_checkpoint_tokens": 0,
        "latest_checkpoint_at": "",
        "model_before_checkpoint": "",
    }
    if not transcript_path.is_file():
        return out
    try:
        size = transcript_path.stat().st_size
        if size <= 0:
            return out
        with transcript_path.open("rb") as fh:
            if size > tail_bytes:
                fh.seek(size - tail_bytes)
                raw = fh.read()
                nl = raw.find(b"\n")
                if nl != -1:
                    raw = raw[nl + 1 :]
            else:
                raw = fh.read()
    except Exception:
        return out

    last_model_seen = ""
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line.decode("utf-8", errors="replace"))
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        ev_type = obj.get("type")
        step_idx = obj.get("step_index")
        if not isinstance(step_idx, int):
            continue
        if ev_type == "PLANNER_RESPONSE":
            model = str(obj.get("model") or "").strip()
            if model:
                last_model_seen = model
                out["latest_model"] = model
            in_tok = int(obj.get("input_tokens") or 0)
            cache_tok = int(obj.get("cache_read_tokens") or 0)
            out["latest_planner_step"] = step_idx
            out["prompt_tokens"] = in_tok + cache_tok
        elif ev_type == "CHECKPOINT":
            in_tok = int(obj.get("input_tokens") or 0)
            cache_tok = int(obj.get("cache_read_tokens") or 0)
            out["latest_checkpoint_step"] = step_idx
            out["latest_checkpoint_tokens"] = in_tok + cache_tok
            out["latest_checkpoint_at"] = str(obj.get("created_at") or "")
            if last_model_seen:
                out["model_before_checkpoint"] = last_model_seen
    return out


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


def _capture_git_snapshot_lazy(root: Path, timeout_sec: float = 1.0) -> dict[str, Any]:
    import subprocess

    def _run(args: list[str]) -> str:
        try:
            kwargs: dict[str, Any] = {
                "capture_output": True,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
                "timeout": timeout_sec,
            }
            if os.name == "nt":
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
            proc = subprocess.run(["git", "-C", str(root), *args], **kwargs)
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


def _capture_claims_lazy(root: Path) -> list[dict[str, Any]]:
    claims_path = root / ".project-brain" / "claims.json"
    data = _read_json(claims_path)
    if not data:
        return []
    claims = data.get("claims")
    if not isinstance(claims, list):
        return []
    out: list[dict[str, Any]] = []
    for c in claims[:8]:
        if isinstance(c, dict):
            out.append({
                "owner": str(c.get("owner") or "")[:64],
                "paths": [str(p)[:120] for p in (c.get("paths") or [])[:8]],
            })
    return out


def _format_handoff_markdown(record: dict[str, Any], live_git: dict[str, Any] | None = None) -> str:
    lines: list[str] = []
    slot = record.get("slot", "default")
    kind = record.get("kind", "manual")
    saved_at = record.get("saved_at", "")
    lines.append(f"## Project Brain Handoff (`{slot}`, {kind}, {saved_at})")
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
    if record.get("note"):
        lines.append(f"- **Note**: {record['note']}")

    git_info = live_git if live_git else (record.get("git_snapshot") or {})
    if git_info and git_info.get("branch"):
        label = "Live Git State" if live_git else "Git Snapshot"
        lines.append(f"- **{label}**: branch `{git_info['branch']}`, dirty={git_info.get('dirty_count', 0)}")
        for st in (git_info.get("status_short") or [])[:12]:
            lines.append(f"  - `{st}`")
    claims = record.get("active_claims") or []
    if claims:
        formatted = "; ".join(f"{c.get('owner', '?')}: {', '.join(c.get('paths') or [])}" for c in claims[:5])
        lines.append(f"- **Active Claims**: {formatted}")
    return "\n".join(lines)


def _inject_step(system_text: str, user_markdown: str = "") -> dict[str, Any]:
    # NOTE: Intentionally omit `metadata` (e.g., `user_markdown`): Antigravity
    # language_server.exe (v2.38.0) panics in `utils.ScrubInternalFields`
    # (`proto_utils.go:34`: `type mismatch: cannot convert string to message`)
    # whenever `systemMessage.metadata` is a non-empty map<string, string>,
    # silently dropping the entire hook response.
    _ = user_markdown
    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": system_text,
                }
            }
        ]
    }


def evaluate_pre_invocation(payload: dict[str, Any], *, now_ts: float | None = None) -> dict[str, Any]:
    """Evaluate a PreInvocation hook payload and return the Antigravity hook response dict."""
    if os.environ.get("PROJECT_BRAIN_COMPACT_GUARD", "1").strip() in ("0", "false", "False", "off"):
        return {}
    root = _resolve_workspace_root(payload)
    raw_transcript = str(payload.get("transcriptPath") or "").strip()
    if root is None or not raw_transcript:
        return {}

    now = time.time() if now_ts is None else float(now_ts)
    conv_id = str(payload.get("conversationId") or "").strip()
    slot = _slot_from_conversation_id(conv_id)
    handoffs_dir = _resolve_handoffs_dir(root)
    state_path = handoffs_dir / f".hook_state_{slot}.json"
    handoff_path = handoffs_dir / f"{slot}.json"

    scan = _scan_transcript_tail(Path(raw_transcript))
    state = _read_json(state_path) or {}
    learned: dict[str, int] = dict(state.get("learned_thresholds") or {})

    tail_ckpt = scan["latest_checkpoint_step"]
    active_model = scan["latest_model"] or str(payload.get("modelName") or "").strip()
    if active_model.lower() == "auto":
        active_model = ""

    # Learn exact observed threshold whenever an automatic CHECKPOINT appears in the tail.
    # Ignore explicit manual `/compact` runs so they cannot poison the learned auto-compaction ceiling.
    ckpt_model = scan["model_before_checkpoint"] or active_model
    is_manual_compact = str(payload.get("lastUserInput") or "").strip().lower().startswith("/compact")
    if (
        not is_manual_compact
        and tail_ckpt is not None
        and scan["latest_checkpoint_tokens"] >= 140_000
        and ckpt_model
    ):
        prev_learned = int(learned.get(ckpt_model) or 0)
        learned[ckpt_model] = max(prev_learned, int(scan["latest_checkpoint_tokens"]))

    # First observation of this conversation: baseline without firing on historical checkpoints.
    if not state.get("initialized"):
        new_state = {
            "initialized": True,
            "last_seen_checkpoint_step": int(tail_ckpt) if tail_ckpt is not None else -1,
            "warned_after_checkpoint_step": None,
            "fallback_after_checkpoint_step": None,
            "last_injected_saved_at": "",
            "learned_thresholds": learned,
        }
        _atomic_write_json(state_path, new_state)
        return {}

    last_seen_ckpt = int(state.get("last_seen_checkpoint_step", -1))
    effective_ckpt = last_seen_ckpt

    # Transition 1: A NEW CHECKPOINT just occurred -> auto-restore this conversation's saved handoff.
    if tail_ckpt is not None and tail_ckpt > last_seen_ckpt:
        state["last_seen_checkpoint_step"] = int(tail_ckpt)
        state["learned_thresholds"] = learned
        handoff = _read_json(handoff_path)
        if handoff and str(handoff.get("saved_at") or "") != str(state.get("last_injected_saved_at") or ""):
            state["last_injected_saved_at"] = str(handoff.get("saved_at") or "")
            _atomic_write_json(state_path, state)
            live_git = _capture_git_snapshot_lazy(root)
            md = _format_handoff_markdown(handoff, live_git=live_git or None)
            sys_msg = (
                "[Project Brain Post-Compaction Recovery]\n"
                "Context compaction just occurred. Treat the structured handoff below as your authoritative "
                "working state for this conversation (verify against live git state if anything shifted):\n\n"
                f"{md}"
            )
            badge = "Project Brain：偵測到剛完成上下文壓縮，已自動接回本對話的結構化交接快照。"
            return _inject_step(sys_msg, badge)
        _atomic_write_json(state_path, state)
        return {}

    # Fast exit for low-context turns (skip extra disk reads/writes).
    prompt_tokens = int(scan["prompt_tokens"] or 0)
    if prompt_tokens < 40_000:
        if learned != (state.get("learned_thresholds") or {}):
            state["learned_thresholds"] = learned
            _atomic_write_json(state_path, state)
        return {}

    threshold = int(learned.get(active_model) or _default_threshold_for_model(active_model))
    warn_ratio = _ratio_env("PROJECT_BRAIN_COMPACT_WARN_RATIO", _DEFAULT_WARN_RATIO)
    fallback_ratio = _ratio_env("PROJECT_BRAIN_COMPACT_FALLBACK_RATIO", _DEFAULT_FALLBACK_RATIO)
    pct = int(round((prompt_tokens / max(1, threshold)) * 100))

    # Transition 2: Approaching compaction -> nudge AI ONCE per compaction cycle to save structured handoff.
    if prompt_tokens >= int(threshold * warn_ratio) and state.get("warned_after_checkpoint_step") != effective_ckpt:
        existing = _read_json(handoff_path)
        existing_ts = _parse_iso_ts(existing.get("saved_at", "")) if existing else 0.0
        fresh_manual = (
            existing is not None
            and existing.get("kind") == "manual"
            and (now - existing_ts) <= _RECENT_MANUAL_GRACE_SEC
        )
        state["warned_after_checkpoint_step"] = effective_ckpt
        state["warned_at_ts"] = now
        state["learned_thresholds"] = learned
        _atomic_write_json(state_path, state)
        if not fresh_manual:
            root_str = str(root).replace("\\", "\\\\")
            sys_msg = (
                f"[Project Brain Pre-Compaction Notice — Action Required Now]\n"
                f"Active prompt context is ~{pct}% ({prompt_tokens:,} / ~{threshold:,} tokens). "
                f"Compaction will trigger soon and drop working details.\n"
                f"Do NOT defer: in THIS turn (parallel with your next tool call or right before replying), "
                f"save a concise structured handoff via `call_mcp_tool` (no schema read needed):\n"
                f"  ServerName=\"project-brain\", ToolName=\"brain_handoff\", Arguments={{\n"
                f"    \"action\": \"save\", \"slot\": \"{slot}\", \"root\": \"{root_str}\",\n"
                f"    \"goal\": \"<active goal & scope>\",\n"
                f"    \"verified\": [\"<tested/confirmed facts or edits>\"],\n"
                f"    \"in_progress\": [\"<unverified work or blockers>\"],\n"
                f"    \"dead_ends\": [\"<disproven paths not to retry>\"],\n"
                f"    \"next_steps\": [\"<exact next command or file:line>\"],\n"
                f"    \"constraints\": [\"<user rules/redlines>\"],\n"
                f"    \"files\": [\"<key repo-relative paths>\"]\n"
                f"  }}\n"
                f"This snapshot will be auto-restored into your very first turn after compaction."
            )
            badge = f"Project Brain：上下文已達約 {pct}% 壓縮預警水位，已要求代理本輪先寫入結構化交接快照。"
            return _inject_step(sys_msg, badge)
        return {}

    # Transition 3: Very close to compaction without a fresh manual save -> quietly persist objective fallback.
    if prompt_tokens >= int(threshold * fallback_ratio) and state.get("fallback_after_checkpoint_step") != effective_ckpt:
        state["fallback_after_checkpoint_step"] = effective_ckpt
        state["learned_thresholds"] = learned
        existing = _read_json(handoff_path)
        warned_ts = float(state.get("warned_at_ts") or 0.0)
        existing_ts = _parse_iso_ts(existing.get("saved_at", "")) if existing else 0.0
        has_fresh_manual = (
            existing is not None
            and existing.get("kind") == "manual"
            and (
                (warned_ts > 0 and existing_ts >= warned_ts - 5.0)
                or (now - existing_ts) <= 1200.0
            )
        )
        if not has_fresh_manual:
            last_input = str(payload.get("lastUserInput") or "").replace("\x00", "").strip()[:400]
            fallback_record = {
                "schema_version": 1,
                "slot": slot,
                "kind": "auto_fallback",
                "saved_at": _now_iso(),
                "goal": f"Auto-captured before compaction; latest user input: {last_input}" if last_input else "Auto-captured objective repo state before compaction.",
                "verified": [],
                "in_progress": [],
                "dead_ends": [],
                "next_steps": ["Review live git status and resume the latest user request."],
                "constraints": [],
                "files": [],
                "note": "Automatic fallback snapshot written because no manual handoff was saved before compaction.",
                "git_snapshot": _capture_git_snapshot_lazy(root),
                "active_claims": _capture_claims_lazy(root),
            }
            _atomic_write_json(handoff_path, fallback_record)
        _atomic_write_json(state_path, state)
        return {}

    return {}


def main() -> int:
    try:
        raw_bytes = sys.stdin.buffer.read()
        raw = raw_bytes.decode("utf-8", errors="replace")
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
        result = evaluate_pre_invocation(payload)
        out_bytes = json.dumps(result, ensure_ascii=True).encode("ascii")
        sys.stdout.buffer.write(out_bytes)
        sys.stdout.buffer.flush()
    except Exception:
        # Strict fail-open: never block or crash the agent execution loop.
        sys.stdout.buffer.write(b"{}")
        sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
