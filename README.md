# AI Hub Automation

使用 GitHub Actions 排程（每日台灣時間早上 08:00 / UTC 00:00）自動產生測試報告，並透過 Google Apps Script Webhook 寫入 Google Drive 的自動化專案。

## 專案結構

- `main.py`: 每日自動化測試主程式，從環境變數 `GDRIVE_WEBHOOK_URL` 讀取 Google Apps Script Webhook 網址，產生 `daily_report.md` 並以 JSON POST 發送；若發生錯誤則產生 `error_log.md` 並嘗試發送至同一 Webhook。
- `watchlist_cb.csv`: 台股可轉債（CB）個人收藏清單（欄位：`cb_code, stock_code, name, conversion_price, cost_price, notes`），可直接編輯增刪標的。
- `cb_weekly_pipeline.py`: 台股 CB 週報與收藏清單評價自動化腳本，支援 `all`、`weekly_only`、`watchlist_only` 三種模式，整合 `yfinance`、TWSE OpenAPI、TPEx OpenAPI 與備援容錯機制，分別產出 `cb_weekly_report.md` 與 `cb_watchlist_status.md` 並透過 `GDRIVE_WEBHOOK_URL` 寫入 Google Drive；發生異常時產出並上傳 `cb_error_log.md`。
- `requirements.txt`: Python 相依套件清單（`requests`、`yfinance`、`pandas`）。
- `.github/workflows/daily_run.yml`: 每日測試報告排程（台灣時間每日 08:00）。
- `.github/workflows/cb_weekly.yml`: 台股 CB 週報與收藏清單評價排程（台灣時間每週一 08:30 / UTC 00:30），支援 `workflow_dispatch` 手動指定 `mode`（`all` / `weekly_only` / `watchlist_only`）。

## 設定步驟

1. **部署 Google Apps Script Webhook**
   - 在 Google Apps Script 建立網頁應用程式（Web App），接收 `POST` JSON `{"filename": "...", "content": "..."}` 並將檔案寫入目標 Google Drive 資料夾（`04_Output`）。
2. **設定 GitHub Repository Secret**
   - 前往 GitHub Repository 的 **Settings → Secrets and variables → Actions → New repository secret**。
   - Name: `GDRIVE_WEBHOOK_URL`
   - Secret: 貼上 Google Apps Script 部署後的網頁應用程式網址（`https://script.google.com/macros/s/.../exec`）。
3. **編輯 CB 收藏清單**
   - 依需求修改根目錄的 `watchlist_cb.csv`（目前內含範例標的，可直接覆寫或刪減）。
4. **手動測試與即時查詢**
   - 每日測試：前往 **Actions → Daily Google Drive Report Upload → Run workflow**。
   - CB 週報 / 收藏狀態：前往 **Actions → Taiwan CB Weekly Report & Watchlist Status → Run workflow**，選擇 `mode`（例如選 `watchlist_only` 即可在手機或網頁隨時產出最新收藏評價表）。
