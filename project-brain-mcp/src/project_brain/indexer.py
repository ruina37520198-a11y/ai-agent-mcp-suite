"""Zero-dependency incremental cross-language Code Graph, FTS5 knowledge base, and Issue parser."""
from __future__ import annotations

import ast
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import threading
import time
from typing import Any

from project_brain import INDEX_SCHEMA_VERSION
from project_brain.config import (
    config_fingerprint,
    load_config,
    match_any_glob,
    resolve_db_path,
    resolve_root,
)

# Multi-language symbol & dependency regex extractors
PY_ROUTE_RE = re.compile(r"(/(?:api|v\d+|vt)/[A-Za-z0-9_./{}-]+)")

JS_FUNC_RE = re.compile(r"(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\(([^)]*)\)")
JS_CONST_FN_RE = re.compile(
    r"(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s+)?(?:function(?:\s+[A-Za-z_$][A-Za-z0-9_$]*)?\s*\(([^)]*)\)|\(([^)]*)\)\s*=>)"
)
JS_PROP_FN_RE = re.compile(
    r"^\s*([A-Za-z_$][A-Za-z0-9_$.]*)\.([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s+)?(?:function(?:\s+[A-Za-z_$][A-Za-z0-9_$]*)?\s*\(([^)]*)\)|\(([^)]*)\)\s*=>)"
)
JS_CLASS_RE = re.compile(r"(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][A-Za-z0-9_$]*)")
JS_ENUM_RE = re.compile(r"(?:export\s+)?(?:const\s+)?enum\s+([A-Za-z_$][A-Za-z0-9_$]*)")
JS_CONST_VAL_RE = re.compile(r"^\s*(?:export\s+)?const\s+([A-Z][A-Z0-9_]{2,})\s*=")
PY_CONST_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,}$")
GO_CONST_DECL_RE = re.compile(r"^[ \t]*(?:const|var)\s+([A-Z][A-Za-z0-9_]{2,})\b", re.MULTILINE)
GO_BLOCK_CONST_RE = re.compile(r"^\t([A-Z][A-Za-z0-9_]{2,})\s*(?:=|[A-Za-z_])", re.MULTILINE)
JS_IMPORT_RE = re.compile(r"""(?:import\s+.*?\s+from\s+|require\s*\(\s*)['"]([^'"]+)['"]""")
JS_API_CALL_RE = re.compile(r"""(?:fetch|axios\.[a-z]+|EventSource|WebSocket)\s*\(\s*[`'"]([^`'"]*?/(?:api|v\d+|vt)/[^`'"$?]+)""")
JS_API_LIT_RE = re.compile(r"""[`'"](/(?:api|v\d+|vt)/[A-Za-z0-9_./${}-]+)[`'"]""")
I18N_KEY_RE = re.compile(r"""(?:data-i18n\s*=\s*["']|\bt\s*\(\s*["'])([A-Za-z0-9_.-]+)["']""")

