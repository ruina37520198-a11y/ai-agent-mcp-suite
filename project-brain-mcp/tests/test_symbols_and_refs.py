"""Tests for Serena-style symbol overview, body lookup, and caller-qualified reference tracking."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from project_brain import BrainError  # noqa: E402
from project_brain.briefing import (  # noqa: E402
    find_references,
    find_symbol,
    get_edit_brief,
    get_symbols_overview,
    query_issues,
)
from project_brain.indexer import open_readonly_or_refresh  # noqa: E402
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
        self._put(
            "tests/test_engine_patch.py",
            "from unittest.mock import patch\n"
            "from src.engine import Engine\n\n"
            "def test_mock_reset(monkeypatch):\n"
            "    eng = Engine()\n"
            '    with patch.object(eng, "reset", return_value=False):\n'
            '        fn = getattr(eng, "reset")\n'
            '        monkeypatch.setattr(eng, "reboot", lambda: True)\n'
            "        assert fn() is False\n",
        )
        self._put(
            "docs/issues/ISSUES.md",
            "# Issue Tracker\n\n| ID | Summary | Status | Next | Area |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| ISSUE-101 | Engine reset timeout | open | Add timeout | Engine |\n"
            "| ISSUE-102 | Widget paint flicker | open | Fix repaint | Widget |\n",
        )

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

    def test_dynamic_attr_references_and_compact_overview(self):
        refs = find_references(self.root, "Engine.reset", definition_file="src/engine.py")
        dyn = [r for r in refs["references"] if r["ref_kind"] == "dynamic_attr"]
        self.assertTrue(any(r["file_path"] == "tests/test_engine_patch.py" for r in dyn))
        self.assertTrue(all(r["confidence"] == "dynamic" for r in dyn))

        ov_compact = get_symbols_overview(self.root, "src/engine.py", depth=2)
        self.assertNotIn("signature", ov_compact["symbols"][0])
        self.assertNotIn("doc", ov_compact["symbols"][0])

        ov_full = get_symbols_overview(self.root, "src/engine.py", depth=2, include_signature=True)
        self.assertIn("signature", ov_full["symbols"][0])
        self.assertIn("doc", ov_full["symbols"][0])

    def test_batch_find_symbol_multi_keyword_issues_and_brief_symbols(self):
        batch = find_symbol(self.root, name_paths=["Engine.reset", "Widget.render"], include_body=True)
        self.assertEqual(batch["count"], 2)
        self.assertEqual(batch["results"][0]["matches"][0]["qualname"], "Engine.reset")
        self.assertEqual(batch["results"][1]["matches"][0]["qualname"], "Widget.render")

        issues = query_issues(self.root, keywords=["Engine", "Widget"], status="open")
        ids = {i["issue_id"] for i in issues["issues"]}
        self.assertEqual(ids, {"ISSUE-101", "ISSUE-102"})

        brief = get_edit_brief(self.root, ["src/engine.py"], symbols=["Engine.reset"])
        self.assertIn("symbol_details", brief)
        self.assertEqual(len(brief["symbol_details"]), 1)
        sd = brief["symbol_details"][0]
        self.assertEqual(sd["query"], "Engine.reset")
        self.assertIn("def reset(self):", sd["definitions"][0]["body"])
        self.assertTrue(any(r["file_path"] == "tests/test_engine_patch.py" for r in sd["references"]))

        # Verify MCP JSON-RPC end-to-end with new parameters
        r_brief = handle_message(
            self.root,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "brain_edit_brief",
                    "arguments": {"paths": ["src/engine.py"], "symbols": ["Engine.reset"]},
                },
            },
        )
        self.assertFalse(r_brief["result"]["isError"])
        b_json = json.loads(r_brief["result"]["content"][0]["text"])
        self.assertEqual(b_json["symbol_details"][0]["query"], "Engine.reset")

    def test_ttl_readonly_refresh_detects_target_edit(self):
        # First call builds index and primes TTL cache
        res1 = get_symbols_overview(self.root, "src/engine.py", ttl_sec=30.0)
        self.assertNotIn("extra_top", [s["qualname"] for s in res1["symbols"]])

        # Immediately modify target file within TTL window; check_paths must trigger refresh
        p = self.root / "src/engine.py"
        text = p.read_text(encoding="utf-8") + "\ndef extra_top():\n    return 42\n"
        p.write_text(text, encoding="utf-8")
        st = p.stat()
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))

        res2 = get_symbols_overview(self.root, "src/engine.py", ttl_sec=30.0)
        self.assertIn("extra_top", [s["qualname"] for s in res2["symbols"]])

        # Read-only connection opens cleanly on unchanged target within TTL
        _, _, conn = open_readonly_or_refresh(self.root, ttl_sec=30.0, check_paths=["src/engine.py"])
        try:
            cnt = conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
            self.assertGreater(cnt, 0)
        finally:
            conn.close()

    def test_v030_js_commonjs_ts_multiline_go_type_refs_and_locale_skip(self):
        # 1) JS CommonJS property-assigned functions (NodeBB style)
        self._put(
            "web/email.js",
            "const UserEmail = module.exports;\n"
            "UserEmail.sendValidationEmail = async function (uid, options) {\n"
            "  return uid;\n"
            "};\n"
            "exports.helperCheck = (x) => {\n"
            "  return x > 0;\n"
            "};\n",
        )
        # 2) TS multiline method with modifiers and inline object type param (Tutanota style)
        self._put(
            "web/download.ts",
            "export class DesktopDownloadManager {\n"
            "  private readonly _net: DesktopNetworkClient\n"
            "  async downloadNative(\n"
            "    sourceUrl: string,\n"
            "    headers: {\n"
            "      v: string\n"
            "    },\n"
            "  ): Promise<void> {\n"
            "    return this._net.request(sourceUrl)\n"
            "  }\n"
            "}\n",
        )
        # 3) Go struct type references across fields & function params (Flipt style)
        self._put(
            "pkg/config/cache.go",
            "package config\n\n"
            "type CacheConfig struct {\n"
            "    Redis RedisCacheConfig\n"
            "}\n\n"
            "type RedisCacheConfig struct {\n"
            "    Host string\n"
            "}\n",
        )
        self._put(
            "pkg/cache/client.go",
            "package cache\n\n"
            "func NewClient(cfg config.RedisCacheConfig) error {\n"
            "    _ = RedisCacheConfig{}\n"
            "    return nil\n"
            "}\n",
        )
        # 4) Bulk locale JSON should be excluded by default exclude_globs
        self._put("public/language/en-GB/global.json", '{"hello": "world"}\n')
        self._put("locales/zh-TW/messages.json", '{"ok": "好"}\n')

        sym_js = find_symbol(self.root, "UserEmail.sendValidationEmail", include_body=True)
        self.assertEqual(sym_js["count"], 1)
        self.assertIn("return uid", sym_js["matches"][0]["body"])
        sym_exp = find_symbol(self.root, "helperCheck")
        self.assertEqual(sym_exp["count"], 1)

        sym_ts = find_symbol(self.root, "DesktopDownloadManager.downloadNative", include_body=True)
        self.assertEqual(sym_ts["count"], 1)
        self.assertIn("this._net.request", sym_ts["matches"][0]["body"])

        refs_go = find_references(self.root, "RedisCacheConfig", definition_file="pkg/config/cache.go")
        ref_files = {r["file_path"] for r in refs_go["references"]}
        self.assertIn("pkg/config/cache.go", ref_files)
        self.assertIn("pkg/cache/client.go", ref_files)

        _, _, conn = open_readonly_or_refresh(self.root)
        try:
            paths = {r[0] for r in conn.execute("SELECT path FROM files").fetchall()}
        finally:
            conn.close()
        self.assertNotIn("public/language/en-GB/global.json", paths)
        self.assertNotIn("locales/zh-TW/messages.json", paths)

    def test_v040_instanceof_constants_enums_and_batch_queries(self):
        from project_brain.briefing import query_code_graph

        self._put("src/consts.py", "MODULE_INFO = {'a': 1}\n")
        self._put(
            "web/errors.ts",
            "export const UPDATE_SELECTED_SPACE = 'space';\n"
            "export enum SpaceMode { Home = 1 }\n"
            "export class KeyInvalidError extends Error {}\n"
            "export function handleErr(e: unknown) {\n"
            "  if (e instanceof KeyInvalidError) { return true; }\n"
            "  return false;\n"
            "}\n",
        )
        self._put(
            "pkg/auth/errors.go",
            "package auth\n\n"
            "const (\n"
            "\tErrorAuthenticationFail = 40\n"
            ")\n",
        )

        cg = query_code_graph(self.root, queries=["MODULE_INFO", "UPDATE_SELECTED_SPACE", "ErrorAuthenticationFail"])
        self.assertEqual(cg["count"], 3)
        self.assertTrue(any(s["name"] == "MODULE_INFO" for s in cg["results"][0]["symbols"]))
        self.assertTrue(any(s["name"] == "UPDATE_SELECTED_SPACE" for s in cg["results"][1]["symbols"]))
        self.assertTrue(any(s["name"] == "ErrorAuthenticationFail" for s in cg["results"][2]["symbols"]))

        refs_batch = find_references(self.root, name_paths=["KeyInvalidError", "Engine.reset"])
        self.assertEqual(refs_batch["count"], 2)
        key_refs = refs_batch["results"][0]["references"]
        self.assertTrue(any(r["file_path"] == "web/errors.ts" and r["ref_kind"] == "type_ref" for r in key_refs))

    def test_v050_go_vars_ts_interfaces_jsx_and_resolved_imports(self):
        from project_brain.briefing import query_code_graph

        # 1) Go unexported package-level var + CRLF imports + index reference
        self._put(
            "pkg/scan/windows.go",
            'package scan\r\n\r\nimport (\r\n\t"fmt"\r\n)\r\n\r\n'
            'var windowsReleases = map[string]string{"19045": "KB1"}\r\n'
            'func Lookup(k string) string {\r\n\tfmt.Println(k)\r\n\treturn windowsReleases[k]\r\n}\r\n',
        )
        # 2) TS interface + methods, local type, typed export const, multiline React component, JSX refs, resolved JS/TS imports
        self._put(
            "web/types.ts",
            "export interface EntityRestInterface {\n"
            "  load(id: string): Promise<void>;\n"
            "}\n"
            "export const MailDetailsBlobTypeRef: TypeRef<string> = createRef();\n",
        )
        self._put(
            "web/client.ts",
            'import { EntityRestInterface, MailDetailsBlobTypeRef } from "./types.js";\n'
            "type SubSelection = { start: number };\n"
            "export class RestClient implements EntityRestInterface {\n"
            "  load(id: string) { return fetchDetails(MailDetailsBlobTypeRef, id); }\n"
            "}\n"
            "export function ComposerBox(\n"
            "  props: SubSelection\n"
            ") {\n"
            "  const ref = useRef<SubSelection>(props);\n"
            "  return ref;\n"
            "}\n",
        )
        self._put(
            "web/page.tsx",
            'import { ComposerBox } from "./client";\n'
            "export function Page() {\n"
            "  return <ComposerBox start={0} />;\n"
            "}\n",
        )

        cg = query_code_graph(
            self.root,
            queries=["windowsReleases", "EntityRestInterface", "SubSelection", "MailDetailsBlobTypeRef", "ComposerBox"],
        )
        self.assertEqual(cg["count"], 5)
        self.assertTrue(any(s["name"] == "windowsReleases" and s["kind"] == "go_var" for s in cg["results"][0]["symbols"]))
        self.assertTrue(any(s["name"] == "EntityRestInterface" and s["kind"] == "ts_interface" for s in cg["results"][1]["symbols"]))
        self.assertTrue(any(s["qualname"] == "EntityRestInterface.load" for s in cg["results"][1]["symbols"]))
        self.assertTrue(any(s["name"] == "SubSelection" and s["kind"] == "ts_type" for s in cg["results"][2]["symbols"]))
        self.assertTrue(any(s["name"] == "MailDetailsBlobTypeRef" and s["kind"] == "constant" for s in cg["results"][3]["symbols"]))
        self.assertTrue(any(s["name"] == "ComposerBox" and s["kind"] == "js_function" for s in cg["results"][4]["symbols"]))

        # Verify Go var ref, TS value/inherit/type refs, JSX ref, and resolved relative TS import confidence
        r_go = find_references(self.root, "windowsReleases")
        self.assertTrue(any(r["file_path"] == "pkg/scan/windows.go" and r["ref_kind"] == "value_ref" for r in r_go["references"]))

        r_sub = find_references(self.root, "SubSelection")
        self.assertTrue(any(r["ref_kind"] == "type_ref" for r in r_sub["references"]))
        self.assertFalse(any(r["ref_kind"] == "jsx_ref" for r in r_sub["references"]))

        r_jsx = find_references(self.root, "ComposerBox")
        self.assertTrue(any(r["file_path"] == "web/page.tsx" and r["ref_kind"] == "jsx_ref" and r["confidence"] == "high" for r in r_jsx["references"]))

        r_tr = find_references(self.root, "MailDetailsBlobTypeRef")
        self.assertTrue(any(r["file_path"] == "web/client.ts" and r["confidence"] == "high" for r in r_tr["references"]))

        r_if = find_references(self.root, "EntityRestInterface")
        self.assertTrue(any(r["file_path"] == "web/client.ts" and r["ref_kind"] == "inherit" and r["confidence"] == "high" for r in r_if["references"]))

        # Verify resolved JS/TS dependents edge
        dep = query_code_graph(self.root, "web/types.ts", kind="dependents")
        self.assertTrue(any(e["src_file"] == "web/client.ts" for e in dep["edges"]))

    def test_v060_go_receiver_ts_multiline_arrow_enum_and_batch_limit(self):
        from project_brain.briefing import query_code_graph

        # 1) Go receiver method `Store.GetEvaluationRules` + file-local lowercase const ref
        self._put(
            "pkg/cache/store.go",
            'package cache\n\nimport "fmt"\n\n'
            'const evaluationRulesCacheKeyFmt = "s:er:%s:%s"\n\n'
            "type Store struct{}\n\n"
            "func (s *Store) GetEvaluationRules(ns, flag string) string {\n"
            "\treturn fmt.Sprintf(evaluationRulesCacheKeyFmt, ns, flag)\n"
            "}\n",
        )
        # 2) TS/TSX multiline arrow functions, destructured props, comment `// class which ...`, multiline JSX, uppercase enum member
        self._put(
            "web/ui.tsx",
            "// class which must never be parsed as a real JS class\n"
            "export enum UIComponent { FilterContainer = 'filter' }\n"
            "export const startRecording = (\n"
            "  room: string,\n"
            "  client: string,\n"
            "): boolean => {\n"
            "  const x = UIComponent.FilterContainer;\n"
            "  return Boolean(room && client && x);\n"
            "};\n"
            "const RoomView = ({\n"
            "  id,\n"
            "}: { id: string }) => {\n"
            "  return <div>{id}</div>;\n"
            "};\n"
            "export const Shell = () => (\n"
            "  <RoomView\n"
            "    id='1'\n"
            "  />\n"
            ");\n",
        )

        # Go receiver method lookup by Type.Method + local const ref
        s_go = find_symbol(self.root, "Store.GetEvaluationRules", include_body=True)
        self.assertEqual(s_go["count"], 1)
        self.assertEqual(s_go["matches"][0]["kind"], "go_method")
        self.assertIn("evaluationRulesCacheKeyFmt", s_go["matches"][0]["body"])

        r_const = find_references(self.root, "evaluationRulesCacheKeyFmt")
        self.assertTrue(any(r["file_path"] == "pkg/cache/store.go" and r["caller"] == "cache.Store.GetEvaluationRules" for r in r_const["references"]))

        # Multiline TS/TSX arrow functions get full body spans, not 1-line constants
        s_ts = find_symbol(self.root, name_paths=["startRecording", "RoomView"], include_body=True)
        m_start = s_ts["results"][0]["matches"][0]
        m_view = s_ts["results"][1]["matches"][0]
        self.assertEqual(m_start["kind"], "js_function")
        self.assertGreater(m_start["end_lineno"], m_start["lineno"])
        self.assertIn("UIComponent.FilterContainer", m_start["body"])
        self.assertEqual(m_view["kind"], "js_function")
        self.assertGreater(m_view["end_lineno"], m_view["lineno"])

        # Comment `// class which ...` must NOT create bogus class `which`
        cg_bad = query_code_graph(self.root, "which")
        self.assertFalse(any(s["name"] == "which" and s["kind"] == "js_class" for s in cg_bad["symbols"]))

        # Uppercase enum member ref + multiline JSX ref
        r_enum = find_references(self.root, "FilterContainer")
        self.assertTrue(any(r["target_qual"] == "UIComponent.FilterContainer" for r in r_enum["references"]))
        r_jsx = find_references(self.root, "RoomView")
        self.assertTrue(any(r["ref_kind"] == "jsx_ref" for r in r_jsx["references"]))

        # Explicit batch limit > 12 must be honored (not silently clamped to 12)
        many_calls = "\n".join(f"call_{i} = Engine.reset()" for i in range(18))
        self._put("src/many_calls.py", f"from src.engine import Engine\n{many_calls}\n")
        rb = find_references(self.root, name_paths=["Engine.reset", "RoomView"], limit=30, include_snippets=False)
        self.assertGreater(rb["results"][0]["count"], 12)

    def test_v070_compound_code_graph_search_code_reexports_and_arrow_fields(self):
        from project_brain.briefing import query_code_graph, search_code

        # 1) Barrel re-export + 2-hop confidence + alias re-export symbol + class arrow-field + array-body arrow
        self._put(
            "web/field/InputField.tsx",
            "export const InputField = () => {\n"
            "  return '[[error:invalid-data]]';\n"
            "};\n"
            "export default InputField;\n",
        )
        self._put(
            "web/index.ts",
            "export { default as InputFieldTwo } from './field/InputField';\n"
            "export { InputField } from './field/InputField';\n",
        )
        self._put(
            "web/consumer.tsx",
            "import { InputField } from './index';\n"
            "export class VoiceRecorder {\n"
            "  private onAudioProcess = (buf: number) => {\n"
            "    return <InputField />;\n"
            "  };\n"
            "}\n"
            "export const isSupportedImg = (mime: string) => [\n"
            "  'image/heic',\n"
            "  'image/jxl',\n"
            "].includes(mime);\n",
        )

        # Compound 1-shot code_graph with include_body + include_refs
        cg = query_code_graph(self.root, "InputField", include_body=True, include_refs=True)
        self.assertTrue(any(s["name"] == "InputField" and "body" in s for s in cg["symbols"]))
        self.assertIn("references", cg)
        # 2-hop barrel import promotes web/consumer.tsx to high confidence!
        self.assertTrue(
            any(r["file_path"] == "web/consumer.tsx" and r["confidence"] == "high" for r in cg["references"])
        )

        # Named alias re-export symbol + class arrow-field method + array-body arrow full span
        s_batch = find_symbol(
            self.root,
            name_paths=["InputFieldTwo", "VoiceRecorder.onAudioProcess", "isSupportedImg"],
            include_body=True,
        )
        self.assertEqual(s_batch["results"][0]["matches"][0]["kind"], "js_reexport")
        m_arrow = s_batch["results"][1]["matches"][0]
        self.assertEqual(m_arrow["kind"], "js_method")
        self.assertIn("<InputField />", m_arrow["body"])
        m_img = s_batch["results"][2]["matches"][0]
        self.assertEqual(m_img["kind"], "js_function")
        self.assertIn("image/jxl", m_img["body"])

        # Low-RAM symbol-aware literal/regex search_code
        sc = search_code(self.root, "[[error:invalid-data]]")
        self.assertEqual(sc["count"], 1)
        self.assertEqual(sc["matches"][0]["file_path"], "web/field/InputField.tsx")
        self.assertEqual(sc["matches"][0]["caller"], "InputField")

        sc_batch = search_code(self.root, queries=["image/jxl", "invalid-data"], lang="tsx")
        self.assertEqual(sc_batch["count"], 2)
        self.assertEqual(sc_batch["results"][0]["matches"][0]["caller"], "isSupportedImg")

        # Verify MCP JSON-RPC end-to-end for brain_search_code + compound brain_code_graph
        r_sc = handle_message(
            self.root,
            {
                "jsonrpc": "2.0",
                "id": 70,
                "method": "tools/call",
                "params": {"name": "brain_search_code", "arguments": {"query": "image/jxl", "lang": "tsx"}},
            },
        )
        self.assertFalse(r_sc["result"]["isError"])
        sc_json = json.loads(r_sc["result"]["content"][0]["text"])
        self.assertEqual(sc_json["matches"][0]["caller"], "isSupportedImg")

        # Batch > 10 name_paths reports truncated_queries explicitly
        many_q = [f"sym_{i}" for i in range(12)]
        r_trunc = find_references(self.root, name_paths=many_q)
        self.assertEqual(r_trunc.get("truncated_queries"), 2)

        # v0.7.1: explicit batch limit > 20 in search_code is honored across files, scope hint works, and overview sets truncated=True
        for fidx in range(5):
            lines = "\n".join(f"def fn_{fidx}_{i}(): return 'BATCH_HIT_TOKEN_{fidx}_{i}'" for i in range(6))
            self._put(f"src/many_hits_{fidx}.py", lines + "\n")
        many_syms = "\n".join(f"def sym_fn_{i}(): return {i}" for i in range(30))
        self._put("src/many_syms.py", many_syms + "\n")
        sc_big = search_code(self.root, queries=["BATCH_HIT_TOKEN_", "invalid-data"], limit=30)
        self.assertEqual(sc_big["results"][0]["count"], 30)

        r_scope = handle_message(
            self.root,
            {
                "jsonrpc": "2.0",
                "id": 71,
                "method": "tools/call",
                "params": {"name": "brain_search_code", "arguments": {"query": "BATCH_HIT_TOKEN_0_0", "scope": "src"}},
            },
        )
        self.assertFalse(r_scope["result"]["isError"])
        sc_scope_json = json.loads(r_scope["result"]["content"][0]["text"])
        self.assertIn("relative_path", sc_scope_json.get("hint", ""))

        ov_trunc = get_symbols_overview(self.root, "src/many_syms.py", limit=10)
        self.assertEqual(ov_trunc["count"], 10)
        self.assertEqual(ov_trunc["total"], 30)
        self.assertTrue(ov_trunc.get("truncated"))
        ov_full = get_symbols_overview(self.root, "src/many_syms.py", limit=50)
        self.assertFalse(ov_full.get("truncated", False))

    def test_v072_py_const_refs_nested_src_imports_and_shell_scripts(self):
        from project_brain.briefing import query_code_graph, search_code

        # 1) Nested monorepo src/ layout + `from pkg import submod` + Python uppercase constant refs
        self._put(
            "pkg-a/src/mypkg/__init__.py",
            "",
        )
        self._put(
            "pkg-a/src/mypkg/paths.py",
            "OVERRIDE_ENV = 'MY_DATA_DIR'\n"
            "def resolve_dir(env):\n"
            "    return env.get(OVERRIDE_ENV)\n",
        )
        self._put(
            "pkg-a/src/mypkg/legacy.py",
            "from mypkg import paths\n"
            "def migrate(env):\n"
            "    return env.get(paths.OVERRIDE_ENV)\n",
        )
        self._put(
            "pkg-a/tests/test_paths.py",
            "from mypkg.paths import resolve_dir\n"
            "def test_ok():\n"
            "    assert resolve_dir({}) is None\n",
        )
        # 2) PowerShell & Bash scripts indexed for search_code with enclosing function caller
        self._put(
            "Start-App.ps1",
            "function Get-CliStrings {\n"
            "    param($Root)\n"
            "    $dir = $env:MY_DATA_DIR\n"
            "    return $dir\n"
            "}\n",
        )
        self._put(
            "scripts/run.sh",
            "setup_env()\n"
            "{\n"
            "    echo \"$MY_DATA_DIR\"\n"
            "}\n",
        )
        # Uppercase callable should emit a single call ref (not duplicated with const_ref)
        self._put(
            "pkg-a/src/mypkg/factory.py",
            "def MY_FACTORY():\n"
            "    return 1\n"
            "def use_factory():\n"
            "    return MY_FACTORY()\n",
        )

        # Nested src/ imported_by + test_covers now connect in brain_edit_brief!
        brief = get_edit_brief(self.root, ["pkg-a/src/mypkg/paths.py"])
        impact = brief["code_impact"][0]
        self.assertIn("pkg-a/src/mypkg/legacy.py [from_import]", impact["imported_by"])
        self.assertIn("pkg-a/tests/test_paths.py [test_covers]", impact["imported_by"])
        cg_tests = query_code_graph(self.root, "pkg-a/src/mypkg/paths.py", kind="tests")
        self.assertTrue(any(e["src_file"] == "pkg-a/tests/test_paths.py" for e in cg_tests["edges"]))

        # Python uppercase constant refs (both bare and attribute-qualified) with high confidence!
        refs = find_references(self.root, "OVERRIDE_ENV", definition_file="pkg-a/src/mypkg/paths.py")
        ref_pairs = {(r["file_path"], r["caller"], r["confidence"]) for r in refs["references"]}
        self.assertIn(("pkg-a/src/mypkg/paths.py", "resolve_dir", "high"), ref_pairs)
        self.assertIn(("pkg-a/src/mypkg/legacy.py", "migrate", "high"), ref_pairs)

        # PowerShell and Bash (next-line brace) scripts found by search_code with enclosing function callers!
        sc = search_code(self.root, "MY_DATA_DIR")
        hits = {(m["file_path"], m["caller"]) for m in sc["matches"]}
        self.assertIn(("Start-App.ps1", "Get-CliStrings"), hits)
        self.assertIn(("scripts/run.sh", "setup_env"), hits)

        # Uppercase callable emits exactly 1 ref on the call line (no duplicate const_ref)
        f_refs = find_references(self.root, "MY_FACTORY", definition_file="pkg-a/src/mypkg/factory.py")
        self.assertEqual(f_refs["count"], 1)
        self.assertEqual(f_refs["references"][0]["ref_kind"], "call")

    def test_v080_csharp_cross_namespace_refs_and_shader_extensions(self):
        from project_brain.briefing import search_code

        self._put(
            "Assets/Suite/VelvetSkinPresetStore.cs",
            "namespace VelvetSkinSuite.Editor {\n"
            "    public struct StudioLightSettings {\n"
            "        public float Intensity;\n"
            "    }\n"
            "    public static class VelvetSkinPresetStore {\n"
            "        public static StudioLightSettings DefaultLight;\n"
            "        public static void ApplyPreset(StudioLightSettings settings) {\n"
            "        }\n"
            "    }\n"
            "}\n",
        )
        self._put(
            "Assets/Suite/VelvetSkinInspector.cs",
            "using VelvetSkinSuite.Editor;\n"
            "namespace lilToon {\n"
            "    public class VelvetSkinInspector {\n"
            "        private StudioLightSettings _cached;\n"
            "        public void DrawInspector(StudioLightSettings cfg) {\n"
            "            VelvetSkinPresetStore.ApplyPreset(cfg);\n"
            "            _cached = VelvetSkinPresetStore.DefaultLight;\n"
            "        }\n"
            "    }\n"
            "}\n",
        )
        self._put(
            "Assets/Suite/Shaders/VelvetSkin.hlsl",
            "float4 EvalVelvetSkin(float3 n) {\n"
            "    return float4(_VelvetStrength, _SoftContactRadius, 0, 1);\n"
            "}\n",
        )
        self._put(
            "Assets/Suite/Shaders/VelvetBlock.lilblock",
            "_VelvetStrength (\"Velvet Strength\", Range(0, 1)) = 0.5\n",
        )
        self._put(
            "Assets/Suite/Shaders/Custom.myshader",
            "_VelvetStrength = 1.0;\n",
        )

        # Cross-namespace static class & struct type references must be found with high confidence!
        r_store = find_references(self.root, "VelvetSkinPresetStore", definition_file="Assets/Suite/VelvetSkinPresetStore.cs")
        self.assertTrue(
            any(
                r["file_path"] == "Assets/Suite/VelvetSkinInspector.cs"
                and r["caller"] == "lilToon.VelvetSkinInspector.DrawInspector"
                and r["confidence"] == "high"
                for r in r_store["references"]
            ),
            r_store,
        )
        r_struct = find_references(self.root, "StudioLightSettings", definition_file="Assets/Suite/VelvetSkinPresetStore.cs")
        self.assertTrue(
            any(
                r["file_path"] == "Assets/Suite/VelvetSkinInspector.cs"
                and r["confidence"] == "high"
                for r in r_struct["references"]
            ),
            r_struct,
        )
        r_method = find_references(self.root, "ApplyPreset", definition_file="Assets/Suite/VelvetSkinPresetStore.cs")
        self.assertTrue(
            any(
                r["file_path"] == "Assets/Suite/VelvetSkinInspector.cs"
                and r["confidence"] == "high"
                for r in r_method["references"]
            ),
            r_method,
        )

        # Default shader extensions (.hlsl, .lilblock) are indexed and searchable with comma-separated lang filter!
        sc_shader = search_code(self.root, "_VelvetStrength", lang="hlsl,lilblock")
        shader_hits = {(m["file_path"], m["caller"]) for m in sc_shader["matches"]}
        self.assertIn(("Assets/Suite/Shaders/VelvetSkin.hlsl", "EvalVelvetSkin"), shader_hits)
        self.assertIn(("Assets/Suite/Shaders/VelvetBlock.lilblock", "<module>"), shader_hits)

        # Custom index.extra_extensions enables non-default text extensions without overriding defaults
        cfg_path = self.root / ".project-brain.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg.setdefault("index", {})["extra_extensions"] = [".myshader"]
        cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        sc_custom = search_code(self.root, "_VelvetStrength", lang="myshader")
        self.assertEqual([m["file_path"] for m in sc_custom["matches"]], ["Assets/Suite/Shaders/Custom.myshader"])

        # Inline `namespace X { public static class Y {` is indexed as cs_type with nested methods
        self._put(
            "Assets/Suite/InlineNs.cs",
            "namespace InlineNs { public static class InlineStore {\n"
            "    public static void SaveAll() {}\n"
            "}}\n",
        )
        s_inline = find_symbol(self.root, "InlineStore")
        self.assertEqual(s_inline["count"], 1)
        self.assertEqual(s_inline["matches"][0]["qualname"], "InlineNs.InlineStore")
        s_inline_m = find_symbol(self.root, "InlineStore.SaveAll")
        self.assertEqual(s_inline_m["count"], 1)
        self.assertEqual(s_inline_m["matches"][0]["qualname"], "InlineNs.InlineStore.SaveAll")

        # search_code returns >8 hits in a single dense file when limit allows, and sets truncated=True if capped
        many_props = "\n".join(f'private static readonly int Prop{i} = Shader.PropertyToID("_P{i}");' for i in range(25))
        self._put("Assets/Suite/ManyProps.cs", f"public class ManyProps {{\n{many_props}\n}}\n")
        sc_all = search_code(self.root, "Shader.PropertyToID", relative_path="Assets/Suite/ManyProps.cs", limit=50)
        self.assertEqual(sc_all["count"], 25)
        self.assertFalse(sc_all.get("truncated", False))
        sc_cap = search_code(self.root, "Shader.PropertyToID", relative_path="Assets/Suite/ManyProps.cs", limit=10)
        self.assertEqual(sc_cap["count"], 10)
        self.assertTrue(sc_cap.get("truncated", False))


if __name__ == "__main__":
    unittest.main()
