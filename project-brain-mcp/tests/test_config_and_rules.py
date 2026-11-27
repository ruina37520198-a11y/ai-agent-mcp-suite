"""Tests for layered presets, schema, config validation, and CLI rule editors."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from project_brain import BrainError  # noqa: E402
from project_brain.cli import main as cli_main  # noqa: E402
from project_brain.config import (  # noqa: E402
    add_protected_file,
    list_presets,
    load_config,
    upsert_contract,
    upsert_guard_rule,
    validate_config,
)


class ConfigAndRulesTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_schema_and_presets_are_valid_json(self):
        schema_path = ROOT / "schema" / "project-brain.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        self.assertEqual(schema["type"], "object")
        presets = list_presets()
        self.assertEqual(set(presets), {"default", "docs-heavy", "python-web", "unity-csharp"})

    def test_layered_preset_and_local_override(self):
        (self.root / ".project-brain.json").write_text(
            json.dumps({
                "preset": "python-web",
                "guard": {"scan_secrets": True},
            }),
            encoding="utf-8",
        )
        (self.root / ".project-brain.local.json").write_text(
            json.dumps({
                "guard": {"scan_personal_paths": False},
            }),
            encoding="utf-8",
        )
        cfg = load_config(self.root)
        self.assertIn("api-surface", cfg["contracts"])
        self.assertTrue(cfg["guard"]["scan_secrets"])
        self.assertFalse(cfg["guard"]["scan_personal_paths"])

    def test_easy_rule_mutation_helpers_and_validation(self):
        res_c = upsert_contract(
            self.root,
            rule_id="auth",
            paths=["src/auth/**"],
            title="Auth Policy",
            docs=["docs/auth.md"],
            checks=["pytest tests/test_auth.py"],
            notes="Never log session cookies.",
        )
        self.assertTrue(res_c["ok"])

        res_g = upsert_guard_rule(
            self.root,
            rule_id="no-eval",
            pattern=r"\beval\(",
            message="Avoid dynamic eval()",
            severity="error",
            paths=["src/**"],
            exclude_paths=["src/legacy/**"],
        )
        self.assertTrue(res_g["ok"])

        # Updating same rule ID overwrites cleanly rather than duplicating
        upsert_guard_rule(
            self.root,
            rule_id="no-eval",
            pattern=r"\bexec\(",
            message="Avoid dynamic exec()",
            severity="warning",
            paths=["src/**"],
        )

        res_p = add_protected_file(self.root, paths=["migrations/**"], message="Requires DBA signoff", local=True)
        self.assertTrue(res_p["ok"])
        self.assertEqual(res_p["file"], ".project-brain.local.json")

        merged = load_config(self.root)
        self.assertEqual(merged["contracts"]["auth"]["notes"], "Never log session cookies.")
        self.assertEqual(len(merged["guard"]["custom_rules"]), 1)
        self.assertEqual(merged["guard"]["custom_rules"][0]["severity"], "warning")
        self.assertEqual(len(merged["guard"]["protected_files"]), 1)

        with self.assertRaises(BrainError):
            upsert_guard_rule(self.root, rule_id="bad-rx", pattern="[unclosed", message="broken")

        bad_cfg = {"preset": "nonexistent-preset", "guard": {"custom_rules": [{"id": "x", "pattern": "[", "severity": "fatal"}]}}
        errs = validate_config(bad_cfg)
        self.assertGreaterEqual(len(errs), 3)

    def test_cli_config_commands(self):
        rc = cli_main([
            "--root", str(self.root),
            "config", "add-contract",
            "--id", "billing",
            "--paths", "src/billing/**",
            "--notes", "Check idempotency",
        ])
        self.assertEqual(rc, 0)
        rc_val = cli_main(["--root", str(self.root), "config", "validate"])
        self.assertEqual(rc_val, 0)


if __name__ == "__main__":
    unittest.main()