CS_NS_RE = re.compile(r"^[ \t]*namespace\s+([A-Za-z_][A-Za-z0-9_.]*)", re.MULTILINE)
CS_USING_RE = re.compile(r"^[ \t]*using\s+([A-Za-z_][A-Za-z0-9_.]*)\s*;", re.MULTILINE)
CS_TYPE_RE = re.compile(r"^[ \t]*(?:public|internal|private|protected)?[ \t]*(?:static|abstract|sealed|partial)?[ \t]*(?:class|struct|interface|enum|record)\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE)
CS_METHOD_RE = re.compile(r"^[ \t]*(?:public|protected|internal)[ \t]+(?:static[ \t]+|async[ \t]+|virtual[ \t]+|override[ \t]+)*(?:[A-Za-z0-9_<>,\[\]?]+)[ \t]+([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)", re.MULTILINE)

GO_PKG_RE = re.compile(r"^[ \t]*package\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE)
GO_TYPE_RE = re.compile(r"^[ \t]*type\s+([A-Za-z_][A-Za-z0-9_]*)[ \t]+(?:struct|interface)", re.MULTILINE)
GO_FUNC_RE = re.compile(r"^[ \t]*func[ \t]+(?:\([^)]+\)[ \t]+)?([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)", re.MULTILINE)
GO_IMPORT_RE = re.compile(r"""^[ \t]*(?:[A-Za-z_][A-Za-z0-9_]*[ \t]+)?"([^"]+)"[ \t]*$""", re.MULTILINE)

RS_MOD_RE = re.compile(r"^[ \t]*(?:pub[ \t]+)?mod\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE)
RS_TYPE_RE = re.compile(r"^[ \t]*(?:pub[ \t]+)?(?:struct|enum|trait)\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE)
RS_FN_RE = re.compile(r"^[ \t]*(?:pub(?:\([^)]*\))?[ \t]+)?(?:async[ \t]+)?fn\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)", re.MULTILINE)
RS_USE_RE = re.compile(r"^[ \t]*(?:pub[ \t]+)?use\s+([^;]+);", re.MULTILINE)

TOML_KEY_RE = re.compile(r"^([A-Za-z0-9_.-]+)\s*=")
TOML_SECTION_RE = re.compile(r"^\[+([^\]]+)\]+")
YAML_KEY_RE = re.compile(r"^([A-Za-z0-9_.-]+)\s*:")

_REF_SKIP_NAMES = frozenset({
    "len", "str", "int", "float", "bool", "dict", "list", "set", "tuple", "bytes",
    "range", "enumerate", "zip", "isinstance", "issubclass", "getattr", "setattr",
    "hasattr", "delattr", "print", "super", "min", "max", "sum", "any", "all",
    "sorted", "reversed", "open", "type", "object", "repr", "id", "hash", "callable",
    "iter", "next", "abs", "round", "pow", "divmod", "format", "abs", "map", "filter",
    "append", "extend", "insert", "pop", "remove", "clear", "copy", "get", "items",
    "keys", "values", "update", "setdefault", "strip", "lstrip", "rstrip", "split",
    "rsplit", "splitlines", "join", "replace", "lower", "upper", "casefold",
    "startswith", "endswith", "find", "rfind", "index", "count", "encode", "decode",
    "add", "discard", "union", "intersection", "read", "write", "close", "flush",
    "if", "for", "foreach", "while", "switch", "catch", "using", "return", "throw",
    "typeof", "sizeof", "nameof", "lock", "await", "async", "function", "class",
    "match", "new", "var", "let", "const", "def", "fn", "func", "constructor",
    "push", "shift", "unshift", "slice", "splice", "map", "filter", "reduce",
    "forEach", "includes", "indexOf", "trim", "toString", "valueOf", "log",
})


class _GitIgnoreRule:
    __slots__ = ("negated", "dir_only", "anchored", "regex")

    def __init__(self, raw_line: str) -> None:
        line = raw_line.rstrip("\r\n")
        self.negated = line.startswith("!")
        if self.negated:
            line = line[1:]
        self.dir_only = line.endswith("/")
        if self.dir_only:
            line = line[:-1]
        self.anchored = line.startswith("/") or ("/" in line)
        line = line.lstrip("/")
        if self.anchored:
            pat = self._glob_to_re(line)
            self.regex = re.compile(f"^{pat}(?:/.*)?$", re.IGNORECASE)
        else:
            pat = self._glob_to_re(line)
            self.regex = re.compile(f"(?:^|.*/){pat}(?:/.*)?$", re.IGNORECASE)

    @staticmethod
    def _glob_to_re(expr: str) -> str:
        out: list[str] = []
        i = 0
        n = len(expr)
        while i < n:
            if expr[i : i + 2] == "**":
                out.append(".*")
                i += 2
                if i < n and expr[i] == "/":
                    i += 1
            elif expr[i] == "*":
                out.append("[^/]*")
                i += 1
            elif expr[i] == "?":
                out.append("[^/]")
                i += 1
            else:
                out.append(re.escape(expr[i]))
                i += 1
        return "".join(out)


def _load_gitignore_rules(root_p: Path) -> list[_GitIgnoreRule]:
    rules: list[_GitIgnoreRule] = []
    for candidate in (root_p / ".gitignore", root_p / ".git/info/exclude"):
        if not candidate.is_file():
            continue
        try:
            text = candidate.read_text(encoding="utf-8-sig", errors="ignore")
        except OSError:
            continue
        for raw in text.splitlines():
            s = raw.strip()
            if not s or s.startswith("#"):
                continue
            try:
                rules.append(_GitIgnoreRule(s))
            except re.error:
                continue
    return rules


def _is_gitignored(rel_posix: str, is_dir: bool, rules: list[_GitIgnoreRule]) -> bool:
    ignored = False
    clean = rel_posix.replace("\\", "/").strip("/")
    for r in rules:
        if r.dir_only and not is_dir:
            # Directory rule also matches descendants below that folder
            pass
        if r.regex.match(clean):
            ignored = not r.negated
    return ignored


def classify_tier(rel_posix: str, cfg: dict[str, Any]) -> str:
    clean = rel_posix.replace("\\", "/").strip("/")
    docs_cfg = cfg.get("docs", {})
    if match_any_glob(clean, docs_cfg.get("constitution", [])):
        return "constitution"
    if match_any_glob(clean, docs_cfg.get("skill_globs", [])):
        return "skill"
    if match_any_glob(clean, docs_cfg.get("issue_globs", [])):
        return "issue_tracker"
    if match_any_glob(clean, docs_cfg.get("history_globs", [])):
        return "history"
    if match_any_glob(clean, docs_cfg.get("planning_globs", [])):
        return "planning"
    if match_any_glob(clean, docs_cfg.get("debug_globs", [])):
        return "debug_log"
    if match_any_glob(clean, docs_cfg.get("active_globs", [])):
        return "active_contract"
    if PurePosixPath(clean).name.casefold() == "readme.md":
        return "module_readme"
    if clean.casefold().endswith(".md"):
        return "unclassified_doc"
    return "code"


def _iter_repo_files(root_p: Path, cfg: dict[str, Any]) -> list[tuple[str, Path]]:
    idx_cfg = cfg.get("index", {})
    docs_cfg = cfg.get("docs", {})
    exclude_dirs = {str(d).casefold() for d in idx_cfg.get("exclude_dirs", [])}
    exclude_globs = [str(g) for g in idx_cfg.get("exclude_globs", []) if str(g).strip()]
    include_roots = {str(r).replace("\\", "/").strip("/").casefold() for r in idx_cfg.get("include_roots", []) if str(r).strip()}
    indexed_exts = {str(e).casefold() for e in idx_cfg.get("extensions", [])}
    max_bytes = int(idx_cfg.get("max_file_kb", 512)) * 1024
    respect_gi = bool(idx_cfg.get("respect_gitignore", True))
    gi_rules = _load_gitignore_rules(root_p) if respect_gi else []

    trusted_dot_roots = {str(d).casefold() for d in docs_cfg.get("trusted_dot_roots", [])}
    trusted_subpaths = {str(p).replace("\\", "/").strip("/").casefold() for p in docs_cfg.get("trusted_dot_subpaths", [])}

    def _is_trusted_nested_dot_dir(cand_cf: str) -> bool:
        return any(cand_cf == sp or cand_cf.startswith(sp + "/") or sp.startswith(cand_cf + "/") for sp in trusted_subpaths)

    found: list[tuple[str, Path]] = []

    def _walk_dir(dp: Path, rel_dir: str) -> None:
        try:
            entries = sorted(os.scandir(dp), key=lambda e: e.name)
        except OSError:
            return
        subdirs: list[tuple[Path, str]] = []
        for entry in entries:
            name = entry.name
            try:
                if entry.is_symlink():
                    continue
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                d_cf = name.casefold()
                if d_cf in exclude_dirs:
                    continue
                cand = name if rel_dir == "." else f"{rel_dir}/{name}"
                cand_cf = cand.casefold()
                if name.startswith("."):
                    if rel_dir == ".":
                        if d_cf not in trusted_dot_roots:
                            continue
                    elif not _is_trusted_nested_dot_dir(cand_cf):
                        continue
                elif rel_dir == "." and include_roots and d_cf not in include_roots:
                    continue
                if exclude_globs and match_any_glob(cand, exclude_globs):
                    continue
                if gi_rules and not name.startswith(".") and _is_gitignored(cand, True, gi_rules):
                    continue
                subdirs.append((dp / name, cand))
            else:
                # Filter by extension and exclude_globs BEFORE stat() syscalls
                dot_idx = name.rfind(".")
                ext = name[dot_idx:].casefold() if dot_idx != -1 else ""
                if indexed_exts and ext not in indexed_exts:
                    continue
                rel = name if rel_dir == "." else f"{rel_dir}/{name}"
                if exclude_globs and match_any_glob(rel, exclude_globs):
                    continue
                if gi_rules and not rel.startswith(".") and _is_gitignored(rel, False, gi_rules):
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if st.st_size > max_bytes:
                    continue
                found.append((rel, dp / name))
        for sub_dp, sub_rel in subdirs:
            _walk_dir(sub_dp, sub_rel)

    _walk_dir(root_p, ".")
    return found


def _init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=NORMAL;
        CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS files (
            path TEXT PRIMARY KEY,
            lang TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            mtime_ns INTEGER NOT NULL,
            sha256 TEXT NOT NULL,
            tier TEXT NOT NULL,
            title TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS symbols (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_path TEXT NOT NULL,
            name TEXT NOT NULL,
            qualname TEXT NOT NULL,
            kind TEXT NOT NULL,
            lineno INTEGER NOT NULL,
            end_lineno INTEGER NOT NULL,
            signature TEXT NOT NULL,
            doc_summary TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_symbols_name ON symbols(name);
        CREATE INDEX IF NOT EXISTS idx_symbols_file ON symbols(file_path);
        CREATE TABLE IF NOT EXISTS edges (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            src_file TEXT NOT NULL,
            dst_target TEXT NOT NULL,
            kind TEXT NOT NULL,
            lineno INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src_file);
        CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst_target);
        CREATE TABLE IF NOT EXISTS doc_sections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_path TEXT NOT NULL,
            tier TEXT NOT NULL,
            heading TEXT NOT NULL,
            lineno INTEGER NOT NULL,
            body TEXT NOT NULL,
            sha256 TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_doc_sec_file ON doc_sections(file_path);
        CREATE TABLE IF NOT EXISTS symbol_refs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            src_file TEXT NOT NULL,
            caller_qualname TEXT NOT NULL,
            target_name TEXT NOT NULL,
            target_qual TEXT NOT NULL,
            ref_kind TEXT NOT NULL,
            lineno INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_symrefs_target ON symbol_refs(target_name);
        CREATE INDEX IF NOT EXISTS idx_symrefs_file ON symbol_refs(src_file);
        CREATE TABLE IF NOT EXISTS issues (
            issue_id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            status TEXT NOT NULL,
            category TEXT NOT NULL,
            next_step TEXT NOT NULL,
            body TEXT NOT NULL,
            source_file TEXT NOT NULL,
            lineno INTEGER NOT NULL
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(
            path, tier, heading, body, tokenize='trigram'
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS docs_tok_fts USING fts5(
            path, tier, heading, body, tokenize='unicode61'
        );
        """
    )


def _resolve_py_module_to_rel(root: Path, mod: str) -> str | None:
    if not mod:
        return None
    parts = mod.split(".")
    cand_py = root.joinpath(*parts).with_suffix(".py")
    if cand_py.is_file():
        return cand_py.relative_to(root).as_posix()
    cand_init = root.joinpath(*parts, "__init__.py")
    if cand_init.is_file():
        return cand_init.relative_to(root).as_posix()
    return None


_BRACE_NEW_RE = re.compile(r"\bnew\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?:\(|<|\[|\{)")
_BRACE_ATTR_CALL_RE = re.compile(r"([A-Za-z_$][A-Za-z0-9_$]*)\s*\.\s*([A-Za-z_$][A-Za-z0-9_$]*)\s*\(")
_BRACE_BARE_CALL_RE = re.compile(r"(?:^|[^.\w$])([A-Za-z_$][A-Za-z0-9_$]*)\s*\(")
_BRACE_QUAL_TYPE_RE = re.compile(r"\b([a-z_][A-Za-z0-9_]*)\s*\.\s*([A-Z][A-Za-z0-9_]{2,})\b(?!\s*\()")
_GO_STRUCT_LIT_RE = re.compile(r"(?:^|[^.\w$])([A-Z][A-Za-z0-9_]{2,})\s*\{")
_GO_FIELD_TYPE_RE = re.compile(r"^\s*[A-Za-z_][A-Za-z0-9_]*\s+\*?(?:\[\])?(?:([a-z_][A-Za-z0-9_]*)\.)?([A-Z][A-Za-z0-9_]{2,})\b")
_TS_TYPE_ANNOT_RE = re.compile(r":\s*(?:readonly\s+)?(?:[A-Za-z_$][A-Za-z0-9_$]*\.)?([A-Z][A-Za-z0-9_]{2,})\b")
_TYPE_REF_SKIP = frozenset({
    "String", "Number", "Boolean", "Object", "Array", "Promise", "Error", "Record",
    "Partial", "Required", "Readonly", "Pick", "Omit", "Map", "Set", "Date", "RegExp",
    "Uint8Array", "Buffer", "Function", "Symbol", "Void", "Any", "Never", "Unknown",
    "Context", "Duration", "Time", "Reader", "Writer", "Closer", "Testing",
    "True", "False", "None", "Null",
})
_JS_METHOD_START_RE = re.compile(
    r"^\s*(?:(?:public|private|protected|static|async|override|readonly|get|set)\s+)*([A-Za-z_$][A-Za-z0-9_$]*)\s*(?:<[^>{}]*>)?\s*\("
)


def _match_ts_method_header(
    lines: list[str],
    masked: list[str],
    start_ln: int,
    max_ln: int,
) -> tuple[str, str, int] | None:
    """Match a JS/TS class method header (including multiline params and TS modifiers) and return (name, params, body_open_ln)."""
    raw = lines[start_ln - 1]
    m = _JS_METHOD_START_RE.match(raw)
    if not m:
        return None
    name = m.group(1)
    if name in _REF_SKIP_NAMES:
        return None
    # Scan balanced '(' ... ')' across up to 15 lines in masked text, then locate body '{'
    paren_depth = 0
    started = False
    end_paren_ln = start_ln
    end_paren_col = 0
    limit_ln = min(max_ln, start_ln + 15)
    for cur in range(start_ln, limit_ln + 1):
        ml = masked[cur - 1]
        col_start = m.end() - 1 if cur == start_ln else 0
        for col in range(col_start, len(ml)):
            ch = ml[col]
            if ch == "(":
                paren_depth += 1
                started = True
            elif ch == ")":
                if started:
                    paren_depth -= 1
                    if paren_depth == 0:
                        end_paren_ln = cur
                        end_paren_col = col + 1
                        break
        if started and paren_depth == 0:
            break
    if not started or paren_depth != 0:
        return None
    # After closing ')', look for method body '{' on same or next 2 lines (before any ';')
    for cur in range(end_paren_ln, min(max_ln, end_paren_ln + 3) + 1):
        tail = masked[cur - 1][end_paren_col if cur == end_paren_ln else 0 :]
        brace_pos = tail.find("{")
        semi_pos = tail.find(";")
        if semi_pos != -1 and (brace_pos == -1 or semi_pos < brace_pos):
            return None
        if brace_pos != -1:
            # Build compact param summary from raw lines
            raw_sig = " ".join(l.strip() for l in lines[start_ln - 1 : end_paren_ln])
            p_start = raw_sig.find("(")
            p_end = raw_sig.rfind(")")
            params = raw_sig[p_start + 1 : p_end].strip()[:80] if p_start != -1 and p_end > p_start else ""
            return name, params, cur
    return None


_BRACE_INSTANCEOF_RE = re.compile(r"\binstanceof\s+([A-Z][A-Za-z0-9_]{2,})\b")
_HAS_UPPER_RE = re.compile(r"[A-Z]")
_BRACE_MASK_RE = re.compile(
    r"//[^\n]*|/\*[\s\S]*?\*/|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`"
)
_NON_NL_RE = re.compile(r"[^\n]")


def _mask_match(m: re.Match[str]) -> str:
    s = m.group(0)
    if "\n" in s:
        return _NON_NL_RE.sub(" ", s)
    return " " * len(s)


def _strip_brace_comments_and_strings(lines: list[str]) -> list[str]:
    """Mask // comments, /* ... */ blocks, and string literals in C-speed regex keeping 1:1 lines."""
    if not lines:
        return []
    return _BRACE_MASK_RE.sub(_mask_match, "\n".join(lines)).split("\n")


def _find_brace_end_line(masked_lines: list[str], start_lineno: int) -> int:
    """Find the closing '}' line (1-based) for a block declaration starting at start_lineno."""
    idx = max(0, start_lineno - 1)
    n = len(masked_lines)
    depth = 0
    started = False
    header_limit = min(n, idx + 8)
    for cur in range(idx, n):
        line = masked_lines[cur]
        for ch in line:
            if ch == "{":
                depth += 1
                started = True
            elif ch == "}":
                if started:
                    depth -= 1
                    if depth <= 0:
                        return cur + 1
            elif ch == ";" and not started:
                return start_lineno
        if not started and cur + 1 >= header_limit:
            return start_lineno
    return start_lineno


def _extract_brace_lang_refs(
    masked_lines: list[str],
    symbols: list[tuple],
    *,
    class_kinds: tuple[str, ...],
    method_kinds: tuple[str, ...],
    extract_type_refs: bool = False,
) -> list[tuple]:
    """Extract caller-qualified call/instantiation/type references from masked C#/JS/TS/Go/Rust lines."""
    classes = [(s[0], s[1], s[3], s[4]) for s in symbols if s[2] in class_kinds]
    class_methods: dict[str, set[str]] = {}
    for s in symbols:
        if s[2] in method_kinds and "." in s[1]:
            owner = s[1].rsplit(".", 1)[0]
            class_methods.setdefault(owner, set()).add(s[0])

    # Sort symbols narrowest span first so innermost declaration encloses a line
    span_syms = sorted(
        [(s[0], s[1], s[2], s[3], s[4]) for s in symbols],
        key=lambda x: (max(0, x[4] - x[3]), -x[3]),
    )
    decl_names_by_line: dict[int, set[str]] = {}
    for s in symbols:
        decl_names_by_line.setdefault(s[3], set()).add(s[0])

    def _enclosing(ln: int) -> tuple[str, str]:
        caller = "<module>"
        for _, qn, _, s_ln, e_ln in span_syms:
            if s_ln <= ln <= e_ln:
                caller = qn
                break
        owner_cls = ""
        for c_name, c_qn, c_s, c_e in classes:
            if c_s <= ln <= c_e:
                owner_cls = c_qn
        return caller, owner_cls

    refs: list[tuple] = []
    seen: set[tuple] = set()

    def _add(caller: str, t_name: str, t_qual: str, r_kind: str, ln: int) -> None:
        if not t_name or len(t_name) < 2 or t_name in _REF_SKIP_NAMES:
            return
        if t_name in decl_names_by_line.get(ln, ()):
            return
        key = (caller, t_name, t_qual, r_kind, ln)
        if key not in seen:
            seen.add(key)
            refs.append(key)

    is_go = "go_type" in class_kinds
    for ln, line in enumerate(masked_lines, 1):
        has_call_delim = "(" in line or "{" in line
        if not has_call_delim and not extract_type_refs:
            continue
        has_upper = bool(_HAS_UPPER_RE.search(line))
        if not has_call_delim and not has_upper:
            continue
        caller, owner_cls = _enclosing(ln)
        if has_call_delim:
            if "new " in line:
                for m in _BRACE_NEW_RE.finditer(line):
                    cls_n = m.group(1)
                    _add(caller, cls_n, cls_n, "new", ln)
            attr_spans: list[tuple[int, int]] = []
            if "." in line:
                for m in _BRACE_ATTR_CALL_RE.finditer(line):
                    obj, fn = m.group(1), m.group(2)
                    attr_spans.append(m.span())
                    if obj in ("this", "self") and owner_cls:
                        _add(caller, fn, f"{owner_cls}.{fn}", "method_call", ln)
                    else:
                        _add(caller, fn, f"{obj}.{fn}", "attr_call", ln)
            if "(" in line:
                for m in _BRACE_BARE_CALL_RE.finditer(line):
                    pos = m.start(1)
                    if any(a <= pos < b for a, b in attr_spans):
                        continue
                    fn = m.group(1)
                    if owner_cls and fn in class_methods.get(owner_cls, ()):
                        _add(caller, fn, f"{owner_cls}.{fn}", "method_call", ln)
                    else:
                        _add(caller, fn, fn, "call", ln)
        if extract_type_refs and has_upper:
            if "." in line:
                for m in _BRACE_QUAL_TYPE_RE.finditer(line):
                    pkg_n, ty_n = m.group(1), m.group(2)
                    if ty_n not in _TYPE_REF_SKIP:
                        _add(caller, ty_n, f"{pkg_n}.{ty_n}", "type_ref", ln)
            if "instanceof" in line:
                for m in _BRACE_INSTANCEOF_RE.finditer(line):
                    ty_n = m.group(1)
                    if ty_n not in _TYPE_REF_SKIP:
                        _add(caller, ty_n, ty_n, "type_ref", ln)
            if is_go:
                if "{" in line:
                    for m in _GO_STRUCT_LIT_RE.finditer(line):
                        ty_n = m.group(1)
                        if ty_n not in _TYPE_REF_SKIP:
                            _add(caller, ty_n, ty_n, "new", ln)
                mf = _GO_FIELD_TYPE_RE.match(line)
                if mf:
                    pkg_n, ty_n = mf.group(1), mf.group(2)
                    if ty_n not in _TYPE_REF_SKIP:
                        qual = f"{pkg_n}.{ty_n}" if pkg_n else ty_n
                        _add(caller, ty_n, qual, "type_ref", ln)
            elif ":" in line:
                for m in _TS_TYPE_ANNOT_RE.finditer(line):
                    ty_n = m.group(1)
                    if ty_n not in _TYPE_REF_SKIP:
                        _add(caller, ty_n, ty_n, "type_ref", ln)
    return refs


def _extract_python_refs(tree: ast.AST, aliases: dict[str, str]) -> list[tuple]:
    """Extract caller-qualified calls, decorators, inheritance, and imports from Python AST."""
    refs: list[tuple] = []
    seen: set[tuple] = set()

    def _add(caller: str, t_name: str, t_qual: str, r_kind: str, ln: int) -> None:
        if not t_name or len(t_name) < 2 or t_name in _REF_SKIP_NAMES:
            return
        key = (caller, t_name, t_qual, r_kind, ln)
        if key not in seen:
            seen.add(key)
            refs.append(key)

    def _expr_tail(node: ast.AST) -> tuple[str, str] | None:
        if isinstance(node, ast.Name):
            n = node.id
            return n, aliases.get(n, n)
        if isinstance(node, ast.Attribute):
            base = _expr_tail(node.value)
            if base:
                return node.attr, f"{base[1]}.{node.attr}"
            return node.attr, node.attr
        return None

    class _Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.scope_stack: list[str] = ["<module>"]
            self.class_stack: list[str] = []

        @property
        def caller(self) -> str:
            return self.scope_stack[-1]

        def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
            mod = node.module or ""
            for alias in node.names:
                if alias.name != "*":
                    qual = f"{mod}.{alias.name}" if mod else alias.name
                    _add(self.caller, alias.name, qual, "import_ref", node.lineno)

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            for dec in node.decorator_list:
                self.visit(dec)
                info = _expr_tail(dec.func if isinstance(dec, ast.Call) else dec)
                if info:
                    _add(self.caller, info[0], info[1], "decorator", getattr(dec, "lineno", node.lineno))
            for base in node.bases:
                info = _expr_tail(base)
                if info:
                    _add(self.caller, info[0], info[1], "inherit", getattr(base, "lineno", node.lineno))
            self.class_stack.append(node.name)
            self.scope_stack.append(node.name)
            for item in node.body:
                self.visit(item)
            self.scope_stack.pop()
            self.class_stack.pop()

        def _visit_fn(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
            for dec in node.decorator_list:
                self.visit(dec)
                info = _expr_tail(dec.func if isinstance(dec, ast.Call) else dec)
                if info:
                    _add(self.caller, info[0], info[1], "decorator", getattr(dec, "lineno", node.lineno))
            qn = f"{self.class_stack[-1]}.{node.name}" if self.class_stack and self.caller == self.class_stack[-1] else node.name
            self.scope_stack.append(qn)
            for item in node.body:
                self.visit(item)
            self.scope_stack.pop()

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self._visit_fn(node)

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            self._visit_fn(node)

        def visit_Call(self, node: ast.Call) -> None:
            fn = node.func
            call_leaf = ""
            if isinstance(fn, ast.Name):
                call_leaf = fn.id
                _add(self.caller, fn.id, aliases.get(fn.id, fn.id), "call", node.lineno)
            elif isinstance(fn, ast.Attribute):
                call_leaf = fn.attr
                if isinstance(fn.value, ast.Name):
                    obj = fn.value.id
                    if obj in ("self", "cls") and self.class_stack:
                        _add(self.caller, fn.attr, f"{self.class_stack[-1]}.{fn.attr}", "method_call", node.lineno)
                    else:
                        mapped = aliases.get(obj, obj)
                        _add(self.caller, fn.attr, f"{mapped}.{fn.attr}", "attr_call", node.lineno)
                else:
                    _add(self.caller, fn.attr, fn.attr, "attr_call", node.lineno)

            # Capture dynamic string-literal attribute targets (patch.object, monkeypatch.setattr, getattr/setattr/hasattr/delattr)
            if call_leaf in ("object", "setattr", "delattr", "getattr", "hasattr"):
                is_dynamic_helper = (
                    (isinstance(fn, ast.Name) and call_leaf in ("getattr", "setattr", "hasattr", "delattr"))
                    or (isinstance(fn, ast.Attribute) and call_leaf in ("object", "setattr", "delattr"))
                )
                if is_dynamic_helper:
                    attr_node: ast.AST | None = node.args[1] if len(node.args) >= 2 else None
                    if attr_node is None:
                        for kw in node.keywords:
                            if kw.arg in ("attribute", "name"):
                                attr_node = kw.value
                                break
                    if isinstance(attr_node, ast.Constant) and isinstance(attr_node.value, str):
                        attr_name = attr_node.value.strip()
                        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", attr_name):
                            obj_info = _expr_tail(node.args[0]) if node.args else None
                            qual = f"{obj_info[1]}.{attr_name}" if obj_info else attr_name
                            _add(self.caller, attr_name, qual, "dynamic_attr", node.lineno)
            self.generic_visit(node)

    _Visitor().visit(tree)
    return refs


def _parse_python(root: Path, rel: str, text: str) -> tuple[list[tuple], list[tuple], list[tuple], str]:
    symbols: list[tuple] = []
    edges: list[tuple] = []
    title = ""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return symbols, edges, [], title

    mod_doc = ast.get_docstring(tree) or ""
    if mod_doc:
        title = mod_doc.splitlines()[0][:180]

    is_test_file = rel.startswith("tests/") or Path(rel).name.startswith("test_")
    imported_files: list[tuple[str, int]] = []
    aliases: dict[str, str] = {}

    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            doc = (ast.get_docstring(node) or "").splitlines()[:1]
            symbols.append((node.name, node.name, "class", node.lineno, getattr(node, "end_lineno", node.lineno), f"class {node.name}", doc[0][:160] if doc else ""))
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    args = [a.arg for a in sub.args.args]
                    sdoc = (ast.get_docstring(sub) or "").splitlines()[:1]
                    symbols.append((sub.name, f"{node.name}.{sub.name}", "method", sub.lineno, getattr(sub, "end_lineno", sub.lineno), f"def {sub.name}({', '.join(args)})", sdoc[0][:160] if sdoc else ""))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = [a.arg for a in node.args.args]
            sdoc = (ast.get_docstring(node) or "").splitlines()[:1]
            symbols.append((node.name, node.name, "function", node.lineno, getattr(node, "end_lineno", node.lineno), f"def {node.name}({', '.join(args)})", sdoc[0][:160] if sdoc else ""))
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and PY_CONST_NAME_RE.match(tgt.id):
                    symbols.append((tgt.id, tgt.id, "constant", node.lineno, getattr(node, "end_lineno", node.lineno), f"{tgt.id} = ...", ""))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and PY_CONST_NAME_RE.match(node.target.id):
            symbols.append((node.target.id, node.target.id, "constant", node.lineno, getattr(node, "end_lineno", node.lineno), f"{node.target.id}: ...", ""))

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".")[0]
                aliases[local] = alias.name
                resolved = _resolve_py_module_to_rel(root, alias.name)
                target = resolved or alias.name
                edges.append((target, "import", node.lineno))
                if resolved:
                    imported_files.append((resolved, node.lineno))
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            for alias in node.names:
                if alias.name != "*":
                    local = alias.asname or alias.name
                    aliases[local] = alias.name
            resolved = _resolve_py_module_to_rel(root, mod)
            target = resolved or mod or "."
            edges.append((target, "from_import", node.lineno))
            if resolved:
                imported_files.append((resolved, node.lineno))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            val = node.value
            if val.startswith(("/api/", "/vt/", "/v1/", "/v2/")):
                for m in PY_ROUTE_RE.finditer(val):
                    edges.append((m.group(1), "api_route", node.lineno))

    if is_test_file:
        for target_rel, ln in imported_files:
            edges.append((target_rel, "test_covers", ln))

    refs = _extract_python_refs(tree, aliases)
    return symbols, edges, refs, title


def _parse_web(rel: str, text: str) -> tuple[list[tuple], list[tuple], list[tuple], str]:
    symbols: list[tuple] = []
    edges: list[tuple] = []
    title = Path(rel).name
    lines = text.splitlines()
    masked = _strip_brace_comments_and_strings(lines)
    class_spans: list[tuple[str, int, int]] = []

    for idx, line in enumerate(lines, 1):
        if not line or line.isspace():
            continue
        if "function" in line:
            m = JS_FUNC_RE.search(line)
            if m:
                end_ln = _find_brace_end_line(masked, idx)
                symbols.append((m.group(1), m.group(1), "js_function", idx, end_ln, f"function {m.group(1)}({m.group(2).strip()})", ""))
        if "=" in line:
            if "=>" in line or "function" in line:
                m2 = JS_CONST_FN_RE.search(line)
                if m2:
                    params = (m2.group(2) if m2.group(2) is not None else (m2.group(3) or "")).strip()
                    end_ln = _find_brace_end_line(masked, idx)
                    symbols.append((m2.group(1), m2.group(1), "js_function", idx, end_ln, f"const {m2.group(1)} = ({params}) =>", ""))
                elif "." in line:
                    mp = JS_PROP_FN_RE.match(line)
                    if mp and mp.group(2) not in _REF_SKIP_NAMES:
                        owner_raw, fn_name = mp.group(1), mp.group(2)
                        params = (mp.group(3) if mp.group(3) is not None else (mp.group(4) or "")).strip()
                        qn = fn_name if owner_raw in ("exports", "module.exports") else f"{owner_raw}.{fn_name}"
                        end_ln = _find_brace_end_line(masked, idx)
                        symbols.append((fn_name, qn, "js_function", idx, end_ln, f"{qn}({params})", ""))
            elif "const " in line:
                mcv = JS_CONST_VAL_RE.match(line)
                if mcv:
                    symbols.append((mcv.group(1), mcv.group(1), "constant", idx, idx, f"const {mcv.group(1)}", ""))
        if "class " in line:
            mc = JS_CLASS_RE.search(line)
            if mc:
                end_ln = _find_brace_end_line(masked, idx)
                symbols.append((mc.group(1), mc.group(1), "js_class", idx, end_ln, f"class {mc.group(1)}", ""))
                class_spans.append((mc.group(1), idx, end_ln))
        if "enum " in line:
            me = JS_ENUM_RE.search(line)
            if me:
                end_ln = _find_brace_end_line(masked, idx)
                symbols.append((me.group(1), me.group(1), "js_enum", idx, end_ln, f"enum {me.group(1)}", ""))
        if "from " in line or "require(" in line or "require (" in line:
            for mi in JS_IMPORT_RE.finditer(line):
                edges.append((mi.group(1), "js_import", idx))
        if "/api/" in line or "/vt/" in line or "/v1/" in line or "/v2/" in line:
            for ma in JS_API_CALL_RE.finditer(line):
                edges.append((ma.group(1).split("?")[0], "api_call", idx))
            for ml in JS_API_LIT_RE.finditer(line):
                edges.append((ml.group(1).split("?")[0], "api_call", idx))
        if "i18n" in line or "t(" in line or "t (" in line:
            for mk in I18N_KEY_RE.finditer(line):
                edges.append((mk.group(1), "i18n_key", idx))

    for cls_name, c_start, c_end in class_spans:
        ln = c_start + 1
        max_ln = min(c_end, len(lines))
        while ln <= max_ln:
            matched = _match_ts_method_header(lines, masked, ln, max_ln)
            if matched:
                m_name, m_params, body_open_ln = matched
                m_end = _find_brace_end_line(masked, body_open_ln)
                symbols.append((m_name, f"{cls_name}.{m_name}", "js_method", ln, m_end, f"{m_name}({m_params})", ""))
                ln = max(ln + 1, m_end + 1)
            else:
                ln += 1

    refs = _extract_brace_lang_refs(masked, symbols, class_kinds=("js_class",), method_kinds=("js_method",), extract_type_refs=True)
    return symbols, edges, refs, title


def _parse_csharp(rel: str, text: str) -> tuple[list[tuple], list[tuple], list[tuple], str]:
    symbols: list[tuple] = []
    edges: list[tuple] = []
    lines = text.splitlines()
    masked = _strip_brace_comments_and_strings(lines)
    ns = ""
    m_ns = CS_NS_RE.search(text)
    if m_ns:
        ns = m_ns.group(1)
    for m in CS_USING_RE.finditer(text):
        ln = text[: m.start()].count("\n") + 1
        edges.append((m.group(1), "using", ln))

    type_spans: list[tuple[str, int, int]] = []
    for m in CS_TYPE_RE.finditer(text):
        ln = text[: m.start()].count("\n") + 1
        end_ln = _find_brace_end_line(masked, ln)
        qn = f"{ns}.{m.group(1)}" if ns else m.group(1)
        symbols.append((m.group(1), qn, "cs_type", ln, end_ln, m.group(0).strip(), ""))
        type_spans.append((qn, ln, end_ln))

    for m in CS_METHOD_RE.finditer(text):
        ln = text[: m.start()].count("\n") + 1
        end_ln = _find_brace_end_line(masked, ln)
        owner = ""
        for t_qn, t_s, t_e in sorted(type_spans, key=lambda x: x[2] - x[1]):
            if t_s < ln <= t_e:
                owner = t_qn
                break
        qn = f"{owner}.{m.group(1)}" if owner else (f"{ns}.{m.group(1)}" if ns else m.group(1))
        symbols.append((m.group(1), qn, "cs_method", ln, end_ln, f"{m.group(1)}({m.group(2).strip()})", ""))

    refs = _extract_brace_lang_refs(masked, symbols, class_kinds=("cs_type",), method_kinds=("cs_method",), extract_type_refs=True)
    return symbols, edges, refs, ns or Path(rel).name


def _parse_go(rel: str, text: str) -> tuple[list[tuple], list[tuple], list[tuple], str]:
    symbols: list[tuple] = []
    edges: list[tuple] = []
    lines = text.splitlines()
    masked = _strip_brace_comments_and_strings(lines)
    pkg_m = GO_PKG_RE.search(text)
    pkg = pkg_m.group(1) if pkg_m else Path(rel).name
    for m in GO_IMPORT_RE.finditer(text):
        ln = text[: m.start()].count("\n") + 1
        edges.append((m.group(1), "go_import", ln))
    for m in GO_TYPE_RE.finditer(text):
        ln = text[: m.start()].count("\n") + 1
        end_ln = _find_brace_end_line(masked, ln)
        symbols.append((m.group(1), f"{pkg}.{m.group(1)}", "go_type", ln, end_ln, f"type {m.group(1)}", ""))
    for m in GO_FUNC_RE.finditer(text):
        ln = text[: m.start()].count("\n") + 1
        end_ln = _find_brace_end_line(masked, ln)
        symbols.append((m.group(1), f"{pkg}.{m.group(1)}", "go_func", ln, end_ln, f"func {m.group(1)}({m.group(2).strip()})", ""))
    seen_consts: set[str] = set()
    for m in GO_CONST_DECL_RE.finditer(text):
        cname = m.group(1)
        if cname not in seen_consts:
            seen_consts.add(cname)
            ln = text[: m.start()].count("\n") + 1
            symbols.append((cname, f"{pkg}.{cname}", "go_const", ln, ln, f"const {cname}", ""))
    for m in GO_BLOCK_CONST_RE.finditer(text):
        cname = m.group(1)
        if cname not in seen_consts:
            seen_consts.add(cname)
            ln = text[: m.start()].count("\n") + 1
            symbols.append((cname, f"{pkg}.{cname}", "go_const", ln, ln, f"const {cname}", ""))
    refs = _extract_brace_lang_refs(masked, symbols, class_kinds=("go_type",), method_kinds=("go_func",), extract_type_refs=True)
    return symbols, edges, refs, pkg


def _parse_rust(rel: str, text: str) -> tuple[list[tuple], list[tuple], list[tuple], str]:
    symbols: list[tuple] = []
    edges: list[tuple] = []
    lines = text.splitlines()
    masked = _strip_brace_comments_and_strings(lines)
    for m in RS_USE_RE.finditer(text):
        ln = text[: m.start()].count("\n") + 1
        edges.append((m.group(1).strip(), "rust_use", ln))
    for m in RS_MOD_RE.finditer(text):
        ln = text[: m.start()].count("\n") + 1
        symbols.append((m.group(1), m.group(1), "rust_mod", ln, ln, f"mod {m.group(1)}", ""))
    for m in RS_TYPE_RE.finditer(text):
        ln = text[: m.start()].count("\n") + 1
        end_ln = _find_brace_end_line(masked, ln)
        symbols.append((m.group(1), m.group(1), "rust_type", ln, end_ln, m.group(0).strip(), ""))
    for m in RS_FN_RE.finditer(text):
        ln = text[: m.start()].count("\n") + 1
        end_ln = _find_brace_end_line(masked, ln)
        symbols.append((m.group(1), m.group(1), "rust_fn", ln, end_ln, f"fn {m.group(1)}({m.group(2).strip()})", ""))
    refs = _extract_brace_lang_refs(masked, symbols, class_kinds=("rust_type",), method_kinds=("rust_fn",))
    return symbols, edges, refs, Path(rel).name


def _parse_config_doc(rel: str, ext: str, text: str) -> tuple[list[tuple], list[tuple], str]:
    symbols: list[tuple] = []
    if ext == ".json":
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                for k in list(data.keys())[:40]:
                    symbols.append((str(k), f"{rel}::{k}", "config_key", 1, 1, str(k), ""))
        except json.JSONDecodeError:
            pass
    elif ext == ".toml":
        for idx, line in enumerate(text.splitlines(), 1):
            ms = TOML_SECTION_RE.match(line.strip())
            if ms:
                sec = ms.group(1).strip()
                symbols.append((sec, f"{rel}::[{sec}]", "config_section", idx, idx, f"[{sec}]", ""))
            else:
                mk = TOML_KEY_RE.match(line)
                if mk:
                    symbols.append((mk.group(1), f"{rel}::{mk.group(1)}", "config_key", idx, idx, mk.group(1), ""))
    elif ext in (".yaml", ".yml"):
        for idx, line in enumerate(text.splitlines(), 1):
            mk = YAML_KEY_RE.match(line)
            if mk:
                symbols.append((mk.group(1), f"{rel}::{mk.group(1)}", "config_key", idx, idx, mk.group(1), ""))
    return symbols, [], Path(rel).name


def _fence_transition(line: str, fence_char: str, fence_len: int) -> tuple[bool, str, int]:
    """Track CommonMark fenced code blocks (``` or ~~~) to avoid parsing code comments as headings."""
    stripped = line.lstrip()
    if not fence_char:
        for ch in ("`", "~"):
            if stripped.startswith(ch * 3):
                run = 0
                while run < len(stripped) and stripped[run] == ch:
                    run += 1
                # Backtick info strings cannot contain another backtick.
                if ch == "`" and "`" in stripped[run:]:
                    return False, "", 0
                return True, ch, run
        return False, "", 0

    if stripped.startswith(fence_char * fence_len) and not stripped[fence_len:].strip(fence_char + " \t"):
        return True, "", 0
    return False, fence_char, fence_len


def _parse_markdown(rel: str, tier: str, text: str, sha: str, issue_id_re: re.Pattern[str]) -> tuple[list[tuple], list[tuple], str]:
    lines = text.replace("\r\n", "\n").split("\n")
    title = ""
    sections: list[tuple] = []
    cur_heading = "(intro)"
    cur_line = 1
    buf: list[str] = []
    fence_char = ""
    fence_len = 0

    for idx, line in enumerate(lines, 1):
        toggled, fence_char, fence_len = _fence_transition(line, fence_char, fence_len)
        if toggled or fence_char:
            buf.append(line)
            continue

        if line.startswith("# "):
            heading_txt = line[2:].strip()
            if not title:
                title = heading_txt[:180]
            body = "\n".join(buf).strip()
            if cur_heading == "(intro)" and not body:
                cur_heading = heading_txt
                cur_line = idx
            else:
                if body:
                    sections.append((tier, cur_heading, cur_line, body, sha))
                cur_heading = heading_txt
                cur_line = idx
                buf = []
        elif line.startswith("## "):
            body = "\n".join(buf).strip()
            if body:
                sections.append((tier, cur_heading, cur_line, body, sha))
            cur_heading = line[3:].strip()
            cur_line = idx
            buf = []
        else:
            buf.append(line)

    body = "\n".join(buf).strip()
    if body or not sections:
        sections.append((tier, cur_heading, cur_line, body or text[:1000], sha))

    issues: list[tuple] = []
    if tier == "issue_tracker":
        table_row_re = re.compile(
            rf"^\|\s*\[?({issue_id_re.pattern})\]?(?:\([^)]+\))?\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*(?:\|\s*(.*?)\s*)?\|$"
        )
        detail_heading_re = re.compile(rf"^##+\s+({issue_id_re.pattern})\b")
        issue_details: dict[str, str] = {}
        cur_id: str | None = None
        det_buf: list[str] = []
        f_ch = ""
        f_ln = 0
        for line in lines:
            tog, f_ch, f_ln = _fence_transition(line, f_ch, f_ln)
            if tog or f_ch:
                if cur_id is not None:
                    det_buf.append(line)
                continue
            mh = detail_heading_re.match(line.strip())
            if mh:
                if cur_id and det_buf:
                    issue_details[cur_id] = "\n".join(det_buf).strip()[:4000]
                cur_id = mh.group(1)
                det_buf = []
            elif cur_id is not None:
                det_buf.append(line)
        if cur_id and det_buf:
            issue_details[cur_id] = "\n".join(det_buf).strip()[:4000]

        for idx, line in enumerate(lines, 1):
            m = table_row_re.match(line.strip())
            if m:
                iid = m.group(1).strip()
                desc = m.group(2).strip()
                status = m.group(3).strip()
                nxt = m.group(4).strip()
                cat = (m.group(5) or "").strip()
                issues.append((iid, desc, status, cat, nxt, issue_details.get(iid, ""), rel, idx))
    return sections, issues, title


def build_or_update_index(
    root: Path | str | None = None,
    db_path: Path | str | None = None,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Incrementally index repository source files, configs, and Markdown knowledge base."""
    root_p = resolve_root(root)
    cfg = load_config(root_p)
    cfg_hash = config_fingerprint(cfg)
    db_p = resolve_db_path(root_p, db_path)
    db_p.parent.mkdir(parents=True, exist_ok=True)

    if force and db_p.exists():
        for ext in ("", "-wal", "-shm"):
            Path(str(db_p) + ext).unlink(missing_ok=True)

    conn = sqlite3.connect(str(db_p))
    try:
        _init_schema(conn)
        prev_ver = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        prev_cfg = conn.execute("SELECT value FROM meta WHERE key='config_hash'").fetchone()
        if (prev_ver and prev_ver[0] != INDEX_SCHEMA_VERSION) or (prev_cfg and prev_cfg[0] != cfg_hash):
            conn.close()
            for ext in ("", "-wal", "-shm"):
                Path(str(db_p) + ext).unlink(missing_ok=True)
            conn = sqlite3.connect(str(db_p))
            _init_schema(conn)

        existing = {
            row[0]: (row[1], row[2])
            for row in conn.execute("SELECT path, mtime_ns, size_bytes FROM files").fetchall()
        }
        disk_files = _iter_repo_files(root_p, cfg)
        disk_map = {rel: full for rel, full in disk_files}
        issue_id_re = re.compile(str(cfg.get("issues", {}).get("id_regex", r"(?:ISSUE|BUG|TASK)-\d+")))

        removed = sorted(set(existing) - set(disk_map))
        updated = 0
        unchanged = 0

        with conn:
            for rel in removed:
                conn.execute("DELETE FROM files WHERE path=?", (rel,))
                conn.execute("DELETE FROM symbols WHERE file_path=?", (rel,))
                conn.execute("DELETE FROM edges WHERE src_file=?", (rel,))
                conn.execute("DELETE FROM symbol_refs WHERE src_file=?", (rel,))
                conn.execute("DELETE FROM doc_sections WHERE file_path=?", (rel,))
                conn.execute("DELETE FROM docs_fts WHERE path=?", (rel,))
                conn.execute("DELETE FROM docs_tok_fts WHERE path=?", (rel,))
                conn.execute("DELETE FROM issues WHERE source_file=?", (rel,))

            for rel, full in disk_files:
                try:
                    st = full.stat()
                except OSError:
                    continue
                prev = existing.get(rel)
                if not force and prev == (st.st_mtime_ns, st.st_size):
                    unchanged += 1
                    continue
                try:
                    raw = full.read_bytes()
                except OSError:
                    continue

                sha = hashlib.sha256(raw).hexdigest()
                text = raw.decode("utf-8-sig", errors="replace")
                ext = full.suffix.casefold()
                tier = classify_tier(rel, cfg)
                lang = ext.lstrip(".")

                if prev is not None:
                    if ext == ".md":
                        conn.execute("DELETE FROM doc_sections WHERE file_path=?", (rel,))
                        conn.execute("DELETE FROM docs_fts WHERE path=?", (rel,))
                        conn.execute("DELETE FROM docs_tok_fts WHERE path=?", (rel,))
                        conn.execute("DELETE FROM issues WHERE source_file=?", (rel,))
                    else:
                        conn.execute("DELETE FROM symbols WHERE file_path=?", (rel,))
                        conn.execute("DELETE FROM edges WHERE src_file=?", (rel,))
                        conn.execute("DELETE FROM symbol_refs WHERE src_file=?", (rel,))

                title = ""
                if ext == ".py":
                    syms, eds, refs, title = _parse_python(root_p, rel, text)
                    _insert_symbols_edges(conn, rel, syms, eds, refs)
                elif ext in (".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".html", ".vue"):
                    syms, eds, refs, title = _parse_web(rel, text)
                    _insert_symbols_edges(conn, rel, syms, eds, refs)
                elif ext == ".cs":
                    syms, eds, refs, title = _parse_csharp(rel, text)
                    _insert_symbols_edges(conn, rel, syms, eds, refs)
                elif ext == ".go":
                    syms, eds, refs, title = _parse_go(rel, text)
                    _insert_symbols_edges(conn, rel, syms, eds, refs)
                elif ext == ".rs":
                    syms, eds, refs, title = _parse_rust(rel, text)
                    _insert_symbols_edges(conn, rel, syms, eds, refs)
                elif ext in (".json", ".toml", ".yaml", ".yml"):
                    syms, eds, title = _parse_config_doc(rel, ext, text)
                    _insert_symbols_edges(conn, rel, syms, eds)
                elif ext == ".md":
                    secs, iss, title = _parse_markdown(rel, tier, text, sha, issue_id_re)
                    if secs:
                        conn.executemany(
                            "INSERT INTO doc_sections(file_path, tier, heading, lineno, body, sha256) VALUES (?,?,?,?,?,?)",
                            [(rel, t_name, heading, lineno, body, s_hash) for t_name, heading, lineno, body, s_hash in secs],
                        )
                        fts_rows = [(rel, t_name, heading, body) for t_name, heading, _ln, body, _sh in secs]
                        conn.executemany("INSERT INTO docs_fts(path, tier, heading, body) VALUES (?,?,?,?)", fts_rows)
                        conn.executemany("INSERT INTO docs_tok_fts(path, tier, heading, body) VALUES (?,?,?,?)", fts_rows)
                    if iss:
                        conn.executemany(
                            "INSERT OR REPLACE INTO issues(issue_id, title, status, category, next_step, body, source_file, lineno) VALUES (?,?,?,?,?,?,?,?)",
                            iss,
                        )

                conn.execute(
                    "INSERT OR REPLACE INTO files(path, lang, size_bytes, mtime_ns, sha256, tier, title) VALUES (?,?,?,?,?,?,?)",
                    (rel, lang, st.st_size, st.st_mtime_ns, sha, tier, title),
                )
                updated += 1

        if updated > 0 or removed or force or not prev_ver or not prev_cfg:
            now_iso = datetime.now(timezone.utc).isoformat()
            with conn:
                conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)", (INDEX_SCHEMA_VERSION,))
                conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('config_hash', ?)", (cfg_hash,))
                conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('updated_at', ?)", (now_iso,))

        _LAST_REFRESH_CACHE[(str(root_p), str(db_p))] = (time.monotonic(), cfg_hash)
        updated_at_row = conn.execute("SELECT value FROM meta WHERE key='updated_at'").fetchone()
        return {
            "db_path": str(db_p),
            "updated_files": updated,
            "removed_files": len(removed),
            "unchanged_files": unchanged,
            "total_files": conn.execute("SELECT COUNT(*) FROM files").fetchone()[0],
            "total_symbols": conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0],
            "total_edges": conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0],
            "total_symbol_refs": conn.execute("SELECT COUNT(*) FROM symbol_refs").fetchone()[0],
            "total_doc_sections": conn.execute("SELECT COUNT(*) FROM doc_sections").fetchone()[0],
            "total_issues": conn.execute("SELECT COUNT(*) FROM issues").fetchone()[0],
            "updated_at": updated_at_row[0] if updated_at_row else "",
        }
    finally:
        conn.close()


def _insert_symbols_edges(
    conn: sqlite3.Connection,
    rel: str,
    syms: list[tuple],
    eds: list[tuple],
    refs: list[tuple] | None = None,
) -> None:
    if syms:
        conn.executemany(
            "INSERT INTO symbols(file_path, name, qualname, kind, lineno, end_lineno, signature, doc_summary) VALUES (?,?,?,?,?,?,?,?)",
            [(rel, *s) for s in syms],
        )
    if eds:
        conn.executemany(
            "INSERT INTO edges(src_file, dst_target, kind, lineno) VALUES (?,?,?,?)",
            [(rel, *e) for e in eds],
        )
    if refs:
        conn.executemany(
            "INSERT INTO symbol_refs(src_file, caller_qualname, target_name, target_qual, ref_kind, lineno) VALUES (?,?,?,?,?,?)",
            [(rel, *r) for r in refs],
        )


_LAST_REFRESH_CACHE: dict[tuple[str, str], tuple[float, str]] = {}
_REPO_LOCKS_GUARD = threading.Lock()
_REPO_LOCKS: dict[tuple[str, str], threading.Lock] = {}


def _get_repo_lock(cache_key: tuple[str, str]) -> threading.Lock:
    with _REPO_LOCKS_GUARD:
        lock = _REPO_LOCKS.get(cache_key)
        if lock is None:
            lock = threading.Lock()
            _REPO_LOCKS[cache_key] = lock
        return lock


def _targets_stale(root_p: Path, conn: sqlite3.Connection, check_paths: list[str] | None) -> bool:
    """Quick O(k) stat check on specific target paths so edited targets refresh immediately even inside TTL."""
    if not check_paths:
        return False
    for raw in check_paths:
        if not raw:
            continue
        p = Path(raw)
        full = p.resolve() if p.is_absolute() else (root_p / raw).resolve()
        if not full.is_relative_to(root_p) or not full.is_file():
            continue
        rel = full.relative_to(root_p).as_posix()
        try:
            st = full.stat()
        except OSError:
            continue
        row = conn.execute("SELECT mtime_ns, size_bytes FROM files WHERE path=?", (rel,)).fetchone()
        if row is None or (int(row[0]), int(row[1])) != (st.st_mtime_ns, st.st_size):
            return True
    return False


def _try_open_cached_ro(
    root_p: Path,
    db_p: Path,
    cache_key: tuple[str, str],
    cfg_hash: str,
    ttl_sec: float,
    check_paths: list[str] | None,
) -> sqlite3.Connection | None:
    if ttl_sec <= 0.0 or not db_p.is_file():
        return None
    cached = _LAST_REFRESH_CACHE.get(cache_key)
    if cached is None or (time.monotonic() - cached[0]) >= ttl_sec or cached[1] != cfg_hash:
        return None
    try:
        ro_conn = sqlite3.connect(f"file:{db_p}?mode=ro", uri=True)
        ro_conn.row_factory = sqlite3.Row
        if not _targets_stale(root_p, ro_conn, check_paths):
            return ro_conn
        ro_conn.close()
    except sqlite3.Error:
        pass
    return None


def open_readonly_or_refresh(
    root: Path | str | None = None,
    db_path: Path | str | None = None,
    *,
    ttl_sec: float = 0.0,
    check_paths: list[str] | None = None,
) -> tuple[Path, dict[str, Any], sqlite3.Connection]:
    root_p = resolve_root(root)
    cfg = load_config(root_p)
    db_p = resolve_db_path(root_p, db_path)
    cache_key = (str(root_p), str(db_p))
    cfg_hash = config_fingerprint(cfg)

    ro_conn = _try_open_cached_ro(root_p, db_p, cache_key, cfg_hash, ttl_sec, check_paths)
    if ro_conn is not None:
        return root_p, cfg, ro_conn

    # Per-repo lock: parallel requests to DIFFERENT repos build concurrently,
    # while concurrent requests to the SAME repo serialize cleanly and reuse the built index.
    with _get_repo_lock(cache_key):
        ro_conn = _try_open_cached_ro(root_p, db_p, cache_key, cfg_hash, ttl_sec, check_paths)
        if ro_conn is not None:
            return root_p, cfg, ro_conn
        build_or_update_index(root_p, db_p, force=False)

    conn = sqlite3.connect(f"file:{db_p}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return root_p, cfg, conn
