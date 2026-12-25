# AI Hub Automation

使用 GitHub Actions 排程（每日台灣時間早上 08:00 / UTC 00:00）自動產生測試報告，並透過 Google Apps Script Webhook 寫入 Google Drive 的自動化專案。

## 專案結構

- `main.py`: 主程式，從環境變數 `GDRIVE_WEBHOOK_URL` 讀取 Google Apps Script Webhook 網址，產生包含台灣時間戳記與狀態的 `daily_report.md` 並以 JSON POST 發送；若發生錯誤則產生 `error_log.md` 並嘗試發送至同一 Webhook。
- `requirements.txt`: Python 相依套件清單（`requests`）。
- `.github/workflows/daily_run.yml`: GitHub Actions 排程設定（支援定時排程與手動觸發 `workflow_dispatch`）。

## 設定步驟

1. **部署 Google Apps Script Webhook**
   - 在 Google Apps Script 建立網頁應用程式（Web App），接收 `POST` JSON `{"filename": "...", "content": "..."}` 並將檔案寫入目標 Google Drive 資料夾。
2. **設定 GitHub Repository Secret**
   - 前往 GitHub Repository 的 **Settings → Secrets and variables → Actions → New repository secret**。
   - Name: `GDRIVE_WEBHOOK_URL`
   - Secret: 貼上 Google Apps Script 部署後的網頁應用程式網址（`https://script.google.com/macros/s/.../exec`）。
3. **手動測試執行**
   - 前往 GitHub Repository 的 **Actions → Daily Google Drive Report Upload → Run workflow** 即可手動觸發測試。
