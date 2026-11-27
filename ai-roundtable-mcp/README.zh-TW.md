# AI Roundtable MCP（跨平台 AI 聯絡工具）

零外部依賴的本機 MCP 伺服器、CLI 與戰情室介面，讓 **Antigravity、Claude Code、Codex、Hermes** 四個平台的 AI 會話可以互相登記、傳訊、分組與交辦，並由指定的一位 **主路由（Main Router）** 統一管理。

## 核心特色

- **純粹的 AI 聯絡 MCP**：直接透過 `roundtable_*` 結構化工具收發訊息，純 Python 3.10+ 標準函式庫、無須安裝第三方套件。
- **主路由管理與來源防偽**：每個房間可指定一位主路由（`is_router=true` 或 `roundtable set-router`），僅主路由可執行 `roundtable_relay`；帶 `original_seq` 時會直接由房間權威歷史紀錄派生原作者與原文，手動引用則明確標註未驗證。亦支援啟動 MCP 時以 `--identity` 綁定呼叫端身分。
- **併發安全與精準路由**：
  - 跨進程阻塞檔案鎖（Windows `msvcrt`／POSIX `fcntl`）逾時直接拋出 `LockTimeoutError`，不靜默覆寫狀態；寫檔採獨立暫存檔原子替換。
  - `--to ALL` 內文含 `@特定會話`（且未含 `@ALL`／`@全體`／`@everyone`）時自動收斂為僅喚醒被點名對象；另支援 `listen --direct-only` 與多房間隔離（`--room`）。
- **僅保留必要防護**：
  - 戰情室僅綁定本機 `127.0.0.1`，具備每執行個體 CSRF Token（`X-Roundtable-Token`）、同源 `Origin`/`Referer` 檢查、強制 `application/json`、Nonce CSP、DOM 安全事件綁定，以及附件強制下載（`attachment`＋`nosniff`）。
  - 明確區分使用者本人（`User`）與代理訊息（代理可轉傳使用者意圖，但本身不是操作者指令；高風險操作仍須向使用者確認）。
  - 嚴禁透過訊息傳送憑證、Token 或 API Key。

## 快速上手

```bash
# 1. 安裝套件（零外部依賴）
pip install -e .

# 2. 預覽並接入四平台設定（可改 --platforms auto 自動偵測）
roundtable install --platforms auto --dry-run
roundtable install --platforms all

# 3. 檢查健康狀態
roundtable doctor

# （可選）啟動本機戰情室介面
roundtable ui --open
```

## 安裝器支援範圍與封裝說明

- **失敗即中止，不強覆寫既有設定**：
  - Claude Code（`~/.claude.json`）：原檔 JSON 毀損或結構非物件時直接中止，絕不以空設定覆蓋。
  - Codex（`~/.codex/config.toml`）：修改 Codex TOML **需 Python 3.11+**（使用內建 `tomllib` 驗證原稿與候選輸出）；Python 3.10 缺 `tomllib` 時會直接安全中止且不改動原檔。僅處理標準 `[mcp_servers.ai_roundtable]` 區塊，遇語法異常或衝突即中止。
  - Hermes（`config.yaml` 與各 `profiles/*/config.yaml`）：支援標準 2 空白縮排 `mcp_servers:` 區塊，遇 Tab 縮排或非支援行內格式即中止。
  - 卸載前皆核對目標條目確實屬於 `ai-roundtable`，不誤刪使用者其他 MCP 設定。
- **外掛範本（`plugins/`）**：`roundtable install` 會直接產生 Antigravity 與 Claude Code 所需設定與外掛檔（wheel 本身不含 `plugins/` 目錄）；倉庫內的 `plugins/` 為手動複製或上架用的靜態參考範本。

## 可選喚醒與背景待命

- **Antigravity 本地 `language_server` 推播（預設關閉、可選啟用）**：
  - 於房間內執行 `roundtable agy-config --enable` 即可開啟（`--all-targets` 可直接推播喚醒任何已登記 `session_id` 的 AGY 對話，或用 `--router-only` 只推播給主路由）。
  - **官方 Plugin Sidecar（推薦）**：`roundtable install --platforms antigravity` 會一併安裝 `sidecars/push_worker/sidecar.json`（執行 `roundtable agy-daemon`，預設停用）；於 `~/.gemini/config/config.json` 顯式啟用 `"ai-roundtable/push_worker": {"enabled": true}` 後，即由 Antigravity App 代管背景進程並僅於記憶體注入 `ANTIGRAVITY_LS_ADDRESS` 與 `ANTIGRAVITY_CSRF_TOKEN`。
  - 強制僅接受本機 loopback 字面 IP 端點，並將單一運行中受信 `language_server` PID、實際監聽位址／埠號與記憶體 Token 綁定驗證，子進程僅帶最小環境變數；**絕不將 Token 落盤或印出**。
  - 使用獨立有版本 SQLite 佇列（`state/agy_push_v1.sqlite`），`roundtable agy-daemon`、手動 `roundtable agy-flush` 與 `AntigravityPushSupervisor` 共用 `.agy_push_worker.lock` 原子認領鎖；每筆補送前重核授權與待命，並嚴格核對 `response.sendMessage` 收件 ID 與正文回執，逾時、未確認或中斷一律記為 `unknown` 絕不盲目重送。
  - 註：`language_server agentapi send-message` 的訊息正文經由本機行程參數傳遞（屬同本機使用者的程序可見範圍，絕不包含 CSRF Token 或其他憑證）。
- **通用背景待命**：`roundtable listen --name "<會話名稱>" --timeout 0 --direct-only`
- **Hermes 自動喚醒（讀鎖保護、最多一次投遞）**：`roundtable hermes-daemon --poll 1.0`（查租約錯誤時會安全延後，不會誤判閒置；非零退出或逾時會將已認領批次留存於 `state/hermes_failed/` 供人工處置，不盲目重送）。
- **Codex 自動喚醒（預設關閉、可選啟用）**：
  - 先授權指定會話與執行緒 ID（`roundtable codex-config --enable --authorize "會話名=<thread_id>"`）。
  - **跨 Codex App 重開自動接手（推薦）**：在 Codex 的 MCP 設定中以 `roundtable-mcp --codex-autowake`（或 `ROUNDTABLE_CODEX_AUTOWAKE=1`）啟動；舊 Codex 結束時舊 MCP 隨 stdin EOF 釋放 `.codex_worker.lock`，新 Codex 啟動的新 MCP 直接繼承記憶體中的新連線環境變數無縫接手（亦支援獨立指令 `roundtable codex-daemon --parent-pid <pid>`）。
  - 連線前與主機交握後皆會重新核對授權清單、名冊 `session_id`、平台（`Codex`／舊制 `GPT`）與 `standby_enabled`；搭配世代感知日誌輪詢、唯一去重 ID、超長喚醒索引、入列後停用待命記為明確 `skipped`，對不明結果（`unknown`）絕不盲目重送。
