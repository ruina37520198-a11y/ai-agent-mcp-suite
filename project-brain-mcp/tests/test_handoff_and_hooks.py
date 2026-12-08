"""Unit, invariant, and end-to-end tests for structured handoffs and compaction hooks."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from project_brain import BrainError  # noqa: E402
from project_brain.cli import main as cli_main  # noqa: E402
from project_brain.handoff import (  # noqa: E402
    clear_handoff,
    list_handoffs,
    load_handoff,
    resolve_handoffs_dir,
    sanitize_slot,
    save_handoff,
    slot_from_conversation_id,
)
from project_brain.init_wizard import init_project  # noqa: E402
from project_brain.mcp_server import handle_message  # noqa: E402

AGY_HOOK_PATH = ROOT / "plugins" / "antigravity" / "project-brain" / "hooks" / "agy_compaction_hook.py"
CLAUDE_HOOK_PATH = ROOT / "plugins" / "claude-code" / "project-brain" / "hooks" / "claude_compaction_hook.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_transcript(path: Path, entries: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in entries) + "\n", encoding="utf-8")


class HandoffAndHookTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "repo"
        self.root.mkdir(parents=True)
        init_project(self.root, preset="default")
        self.agy_hook = _load_module("agy_compaction_hook", AGY_HOOK_PATH)
        self.claude_hook = _load_module("claude_compaction_hook", CLAUDE_HOOK_PATH)

    def test_handoff_save_load_list_clear_and_validation(self):
        # Empty manual handoff must be rejected.
        with self.assertRaises(BrainError):
            save_handoff(self.root, slot="default")

        # Invalid slot names (traversal, NUL, control chars, spaces) must be rejected.
        for bad in ("../escape", "a/b", "a\\b", "bad\x00slot", "bad\nslot", "has space", ".."):
            with self.assertRaises(BrainError):
                sanitize_slot(bad)

        saved = save_handoff(
            self.root,
            slot="task-auth",
            goal="Migrate token refresh flow without breaking legacy sessions",
            verified=["Unit tests pass after locking refresh mutex"],
            in_progress=["Add retry backoff jitter"],
            dead_ends=["Do not use asyncio.Lock across worker threads"],
            next_steps=["Run pytest tests/test_auth.py -k refresh"],
            constraints=["Keep zero external dependencies"],
            files=["src/auth.py", "tests/test_auth.py"],
            include_git=False,
        )
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["slot"], "task-auth")

        loaded = load_handoff(self.root, slot="task-auth")
        self.assertTrue(loaded["found"])
        self.assertIn("Dead Ends (Do Not Retry)", loaded["markdown"])
        self.assertIn("asyncio.Lock", loaded["markdown"])

        listed = list_handoffs(self.root)
        self.assertEqual(listed["count"], 1)
        self.assertEqual(listed["slots"][0]["slot"], "task-auth")

        # Missing slot does not leak another slot unless fallback_default=True and default exists.
        missing = load_handoff(self.root, slot="other-slot")
        self.assertFalse(missing["found"])

        cleared = clear_handoff(self.root, slot="task-auth")
        self.assertTrue(cleared["removed"])
        self.assertFalse(load_handoff(self.root, slot="task-auth")["found"])

    def test_uninitialized_repo_writes_to_external_cache_not_workspace(self):
        ext_repo = Path(self._tmp.name) / "external_clean_repo"
        ext_repo.mkdir()
        cache_dir = Path(self._tmp.name) / "custom_cache"
        old_env = os.environ.get("PROJECT_BRAIN_CACHE_DIR")
        os.environ["PROJECT_BRAIN_CACHE_DIR"] = str(cache_dir)
        try:
            res = save_handoff(ext_repo, slot="conv-abc1234567", goal="Audit external repo", include_git=False)
            self.assertTrue(res["ok"])
            self.assertFalse((ext_repo / ".project-brain").exists())
            self.assertTrue(Path(res["path"]).is_file())
            # Hook path resolver must agree identically with project_brain.handoff.
            self.assertEqual(
                resolve_handoffs_dir(ext_repo).resolve(),
                self.agy_hook._resolve_handoffs_dir(ext_repo).resolve(),
            )
        finally:
            if old_env is None:
                os.environ.pop("PROJECT_BRAIN_CACHE_DIR", None)
            else:
                os.environ["PROJECT_BRAIN_CACHE_DIR"] = old_env

    def test_mcp_tool_and_cli_handoff_roundtrip(self):
        list_resp = handle_message(self.root, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        tool_names = {t["name"] for t in list_resp["result"]["tools"]}
        self.assertIn("brain_handoff", tool_names)

        save_resp = handle_message(
            self.root,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "brain_handoff",
                    "arguments": {
                        "action": "save",
                        "slot": "conv-1122334455",
                        "goal": "Implement compaction handoff",
                        "next_steps": ["Run full test suite"],
                        "include_git": False,
                    },
                },
            },
        )
        self.assertFalse(save_resp["result"].get("isError", False))
        save_data = json.loads(save_resp["result"]["content"][0]["text"])
        self.assertTrue(save_data["ok"])

        load_resp = handle_message(
            self.root,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "brain_handoff", "arguments": {"action": "load", "slot": "conv-1122334455"}},
            },
        )
        load_data = json.loads(load_resp["result"]["content"][0]["text"])
        self.assertTrue(load_data["found"])
        self.assertEqual(load_data["handoff"]["goal"], "Implement compaction handoff")

        rc = cli_main(["--root", str(self.root), "handoff", "list"])
        self.assertEqual(rc, 0)

    def test_agy_hook_full_lifecycle_anti_spam_and_isolation(self):
        transcript = Path(self._tmp.name) / "transcript.jsonl"
        conv_a = "11111111-2222-3333-4444-555555555555"
        conv_b = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        slot_a = slot_from_conversation_id(conv_a)

        # 1. Existing conversation with an OLD historical checkpoint at step 100:
        # First hook run must baseline cleanly and NOT falsely inject on step 100.
        entries = [
            {"step_index": 98, "type": "PLANNER_RESPONSE", "model": "gemini-4-neon-high", "input_tokens": 3000, "cache_read_tokens": 507000},
            {"step_index": 100, "type": "CHECKPOINT", "input_tokens": 2000, "cache_read_tokens": 510000, "created_at": "2026-12-01T01:00:00Z"},
            {"step_index": 102, "type": "PLANNER_RESPONSE", "model": "gemini-4-neon-high", "input_tokens": 35000, "cache_read_tokens": 0},
        ]
        _write_transcript(transcript, entries)
        payload = {
            "conversationId": conv_a,
            "workspacePaths": [str(self.root)],
            "transcriptPath": str(transcript),
            "modelName": "auto",
            "lastUserInput": "continue work",
        }
        r0 = self.agy_hook.evaluate_pre_invocation(payload)
        self.assertEqual(r0, {})

        # 2. Normal low-context turn -> empty fast path.
        entries.append({"step_index": 110, "type": "PLANNER_RESPONSE", "model": "gemini-4-neon-high", "input_tokens": 4000, "cache_read_tokens": 120000})
        _write_transcript(transcript, entries)
        self.assertEqual(self.agy_hook.evaluate_pre_invocation(payload), {})

        # 3. Crosses 82% of learned 512k threshold (~425k) -> emits ONE pre-compaction nudge with exact slot.
        entries.append({"step_index": 200, "type": "PLANNER_RESPONSE", "model": "gemini-4-neon-high", "input_tokens": 5000, "cache_read_tokens": 425000})
        _write_transcript(transcript, entries)
        r_warn = self.agy_hook.evaluate_pre_invocation(payload)
        self.assertIn("injectSteps", r_warn)
        self.assertNotIn("metadata", r_warn["injectSteps"][0]["systemMessage"])
        msg_warn = r_warn["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn(slot_a, msg_warn)
        self.assertIn(conv_a, msg_warn)
        self.assertIn('"include_git": false', msg_warn)
        self.assertIn("brain_handoff", msg_warn)

        # 4. Next turn still above 82% -> MUST NOT spam a second warning!
        entries.append({"step_index": 205, "type": "PLANNER_RESPONSE", "model": "gemini-4-neon-high", "input_tokens": 5000, "cache_read_tokens": 440000})
        _write_transcript(transcript, entries)
        self.assertEqual(self.agy_hook.evaluate_pre_invocation(payload), {})

        # 5. AI saves structured manual handoff via project_brain.handoff (defaults to include_git=False).
        save_handoff(
            self.root,
            slot=slot_a,
            conversation_id=conv_a,
            goal="Finish compaction guard cleanly",
            verified=["Hook fast path verified"],
            dead_ends=["Avoid sqlite on PreInvocation"],
            next_steps=["Run unittest suite"],
        )
        saved_a = load_handoff(self.root, slot=slot_a)["handoff"]
        self.assertEqual(saved_a.get("conversation_id"), conv_a)
        self.assertEqual(saved_a.get("git_snapshot"), {})

        # 6. Hits 95% -> fallback MUST NOT overwrite the fresh manual handoff!
        entries.append({"step_index": 250, "type": "PLANNER_RESPONSE", "model": "gemini-4-neon-high", "input_tokens": 6000, "cache_read_tokens": 485000})
        _write_transcript(transcript, entries)
        self.assertEqual(self.agy_hook.evaluate_pre_invocation(payload), {})
        loaded_before_ckpt = load_handoff(self.root, slot=slot_a)
        self.assertEqual(loaded_before_ckpt["handoff"]["kind"], "manual")

        # 7. Compaction occurs (new CHECKPOINT at step 260) -> next PreInvocation auto-injects handoff!
        entries.append({"step_index": 260, "type": "CHECKPOINT", "input_tokens": 3000, "cache_read_tokens": 511000, "created_at": "2026-12-01T02:00:00Z"})
        entries.append({"step_index": 261, "type": "PLANNER_RESPONSE", "model": "gemini-4-neon-high", "input_tokens": 28000, "cache_read_tokens": 0})
        _write_transcript(transcript, entries)
        r_post = self.agy_hook.evaluate_pre_invocation(payload)
        self.assertIn("injectSteps", r_post)
        self.assertNotIn("metadata", r_post["injectSteps"][0]["systemMessage"])
        msg_post = r_post["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("Post-Compaction Recovery", msg_post)
        self.assertIn("Supplemental Notes", msg_post)
        self.assertIn("NEVER redo work already completed", msg_post)
        self.assertNotIn("authoritative working state", msg_post)
        self.assertNotIn("Live Git State", msg_post)
        self.assertEqual(self.agy_hook._default_threshold_for_model("claude-opus-5-5-high"), 800_000)
        self.assertEqual(self.agy_hook._default_threshold_for_model("claude-3-7-sonnet"), 180_000)
        self.assertIn("Finish compaction guard cleanly", msg_post)
        self.assertIn("Avoid sqlite on PreInvocation", msg_post)

        # 8. Turn after recovery -> MUST NOT re-inject!
        entries.append({"step_index": 265, "type": "PLANNER_RESPONSE", "model": "gemini-4-neon-high", "input_tokens": 32000, "cache_read_tokens": 0})
        _write_transcript(transcript, entries)
        self.assertEqual(self.agy_hook.evaluate_pre_invocation(payload), {})

        # 9. Second compaction with NO new handoff saved -> MUST NOT re-inject stale consumed handoff!
        entries.append({"step_index": 400, "type": "CHECKPOINT", "input_tokens": 3000, "cache_read_tokens": 511500, "created_at": "2026-12-01T03:00:00Z"})
        _write_transcript(transcript, entries)
        self.assertEqual(self.agy_hook.evaluate_pre_invocation(payload), {})

        # 10. Concurrent conversation B on the same repo MUST NOT receive conversation A's handoff!
        transcript_b = Path(self._tmp.name) / "transcript_b.jsonl"
        _write_transcript(transcript_b, [{"step_index": 1, "type": "PLANNER_RESPONSE", "model": "gemini-4-neon-high", "input_tokens": 10000, "cache_read_tokens": 0}])
        payload_b = {
            "conversationId": conv_b,
            "workspacePaths": [str(self.root)],
            "transcriptPath": str(transcript_b),
            "modelName": "auto",
            "lastUserInput": "unrelated task",
        }
        self.assertEqual(self.agy_hook.evaluate_pre_invocation(payload_b), {})
        _write_transcript(
            transcript_b,
            [
                {"step_index": 1, "type": "PLANNER_RESPONSE", "model": "gemini-4-neon-high", "input_tokens": 10000, "cache_read_tokens": 0},
                {"step_index": 50, "type": "CHECKPOINT", "input_tokens": 2000, "cache_read_tokens": 510000, "created_at": "2026-12-01T03:10:00Z"},
            ],
        )
        self.assertEqual(self.agy_hook.evaluate_pre_invocation(payload_b), {})

    def test_agy_hook_emergency_fallback_and_fail_open_subprocess(self):
        transcript = Path(self._tmp.name) / "fallback_transcript.jsonl"
        conv_c = "99999999-8888-7777-6666-555555555555"
        slot_c = slot_from_conversation_id(conv_c)

        entries = [{"step_index": 1, "type": "PLANNER_RESPONSE", "model": "claude-opus", "input_tokens": 10000, "cache_read_tokens": 0}]
        _write_transcript(transcript, entries)
        payload = {
            "conversationId": conv_c,
            "workspacePaths": [str(self.root)],
            "transcriptPath": str(transcript),
            "modelName": "claude-opus",
            "lastUserInput": "Fix payment timeout race",
        }
        # Baseline init
        self.assertEqual(self.agy_hook.evaluate_pre_invocation(payload), {})

        # Jump straight to 95% of 180k (~171k): first emits warning, next turn writes quiet auto_fallback.
        entries.append({"step_index": 40, "type": "PLANNER_RESPONSE", "model": "claude-opus", "input_tokens": 5000, "cache_read_tokens": 167000})
        _write_transcript(transcript, entries)
        r_warn = self.agy_hook.evaluate_pre_invocation(payload)
        self.assertIn("injectSteps", r_warn)

        # AI ignored warning; next turn writes auto_fallback silently.
        entries.append({"step_index": 42, "type": "PLANNER_RESPONSE", "model": "claude-opus", "input_tokens": 6000, "cache_read_tokens": 168000})
        _write_transcript(transcript, entries)
        self.assertEqual(self.agy_hook.evaluate_pre_invocation(payload), {})
        fb = load_handoff(self.root, slot=slot_c)
        self.assertTrue(fb["found"])
        self.assertEqual(fb["handoff"]["kind"], "auto_fallback")
        self.assertEqual(fb["handoff"]["conversation_id"], conv_c)
        self.assertEqual(fb["handoff"]["git_snapshot"], {})
        self.assertIn("Fix payment timeout race", fb["handoff"]["goal"])

        # Compaction after auto_fallback ONLY -> MUST NOT inject empty auto_fallback over <CONTEXT_SUMMARY>!
        entries.append({"step_index": 50, "type": "CHECKPOINT", "input_tokens": 3000, "cache_read_tokens": 175000, "created_at": "2026-12-01T05:00:00Z"})
        _write_transcript(transcript, entries)
        self.assertEqual(self.agy_hook.evaluate_pre_invocation(payload), {})

        # Cross-conversation ownership mismatch MUST NEVER be injected into another conversation!
        save_handoff(
            self.root,
            slot=slot_c,
            conversation_id="other-conversation-id-do-not-mix",
            goal="Someone else's task",
        )
        entries.append({"step_index": 60, "type": "CHECKPOINT", "input_tokens": 3000, "cache_read_tokens": 175000, "created_at": "2026-12-01T06:00:00Z"})
        _write_transcript(transcript, entries)
        self.assertEqual(self.agy_hook.evaluate_pre_invocation(payload), {})

        # Missing conversationId MUST fail-closed (never touch shared "default" slot).
        self.assertEqual(
            self.agy_hook.evaluate_pre_invocation({**payload, "conversationId": ""}),
            {},
        )

        # Subprocess fail-open check on malformed stdin + real hook command execution from plugin root.
        plugin_dir = ROOT / "plugins" / "antigravity" / "project-brain"
        t0 = time.perf_counter()
        proc = subprocess.run(
            [sys.executable, "-B", "hooks/agy_compaction_hook.py"],
            cwd=str(plugin_dir),
            input="{not-valid-json",
            capture_output=True,
            text=True,
            timeout=5,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(json.loads(proc.stdout), {})
        self.assertLess(elapsed_ms, 2000.0)

    def test_claude_hook_pre_and_post_compact(self):
        sid = "claude-session-xyz"
        slot = slot_from_conversation_id(sid)
        # PreCompact creates fallback when no manual handoff exists.
        self.assertEqual(
            self.claude_hook.handle_claude_event({"cwd": str(self.root), "session_id": sid}, "pre-compact"),
            "",
        )
        fb = load_handoff(self.root, slot=slot)
        self.assertTrue(fb["found"])
        self.assertEqual(fb["handoff"]["kind"], "auto_fallback")

        # Post-compact prints recovery markdown.
        out = self.claude_hook.handle_claude_event({"cwd": str(self.root), "session_id": sid}, "post-compact")
        self.assertIn("Post-Compaction Recovery", out)

        # Fresh manual handoff is preserved across PreCompact.
        save_handoff(self.root, slot=slot, goal="Manual Claude handoff", include_git=False)
        self.claude_hook.handle_claude_event({"cwd": str(self.root), "session_id": sid}, "pre-compact")
        self.assertEqual(load_handoff(self.root, slot=slot)["handoff"]["kind"], "manual")

    def test_agy_hook_surrogates_and_non_utf8_console_encoding(self):
        transcript = Path(self._tmp.name) / "unicode_transcript.jsonl"
        conv_u = "uuuuuuuu-1111-2222-3333-444444444444"
        slot_u = slot_from_conversation_id(conv_u)
        entries = [{"step_index": 1, "type": "PLANNER_RESPONSE", "model": "claude-opus", "input_tokens": 10000, "cache_read_tokens": 0}]
        _write_transcript(transcript, entries)

        # Unpaired UTF-16 surrogate in lastUserInput must NOT crash or leave 0-byte .tmp files!
        payload = {
            "conversationId": conv_u,
            "workspacePaths": [str(self.root)],
            "transcriptPath": str(transcript),
            "modelName": "claude-opus",
            "lastUserInput": "中文測試\ud83d未配對代理字元",
        }
        self.assertEqual(self.agy_hook.evaluate_pre_invocation(payload), {})

        entries.append({"step_index": 40, "type": "PLANNER_RESPONSE", "model": "claude-opus", "input_tokens": 5000, "cache_read_tokens": 168000})
        _write_transcript(transcript, entries)
        # Turn 1: pre-compaction nudge
        self.assertIn("injectSteps", self.agy_hook.evaluate_pre_invocation(payload))
        # Turn 2: auto_fallback write with unpaired surrogate
        entries.append({"step_index": 42, "type": "PLANNER_RESPONSE", "model": "claude-opus", "input_tokens": 6000, "cache_read_tokens": 170000})
        _write_transcript(transcript, entries)
        self.assertEqual(self.agy_hook.evaluate_pre_invocation(payload), {})

        fb = load_handoff(self.root, slot=slot_u)
        self.assertTrue(fb["found"])
        self.assertEqual(fb["handoff"]["kind"], "auto_fallback")
        # Zero orphaned .tmp files
        hdir = resolve_handoffs_dir(self.root)
        self.assertEqual(list(hdir.glob("*.tmp.*")), [])

        # Subprocess execution with PYTHONUTF8 unset (e.g. Windows cp950) + raw UTF-8 CJK/emoji on stdin/stdout!
        save_handoff(self.root, slot=slot_u, goal="這是一個含 🚀 與简体中文的測試", include_git=False)
        entries.append({"step_index": 50, "type": "CHECKPOINT", "input_tokens": 3000, "cache_read_tokens": 175000, "created_at": "2026-12-01T04:00:00Z"})
        _write_transcript(transcript, entries)
        env = {k: v for k, v in os.environ.items() if k.upper() not in ("PYTHONUTF8", "PYTHONIOENCODING")}
        plugin_dir = ROOT / "plugins" / "antigravity" / "project-brain"
        raw_in = json.dumps(
            {
                "conversationId": conv_u,
                "workspacePaths": [str(self.root)],
                "transcriptPath": str(transcript),
                "modelName": "claude-opus",
                "lastUserInput": "繼續處理🚀简体中文",
            },
            ensure_ascii=False,
        ).encode("utf-8")
        proc = subprocess.run(
            [sys.executable, "-B", "hooks/agy_compaction_hook.py"],
            cwd=str(plugin_dir),
            input=raw_in,
            env=env,
            capture_output=True,
            timeout=5,
        )
        self.assertEqual(proc.returncode, 0)
        parsed_out = json.loads(proc.stdout.decode("utf-8"))
        self.assertIn("injectSteps", parsed_out)
        self.assertIn("🚀", parsed_out["injectSteps"][0]["systemMessage"]["systemMessage"])


if __name__ == "__main__":
    unittest.main()
