"""Tests for staged blob guardrails, custom regex rules, non-ASCII paths, and work claims."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from project_brain.claims import check_scope, claim_scope, release_claim  # noqa: E402
from project_brain.config import add_protected_file, upsert_guard_rule  # noqa: E402
from project_brain.guard import run_guard  # noqa: E402

FAKE_USER_PATH = "C:" + "\\" + "Users" + "\\" + "demo" + "\\" + "workspace"
FAKE_API_KEY = "AIza" + "0123456789abcdefghijklmnopqrs_UVWXYZ"


class GuardAndClaimsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _put(self, rel: str, content: str) -> Path:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    def test_staged_blob_toml_and_cjk_filename_and_git_error(self):
        subprocess.run(["git", "init"], cwd=self.root, capture_output=True, check=True, timeout=15)
        subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=self.root, check=True, timeout=10)
        subprocess.run(["git", "config", "user.name", "Dev"], cwd=self.root, check=True, timeout=10)

        self._put("src/ok.py", "def ok():\n    return True\n")
        subprocess.run(["git", "add", "."], cwd=self.root, check=True, timeout=10)
        subprocess.run(["git", "commit", "-m", "init"], cwd=self.root, capture_output=True, check=True, timeout=15)

        cjk_py = "src/秘密 檔案.py"
        secret_toml = "config/settings.toml"
        p_py = self._put(cjk_py, f'TOKEN = "{FAKE_API_KEY}"\nLOCAL = r"{FAKE_USER_PATH}"\n')
        p_toml = self._put(secret_toml, f'api_key = "{FAKE_API_KEY}"\n')

        subprocess.run(["git", "-c", "core.quotepath=false", "add", "--", cjk_py, secret_toml], cwd=self.root, check=True, timeout=10)
        # Clean working tree should NOT fool staged_only guard
        p_py.write_text("# clean disk copy\n", encoding="utf-8")
        p_toml.write_text('api_key = "placeholder"\n', encoding="utf-8")

        res = run_guard(self.root, staged_only=True)
        self.assertFalse(res["ok"])
        self.assertEqual(res["checked_count"], 2)
        pairs = {(v["path"], v["rule"]) for v in res["violations"]}
        self.assertIn((cjk_py, "credential_pattern"), pairs)
        self.assertIn((cjk_py, "hardcoded_personal_path"), pairs)
        self.assertIn((secret_toml, "credential_pattern"), pairs)

        with tempfile.TemporaryDirectory() as not_git:
            err = run_guard(not_git, staged_only=True)
            self.assertFalse(err["ok"])
            self.assertIn("git_error", {v["rule"] for v in err["violations"]})

    def test_custom_rules_protected_and_forbidden_paths(self):
        upsert_guard_rule(
            self.root,
            rule_id="no-print",
            pattern=r"\bprint\(",
            message="Use logger instead of print()",
            severity="error",
            paths=["src/**"],
            exclude_paths=["src/cli.py"],
        )
        upsert_guard_rule(
            self.root,
            rule_id="todo-warn",
            pattern=r"TODO:",
            message="Track TODO in issue list",
            severity="warning",
        )
        add_protected_file(self.root, paths=["src/core/**"], message="Core engine protected")

        self._put("src/core/app.py", "def run():\n    # TODO: check\n    print('hi')\n")
        self._put("src/cli.py", "def main():\n    print('allowed in cli')\n")
        self._put(".env.prod", "SECRET=1\n")

        res = run_guard(self.root, paths=["src/core/app.py", "src/cli.py", ".env.prod"])
        self.assertFalse(res["ok"])
        v_rules = {(v["path"], v["rule"]) for v in res["violations"]}
        w_rules = {(w["path"], w["rule"]) for w in res["warnings"]}
        self.assertEqual(v_rules, {("src/core/app.py", "no-print"), (".env.prod", "forbidden_path")})
        self.assertIn(("src/core/app.py", "todo-warn"), w_rules)
        self.assertIn(("src/core/app.py", "protected_file"), w_rules)

    def test_claims_lifecycle_and_overlap_prevention(self):
        c1 = claim_scope(self.root, owner="agent-a", paths=["src/auth"])
        self.assertTrue(c1["ok"])
        c2 = claim_scope(self.root, owner="agent-b", paths=["src/auth/login.py"])
        self.assertFalse(c2["ok"])
        self.assertTrue(check_scope(self.root, owner="agent-a", paths=["src/auth/login.py"])["ok"])
        rel = release_claim(self.root, owner="agent-a", claim_id=c1["claim"]["id"])
        self.assertTrue(rel["ok"])
        self.assertTrue(claim_scope(self.root, owner="agent-b", paths=["src/auth/login.py"])["ok"])

    def test_max_file_kb_preexisting_staged_downgrade_and_ignore_globs(self):
        import json

        # Lower max_file_kb to 8 KB in test config for fast deterministic verification
        cfg_path = self.root / ".project-brain.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {"preset": "default"}
        cfg.setdefault("guard", {})["max_file_kb"] = 8
        cfg["guard"]["max_file_kb_ignore"] = ["Data/Ignored/**"]
        cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")

        subprocess.run(["git", "init"], cwd=self.root, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=self.root, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=self.root, check=True, capture_output=True)

        # Commit a pre-existing 10 KB JSON file into HEAD
        base_payload = json.dumps({"items": ["x" * 100 for _ in range(100)]})
        self._put("Data/Locales/en/web_assets.json", base_payload)
        subprocess.run(["git", "add", ".project-brain.json", "Data/Locales/en/web_assets.json"], cwd=self.root, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=self.root, check=True, capture_output=True)

        # 1) Small incremental edit (+200 B) on pre-existing >max_file_kb file -> warning, ok=True!
        self._put("Data/Locales/en/web_assets.json", base_payload + "\n/* small edit */\n")
        subprocess.run(["git", "add", "Data/Locales/en/web_assets.json"], cwd=self.root, check=True, capture_output=True)
        res_small = run_guard(self.root, staged_only=True)
        self.assertTrue(res_small["ok"], res_small)
        self.assertIn("max_file_kb_preexisting", {w["rule"] for w in res_small["warnings"]})

        # 2) Large sudden bloat (+80 KB) on pre-existing large file -> still a blocking violation!
        self._put("Data/Locales/en/web_assets.json", base_payload + ("y" * 80000))
        subprocess.run(["git", "add", "Data/Locales/en/web_assets.json"], cwd=self.root, check=True, capture_output=True)
        res_bloat = run_guard(self.root, staged_only=True)
        self.assertFalse(res_bloat["ok"])
        self.assertIn("max_file_kb", {v["rule"] for v in res_bloat["violations"]})

        # 3) Explicit guard.max_file_kb_ignore allows new >max_file_kb file, while still scanning secrets!
        subprocess.run(["git", "reset", "HEAD", "Data/Locales/en/web_assets.json"], cwd=self.root, check=True, capture_output=True)
        self._put("Data/Ignored/big.json", json.dumps({"pad": "z" * 12000}))
        subprocess.run(["git", "add", "Data/Ignored/big.json"], cwd=self.root, check=True, capture_output=True)
        res_ign = run_guard(self.root, staged_only=True)
        self.assertTrue(res_ign["ok"], res_ign)

        # 4) Brand-new >max_file_kb file NOT in ignore list -> blocking violation!
        self._put("Data/NewBig/new.json", json.dumps({"pad": "w" * 12000}))
        subprocess.run(["git", "add", "Data/NewBig/new.json"], cwd=self.root, check=True, capture_output=True)
        res_new = run_guard(self.root, staged_only=True)
        self.assertFalse(res_new["ok"])
        self.assertIn(("Data/NewBig/new.json", "max_file_kb"), {(v["path"], v["rule"]) for v in res_new["violations"]})


if __name__ == "__main__":
    unittest.main()
