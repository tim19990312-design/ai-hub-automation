import os
import sys
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests

REPORT_FILENAME = "daily_report.md"
ERROR_LOG_FILENAME = "error_log.md"
REQUEST_TIMEOUT_SECONDS = 30


def get_taiwan_now() -> datetime:
    """Return current datetime in Taiwan timezone (UTC+8)."""
    try:
        tz = ZoneInfo("Asia/Taipei")
    except ZoneInfoNotFoundError:
        tz = timezone(timedelta(hours=8), name="Asia/Taipei")
    return datetime.now(tz)


def get_webhook_url() -> str:
    """Read and validate GDRIVE_WEBHOOK_URL from environment variables."""
    webhook_url = os.environ.get("GDRIVE_WEBHOOK_URL", "").strip()
    if not webhook_url:
        raise ValueError(
            "Environment variable GDRIVE_WEBHOOK_URL is missing or empty."
        )
    if not webhook_url.startswith(("https://", "http://")):
        raise ValueError(
            "GDRIVE_WEBHOOK_URL must be a valid HTTP/HTTPS URL."
        )
    return webhook_url


def send_to_webhook(webhook_url: str, filename: str, content: str) -> requests.Response:
    """Send filename and markdown content as JSON payload to Google Apps Script webhook."""
    payload = {
        "filename": filename,
        "content": content,
    }
    response = requests.post(
        webhook_url,
        json=payload,
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    return response


def generate_daily_report(executed_at: datetime) -> str:
    """Run test task logic and return Markdown report content with Taiwan timestamp."""
    timestamp_str = executed_at.strftime("%Y-%m-%d %H:%M:%S %Z (UTC%z)")
    github_run_id = os.environ.get("GITHUB_RUN_ID", "local")
    github_repository = os.environ.get("GITHUB_REPOSITORY", "local")
    trigger_event = os.environ.get("GITHUB_EVENT_NAME", "manual/local")

    return f"""# Daily Automation Test Report

- **執行狀態 (Status)**: ✅ SUCCESS
- **執行時間 (Taiwan Time)**: `{timestamp_str}`
- **上傳方式 (Method)**: Google Apps Script Webhook (`GDRIVE_WEBHOOK_URL`)
- **執行環境 (Repository)**: `{github_repository}`
- **觸發方式 (Event)**: `{trigger_event}`
- **GitHub Run ID**: `{github_run_id}`

## 測試結果摘要

1. 成功讀取 `GDRIVE_WEBHOOK_URL` 設定。
2. 成功產生自動化測試報告 `{REPORT_FILENAME}`。
3. 準備透過 HTTP POST (JSON) 發送至 Google Apps Script Webhook 並寫入 Google Drive。
"""


def generate_error_log(
    executed_at: datetime,
    exc: Exception,
    tb_str: str,
) -> str:
    """Return error_log.md content containing a structured error summary."""
    timestamp_str = executed_at.strftime("%Y-%m-%d %H:%M:%S %Z (UTC%z)")
    github_run_id = os.environ.get("GITHUB_RUN_ID", "local")
    trigger_event = os.environ.get("GITHUB_EVENT_NAME", "manual/local")

    return f"""# Automation Execution Error Log

- **執行狀態 (Status)**: ❌ FAILED
- **發生時間 (Taiwan Time)**: `{timestamp_str}`
- **觸發方式 (Event)**: `{trigger_event}`
- **GitHub Run ID**: `{github_run_id}`
- **錯誤類型 (Exception Type)**: `{type(exc).__name__}`
- **錯誤摘要 (Error Message)**: `{exc}`

## 詳細堆疊追蹤 (Traceback)

```text
{tb_str.strip()}
```
"""


def main() -> int:
    executed_at = get_taiwan_now()
    report_path = Path(REPORT_FILENAME)
    error_log_path = Path(ERROR_LOG_FILENAME)
    webhook_url: str | None = None

    try:
        print(f"[{executed_at.isoformat()}] Starting Google Drive webhook automation...")
        webhook_url = get_webhook_url()

        # Optional test hook to simulate failure when testing error logging
        if os.environ.get("SIMULATE_ERROR", "").lower() in {"1", "true", "yes"}:
            raise RuntimeError("Simulated execution error triggered by SIMULATE_ERROR.")

        report_content = generate_daily_report(executed_at)
        report_path.write_text(report_content, encoding="utf-8")

        response = send_to_webhook(webhook_url, REPORT_FILENAME, report_content)
        print(
            f"Successfully sent '{REPORT_FILENAME}' to webhook "
            f"(HTTP {response.status_code})."
        )
        if response.text.strip():
            print(f"Webhook response: {response.text.strip()[:300]}")
        return 0

    except Exception as exc:
        tb_str = traceback.format_exc()
        print(f"Automation failed: {exc}", file=sys.stderr)

        error_content = generate_error_log(executed_at, exc, tb_str)
        error_log_path.write_text(error_content, encoding="utf-8")
        print(f"Generated error log at '{error_log_path}'.", file=sys.stderr)

        try:
            target_url = webhook_url or get_webhook_url()
            err_response = send_to_webhook(
                target_url, ERROR_LOG_FILENAME, error_content
            )
            print(
                f"Sent '{ERROR_LOG_FILENAME}' to webhook "
                f"(HTTP {err_response.status_code}).",
                file=sys.stderr,
            )
        except Exception as upload_exc:
            print(
                f"Failed to send error_log.md to webhook: {upload_exc}",
                file=sys.stderr,
            )

        return 1


if __name__ == "__main__":
    sys.exit(main())
