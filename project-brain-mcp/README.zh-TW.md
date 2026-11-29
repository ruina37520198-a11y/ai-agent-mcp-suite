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
- **`brain_edit_brief`**：傳入你要改的檔案路徑（並可選填 `symbols=["MyClass.run"]`），一次只吐出「跟這幾個檔案相關的契約規則、上下游程式碼呼叫鏈（Python / JS / TS / HTML / C# / Go / Rust）、對應測試、未結案議題、目標符號本體與跨檔呼叫者，以及同事認領狀態」。
- **`brain_code_graph` 與 `brain_search_code`**：支援一次到位複合查詢（`include_body=True, include_refs=True` 約 `22 ms`／峰值 `0.3 MB` RAM 一次取回定義本體＋跨檔呼叫者），以及低記憶體串流字面／正則搜碼（`brain_search_code`，零 SQLite 全文膨脹、約 `259 ms` 掃過 1,549 檔、峰值 `3.4 MB` 用完即釋放，並自動標註每筆命中所屬 `Class.method`）。
- **`brain_symbols_overview` / `brain_find_symbol` / `brain_find_references`**：免啟動 LSP 即可查精簡檔案大綱（預設只回傳 `qualname`／`kind`／`lines`，按需再加 `include_signature=True`）、支援 `name_paths=[...]` 單次批次查多個符號本體，以及結合 `re-export` 2-hop 匯入圖譜的跨檔呼叫、繼承與動態字串引用（涵蓋 `patch.object`／`monkeypatch.setattr`／`getattr`）。
- **`brain_search_docs` 與 `brain_issues`**：內建支援中文 trigram 與分詞雙引擎 FTS5。預設 `scope="active"` 只檢索 `AGENTS.md`、現行文件、問題清單、Skills 與模組 README；`docs/archive/`、`docs/logs/`、未歸檔草稿與隱藏 dot 資料夾預設完全隔離。`brain_issues` 支援 `keywords=[...]` 單次多關鍵字 OR 查詢。
- **`brain_guard`**：在 commit 前直接讀取 **Git 暫存區實際 blob（`git diff -z` + `git show :<path>`）**，攔截 API Key／私鑰外洩、寫死個人路徑、禁提交檔案與你自己定義的規則。
- **低延遲唯讀查詢**：MCP 預設採用唯讀 SQLite URI 連線＋快取 TTL（`PROJECT_BRAIN_REFRESH_TTL`，預設 `3.0` 秒）搭配目標檔案即時 `O(k)` mtime 檢查，避免連續查詢反覆掃描整個倉庫，同時確保剛改過的檔案立刻刷新。

---

## 實測成效（v0.7.1）

| 實測情境（同模型 `gemini-4-neon-high`） | 對照組 | **Project Brain** | 改善幅度 |
| --- | ---: | ---: | ---: |
| **已建 `.md` 契約之暖機專案**（約 2,885 檔，3 題）：總耗時 | 848.0 秒 | **338.0 秒** | **快 2.51×（−60.1%）** |
| 已建 `.md` 契約之暖機專案：新輸入／快取讀取 Token | 1.64M ／ 12.05M | **201K ／ 892K** | **−87.8% ／ −92.6%** |
| 小型外部零設定倉庫（`root="..."`）：總耗時與新輸入 | 274.0 秒 ／ 188K | **128.0 秒 ／ 56K** | **快 2.14× ／ −70.2% 新輸入** |
| **完全陌生冷啟外部大倉 SWE-bench Pro**（32 題全新題 R2–R5 vs 強 `git grep`） | 577 輪 ／ 33.75M 快取 | **498 輪 ／ 27.18M 快取** | **−13.7% 輪／−19.5% 快取／−52.3% Shell／+2.6 pts 精確** |
| 單次暖查詢延遲（`brief`／`overview`／`docs`／`issues`） | 536～1,751 ms（v0.1） | **2.0～13.5 ms** | **加速 129×～320×** |
| 複合 `brain_code_graph`／串流 `brain_search_code` | — | **22.4 ms ／ 259.2 ms** | **峰值 0.3 MB ／ 3.4 MB RAM（零 DB 膨脹）** |
| 並行冷啟動建索引（`ansible` 3,467 索引檔） | 22.63 秒（v0.4） | **1.86～3.15 秒** | **加速 7.2×～12.2×** |

完整五輪演進表（R2–R5 32 題累計）與測試方法見 [docs/BENCHMARK.md](docs/BENCHMARK.md)。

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

## Plugin 打包模板、子代理與跨專案切換

- **跨專案動態切換（單一全域 MCP、不汙染外部倉庫）**：所有 MCP 工具都支援選填 `root` 參數（例如 `brain_edit_brief(..., root="/path/to/repo")`），讓 Antigravity 全域只需掛一支 `project-brain` 就能隨時切換查詢不同專案。若外部專案尚未建立 `.project-brain.json`，索引會自動寫入使用者快取目錄（`~/.cache/project-brain/repos/`，可用 `PROJECT_BRAIN_CACHE_DIR` 覆蓋），**不會在對方倉庫殘留未追蹤的 `.project-brain/` 資料夾**。
- **子代理使用 MCP 注意事項（Antigravity 必讀）**：內建的 `research` 子代理位於不含本機 MCP 的沙盒，**預設看不到 `project-brain` MCP**，會退回暴力讀檔、耗費大量 token。派子代理查程式碼、契約或呼叫鏈時，請改用 `TypeName="self"`、`/swarm` worker，或用 `define_subagent(..., EnableMCPTools=True, EnableWriteTools=False)` 建立帶 MCP 的唯讀研究子代理，才能真正發揮 Project Brain 效果。
- **實測效能與 Token 報告**：見 [docs/BENCHMARK.md](docs/BENCHMARK.md)（暖查詢加速 129×～320×、多代理實戰提速 2.1×～2.5×、Token 節省 70%～92%，含零設定外部倉庫實測）。
- **Antigravity Plugin**：見 [plugins/antigravity/project-brain/README.md](plugins/antigravity/project-brain/README.md)
- **Claude Code Plugin**：見 [plugins/claude-code/project-brain/README.md](plugins/claude-code/project-brain/README.md)

## 授權

MIT License（見 [LICENSE](LICENSE)）。
