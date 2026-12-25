# AI Hub Automation

使用 GitHub Actions 排程（每日台灣時間早上 08:00 / UTC 00:00）自動產生測試報告並上傳至指定 Google Drive 資料夾的自動化專案。

## 專案結構

- `main.py`: 主程式，從環境變數讀取 Google Service Account 憑證，產生包含台灣時間戳記與狀態的 `daily_report.md` 並上傳至 Google Drive；若發生錯誤則產生 `error_log.md` 並嘗試上傳至同一資料夾。
- `requirements.txt`: Python 相依套件清單（`google-api-python-client`、`google-auth`）。
- `.github/workflows/daily_run.yml`: GitHub Actions 排程設定（支援定時排程與手動觸發 `workflow_dispatch`）。

## 設定步驟

1. **準備 Google Drive 資料夾權限**
   - 將目標 Google Drive 資料夾（ID: `1TCpxi_w2w1kg5WIIf0JxCASb2vFPAWjM`）共用給你的 Google Service Account Email（權限設為 **編輯者 / Editor**）。
2. **設定 GitHub Repository Secret**
   - 前往 GitHub Repository 的 **Settings → Secrets and variables → Actions → New repository secret**。
   - Name: `GDRIVE_SERVICE_ACCOUNT_JSON`
   - Secret: 貼上完整的 Service Account JSON 金鑰內容。
3. **手動測試執行**
   - 前往 GitHub Repository 的 **Actions → Daily Google Drive Report Upload → Run workflow** 即可手動觸發測試。
