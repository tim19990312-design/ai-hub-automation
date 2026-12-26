# AI Hub Automation & TW-CB-Bot

結合「每日 Google Drive 測試報告」與「台股可轉債（CB / CBAS）量化分析、GitHub Pages 互動報告與 Discord Webhook 推播」的雲端自動化儲存庫。

## 專案架構

### A. TW-CB-Bot（台股 CB / CBAS 量化分析與推播）
- `cb_master_pipeline.py`: 週報主流水線。抓取 TPEx 每日行情表（`RSTA3104` / `RSta0113`）與公開轉債看板（`RSdrs001`）、`yfinance` 3 個月日 K、MOPS 民國年重訊與 Google News RSS 近 7 日新聞，計算 Parity、溢價率、±5% 轉換價頸線突破雷達、CBAS 權利金與實質槓桿、130% 強贖風險與動能評分；動態挑選最新 Gemini 模型並注入專家知識庫生成 5 大章節週報，繪製 16 欄結構表 PNG、雙雷達圖 PNG、手機互動 HTML，並以分章節 Rich Embeds（內嵌章節表格 PNG）＋ 2 張總結圖 ＋ 公開網址推播至 Discord。
- `cb_single_analyzer.py`: 單一標的深度查詢引擎。支援 5 碼 CB 代號、4 碼母股代號或中文名稱，自動展開同母股最多 6 檔 CB，產出同規格 5 章節深度解析與圖表並推播至 Discord。
- `cb_publisher.py`: 網頁與雲端雙軌發布模組。網頁優先透過 GitHub REST API 將 `index.html`、`reports/weekly_{date}.html`、`single/{cb_id}_{ts}.html` 發布至 `gh-pages` 分支並啟用 GitHub Pages；同時透過 `GDRIVE_WEBHOOK_URL` 將加上當天台灣日期前綴（`YYYY-MM-DD_`）的 `.md` 報告寫入 Google Drive 兩層子資料夾 `CB_Radar/{PROJECT_VERSION}`（預設 `PROJECT_VERSION = "v1.0"`，存於 `AI_Hub/04_Output/CB_Radar/v1.0/`）。
- `knowledge_base.py` & `expert_posts/`: 無狀態環境的專家知識庫 RAG。每次執行自動同步 Git 追蹤的 `expert_posts/*.md`（或 `.txt`）進 SQLite `expert_knowledge.db`，依關鍵字擴展比對分數注入 Gemini 提示詞（週報上限 10 則、單股上限 8 則、最多 9,000 字）。
- `my_watchlist.csv`: 個人自選清單（欄位：`cb_id,cb_name,conv_price,due_date,tcri`）。

### B. 既有每日 Google Drive 自動化（保留未動）
- `main.py` & `.github/workflows/daily_run.yml`: 每日台灣時間 08:00 產出 `daily_report.md` 並透過 `GDRIVE_WEBHOOK_URL` 寫入 Google Drive。

## GitHub Secrets 設定（Repository Settings → Secrets and variables → Actions）

| Secret 名稱 | 必填 | 用途說明 |
| --- | --- | --- |
| `DISCORD_WEBHOOK_URL` | 建議必填 | Discord 頻道 Webhook 網址，接收 Rich Embeds、章節表格 PNG 與報告網址 |
| `GEMINI_API_KEY` | 建議必填 | Google Gemini API 金鑰（未設時會自動退回規則式量化週報，確保流程不中斷） |
| `GDRIVE_WEBHOOK_URL` | 建議必填 | Google Apps Script Webhook 網址，同時供 `daily_run.yml` 與 `TW-CB-Bot` 上傳報告（`TW-CB-Bot` 會帶入 `subfolder: "CB_Radar/{PROJECT_VERSION}"` 與 `YYYY-MM-DD_` 日期前綴） |
| `GH_PAT` | 選填 | 若需跨 Repo 發布時使用；同一 Repo 預設已直接使用 `secrets.GITHUB_TOKEN` 推送 `gh-pages` |

## GitHub Actions Workflows

1. **TW-CB-Bot Weekly Report & Discord Push** (`.github/workflows/cb_weekly.yml`)
   - 每週五台灣時間 18:30（UTC `30 10 * * 5`）自動執行，亦支援手動一鍵執行。
2. **TW-CB-Bot Single Target Query** (`.github/workflows/cb_single_query.yml`)
   - 手動觸發並輸入 `query`（例如 `62746`、`6274` 或 `台燿`），即時分析並推播到 Discord。
3. **TW-CB-Bot Add Expert Knowledge Note** (`.github/workflows/cb_knowledge_add.yml`)
   - 手動輸入專家貼文標題與內容，自動存檔至 `expert_posts/` 並 commit 回 `main`。

> 註：長駐型 WebSocket 機器人（`discord_cb_bot.py`）不適合直接於 GitHub Actions 掛機；目前採用「排程 + Actions 手動查詢 + Discord Webhook」免伺服器架構。若未來需要頻道即時互動輸入指令，可另行部署 Discord HTTP Interactions (Slash Commands) 或將 Bot 託管於雲端主機。
