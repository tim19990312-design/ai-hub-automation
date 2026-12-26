from __future__ import annotations

import base64
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests

REQUEST_TIMEOUT_SECONDS = 30
GH_PAGES_BRANCH = "gh-pages"

PROJECT_NAME = "CB_Radar"
DEFAULT_PROJECT_VERSION = "v1.0"
PROJECT_VERSION = (
    os.environ.get("PROJECT_VERSION", DEFAULT_PROJECT_VERSION).strip()
    or DEFAULT_PROJECT_VERSION
)


def get_taiwan_now() -> datetime:
    """Return current datetime in Taiwan timezone (UTC+8)."""
    try:
        tz = ZoneInfo("Asia/Taipei")
    except ZoneInfoNotFoundError:
        tz = timezone(timedelta(hours=8), name="Asia/Taipei")
    return datetime.now(tz)


def get_project_version() -> str:
    """Return configured project version (env PROJECT_VERSION overrides default)."""
    return (
        os.environ.get("PROJECT_VERSION", PROJECT_VERSION).strip()
        or DEFAULT_PROJECT_VERSION
    )


def get_gdrive_subfolder(
    project_name: str = PROJECT_NAME,
    project_version: str | None = None,
) -> str:
    """Return two-level Google Drive subfolder path: '<PROJECT_NAME>/<PROJECT_VERSION>'."""
    ver = (project_version or get_project_version()).strip() or DEFAULT_PROJECT_VERSION
    clean_proj = project_name.strip().strip("/") or PROJECT_NAME
    clean_ver = ver.strip("/")
    return f"{clean_proj}/{clean_ver}"


def build_dated_filename(
    base_filename: str,
    taiwan_now: datetime | None = None,
) -> str:
    """Prepend Taiwan YYYY-MM-DD_ prefix to filename to preserve historical archives."""
    clean_name = Path(base_filename).name.strip()
    now_tw = taiwan_now or get_taiwan_now()
    date_prefix = now_tw.strftime("%Y-%m-%d_")
    if clean_name.startswith(date_prefix):
        return clean_name
    # Also avoid double date prefix if already formatted with another YYYY-MM-DD_
    if len(clean_name) > 11 and clean_name[4] == "-" and clean_name[7] == "-" and clean_name[10] == "_":
        if clean_name[:4].isdigit() and clean_name[5:7].isdigit() and clean_name[8:10].isdigit():
            return clean_name
    return f"{date_prefix}{clean_name}"


