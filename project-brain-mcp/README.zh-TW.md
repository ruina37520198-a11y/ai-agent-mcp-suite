# Project Brain MCP（繁體中文說明）

> English documentation: [README.md](README.md)

**零外部依賴的本機 AI 開發大腦（MCP Server ＋ 跨語言程式圖譜 ＋ 中英日分層 FTS5 文件檢索 ＋ Git 暫存區守衛）**

只依賴 Python `>= 3.10` 標準函式庫（`sqlite3` + FTS5 + `ast`），不需向量資料庫、不需 Docker、也不用 API Key。支援 **Claude Code**、**Codex CLI**、**Antigravity**、**Cursor**、**Windsurf**。

---

## 解決什麼痛點？

當專案裡累積數十到上百份文件後，AI 代理通常面臨兩難：
1. 每次都從頭掃描全部 `.md`，浪費大量 context 且很容易讀到過期草稿；
2. 乾脆不讀文件，直接漏掉重要架構契約、或改了後端 API 卻忘了改前端呼叫。

**Project Brain 的做法：**
- **`brain_edit_brief`**：傳入你要改的檔案路徑，一次只吐出「跟這幾個檔案相關的契約規則、上下游程式碼呼叫鏈（Python / JS / TS / HTML / C# / Go / Rust）、對應測試、未結案議題與同事認領狀態」。
- **`brain_symbols_overview` / `brain_find_symbol` / `brain_find_references`**：免啟動 LSP 即可查檔案大綱（含起訖行號）、按需只讀單一類別／函式本體，以及追跨檔呼叫與繼承引用鏈（依限定名與匯入圖做可信度排序）。
- **`brain_search_docs`**：內建支援中文 trigram 與分詞雙引擎 FTS5。預設 `scope="active"` 只檢索 `AGENTS.md`、現行文件、問題清單、Skills 與模組 README；`docs/archive/`、`docs/logs/`、未歸檔草稿與隱藏 dot 資料夾預設完全隔離。
- **`brain_guard`**：在 commit 前直接讀取 **Git 暫存區實際 blob（`git diff -z` + `git show :<path>`）**，攔截 API Key／私鑰外洩、寫死個人路徑、禁提交檔案與你自己定義的規則。

---

## 不想自己打指令？直接把這段話貼給你的 AI Agent

如果你是剛接觸這套工具的使用者，打開你的專案後，**直接複製下面這段話貼給你的 AI 代理**（Claude Code、Codex、Antigravity 或 Cursor），讓它自動幫你下載安裝並接好你專案裡原本的 `.md` 文件：

> 幫我從 `<REPO_URL>` 安裝 `project-brain-mcp`（優先用 `pipx install git+<REPO_URL>` 或 `pip install git+<REPO_URL>`），接著掃描我目前這個專案裡現有的 `.md` 文件資料夾與程式碼結構，並完成設定：
> 1. 執行 `project-brain init --clients <你的平台> --agents-md` 初始化專案與 MCP 設定。
> 2. 依照我們專案實際的目錄，幫我調整 `.project-brain.json` 裡的 `docs` 分層規則（`trusted_dot_roots`、`active_globs`、`history_globs`、`planning_globs`、`debug_globs`、`issue_globs`），並替核心模組加上 `contracts` 綁定對應的 `.md` 文件。
> 3. 依序執行 `project-brain config validate`、`project-brain check` 與 `project-brain reindex --force`，檢查 `doc_tiers` 分類是否正確並確認 MCP 已接通（提醒我開新對話即可開始使用）。

*（把 `<REPO_URL>` 換成這個 GitHub 倉庫網址，`<你的平台>` 填 `claude`、`codex`、`agy`、`cursor` 或 `windsurf`。）*

---

## 快速開始（2 分鐘手動安裝）

```bash
# 1. 安裝（零第三方套件依賴）
pipx install .
# 或開發模式：pip install -e .

# 2. 到你的專案根目錄執行初始化（自動偵測專案類型並設定 MCP）
cd /path/to/your-project
project-brain init --clients claude codex cursor --agents-md
```

這會自動建立乾淨的 `.project-brain.json`、把 `.project-brain/` 與 `.project-brain.local.json` 加入 `.gitignore`，並把 MCP 設定無痛合併進對應的用戶端設定檔（不會蓋掉你原本的其他 MCP）。

---

## 輕鬆調整自訂規則（3 種做法隨你選）

系統會自動依序合併：
```
內建 Preset  -->  .project-brain.json（團隊共用）  -->  .project-brain.local.json（個人本機覆蓋，不進 git）
```

### 方式 A：直接選用內建 Preset
執行 `project-brain config presets` 查看全部預設樣板：
- `default`：通用專案預設（`AGENTS.md`、`docs/**`、隔離 `docs/archive/**`）。
- `python-web`：Python 後端 ＋ Web 前端跨語言 API 提醒。
- `unity-csharp`：自動排除 `Library/`、`Temp/`、`Obj/`、`Logs/`、`Builds/`。
- `docs-heavy`：以 Spec／ADR／RFC 為主的文件型專案，將會議紀錄與舊紀錄自動分層隔離。

### 方式 B：一行指令新增規則（不用手寫 JSON）

```bash
# 1. 幫某個模組路徑綁定契約文件、必跑測試或提醒事項
project-brain config add-contract \
  --id auth-boundary \
  --paths "src/auth/**" \
  --docs docs/contracts/auth.md \
  --checks "pytest tests/test_auth.py" \
  --notes "禁止把原始 token 寫入 log"

# 2. 新增自訂正則守衛規則（error 會擋 commit，warning 只提醒）
project-brain config add-guard-rule \
  --id no-debug-print \
  --pattern "\\bprint\\(" \
  --message "請改用結構化 logger，不要留 print()" \
  --severity error \
  --paths "src/**" \
  --exclude-paths "src/cli/**"

# 3. 設定重要檔案保護提醒
project-brain config add-protected \
  --paths "migrations/**" ".github/workflows/**" \
  --message "動到資料庫遷移或 CI 設定請務必先複核"
```

只要加上 `--local`，規則就會寫進 `.project-brain.local.json`，完全不會影響團隊版本控制。

### 方式 C：直接編輯 `.project-brain.json`（含 JSON Schema 自動補全）

隨時執行 `project-brain config validate` 即可檢查正則與格式是否合法；只要調整了文件分層規則，下次查詢索引時會自動套用生效，不需手動清資料庫。

---

## Plugin 打包模板與跨專案切換

- **跨專案動態切換（單一全域 MCP）**：所有 MCP 工具都支援選填 `root` 參數（例如 `brain_edit_brief(..., root="/path/to/repo")`），讓 Antigravity 全域只需掛一支 `project-brain` 就能隨時切換查詢不同專案的 `.project-brain.json` 與文件。
- **Antigravity Plugin**：見 [plugins/antigravity/project-brain/README.md](plugins/antigravity/project-brain/README.md)
- **Claude Code Plugin**：見 [plugins/claude-code/project-brain/README.md](plugins/claude-code/project-brain/README.md)

## 授權

MIT License（見 [LICENSE](LICENSE)）。
