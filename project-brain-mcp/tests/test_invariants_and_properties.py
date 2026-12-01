"""Deterministic property-based & invariant tests for project-brain-mcp (stdlib only)."""
from __future__ import annotations

import io
import json
from pathlib import Path
import random
import tempfile
import unittest

from project_brain import BrainError
from project_brain.briefing import (
    find_references,
    find_symbol,
    get_edit_brief,
    get_symbols_overview,
    search_code,
    search_docs,
)
from project_brain.claims import _scopes_overlap, claim_scope
from project_brain.indexer import (
    _parse_csharp,
    _parse_go,
    _parse_python,
    _parse_rust,
    _parse_shell_script,
    _parse_web,
    build_or_update_index,
)
from project_brain.mcp_server import (
    _read_next_message,
    _serialize_with_budget,
    _write_message,
    handle_message,
)


class ProjectBrainInvariantTests(unittest.TestCase):
    def test_property_response_budget_always_valid_json_and_bounded(self) -> None:
        rng = random.Random(20261129)
        budgets = [20, 50, 80, 120, 300, 800, 2000, 5000]
        for trial in range(100):
            budget = rng.choice(budgets)
            kind = trial % 5
            if kind == 0:
                payload = {
                    "results": [
                        {
                            "query": f"q{i}",
                            "body": "中" * rng.randint(80, 400),
                            "matches": [{"snippet": "x" * rng.randint(50, 180)} for _ in range(12)],
                        }
                        for i in range(6)
                    ]
                }
            elif kind == 1:
                payload = {"huge": "A" * rng.randint(1000, 4000), "cjk": "測" * 1000}
            elif kind == 2:
                payload = {f"k_{i}": "v" * rng.randint(20, 120) for i in range(30)}
            elif kind == 3:
                payload = {"matches": [{"file_path": f"a/b_{i}.py", "body": "line\n" * 60} for i in range(20)]}
            else:
                payload = {"nested": {"deep": {"items": [f"item_{i}_" + ("Z" * 70) for i in range(20)]}}}

            out = _serialize_with_budget(payload, budget)
            parsed = json.loads(out)
            self.assertIsInstance(parsed, dict)
            self.assertLessEqual(
                len(out),
                budget,
                f"trial={trial} kind={kind} budget={budget} got len={len(out)}: {out[:120]}",
            )

    def test_property_path_boundary_and_nul_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "repo"
            root.mkdir()
            outside = Path(td) / "outside_secret.py"
            outside.write_text("TOP_SECRET_VALUE = 'do_not_leak'\n", encoding="utf-8")
            (root / "app.py").write_text("def hello():\n    return 1\n", encoding="utf-8")
            build_or_update_index(root)

            hostile_paths = [
                "../outside_secret.py",
                "..\\outside_secret.py",
                str(outside),
                "app.py\x00.txt",
                "src/\x00bad",
                "/",
            ]
            for hp in hostile_paths:
                for fn in (
                    lambda p=hp: get_edit_brief(root, [p]),
                    lambda p=hp: get_symbols_overview(root, p),
                    lambda p=hp: search_code(root, "TOP_SECRET_VALUE", relative_path=p),
                    lambda p=hp: find_symbol(root, "TOP_SECRET_VALUE", relative_path=p),
                    lambda p=hp: find_references(root, "hello", relative_path=p),
                    lambda p=hp: claim_scope(root, owner="A", paths=[p]),
                ):
                    try:
                        res = fn()
                        dumped = json.dumps(res, ensure_ascii=False)
                        self.assertNotIn("do_not_leak", dumped)
                    except BrainError:
                        pass

    def test_property_parsers_never_crash_valid_spans_and_mask_comments(self) -> None:
        snippets = [
            "",
            "\n\n\n",
            "// class FakeLine {}\n/* class FakeBlock {\n*/\nconst s = 'class FakeStr {}';\nexport class RealOne { run() { return 1; } }\n",
            "/* unclosed comment at EOF\nclass FakeUnclosed {\n  method() {}\n}\n",
            "export const arrowArr = (\n  x = '((('\n) => [\n  1,\n  2,\n];\n",
            "func (s *Store[T]) Get(x map[string]interface{}) (int, error) {\n\treturn 1, nil\n}\n",
            "def broken_py(:\n    pass\n",
            "function Get-CliStrings {\n  $x = '# } not end'\n  return $x\n}\n",
            "setup_env()\n{\n  echo \"# } not end\"\n}\n",
            "const tpl = `multiline\nclass FakeTpl {}\n`;\n",
            "`unterminated template literal\nclass FakeTail {}\n",
        ]
        rng = random.Random(99)
        alphabet = ["class ", "def ", "func ", "/*", "*/", "//", "{", "}", "(", ")", "'", '"', "`", "\n", "Fake", "x", "1"]
        for _ in range(30):
            snippets.append("".join(rng.choices(alphabet, k=rng.randint(15, 120))))

        for idx, snip in enumerate(snippets):
            n_lines = max(1, len(snip.splitlines()))
            for lang, runner in (
                ("py", lambda s=snip: _parse_python(Path("."), "f.py", s)[0]),
                ("ts", lambda s=snip: _parse_web("f.ts", s)[0]),
                ("go", lambda s=snip: _parse_go("f.go", s)[0]),
                ("cs", lambda s=snip: _parse_csharp("f.cs", s)[0]),
                ("rs", lambda s=snip: _parse_rust("f.rs", s)[0]),
                ("ps1", lambda s=snip: _parse_shell_script("f.ps1", ".ps1", s)[0]),
                ("sh", lambda s=snip: _parse_shell_script("f.sh", ".sh", s)[0]),
            ):
                syms = runner()
                for sym in syms:
                    ln, end_ln = sym[3], sym[4]
                    self.assertTrue(
                        1 <= ln <= end_ln <= n_lines,
                        f"{lang} idx={idx} invalid span {ln}..{end_ln} (n_lines={n_lines}) sym={sym[:3]}",
                    )
                    if idx < 11 and lang == "ts":
                        self.assertFalse(
                            str(sym[0]).startswith("Fake"),
                            f"TS parser leaked fake symbol {sym[:5]} from comment/string snippet {idx}",
                        )

    def test_property_claims_glob_and_path_overlap_symmetry(self) -> None:
        samples = [
            "src/auth/**",
            "src/auth/*.py",
            "src/auth/login.py",
            "src/auth/sub/token.py",
            "src/billing/**",
            "src/billing/invoice.py",
            "src/auth",
            "docs/**",
        ]
        # Symmetry invariant: overlap(a, b) == overlap(b, a) for all pairs
        for a in samples:
            for b in samples:
                self.assertEqual(
                    _scopes_overlap(a, b),
                    _scopes_overlap(b, a),
                    f"asymmetric overlap between {a!r} and {b!r}",
                )
        # Key semantic invariants
        self.assertTrue(_scopes_overlap("src/auth/**", "src/auth/login.py"))
        self.assertTrue(_scopes_overlap("src/auth/**", "src/auth/sub/token.py"))
        self.assertTrue(_scopes_overlap("src/auth/*.py", "src/auth/login.py"))
        self.assertFalse(_scopes_overlap("src/auth/*.py", "src/auth/sub/token.py"))
        self.assertFalse(_scopes_overlap("src/auth/**", "src/billing/invoice.py"))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertTrue(claim_scope(root, owner="AgentA", paths=["src/auth/**"])["ok"])
            r2 = claim_scope(root, owner="AgentB", paths=["src/auth/login.py"])
            self.assertFalse(r2["ok"])
            self.assertTrue(r2["conflicts"])

    def test_property_cyclic_reexports_hostile_fts_and_extreme_limits(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.ts").write_text("export { Foo } from './b';\nexport const Real = 1;\n", encoding="utf-8")
            (root / "b.ts").write_text("export { Foo } from './a';\n", encoding="utf-8")
            (root / "deep.py").write_text("from ......outside import nope\nfrom . import missing\n", encoding="utf-8")
            (root / "README.md").write_text("# Title\nSome active docs.\n", encoding="utf-8")
            build_or_update_index(root)

            # Cyclic re-exports never loop infinitely
            refs = find_references(root, "Foo")
            self.assertIsInstance(refs, dict)

            # Hostile FTS5 punctuation queries never crash (empty query raises BrainError cleanly)
            for q in ['"" OR () *** ::: ---', "NOT AND NEAR/5", "???***"]:
                res = search_docs(root, q, scope="active")
                self.assertIsInstance(res, dict)
            with self.assertRaises(BrainError):
                search_docs(root, "   ", scope="active")

            # Extreme/negative MCP limits never crash server and always return valid JSON or clean isError
            for idx, (tname, targs) in enumerate(
                [
                    ("brain_search_code", {"query": "[unclosed", "regex": True}),
                    ("brain_search_code", {"query": "Real", "limit": -5}),
                    ("brain_symbols_overview", {"path": "a.ts", "limit": 0}),
                    ("brain_code_graph", {"query": "Real", "limit": -2, "max_response_chars": 25}),
                    ("brain_find_symbol", {"name_path": "Real", "limit": -1}),
                    ("brain_find_references", {"name_path": "Real", "limit": 0}),
                ]
            ):
                resp = handle_message(
                    root,
                    {"jsonrpc": "2.0", "id": idx, "method": "tools/call", "params": {"name": tname, "arguments": targs}},
                )
                txt = resp["result"]["content"][0]["text"]
                if not resp["result"]["isError"]:
                    json.loads(txt)

    def test_property_mcp_utf8_multibyte_framing_roundtrip(self) -> None:
        rng = random.Random(777)
        glyphs = list("abcXYZ0123繁體中文日本語🚀🔥✅\n\t\"\\")
        for i in range(30):
            text = "".join(rng.choices(glyphs, k=rng.randint(10, 120)))
            msg = {"jsonrpc": "2.0", "id": i, "method": "ping", "params": {"text": text}}
            for mode in ("lsp", "ndjson"):
                buf = io.BytesIO()
                _write_message(buf, msg, mode)
                raw = buf.getvalue()
                if mode == "lsp":
                    hdr, body = raw.split(b"\r\n\r\n", 1)
                    cl = int(hdr.decode("ascii").split(":", 1)[1].strip())
                    self.assertEqual(cl, len(body))
                got_msg, got_mode = _read_next_message(io.BytesIO(raw))
                self.assertEqual(got_mode, mode)
                self.assertEqual(got_msg, msg)

    def test_unicode_casefold_search_and_secondary_index_recovery(self) -> None:
        import sqlite3
        from project_brain.briefing import search_code
        from project_brain.indexer import build_or_update_index

        expected_indexes = {
            "idx_symbols_name",
            "idx_symbols_file",
            "idx_edges_src",
            "idx_edges_dst",
            "idx_doc_sec_file",
            "idx_symrefs_target",
            "idx_symrefs_file",
        }

        def _get_indexes(db: Path) -> set[str]:
            conn = sqlite3.connect(str(db))
            try:
                return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
            finally:
                conn.close()

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / ".project-brain.json").write_text('{"preset":"default"}\n', encoding="utf-8")
            (root / "addr.py").write_text("STREET = 'Straße'\nASCII_KEY = 'hello_world'\n", encoding="utf-8")
            db = root / ".project-brain" / "brain.db"

            # Fresh build creates all 7 secondary indexes
            build_or_update_index(root, db_path=db, force=False)
            self.assertTrue(expected_indexes.issubset(_get_indexes(db)))

            # Unicode casefold: STRASSE must match Straße when case_sensitive=False, not when True
            ci_hits = search_code(root, "STRASSE", case_sensitive=False, db_path=db)
            self.assertEqual(ci_hits["count"], 1)
            cs_hits = search_code(root, "STRASSE", case_sensitive=True, db_path=db)
            self.assertEqual(cs_hits["count"], 0)

            # Forced rebuild preserves all 7 secondary indexes
            build_or_update_index(root, db_path=db, force=True)
            self.assertTrue(expected_indexes.issubset(_get_indexes(db)))

            # Simulate interrupted fresh build (drop secondary indexes), then incremental update must recover them
            conn = sqlite3.connect(str(db))
            for idx_name in expected_indexes:
                conn.execute(f"DROP INDEX IF EXISTS {idx_name}")
            conn.commit()
            conn.close()
            self.assertFalse(expected_indexes.issubset(_get_indexes(db)))

            build_or_update_index(root, db_path=db, force=False)
            self.assertTrue(expected_indexes.issubset(_get_indexes(db)))


if __name__ == "__main__":
    unittest.main()