def upload_markdown_to_gdrive(
    base_filename: str,
    content: str,
    taiwan_now: datetime | None = None,
    webhook_url: str | None = None,
    subfolder: str | None = None,
) -> dict[str, Any]:
    """Upload Markdown report to Google Apps Script Webhook with dated filename and subfolder."""
    target_url = (
        webhook_url
        if webhook_url is not None
        else os.environ.get("GDRIVE_WEBHOOK_URL", "")
    ).strip()
    dated_filename = build_dated_filename(base_filename, taiwan_now=taiwan_now)
    target_subfolder = (subfolder or get_gdrive_subfolder()).strip().strip("/")

    if not target_url:
        print(
            f"[gdrive] GDRIVE_WEBHOOK_URL not set; skipped upload for "
            f"{target_subfolder}/{dated_filename}."
        )
        return {
            "ok": False,
            "skipped": True,
            "filename": dated_filename,
            "subfolder": target_subfolder,
            "reason": "GDRIVE_WEBHOOK_URL missing",
        }

    if not target_url.startswith(("https://", "http://")):
        raise ValueError("GDRIVE_WEBHOOK_URL must be a valid HTTP/HTTPS URL.")

    payload = {
        "filename": dated_filename,
        "content": content,
        "subfolder": target_subfolder,
    }
    response = requests.post(
        target_url,
        json=payload,
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    response.raise_for_status()

    resp_text = (response.text or "").strip()
    # Validate Apps Script JSON error payloads even if HTTP 200 is returned
    if resp_text.startswith("{"):
        try:
            resp_json = json.loads(resp_text)
            if isinstance(resp_json, dict):
                status_val = str(resp_json.get("status", "")).lower()
                if status_val in {"error", "failed"} or resp_json.get("ok") is False:
                    raise RuntimeError(
                        f"Google Apps Script returned error: {resp_text[:300]}"
                    )
        except json.JSONDecodeError:
            pass

    print(
        f"[gdrive] Uploaded '{dated_filename}' to subfolder '{target_subfolder}' "
        f"(HTTP {response.status_code})."
    )
    if resp_text:
        print(f"[gdrive] Webhook response: {resp_text[:300]}")

    return {
        "ok": True,
        "skipped": False,
        "status_code": response.status_code,
        "filename": dated_filename,
        "subfolder": target_subfolder,
        "response": resp_text[:300],
    }


def _github_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _get_github_config() -> tuple[str, str] | None:
    token = (
        os.environ.get("GH_PAT", "").strip()
        or os.environ.get("GITHUB_TOKEN", "").strip()
    )
    repo = (
        os.environ.get("GITHUB_REPO", "").strip()
        or os.environ.get("GITHUB_REPOSITORY", "").strip()
    )
    if not token or not repo or "/" not in repo:
        return None
    return token, repo


def _ensure_gh_pages_branch(repo: str, token: str) -> bool:
    """Ensure gh-pages branch exists; create an orphan root branch if absent."""
    headers = _github_headers(token)
    ref_url = f"https://api.github.com/repos/{repo}/git/ref/heads/{GH_PAGES_BRANCH}"
    resp = requests.get(ref_url, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS)
    if resp.status_code == 200:
        return True
    if resp.status_code != 404:
        return False

    try:
        # Create an orphan commit containing .nojekyll on gh-pages
        blob_resp = requests.post(
            f"https://api.github.com/repos/{repo}/git/blobs",
            headers=headers,
            json={"content": "", "encoding": "utf-8"},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        blob_resp.raise_for_status()
        blob_sha = blob_resp.json()["sha"]

        tree_resp = requests.post(
            f"https://api.github.com/repos/{repo}/git/trees",
            headers=headers,
            json={
                "tree": [
                    {
                        "path": ".nojekyll",
                        "mode": "100644",
                        "type": "blob",
                        "sha": blob_sha,
                    }
                ]
            },
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        tree_resp.raise_for_status()
        tree_sha = tree_resp.json()["sha"]

        commit_resp = requests.post(
            f"https://api.github.com/repos/{repo}/git/commits",
            headers=headers,
            json={
                "message": "chore: initialize gh-pages branch",
                "tree": tree_sha,
                "parents": [],
            },
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        commit_resp.raise_for_status()
        commit_sha = commit_resp.json()["sha"]

        create_ref_resp = requests.post(
            f"https://api.github.com/repos/{repo}/git/refs",
            headers=headers,
            json={"ref": f"refs/heads/{GH_PAGES_BRANCH}", "sha": commit_sha},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        create_ref_resp.raise_for_status()
        return True
    except Exception:
        return False


def _ensure_github_pages_enabled(repo: str, token: str) -> str | None:
    """Ensure GitHub Pages is enabled on gh-pages branch and return base URL, or None if unavailable."""
    headers = _github_headers(token)
    owner, repo_name = repo.split("/", 1)
    default_base_url = f"https://{owner}.github.io/{repo_name}"

    pages_url = f"https://api.github.com/repos/{repo}/pages"
    try:
        resp = requests.get(pages_url, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS)
        if resp.status_code == 200:
            html_url = str(resp.json().get("html_url", "")).rstrip("/")
            return html_url or default_base_url
        if resp.status_code == 404:
            create_resp = requests.post(
                pages_url,
                headers=headers,
                json={"source": {"branch": GH_PAGES_BRANCH, "path": "/"}},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            if create_resp.status_code in (200, 201, 204):
                html_url = str(create_resp.json().get("html_url", "")).rstrip("/") if create_resp.content else ""
                return html_url or default_base_url
            print(
                f"[publisher] Cannot enable GitHub Pages (HTTP {create_resp.status_code}): "
                f"{create_resp.text[:200]}"
            )
            return None
        print(f"[publisher] GitHub Pages status check HTTP {resp.status_code}")
        return None
    except Exception as exc:
        print(f"[publisher] GitHub Pages check error: {exc}")
        return None


def _upsert_github_file(
    repo: str,
    token: str,
    repo_path: str,
    content_text: str,
    commit_message: str,
) -> bool:
    """Create or update a file on the gh-pages branch via GitHub Contents API."""
    headers = _github_headers(token)
    clean_path = repo_path.lstrip("/")
    url = f"https://api.github.com/repos/{repo}/contents/{clean_path}"

    sha: str | None = None
    get_resp = requests.get(
        url,
        headers=headers,
        params={"ref": GH_PAGES_BRANCH},
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    if get_resp.status_code == 200:
        sha = get_resp.json().get("sha")

    encoded = base64.b64encode(content_text.encode("utf-8")).decode("ascii")
    payload: dict[str, Any] = {
        "message": commit_message,
        "content": encoded,
        "branch": GH_PAGES_BRANCH,
    }
    if sha:
        payload["sha"] = sha

    put_resp = requests.put(
        url, headers=headers, json=payload, timeout=REQUEST_TIMEOUT_SECONDS
    )
    put_resp.raise_for_status()
    return True


def publish_to_github_pages(
    html_content: str,
    target_paths: list[str],
    commit_message: str = "chore: publish CB HTML report",
) -> str | None:
    """Upload HTML report(s) to gh-pages and return the live GitHub Pages URL."""
    cfg = _get_github_config()
    if cfg is None:
        return None
    token, repo = cfg

    try:
        if not _ensure_gh_pages_branch(repo, token):
            return None
        for rel_path in target_paths:
            _upsert_github_file(
                repo=repo,
                token=token,
                repo_path=rel_path,
                content_text=html_content,
                commit_message=f"{commit_message} ({rel_path})",
            )
        base_url = _ensure_github_pages_enabled(repo, token)
        if not base_url:
            return None

        primary_path = target_paths[0].lstrip("/")
        if primary_path == "index.html":
            return f"{base_url.rstrip('/')}/"
        return f"{base_url.rstrip('/')}/{primary_path}"
    except Exception as exc:
        print(f"[publisher] GitHub Pages publish failed: {exc}")
        return None


def _upload_catbox(filename: str, html_content: str) -> str | None:
    try:
        resp = requests.post(
            "https://catbox.moe/user/api.php",
            data={"reqtype": "fileupload"},
            files={"fileToUpload": (filename, html_content.encode("utf-8"), "text/html")},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        text = resp.text.strip()
        if resp.status_code == 200 and text.startswith("http"):
            return text
    except Exception:
        pass
    return None


def _upload_litterbox(filename: str, html_content: str) -> str | None:
    try:
        resp = requests.post(
            "https://litterbox.catbox.moe/resources/internals/api.php",
            data={"reqtype": "fileupload", "time": "72h"},
            files={"fileToUpload": (filename, html_content.encode("utf-8"), "text/html")},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        text = resp.text.strip()
        if resp.status_code == 200 and text.startswith("http"):
            return text
    except Exception:
        pass
    return None


def _upload_bytebin(html_content: str) -> str | None:
    try:
        resp = requests.post(
            "https://bytebin.lucko.me/post",
            data=html_content.encode("utf-8"),
            headers={"Content-Type": "text/html; charset=utf-8"},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        if resp.status_code in (200, 201):
            key = resp.json().get("key")
            if key:
                return f"https://bytebin.lucko.me/{key}"
    except Exception:
        pass
    return None


def _upload_dpaste(html_content: str) -> str | None:
    try:
        resp = requests.post(
            "https://dpaste.com/api/v2/",
            data={"content": html_content, "syntax": "html", "expiry_days": 7},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        text = resp.text.strip()
        if resp.status_code in (200, 201) and text.startswith("http"):
            return text
    except Exception:
        pass
    return None


def publish_html_with_fallback(
    html_content: str,
    local_filename: str,
    target_paths: list[str],
    commit_message: str = "chore: publish CB HTML report",
) -> tuple[str | None, str]:
    """Publish HTML report to GitHub Pages first, falling back only to HTML-rendering file hosts.

    Returns (public_url_or_None, publisher_name).
    """
    gh_url = publish_to_github_pages(
        html_content=html_content,
        target_paths=target_paths,
        commit_message=commit_message,
    )
    if gh_url:
        return gh_url, "GitHub Pages"

    for name, uploader in (
        ("Catbox", lambda: _upload_catbox(local_filename, html_content)),
        ("Litterbox", lambda: _upload_litterbox(local_filename, html_content)),
    ):
        url = uploader()
        if url:
            return url, name

    return None, "Local Only"


def publish_weekly_report(
    html_path: str | Path,
    date_tag: str,
) -> tuple[str | None, str]:
    """Publish weekly HTML report to index.html + reports/weekly_{date_tag}.html."""
    path = Path(html_path)
    html_content = path.read_text(encoding="utf-8")
    return publish_html_with_fallback(
        html_content=html_content,
        local_filename=path.name,
        target_paths=["index.html", f"reports/weekly_{date_tag}.html"],
        commit_message=f"chore: publish CB weekly report {date_tag}",
    )


def publish_single_report(
    html_path: str | Path,
    cb_id: str,
    ts_tag: str,
) -> tuple[str | None, str]:
    """Publish single-CB HTML report to single/{cb_id}_{ts_tag}.html."""
    path = Path(html_path)
    html_content = path.read_text(encoding="utf-8")
    return publish_html_with_fallback(
        html_content=html_content,
        local_filename=path.name,
        target_paths=[f"single/{cb_id}_{ts_tag}.html"],
        commit_message=f"chore: publish CB single report {cb_id}_{ts_tag}",
    )
