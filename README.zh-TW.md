# AI Agent MCP Suite（繁體中文首頁）

> English overview: [README.md](./README.md)

零外部依賴的本機 AI 開發代理工具合集，內含兩套互補的標準 MCP 套件，支援 **Antigravity**、**Claude Code**、**Codex** 與 **Hermes**：

- **[`project-brain-mcp/`](./project-brain-mcp/)**：本機 SQLite FTS5（中／英／日）知識庫、跨語言符號與呼叫圖譜、結構化議題查詢、協作認領鎖，以及 Git 暫存區安全守衛（`project-brain` / `project-brain-mcp`）。
- **[`ai-roundtable-mcp/`](./ai-roundtable-mcp/)**：本機跨平台多代理聯絡中心（MCP Server、CLI、僅限本機的 Web 儀表板），支援 **Main Router** 路由、並發鎖、`@mention` 自動縮限，以及可選的 Antigravity（Plugin Sidecar）、Codex、Hermes 自動喚醒轉接器（`roundtable` / `roundtable-mcp`）。

兩套套件皆僅使用 **Python >= 3.10 標準函式庫**（`dependencies = []`），所有執行期狀態皆保留於本機。

---

## 實測效能與 Token 節省數據（`project-brain-mcp` v0.7.2）

以相同模型等級（`gemini-4-neon-high`）與相同唯讀調查題目進行真實多代理對照實測，同時涵蓋**已建好 `.md` 文件與契約的暖機主場環境**，以及**完全陌生零設定的外部大型開源倉庫（SWE-bench Pro 壓力測試）**：

### 1. 主場環境：已建置 `.md` 文件與契約的暖機專案（約 2,885 檔、20,993 符號，3 題合計）

涵蓋「方法重構影響＋動態 mock 追蹤」、「服務契約與未結案議題盤點」與「跨前後端 HTTP API 路由追蹤」：

| 指標（3 題合計） | 未使用 Project Brain | Project Brain v0.1 | **Project Brain v0.2+** | 對比未使用 |
| --- | ---: | ---: | ---: | ---: |
| 總耗時 | 848.0 秒 | 450.0 秒 | **338.0 秒** | **快 2.51×（−60.1%）** |
| 對話輪數 | 64 輪 | 27 輪 | **28 輪** | **−56.3%** |
| 工具呼叫次數（`read_file`／MCP） | 303（300／0） | 99（35／61） | **88（46／39）** | **−71.0%** |
| 新輸入 Token（Uncached） | 1,644,293 | 195,627 | **201,047** | **−87.8%** |
| 快取讀取 Token（Cache Read） | 12,047,193 | 792,896 | **892,366** | **−92.6%** |
| 輸出＋思考 Token | 57,130 | 35,556 | **29,864** | **−47.7%** |

### 2. 極限壓力測試：完全陌生、零設定外部大型開源倉（SWE-bench Pro R2–R5 全新 32 題 vs 強 `git grep`）

無 `.project-brain.json`、無預先 `.md` 契約、把首次冷啟動建索引全數算入耗時（橫跨 Python／Go／JS／TS＋React TSX，最高 15,124 檔，透過 `~/.cache/project-brain/repos/` 達成零倉庫污染）：

| 指標（32 題全新題目、64 場次，v0.4–v0.7） | 強 `git grep` 對照組 | **Project Brain（v0.4–v0.7）** | 差異 |
| --- | ---: | ---: | ---: |
| 總耗時 | 6,955.0 秒 | **6,863.0 秒** | **−92.0 秒（−1.3%）** |
| 對話輪數 | 577 輪 | **498 輪** | **−13.7%** |
| 新輸入 Token（Uncached） | 3,372.4K | **3,126.6K** | **−7.3%** |
| 快取讀取 Token（Cache Read） | 33.75M | **27.18M** | **−19.5%** |
| Shell `run_command` 次數 | 574 次 | **274 次** | **−52.3%（v0.7 單輪 −65.7%）** |
| 純程式碼召回率／精確率 | 86.0% ／ 90.1% | **86.8% ／ 92.7%** | **+0.8 pts ／ +2.6 pts** |
| 冷啟動峰值延遲（v0.6–v0.7 於 5K–9K 檔倉） | — | **5～13.0 秒**（v0.2 為 58 秒） | **257 次呼叫／0 錯／0 髒檔** |

### 3. 查詢延遲、低記憶體占用與並行冷啟動建索引速度

| 操作 | 優化前 | **v0.7.x** | 加速倍率 / 記憶體 |
| --- | ---: | ---: | --- |
| 暖查詢 `brain_edit_brief`／`overview`／`docs`／`issues`（約 2,885 檔） | 536～1,751 ms（v0.1） | **2.0～13.5 ms** | **129×～320×** |
| 複合 `brain_code_graph`（`include_body+refs`，約 2,885 檔） | — | **22.4 ms** | **峰值 328 KB／殘留 25 KB** |
| 串流 `brain_search_code`（1,549 原始碼檔，附 `Class.method`） | — | **259.2 ms** | **峰值 3.4 MB／殘留 0.1 MB** |
| 冷啟動建索引 `ansible/ansible`（3,467 索引檔） | 22.63 秒（v0.4） | **1.86～3.15 秒** | **7.2×～12.2×** |

> 完整五輪演進表（v0.2 → v0.7.1，R2–R5 32 題累計）、暖機與冷啟對比及逐題明細，見 **[`project-brain-mcp/docs/BENCHMARK.md`](./project-brain-mcp/docs/BENCHMARK.md)**。

---

## 快速開始

```bash
# 安裝兩套套件（零第三方 Python 依賴）
pip install -e ./project-brain-mcp
pip install -e ./ai-roundtable-mcp

# 1. 在目標專案中初始化 Project Brain
cd /path/to/your-project
project-brain init
project-brain reindex

# 2. 自動設定四平台 AI Roundtable
roundtable install --platforms auto --dry-run
roundtable install --platforms all
roundtable doctor
```

## 完整文件

- Project Brain：[`project-brain-mcp/README.zh-TW.md`](./project-brain-mcp/README.zh-TW.md) | [`project-brain-mcp/README.md`](./project-brain-mcp/README.md) | [`project-brain-mcp/docs/BENCHMARK.md`](./project-brain-mcp/docs/BENCHMARK.md)
- AI Roundtable：[`ai-roundtable-mcp/README.zh-TW.md`](./ai-roundtable-mcp/README.zh-TW.md) | [`ai-roundtable-mcp/README.md`](./ai-roundtable-mcp/README.md)

## 授權

MIT — 見 [`LICENSE`](./LICENSE)。
