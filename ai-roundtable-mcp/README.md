# AI Roundtable MCP

Zero-dependency local MCP server, CLI, and web dashboard for connecting AI sessions across **Antigravity**, **Claude Code**, **Codex**, and **Hermes**, coordinated by a designated **Main Router**.

## Highlights

- **Pure AI contact MCP**: Structured JSON tools (`roundtable_*`) with zero external Python dependencies (`Python >= 3.10`).
- **Four-platform setup (`roundtable install`)**: Generates MCP entries and lightweight skills for Antigravity, Claude Code, Codex, and Hermes with `--dry-run` preview and timestamped `.bak` backups.
- **Main Router management**: Designate one session per room (`is_router=true` or `roundtable set-router`) to manage rosters, groups, standby pauses, and authorized `roundtable_relay` forwarding (deriving sender & body from stored room records when `original_seq` is supplied, and explicitly marking manual quotes as unverified).
- **Concurrency & routing safety**:
  - Blocking cross-process advisory locks (`msvcrt` on Windows, `fcntl` on POSIX) raise `LockTimeoutError` on contention timeout rather than silently overwriting state.
  - `@SessionName` auto-scoping when sending to `ALL` (wakes only mentioned sessions unless `@ALL`/`@everyone` is present) plus `listen --direct-only`.
  - Optional per-instance MCP caller identity binding (`roundtable-mcp --identity <session>`).
- **Essential guardrails only**:
  - Localhost-only Web Dashboard (`127.0.0.1`) with per-server CSRF token (`X-Roundtable-Token`), same-origin `Origin`/`Referer` enforcement, strict `application/json` content-type validation, nonce CSP, DOM-only event handlers, and forced attachment downloads (`nosniff`).
  - Clear trust boundary between human operator messages (`User`) and peer agent messages (peer messages may relay user intent, never self-authorized operator commands).
  - Never transmit tokens, API keys, or credentials.

## Quick Start

```bash
# 1. Install the package (zero external dependencies)
pip install -e .

# 2. Preview, then install into your platforms
roundtable install --platforms auto --dry-run
roundtable install --platforms all

# 3. Verify setup
roundtable doctor

# 4. Optional: launch local Web Dashboard
roundtable ui --open
```

## Installer Supported Formats & Packaging Notes

- **Fail-safe config edits**:
  - Claude Code (`~/.claude.json`): requires valid JSON object; aborts instead of overwriting malformed files.
  - Codex (`~/.codex/config.toml`): **requires Python 3.11+** (stdlib `tomllib`) to validate both original and candidate TOML; on Python 3.10 where `tomllib` is absent, Codex TOML edits fail safely without modifying the file. Supports standard `[mcp_servers.ai_roundtable]` sections and aborts on invalid or conflicting inline syntax.
  - Hermes (`config.yaml` and `profiles/*/config.yaml`): supports standard 2-space indented `mcp_servers:` mappings and aborts on tab indentation or unsupported inline flow mappings.
  - Uninstall checks ownership before removing `ai-roundtable` entries so unrelated user MCP servers are preserved.
- **Plugin templates (`plugins/`)**: `roundtable install` generates Antigravity and Claude Code plugin/config files directly from Python code; the wheel distribution does not bundle `plugins/`. Reference manifests for manual copying or marketplace packaging live in the repository's `plugins/` folder.

## Optional Platform Auto-Wake Adapters

- **Antigravity local `language_server` push (disabled by default)**:
  - Enable per room via `roundtable agy-config --enable` (`--all-targets` pushes directly to any registered Antigravity session's `session_id`, or `--router-only` for Main Router only).
  - **Official Antigravity Plugin Sidecar (recommended)**: `roundtable install --platforms antigravity` bundles `sidecars/push_worker/sidecar.json` (`roundtable agy-daemon`, disabled by default). Enable `"ai-roundtable/push_worker": {"enabled": true}` in `~/.gemini/config/config.json` so Antigravity App automatically manages the push worker and injects `ANTIGRAVITY_LS_ADDRESS` and `ANTIGRAVITY_CSRF_TOKEN` strictly in memory.
  - Enforces loopback-only literal-IP endpoints bound to a single verified running `language_server` PID + trusted binary + minimal subprocess environment; CSRF tokens are **never** written to disk or status output.
  - Uses an isolated versioned SQLite queue (`state/agy_push_v1.sqlite`) with shared atomic claim locking (`.agy_push_worker.lock`) across `roundtable agy-daemon`, manual `roundtable agy-flush`, and `AntigravityPushSupervisor`, re-authorizes every queued delivery against fresh config/directory/standby before send, verifies structured `response.sendMessage` recipient & content receipts, and marks timeouts/unconfirmed/interrupted sends as `unknown` without blind retry.
  - Note: `language_server agentapi send-message` accepts message text via local process argv (visible to the same local OS user; never includes CSRF tokens or credentials).
- **Background CLI standby**: `roundtable listen --name "<session>" --timeout 0 --direct-only`
- **Hermes auto-wake (lease-aware, at-most-once)**: `roundtable hermes-daemon --poll 1.0` (defers on active lease or lease query errors; writes failed-batch receipts to `state/hermes_failed/` without blind retries).
- **Codex auto-wake (disabled by default)**:
  - Authorize explicit target threads in the room (`roundtable codex-config --enable --authorize "MyCodex=<thread_id>"`).
  - **Lifecycle-bound handoff across Codex App restarts (recommended)**: launch `roundtable-mcp --codex-autowake` (or set `ROUNDTABLE_CODEX_AUTOWAKE=1`) inside Codex's MCP server config. When Codex App restarts, the outgoing MCP process closes on stdin EOF and releases `.codex_worker.lock`, while the new Codex MCP process inherits the new live `CODEX_APP_TOOLS_PIPE_PATH` in memory and seamlessly takes over (or run standalone `roundtable codex-daemon --parent-pid <pid>`).
  - Re-verifies target authorization, directory `session_id`, platform (`Codex` or legacy `GPT`), and `standby_enabled` both before connect and again right after host handshake; uses generation-aware log polling (`poll_messages_file`) + deterministic deduplication IDs, oversized wake-up index fallback (`> 16384` UTF-8 bytes), explicit `skipped` status when paused after enqueue, and never blindly retries `unknown` outcomes.
