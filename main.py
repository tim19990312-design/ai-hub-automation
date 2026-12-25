import json
import os
import sys
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

DEFAULT_FOLDER_ID = "1TCpxi_w2w1kg5WIIf0JxCASb2vFPAWjM"
SCOPES = ["https://www.googleapis.com/auth/drive"]
REPORT_FILENAME = "daily_report.md"
ERROR_LOG_FILENAME = "error_log.md"


def get_taiwan_now() -> datetime:
    """Return current datetime in Taiwan timezone (UTC+8)."""
    try:
        tz = ZoneInfo("Asia/Taipei")
    except ZoneInfoNotFoundError:
        tz = timezone(timedelta(hours=8), name="Asia/Taipei")
    return datetime.now(tz)


def build_drive_service():
    """Initialize Google Drive API client from GDRIVE_SERVICE_ACCOUNT_JSON env var."""
    raw_json = os.environ.get("GDRIVE_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw_json:
        raise ValueError(
            "Environment variable GDRIVE_SERVICE_ACCOUNT_JSON is missing or empty."
        )

    try:
        service_account_info = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"GDRIVE_SERVICE_ACCOUNT_JSON is not valid JSON: {exc}"
        ) from exc

    credentials = service_account.Credentials.from_service_account_info(
        service_account_info,
        scopes=SCOPES,
    )
    return build("drive", "v3", credentials=credentials, cache_discovery=False)


def upload_markdown_to_drive(
    service, file_path: Path, folder_id: str, remote_name: str | None = None
) -> dict:
    """Upload a local markdown file to the target Google Drive folder."""
    target_name = remote_name or file_path.name
    file_metadata = {
        "name": target_name,
        "parents": [folder_id],
    }
    media = MediaFileUpload(
        str(file_path),
        mimetype="text/markdown",
        resumable=False,
    )
    created_file = (
        service.files()
        .create(
            body=file_metadata,
            media_body=media,
            fields="id, name, webViewLink",
            supportsAllDrives=True,
        )
        .execute()
    )
    return created_file


def generate_daily_report(
    output_path: Path, executed_at: datetime, folder_id: str
) -> Path:
    """Run test task logic and generate a Markdown report with Taiwan timestamp."""
    timestamp_str = executed_at.strftime("%Y-%m-%d %H:%M:%S %Z (UTC%z)")
    github_run_id = os.environ.get("GITHUB_RUN_ID", "local")
    github_repository = os.environ.get("GITHUB_REPOSITORY", "local")
    trigger_event = os.environ.get("GITHUB_EVENT_NAME", "manual/local")

    content = f"""# Daily Automation Test Report

- **執行狀態 (Status)**: ✅ SUCCESS
- **執行時間 (Taiwan Time)**: `{timestamp_str}`
- **目標 Google Drive 資料夾 ID**: `{folder_id}`
- **執行環境 (Repository)**: `{github_repository}`
- **觸發方式 (Event)**: `{trigger_event}`
- **GitHub Run ID**: `{github_run_id}`

## 測試結果摘要

1. 成功讀取服務帳戶憑證並初始化 Google Drive API 連線。
2. 成功產生自動化測試報告 `{output_path.name}`。
3. 準備上傳至指定的 Google Drive 資料夾。
"""
    output_path.write_text(content, encoding="utf-8")
    return output_path


def generate_error_log(
    output_path: Path,
    executed_at: datetime,
    folder_id: str,
    exc: Exception,
    tb_str: str,
) -> Path:
    """Generate an error_log.md file containing a structured error summary."""
    timestamp_str = executed_at.strftime("%Y-%m-%d %H:%M:%S %Z (UTC%z)")
    github_run_id = os.environ.get("GITHUB_RUN_ID", "local")
    trigger_event = os.environ.get("GITHUB_EVENT_NAME", "manual/local")

    content = f"""# Automation Execution Error Log

- **執行狀態 (Status)**: ❌ FAILED
- **發生時間 (Taiwan Time)**: `{timestamp_str}`
- **目標 Google Drive 資料夾 ID**: `{folder_id}`
- **觸發方式 (Event)**: `{trigger_event}`
- **GitHub Run ID**: `{github_run_id}`
- **錯誤類型 (Exception Type)**: `{type(exc).__name__}`
- **錯誤摘要 (Error Message)**: `{exc}`

## 詳細堆疊追蹤 (Traceback)

```text
{tb_str.strip()}
```
"""
    output_path.write_text(content, encoding="utf-8")
    return output_path


def main() -> int:
    folder_id = os.environ.get("GDRIVE_FOLDER_ID", DEFAULT_FOLDER_ID).strip() or DEFAULT_FOLDER_ID
    executed_at = get_taiwan_now()
    report_path = Path(REPORT_FILENAME)
    error_log_path = Path(ERROR_LOG_FILENAME)
    drive_service = None

    try:
        print(f"[{executed_at.isoformat()}] Starting Google Drive automation...")
        drive_service = build_drive_service()

        # Optional test hook to simulate failure when testing error logging
        if os.environ.get("SIMULATE_ERROR", "").lower() in {"1", "true", "yes"}:
            raise RuntimeError("Simulated execution error triggered by SIMULATE_ERROR.")

        generate_daily_report(report_path, executed_at, folder_id)
        uploaded = upload_markdown_to_drive(drive_service, report_path, folder_id)
        print(
            f"Successfully uploaded '{uploaded.get('name')}' "
            f"(file ID: {uploaded.get('id')})."
        )
        if uploaded.get("webViewLink"):
            print(f"Drive link: {uploaded['webViewLink']}")
        return 0

    except Exception as exc:
        tb_str = traceback.format_exc()
        print(f"Automation failed: {exc}", file=sys.stderr)
        generate_error_log(error_log_path, executed_at, folder_id, exc, tb_str)
        print(f"Generated error log at '{error_log_path}'.", file=sys.stderr)

        try:
            if drive_service is None:
                drive_service = build_drive_service()
            uploaded_err = upload_markdown_to_drive(
                drive_service, error_log_path, folder_id
            )
            print(
                f"Uploaded error log '{uploaded_err.get('name')}' "
                f"(file ID: {uploaded_err.get('id')}) to Drive folder '{folder_id}'.",
                file=sys.stderr,
            )
        except (Exception, HttpError) as upload_exc:
            print(
                f"Failed to upload error_log.md to Google Drive: {upload_exc}",
                file=sys.stderr,
            )

        return 1


if __name__ == "__main__":
    sys.exit(main())
