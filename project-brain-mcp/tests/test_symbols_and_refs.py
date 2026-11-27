"""Tests for Serena-style symbol overview, body lookup, and caller-qualified reference tracking."""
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
from project_brain.briefing import find_references, find_symbol, get_symbols_overview  # noqa: E402
from project_brain.init_wizard import init_project  # noqa: E402
from project_brain.mcp_server import handle_message  # noqa: E402


class SymbolsAndRefsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        init_project(self.root, preset="python-web")
        self._seed_files()

    def _put(self, rel: str, content: str) -> Path:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    def _seed_files(self):
        self._put("src/__init__.py", "")
        self._put(
            "src/engine.py",
            '"""Core state engine."""\n\n'
            "class Engine:\n"
            '    """Runs simulation."""\n\n'
            "    def reset(self):\n"
            "        self.step = 0\n"
            "        return True\n\n"
            "    def reboot(self):\n"
            "        return self.reset()\n\n"
            "def long_helper():\n"
            "    a = 1\n"
            "    b = 2\n"
            "    c = 3\n"
            "    d = 4\n"
            "    return a + b + c + d\n",
        )
        self._put(
            "src/runner.py",
            "from src.engine import Engine\n\n"
            "class SubEngine(Engine):\n"
            "    pass\n\n"
            "def restart_all():\n"
            "    eng = Engine()\n"
            "    return eng.reset()\n",
        )
        self._put(
            "src/other.py",
            "class Cache:\n"
            "    def reset(self):\n"
            "        return None\n\n"
            "def flush():\n"
            "    c = Cache()\n"
            "    return c.reset()\n",
        )
        self._put(
            "unity/PlayerMove.cs",
            "namespace Game\n"
            "{\n"
            "    public class PlayerMove\n"
            "    {\n"
            "        public void Step(float dt)\n"
            "        {\n"
            '            string fake = "} not closing {";\n'
            "            // } comment brace\n"
            "            ApplyPose();\n"
            "        }\n"
            "\n"
            "        public void ApplyPose()\n"
            "        {\n"
            "            int ok = 1;\n"
            "        }\n"
            "    }\n"
            "}\n",
        )
        self._put(
            "web/widget.ts",
            "export class Widget {\n"
            "  render(id: string) {\n"
            "    return this.paint(id);\n"
            "  }\n"
            "  paint(id: string) {\n"
            "    return id;\n"
            "  }\n"
            "}\n",
        )
        self._put(".env", "SECRET_KEY=topsecret\n")

    def test_symbols_overview_and_depth(self):
        ov_d2 = get_symbols_overview(self.root, "src/engine.py", depth=2)
        qns_d2 = [s["qualname"] for s in ov_d2["symbols"]]
        self.assertEqual(qns_d2, ["Engine", "Engine.reset", "Engine.reboot", "long_helper"])

        ov_d1 = get_symbols_overview(self.root, "src/engine.py", depth=1)
        qns_d1 = [s["qualname"] for s in ov_d1["symbols"]]
        self.assertEqual(qns_d1, ["Engine", "long_helper"])

        with self.assertRaises(BrainError):
            get_symbols_overview(self.root, ".env")

    def test_find_symbol_body_and_brace_spans(self):
        # Support both '.' and '/' separators + on-demand body slicing
        res_py = find_symbol(self.root, "Engine/reset", include_body=True)
        self.assertEqual(res_py["count"], 1)
        m = res_py["matches"][0]
        self.assertEqual(m["qualname"], "Engine.reset")
        self.assertIn("def reset(self):", m["body"])
        self.assertIn("return True", m["body"])

        # Body line cap truncation
        trunc_res = find_symbol(self.root, "long_helper", include_body=True, max_body_lines=3)
        self.assertTrue(trunc_res["matches"][0].get("body_truncated"))
        self.assertIn("more lines truncated", trunc_res["matches"][0]["body"])

        # C# Allman braces + braces inside string/comment must still yield exact end_lineno
        res_cs = find_symbol(self.root, "PlayerMove.Step", include_body=True)
        self.assertEqual(res_cs["count"], 1)
        cs_m = res_cs["matches"][0]
        self.assertEqual(cs_m["qualname"], "Game.PlayerMove.Step")
        self.assertEqual(cs_m["lineno"], 5)
        self.assertEqual(cs_m["end_lineno"], 10)
        self.assertIn("ApplyPose();", cs_m["body"])
        self.assertNotIn("public void ApplyPose", cs_m["body"])

        # TS class method extraction & span
        res_ts = find_symbol(self.root, "Widget.render", include_body=True)
        self.assertEqual(res_ts["count"], 1)
        self.assertIn("this.paint(id)", res_ts["matches"][0]["body"])

    def test_find_references_confidence_and_cross_language(self):
        refs_py = find_references(self.root, "Engine.reset", definition_file="src/engine.py")
        high = [r for r in refs_py["references"] if r["confidence"] == "high"]
        high_callers = {(r["file_path"], r["caller"]) for r in high}
        self.assertIn(("src/engine.py", "Engine.reboot"), high_callers)
        self.assertIn(("src/runner.py", "restart_all"), high_callers)
        # Cache.reset call inside src/other.py must not outrank Engine.reset callers
        first = refs_py["references"][0]
        self.assertEqual(first["confidence"], "high")
        if any(r["file_path"] == "src/other.py" for r in refs_py["references"]):
            other_idx = next(i for i, r in enumerate(refs_py["references"]) if r["file_path"] == "src/other.py")
            runner_idx = next(i for i, r in enumerate(refs_py["references"]) if r["file_path"] == "src/runner.py")
            self.assertLess(runner_idx, other_idx)
        self.assertTrue(all("snippet" in r for r in refs_py["references"]))

        # Inheritance reference
        refs_cls = find_references(self.root, "Engine", definition_file="src/engine.py")
        self.assertTrue(any(r["ref_kind"] == "inherit" and r["file_path"] == "src/runner.py" for r in refs_cls["references"]))

        # C# intra-class reference
        refs_cs = find_references(self.root, "ApplyPose", definition_file="unity/PlayerMove.cs")
        self.assertEqual(refs_cs["count"], 1)
        self.assertEqual(refs_cs["references"][0]["caller"], "Game.PlayerMove.Step")

        # TS intra-class this.paint(id) reference
        refs_ts = find_references(self.root, "Widget.paint", definition_file="web/widget.ts")
        self.assertEqual(refs_ts["count"], 1)
        self.assertEqual(refs_ts["references"][0]["caller"], "Widget.render")

    def test_mcp_tools_expose_and_respect_budget(self):
        lst = handle_message(self.root, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        names = {t["name"] for t in lst["result"]["tools"]}
        self.assertTrue({"brain_symbols_overview", "brain_find_symbol", "brain_find_references"}.issubset(names))

        r_sym = handle_message(
            self.root,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "brain_find_symbol",
                    "arguments": {"name_path": "Engine.reset", "include_body": True, "max_response_chars": 260},
                },
            },
        )
        txt = r_sym["result"]["content"][0]["text"]
        self.assertLessEqual(len(txt), 260)
        parsed = json.loads(txt)
        self.assertIn("_truncated", parsed)


if __name__ == "__main__":
    unittest.main()
