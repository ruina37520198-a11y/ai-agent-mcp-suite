# AI Agent MCP Suite（繁體中文首頁）

> English overview: [README.md](./README.md)

零外部依賴的本機 AI 開發代理工具合集，內含兩套互補的標準 MCP 套件，支援 **Antigravity**、**Claude Code**、**Codex** 與 **Hermes**：

- **[`project-brain-mcp/`](./project-brain-mcp/)**：本機 SQLite FTS5（中／英／日）知識庫、跨語言符號與呼叫圖譜、結構化議題查詢、協作認領鎖，以及 Git 暫存區安全守衛（`project-brain` / `project-brain-mcp`）。
- **[`ai-roundtable-mcp/`](./ai-roundtable-mcp/)**：本機跨平台多代理聯絡中心（MCP Server、CLI、僅限本機的 Web 儀表板），支援 **Main Router** 路由、並發鎖、`@mention` 自動縮限，以及可選的 Antigravity（Plugin Sidecar）、Codex、Hermes 自動喚醒轉接器（`roundtable` / `roundtable-mcp`）。

兩套套件皆僅使用 **Python >= 3.10 標準函式庫**（`dependencies = []`），所有執行期狀態皆保留於本機。

---

## 實測效能與 Token 節省數據（`project-brain-mcp` v0.2.0）

以相同模型等級（`gemini-4-neon-high`）與相同唯讀調查題目進行真實多代理對照實測：

### 1. 大型混合語言專案實戰（約 2,885 檔、20,993 符號，3 題合計）

涵蓋「方法重構影響＋動態 mock 追蹤」、「服務契約與未結案議題盤點」與「跨前後端 HTTP API 路由追蹤」：

| 指標（3 題合計） | 未使用 Project Brain | Project Brain v0.1 | Project Brain v0.2 | v0.2 對比未使用 |
| --- | ---: | ---: | ---: | ---: |
| 總耗時 | 848.0 秒 | 450.0 秒 | **338.0 秒** | **快 2.51×（−60.1%）** |
| 對話輪數 | 64 輪 | 27 輪 | **28 輪** | **−56.3%** |
| 工具呼叫次數（`read_file`／MCP） | 303（300／0） | 99（35／61） | **88（46／39）** | **−71.0%** |
| 新輸入 Token（Uncached） | 1,644,293 | 195,627 | **201,047** | **−87.8%** |
| 快取讀取 Token（Cache Read） | 12,047,193 | 792,896 | **892,366** | **−92.6%** |
| 輸出＋思考 Token | 57,130 | 35,556 | **29,864** | **−47.7%** |

### 2. 專案外零設定通用度實測（未建 `.project-brain.json`，透過 `root="..."` 跨倉查詢）

從外部跨查獨立倉庫（含首次冷啟動建索引；未初始化外部倉庫自動改存 `~/.cache/project-brain/repos/`，不弄髒對方 `git status`）：

| 指標（外部零設定倉庫） | 未使用 Project Brain | Project Brain v0.2 | 差異 |
| --- | ---: | ---: | ---: |
| 總耗時 | 274.0 秒 | **128.0 秒** | **快 2.14×（−53.3%）** |
| 對話輪數 | 20 輪 | **10 輪** | **−50.0%** |
| 工具呼叫次數（`read_file`／MCP） | 185（184／0） | **35（18／16）** | **−81.1%** |
| 新輸入 Token（Uncached） | 187,705 | **55,930** | **−70.2%** |
| 快取讀取 Token（Cache Read） | 2,322,925 | **274,310** | **−88.2%** |
| 輸出＋思考 Token | 29,008 | **11,004** | **−62.1%** |

### 3. 單次查詢延遲對比（唯讀 SQLite URI ＋ TTL 快取）

| 查詢操作（約 2,885 檔） | v0.1 | v0.2 暖查詢均值 | 加速倍率 |
| --- | ---: | ---: | ---: |
| `brain_edit_brief` | 1,750.7 ms | **13.54 ms** | **129×** |
| `brain_symbols_overview`（104 符號 JS 檔） | 536.2 ms | **3.81 ms** | **141×**（字元數 **−60.6%**） |
| `brain_search_docs`（中英混合 `active`） | 565.0 ms | **4.37 ms** | **129×** |
| `brain_issues`（`status="open"`） | 649.7 ms | **2.03 ms** | **320×** |

> 完整逐題明細（T1～T4）、動態 `patch.object` 盲點補齊與子代理 MCP 繼承說明，見 **[`project-brain-mcp/docs/BENCHMARK.md`](./project-brain-mcp/docs/BENCHMARK.md)**。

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
