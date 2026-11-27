"""Interactive/automated project initializer and non-destructive MCP client configurator."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any

from project_brain import BrainError, DEFAULT_CONFIG_NAME
from project_brain.config import list_presets, resolve_root

AGENTS_SNIPPET = """
## Project Brain (MCP / CLI)

Before editing files or searching docs in this repository:
1. Call `brain_edit_brief(paths=[...])` to load path-scoped contracts, code dependencies, covering tests, and open issues.
2. Call `brain_search_docs(query="...", scope="active")` to search current documentation while isolating archived logs.
3. Run `brain_guard(staged_only=True)` (or `project-brain guard --staged`) before committing to catch secrets, personal paths, or custom rule violations.
""".lstrip("\n")

ALL_CLIENTS = ("claude", "codex", "cursor", "agy", "windsurf")


def detect_project_profile(root: Path | str | None = None) -> dict[str, Any]:
    """Inspect a project root and suggest the best built-in preset and layout hints."""
    root_p = resolve_root(root)
    if (root_p / "Assets").is_dir() and (root_p / "ProjectSettings").is_dir():
        return {
            "recommended_preset": "unity-csharp",
            "signals": ["Unity Assets/ and ProjectSettings/ detected"],
        }

    py_count = 0
    web_count = 0
    md_count = 0
    ignore = {".git", "node_modules", ".venv", "venv", "dist", "build", "__pycache__", ".project-brain"}

    for dirpath, dirnames, filenames in os.walk(root_p, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in ignore and not d.startswith(".")]
        rel_depth = len(Path(dirpath).resolve().relative_to(root_p).parts)
        if rel_depth > 2:
            dirnames[:] = []
            continue
        for fn in filenames:
            ext = Path(fn).suffix.casefold()
            if ext == ".py":
                py_count += 1
            elif ext in (".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".html", ".vue"):
                web_count += 1
            elif ext == ".md":
                md_count += 1

    signals: list[str] = []
    if py_count > 0 and web_count > 0:
        preset = "python-web"
        signals.append(f"Detected {py_count} Python files and {web_count} Web/JS/TS files")
    elif md_count >= 5 and (py_count + web_count) <= 2:
        preset = "docs-heavy"
        signals.append(f"Detected documentation-heavy layout ({md_count} Markdown files)")
    else:
        preset = "default"
        signals.append(f"Detected {py_count} Python, {web_count} Web, {md_count} Markdown files")

    return {"recommended_preset": preset, "signals": signals}


def _ensure_gitignore_entries(root_p: Path, entries: list[str]) -> bool:
    gi = root_p / ".gitignore"
    existing_lines = gi.read_text(encoding="utf-8", errors="ignore").splitlines() if gi.is_file() else []
    existing_norm = {ln.strip() for ln in existing_lines}
    missing = [e for e in entries if e not in existing_norm]
    if not missing:
        return False
    out = list(existing_lines)
    if out and out[-1].strip():
        out.append("")
    out.extend(missing)
    gi.write_text("\n".join(out) + "\n", encoding="utf-8")
    return True


def _merge_json_mcp_file(path: Path, server_name: str, server_cfg: dict[str, Any]) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, json.JSONDecodeError) as exc:
            raise BrainError(f"Cannot safely update {path}: invalid JSON ({exc})") from exc
    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise BrainError(f"{path} 'mcpServers' is not a JSON object")
    if servers.get(server_name) == server_cfg:
        return False
    servers[server_name] = server_cfg
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return True


def _merge_codex_toml(path: Path, server_name: str, command: str, args: list[str]) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8-sig") if path.is_file() else ""
    header_pat = re.compile(rf"^\s*\[mcp_servers\.{re.escape(server_name)}\]\s*$", re.MULTILINE)
    if header_pat.search(text):
        return False
    args_lit = ", ".join(json.dumps(a) for a in args)
    block = f"\n[mcp_servers.{server_name}]\ncommand = {json.dumps(command)}\nargs = [{args_lit}]\n"
    new_text = (text.rstrip("\n") + "\n" + block) if text.strip() else block.lstrip("\n")
    path.write_text(new_text, encoding="utf-8")
    return True


def setup_mcp_clients(
    root_p: Path,
    clients: list[str],
    *,
    agy_config_path: Path | None = None,
    command: str = "project-brain-mcp",
) -> dict[str, str]:
    """Configure selected AI coding clients without clobbering existing MCP servers."""
    chosen = list(ALL_CLIENTS) if "all" in clients else [c.strip().casefold() for c in clients if c.strip()]
    results: dict[str, str] = {}
    for client in chosen:
        if client == "claude":
            changed = _merge_json_mcp_file(root_p / ".mcp.json", "project-brain", {"command": command, "args": []})
            results[client] = "updated .mcp.json" if changed else ".mcp.json already configured"
        elif client == "cursor":
            changed = _merge_json_mcp_file(root_p / ".cursor/mcp.json", "project-brain", {"command": command, "args": []})
            results[client] = "updated .cursor/mcp.json" if changed else ".cursor/mcp.json already configured"
        elif client == "windsurf":
            changed = _merge_json_mcp_file(root_p / ".windsurf/mcp.json", "project-brain", {"command": command, "args": []})
            results[client] = "updated .windsurf/mcp.json" if changed else ".windsurf/mcp.json already configured"
        elif client == "codex":
            changed = _merge_codex_toml(root_p / ".codex/config.toml", "project-brain", command, [])
            results[client] = "updated .codex/config.toml" if changed else ".codex/config.toml already configured"
        elif client == "agy":
            target = agy_config_path or (Path.home() / ".gemini/config/mcp_config.json")
            changed = _merge_json_mcp_file(
                target,
                "project-brain",
                {"command": command, "args": ["--root", root_p.as_posix()]},
            )
            results[client] = f"updated {target.name}" if changed else f"{target.name} already configured"
        else:
            raise BrainError(f"Unsupported MCP client '{client}'. Supported: {', '.join(ALL_CLIENTS)}, all")
    return results


def init_project(
    root: Path | str | None = None,
    *,
    preset: str = "auto",
    clients: list[str] | None = None,
    write_agents_snippet: bool = False,
    force: bool = False,
    agy_config_path: Path | None = None,
    command: str = "project-brain-mcp",
) -> dict[str, Any]:
    """Initialize .project-brain.json, .gitignore entries, optional AGENTS.md snippet, and MCP client configs."""
    root_p = resolve_root(root)
    profile = detect_project_profile(root_p)
    chosen_preset = profile["recommended_preset"] if preset == "auto" else preset
    if chosen_preset not in list_presets():
        raise BrainError(f"Unknown preset '{chosen_preset}'.")

    cfg_path = root_p / DEFAULT_CONFIG_NAME
    wrote_config = False
    if force or not cfg_path.is_file():
        starter: dict[str, Any] = {
            "preset": chosen_preset,
            "contracts": {},
            "guard": {
                "protected_files": [],
                "custom_rules": [],
            },
        }
        if (root_p / "schema/project-brain.schema.json").is_file():
            starter = {"$schema": "./schema/project-brain.schema.json", **starter}
        cfg_path.write_text(json.dumps(starter, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        wrote_config = True

    gi_updated = _ensure_gitignore_entries(root_p, [".project-brain/", ".project-brain.local.json"])

    agents_updated = False
    if write_agents_snippet:
        agents_path = root_p / "AGENTS.md"
        existing = agents_path.read_text(encoding="utf-8", errors="ignore") if agents_path.is_file() else ""
        if "brain_edit_brief" not in existing:
            combined = (existing.rstrip() + "\n\n" + AGENTS_SNIPPET) if existing.strip() else AGENTS_SNIPPET
            agents_path.write_text(combined, encoding="utf-8")
            agents_updated = True

    client_results = setup_mcp_clients(
        root_p,
        clients or [],
        agy_config_path=agy_config_path,
        command=command,
    )

    return {
        "ok": True,
        "root": str(root_p),
        "preset": chosen_preset,
        "detection_signals": profile["signals"],
        "config_file": str(cfg_path),
        "wrote_config": wrote_config,
        "gitignore_updated": gi_updated,
        "agents_md_updated": agents_updated,
        "clients": client_results,
    }
