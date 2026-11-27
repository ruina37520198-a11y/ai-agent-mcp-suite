# AI Agent MCP Suite（零外部依賴雙套件整合）

整合兩套互補、零外部 Python 依賴的本機 MCP 工具，支援 **Antigravity、Claude Code、Codex、Hermes** 等跨平台 AI 開發代理協作：

- **[`project-brain-mcp/`](./project-brain-mcp/)**：本機 SQLite FTS5 專案知識索引、跨語言符號與引用呼叫圖、問題追蹤、工作認領鎖與提交前守門員（`project-brain`／`project-brain-mcp`）。
- **[`ai-roundtable-mcp/`](./ai-roundtable-mcp/)**：跨平台 AI 會話聯絡 MCP 伺服器、CLI 與本機戰情室介面，具備單一 **主路由（Main Router）** 管理、跨進程檔案鎖、`@點名` 精準收斂，以及可選的 Antigravity（官方 Plugin Sidecar）、Codex、Hermes 自動喚醒接頭（`roundtable`／`roundtable-mcp`）。

兩套套件皆僅使用 **Python 3.10+ 標準函式庫**（`dependencies = []`），所有執行期資料庫與對話狀態皆留在本機且預設排除於 Git 之外。

## 快速安裝

```bash
# 安裝兩套套件（零外部依賴）
pip install -e ./project-brain-mcp
pip install -e ./ai-roundtable-mcp

# 1. 在目標專案內初始化 Project Brain
cd /path/to/your-project
project-brain init
project-brain reindex

# 2. 一鍵安裝 AI Roundtable 至四個平台
roundtable install --platforms auto --dry-run
roundtable install --platforms all
roundtable doctor
```

## 各套件說明文件

- Project Brain：[`project-brain-mcp/README.zh-TW.md`](./project-brain-mcp/README.zh-TW.md) | [`project-brain-mcp/README.md`](./project-brain-mcp/README.md)
- AI Roundtable：[`ai-roundtable-mcp/README.zh-TW.md`](./ai-roundtable-mcp/README.zh-TW.md) | [`ai-roundtable-mcp/README.md`](./ai-roundtable-mcp/README.md)

## 執行全套測試

```bash
PYTHONPATH=project-brain-mcp/src python -B -m unittest discover -s project-brain-mcp/tests -v
PYTHONPATH=ai-roundtable-mcp/src python -B -m unittest discover -s ai-roundtable-mcp/tests -v
```

## 授權條款

MIT — 詳見 [`LICENSE`](./LICENSE)。
