from __future__ import annotations

import argparse
import base64
import csv
import email.utils
import html
import io
import json
import math
import os
import re
import sqlite3
import sys
import time
import traceback
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import matplotlib

matplotlib.use("Agg")
import matplotlib.font_manager as fm
import matplotlib.pyplot as plt
import pandas as pd
import requests
import urllib3
from bs4 import BeautifulSoup
from dotenv import load_dotenv

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

try:
    import yfinance as yf
except ImportError:  # pragma: no cover
    yf = None  # type: ignore[assignment]

try:
    from google import genai
    from google.genai import types as genai_types
except ImportError:  # pragma: no cover
    genai = None  # type: ignore[assignment]
    genai_types = None  # type: ignore[assignment]

import cb_publisher
import knowledge_base

load_dotenv()

REQUEST_TIMEOUT_SECONDS = 20
HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": "https://www.tpex.org.tw/",
}

TPEX_BASE_HEAD_URL = "https://www.tpex.org.tw/zh-tw/"
TPEX_OPENAPI_SWAGGER_URL = "https://www.tpex.org.tw/openapi/swagger.json"
TPEX_OPENAPI_BASE_URL = "https://www.tpex.org.tw/openapi/v1"
TPEX_CB_DAILY_RSTA3104 = (
    "https://www.tpex.org.tw/storage/bond_zone/tradeinfo/cb/{year}/{ym}/RSTA3104.{ymd}-C.csv"
)
TPEX_CB_DAILY_RSTA0113 = (
    "https://www.tpex.org.tw/storage/bond_zone/tradeinfo/cb/{year}/{ym}/RSta0113.{ymd}-C.csv"
)
TPEX_CB_DAILY_PHP = (
    "https://www.tpex.org.tw/web/bond/tradeinfo/cb/cb_daily_result_download.php?l=zh-tw&d={roc_date}&s=0,asc,0"
)
TPEX_CB_PUBLIC_RSDRS001 = (
    "https://www.tpex.org.tw/storage/bond_zone/tradeinfo/cb/{year}/{ym}/RSdrs001.{ymd}-C.csv"
)
FINMIND_API_URL = "https://api.finmindtrade.com/api/v4/data"
HISTORICAL_CALL_DATES = ("20260615", "20251015")

MOPS_AJAX_URL = "https://mopsov.twse.com.tw/mops/web/ajax_t05st01"
MOPS_KEYWORDS = (
    "轉換公司債",
    "募得價款",
    "資金運用",
    "擴充",
    "資本支出",
    "財報",
    "董事會",
    "贖回",
    "申報轉讓",
)

GOOGLE_NEWS_RSS_URL = "https://news.google.com/rss/search"
BAD_NEWS_KEYWORDS = (
    "砍單",
    "遞延",
    "匯損",
    "毛利率下滑",
    "下修",
    "申報轉讓",
    "衰退",
    "虧損",
    "跌停",
    "處置",
    "注意股",
    "調降",
    "違約",
    "減資",
)

STORY_CACHE_DB = "cb_story_cache.db"
STORY_CACHE_TTL_SECONDS = 86400

DEFAULT_WATCHLIST_PATH = "my_watchlist.csv"

# OTC (上櫃) stocks checked with .TWO first
KNOWN_TWO_STOCKS: set[str] = {
    "3131", "3163", "3260", "3264", "3324", "3363", "3529", "3680",
    "4966", "4979", "5274", "5347", "5483", "6121", "6147", "6187",
    "6223", "6274", "6488", "6510", "6679", "6805", "8069", "8299",
}

GEMINI_SKIP_TOKENS = (
    "2.0", "embed", "image", "imagen", "veo",
    "tts", "audio", "aqa", "bison", "nano",
)
GEMINI_PREFERRED_MODELS = (
    "gemini-3.8-flash",
    "gemini-3.7-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-3.0-flash",
    "gemini-3-flash-preview",
    "gemma-4-31b-it",
    "gemma-4-26b-a4b-it",
    "gemini-2.5-flash",
    "gemini-2.5-pro",
)

RUNTIME_DIAGNOSTICS: list[str] = []


def _record_diag(msg: str) -> None:
    clean = str(msg).strip()
    print(clean)
    if len(RUNTIME_DIAGNOSTICS) < 120:
        RUNTIME_DIAGNOSTICS.append(clean[:240])


@dataclass
class WatchlistEntry:
    cb_id: str
    cb_name: str
    conv_price: float | None
    due_date: str
    tcri: float


@dataclass
class TPExDailyQuote:
    cb_id: str
    cb_name: str
    cb_price: float
    ref_price: float | None
    cb_volume: float
    trade_date: str


@dataclass
class TPExDashboardInfo:
    cb_id: str
    cb_name: str
    stock_id: str
    conv_price: float
    due_date: str
    call_start_date: str
    delist_date: str
    outstanding_pct: float | None
    ref_stock_price: float | None


@dataclass
class WarrantCandidate:
    warrant_id: str
    warrant_name: str
    underlying_id: str
    issuer: str
    market: str
    close_price: float | None
    volume_lots: float
    strike_price: float | None
    exercise_ratio: float | None
    due_date: str
    days_to_maturity: int | None
    moneyness_pct: float | None
    est_leverage: float | None
    liquidity_note: str = ""


@dataclass
class CBAnalytics:
    cb_id: str
    cb_name: str
    stock_id: str
    stock_name: str
    in_watchlist: bool
    tcri: float
    trade_date: str
    cb_price: float
    cb_volume: float
    conv_price: float
    due_date: str
    years_to_maturity: float
    call_start_date: str
    delist_date: str
    outstanding_pct: float | None
    stock_price: float
    ma20: float | None
    vol_ratio: float
    stock_source: str
    parity: float
    premium_rate: float
    stock_vs_conv_pct: float
    neckline_status: str
    annual_opt_rate: float
    cbas_time_cost: float
    cbas_premium: float
    cbas_cost_per_lot: float
    nominal_leverage: float
    effective_leverage: float
    breakeven_price: float
    call_threshold: float
    days_above_130: int
    call_risk_status: str
    momentum_score: float
    stock_prev_high: float | None = None
    stock_prev_high_date: str = ""
    stock_pullback_pct: float | None = None
    stock_vs_prev_high_pct: float | None = None
    stock_just_broke_prev_high: bool = False
    cb_prev_high: float | None = None
    cb_prev_high_date: str = ""
    cb_vs_prev_high_pct: float | None = None
    cb_not_broken_prev_high: bool = False
    warrant_opportunity_signal: str = "—"
    recommended_warrants: list[WarrantCandidate] = field(default_factory=list)
    mops_summary: list[str] = field(default_factory=list)
    news_items: list[dict[str, str]] = field(default_factory=list)
    bad_news_hits: list[str] = field(default_factory=list)


def get_taiwan_now() -> datetime:
    try:
        tz = ZoneInfo("Asia/Taipei")
    except ZoneInfoNotFoundError:
        tz = timezone(timedelta(hours=8), name="Asia/Taipei")
    return datetime.now(tz)


def configure_matplotlib_chinese_font() -> str:
    """Configure Matplotlib with CJK fonts (Ubuntu Noto CJK first, Windows fallback)."""
    preferred_fonts = [
        "Noto Sans CJK TC",
        "Noto Sans TC",
        "WenQuanYi Zen Hei",
        "Microsoft JhengHei",
        "PingFang TC",
        "SimHei",
        "DejaVu Sans",
    ]

    # Ensure system CJK fonts on Linux are registered in fontManager
    for font_dir in ("/usr/share/fonts/opentype/noto", "/usr/share/fonts/truetype/noto", "/usr/share/fonts"):
        dir_path = Path(font_dir)
        if dir_path.exists():
            for ext in ("*.ttc", "*.ttf", "*.otf"):
                for fp in dir_path.rglob(ext):
                    if any(k in fp.name.lower() for k in ("noto", "cjk", "wqy", "zenhei")):
                        try:
                            fm.fontManager.addfont(str(fp))
                        except Exception:
                            pass

    installed = {f.name for f in fm.fontManager.ttflist}
    chosen_list: list[str] = []
    for name in preferred_fonts:
        if name in installed:
            chosen_list.append(name)
        else:
            # Partial match e.g. "Noto Sans CJK TC Regular"
            for inst in installed:
                if name.lower() in inst.lower() and inst not in chosen_list:
                    chosen_list.append(inst)

    if not chosen_list:
        chosen_list = preferred_fonts

    plt.rcParams["font.family"] = "sans-serif"
    plt.rcParams["font.sans-serif"] = chosen_list + ["DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    return chosen_list[0]


def parse_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        if math.isnan(value) or math.isinf(value):
            return None
        return float(value)
    text = str(value).strip()
    if not text or text in {"-", "--", "---", "N/A", "nan", "NaN", "None"}:
        return None
    cleaned = (
        text.replace(",", "")
        .replace("%", "")
        .replace("+", "")
        .replace("元", "")
        .strip()
    )
    try:
        num = float(cleaned)
        if math.isnan(num) or math.isinf(num):
            return None
        return num
    except ValueError:
        return None


def parse_roc_or_iso_date(raw: str) -> str:
    """Normalize ROC date (e.g. '115/06/15', '1150615') or ISO date to YYYY-MM-DD."""
    text = str(raw or "").strip()
    if not text or text in {"-", "--"}:
        return ""
    if "/" in text:
        parts = text.split("/")
        if len(parts) == 3 and all(p.strip().isdigit() for p in parts):
            y = int(parts[0].strip())
            if y < 1911:
                y += 1911
            return f"{y:04d}-{int(parts[1]):02d}-{int(parts[2]):02d}"
    if "-" in text and len(text) >= 8:
        parts = text.split("-")
        if len(parts) == 3 and parts[0].isdigit():
            y = int(parts[0])
            if y < 1911:
                y += 1911
            return f"{y:04d}-{int(parts[1]):02d}-{int(parts[2]):02d}"
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) == 7:
        y = int(digits[:3]) + 1911
        return f"{y:04d}-{digits[3:5]}-{digits[5:7]}"
    if len(digits) == 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return text


def compute_years_to_maturity(due_date_str: str, ref_dt: datetime) -> float:
    norm = parse_roc_or_iso_date(due_date_str)
    if not norm or len(norm) < 10:
        return 2.0
    try:
        due = datetime.strptime(norm[:10], "%Y-%m-%d").date()
        delta_days = (due - ref_dt.date()).days
        return max(0.05, delta_days / 365.0)
    except ValueError:
        return 2.0


def load_my_watchlist(csv_path: str | Path = DEFAULT_WATCHLIST_PATH) -> dict[str, WatchlistEntry]:
    """Load my_watchlist.csv keyed by cb_id."""
    path = Path(csv_path)
    if not path.exists():
        return {}
    entries: dict[str, WatchlistEntry] = {}
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if not row:
                continue
            norm = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items() if k}
            cb_id = norm.get("cb_id", "")
            if not cb_id or cb_id.startswith("#"):
                continue
            tcri_val = parse_float(norm.get("tcri"))
            entries[cb_id] = WatchlistEntry(
                cb_id=cb_id,
                cb_name=norm.get("cb_name", cb_id),
                conv_price=parse_float(norm.get("conv_price")),
                due_date=parse_roc_or_iso_date(norm.get("due_date", "")),
                tcri=tcri_val if tcri_val is not None else 5.0,
            )
    return entries


def get_tpex_reference_date() -> datetime:
    """HEAD https://www.tpex.org.tw/zh-tw/ to align reference date with TPEx server."""
    tw_tz = timezone(timedelta(hours=8))
    try:
        resp = requests.head(
            TPEX_BASE_HEAD_URL,
            headers=HTTP_HEADERS,
            timeout=10,
            allow_redirects=True,
            verify=False,
        )
        date_hdr = resp.headers.get("Date")
        if date_hdr:
            parsed = email.utils.parsedate_to_datetime(date_hdr)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            dt_tw = parsed.astimezone(tw_tz)
            _record_diag(f"[tpex] Server ref date: {dt_tw.strftime('%Y-%m-%d %H:%M')}")
            return dt_tw
    except Exception as exc:
        _record_diag(f"[tpex] HEAD ref failed: {type(exc).__name__}")
    return get_taiwan_now()


def _clean_csv_cell(val: str) -> str:
    s = str(val or "").strip()
    if s.startswith('="') and s.endswith('"'):
        s = s[2:-1].strip()
    elif s.startswith("=") and len(s) > 1:
        s = s.lstrip("=").strip().strip('"').strip()
    return s


def _download_tpex_csv_rows(url: str, timeout: int = REQUEST_TIMEOUT_SECONDS) -> list[list[str]] | None:
    short_name = url.split("/")[-1].split("?")[0]
    try:
        resp = requests.get(url, headers=HTTP_HEADERS, timeout=timeout, verify=False)
        if resp.status_code != 200 or not resp.content or len(resp.content) < 200:
            _record_diag(f"[tpex] HTTP {resp.status_code} ({len(resp.content or b'')}B) for {short_name}")
            return None
        text = resp.content.decode("cp950", errors="replace")
        if "代號" not in text and "名稱" not in text:
            text_utf8 = resp.content.decode("utf-8", errors="replace")
            if "代號" in text_utf8 or "名稱" in text_utf8:
                text = text_utf8
        if "<html" in text[:400].lower() or "<!doctype" in text[:400].lower():
            m_title = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
            snippet = (m_title.group(1).strip() if m_title else text[:100].replace("\n", " "))
            _record_diag(f"[tpex] HTML response for {short_name}: {snippet[:90]}")
            return None
        rows = [[_clean_csv_cell(c) for c in row] for row in csv.reader(io.StringIO(text))]
        if len(rows) < 3:
            _record_diag(f"[tpex] Too few rows ({len(rows)}) for {short_name}")
            return None
        return rows
    except Exception as exc:
        _record_diag(f"[tpex] Request error for {short_name}: {type(exc).__name__}: {str(exc)[:100]}")
        return None


def _find_header_index(rows: list[list[str]], required_keywords: tuple[str, ...]) -> int | None:
    for idx, row in enumerate(rows[:15]):
        joined = ",".join(c.strip() for c in row)
        if all(kw in joined for kw in required_keywords):
            return idx
    return None


def parse_tpex_daily_quotes_csv(rows: list[list[str]], trade_date: str) -> dict[str, TPExDailyQuote]:
    """Parse TPEx RSTA3104 / RSta0113 cp950 CSV rows into TPExDailyQuote dict."""
    hdr_idx = _find_header_index(rows, ("代號", "名稱"))
    if hdr_idx is None:
        hdr_idx = _find_header_index(rows, ("代號", "簡稱"))
    if hdr_idx is None:
        hdr_idx = _find_header_index(rows, ("代號", "收盤"))
    if hdr_idx is None:
        return {}
    headers = [c.strip().replace(" ", "") for c in rows[hdr_idx]]

    def col_idx(candidates: tuple[str, ...]) -> int | None:
        for cand in candidates:
            for i, h in enumerate(headers):
                if cand in h:
                    return i
        return None

    idx_code = col_idx(("債券代號", "代號"))
    idx_name = col_idx(("債券簡稱", "簡稱", "名稱"))
    idx_close = col_idx(("收盤", "收盤價"))
    idx_ref = col_idx(("參考價", "日參考價", "昨收", "開盤"))
    idx_vol_gen = col_idx(("一般交易成交張數", "一般成交張數", "成交張數", "成交單位", "單位"))
    idx_vol_neg = col_idx(("議價交易成交張數", "議價成交張數", "議價張數"))

    if idx_code is None:
        return {}

    quotes: dict[str, TPExDailyQuote] = {}
    for row in rows[hdr_idx + 1 :]:
        if len(row) <= idx_code:
            continue
        cb_id = _clean_csv_cell(row[idx_code])
        if not re.match(r"^[0-9A-Za-z]{4,6}$", cb_id):
            continue
        name = _clean_csv_cell(row[idx_name]) if idx_name is not None and idx_name < len(row) else cb_id
        close_val = parse_float(_clean_csv_cell(row[idx_close])) if idx_close is not None and idx_close < len(row) else None
        ref_val = parse_float(_clean_csv_cell(row[idx_ref])) if idx_ref is not None and idx_ref < len(row) else None
        effective_price = close_val if (close_val is not None and close_val > 0) else ref_val
        if effective_price is None or effective_price <= 0:
            continue

        vol_gen = parse_float(_clean_csv_cell(row[idx_vol_gen])) if idx_vol_gen is not None and idx_vol_gen < len(row) else 0.0
        vol_neg = parse_float(_clean_csv_cell(row[idx_vol_neg])) if idx_vol_neg is not None and idx_vol_neg < len(row) else 0.0
        total_vol = (vol_gen or 0.0) + (vol_neg or 0.0)

        quotes[cb_id] = TPExDailyQuote(
            cb_id=cb_id,
            cb_name=name or cb_id,
            cb_price=effective_price,
            ref_price=ref_val,
            cb_volume=total_vol,
            trade_date=trade_date,
        )
    return quotes


def parse_tpex_dashboard_csv(rows: list[list[str]]) -> dict[str, TPExDashboardInfo]:
    """Parse TPEx RSdrs001 public CB dashboard cp950 CSV rows."""
    hdr_idx = _find_header_index(rows, ("代號", "轉換價"))
    if hdr_idx is None:
        hdr_idx = _find_header_index(rows, ("債券代號",))
    if hdr_idx is None:
        return {}
    headers = [c.strip().replace(" ", "") for c in rows[hdr_idx]]

    def col_idx(candidates: tuple[str, ...]) -> int | None:
        for cand in candidates:
            for i, h in enumerate(headers):
                if cand in h:
                    return i
        return None

    idx_code = col_idx(("債券代號", "轉換公司債代號", "代號"))
    idx_name = col_idx(("債券簡稱", "簡稱", "名稱"))
    idx_stock = col_idx(("標的股代號", "發行公司代號", "股票代號", "母股代號"))
    idx_conv = col_idx(("最新轉換價格", "轉換價格", "轉換價"))
    idx_due = col_idx(("到期日", "發行到期日"))
    idx_call = col_idx(("強制贖回起日", "強贖起日", "提前贖回起日", "最近強制贖回"))
    idx_delist = col_idx(("終止櫃檯買賣日", "終止掛牌日", "下櫃日"))
    idx_out_pct = col_idx(("流通在外餘額比率", "餘額比率", "未轉換餘額比率"))
    idx_ref_stock = col_idx(("參考股價", "標的股參考價", "標的收盤價"))

    if idx_code is None or idx_conv is None:
        return {}

    dashboard: dict[str, TPExDashboardInfo] = {}
    for row in rows[hdr_idx + 1 :]:
        if len(row) <= max(idx_code, idx_conv):
            continue
        cb_id = _clean_csv_cell(row[idx_code])
        if not re.match(r"^[0-9A-Za-z]{4,6}$", cb_id):
            continue
        conv_price = parse_float(_clean_csv_cell(row[idx_conv]))
        if conv_price is None or conv_price <= 0:
            continue

        cb_name = _clean_csv_cell(row[idx_name]) if idx_name is not None and idx_name < len(row) else cb_id
        stock_id = (
            _clean_csv_cell(row[idx_stock])
            if idx_stock is not None and idx_stock < len(row) and _clean_csv_cell(row[idx_stock])
            else cb_id[:4]
        )
        due_date = (
            parse_roc_or_iso_date(_clean_csv_cell(row[idx_due]))
            if idx_due is not None and idx_due < len(row)
            else ""
        )
        call_start = (
            parse_roc_or_iso_date(_clean_csv_cell(row[idx_call]))
            if idx_call is not None and idx_call < len(row)
            else ""
        )
        delist_date = (
            parse_roc_or_iso_date(_clean_csv_cell(row[idx_delist]))
            if idx_delist is not None and idx_delist < len(row)
            else ""
        )
        out_pct = (
            parse_float(_clean_csv_cell(row[idx_out_pct]))
            if idx_out_pct is not None and idx_out_pct < len(row)
            else None
        )
        ref_stock = (
            parse_float(_clean_csv_cell(row[idx_ref_stock]))
            if idx_ref_stock is not None and idx_ref_stock < len(row)
            else None
        )

        dashboard[cb_id] = TPExDashboardInfo(
            cb_id=cb_id,
            cb_name=cb_name or cb_id,
            stock_id=stock_id,
            conv_price=conv_price,
            due_date=due_date,
            call_start_date=call_start,
            delist_date=delist_date,
            outstanding_pct=out_pct,
            ref_stock_price=ref_stock,
        )
    return dashboard


def _fetch_tpex_openapi_cb_fallback(
    base_dt: datetime,
) -> tuple[dict[str, TPExDailyQuote], dict[str, TPExDashboardInfo], str]:
    """Discover and fetch CB daily quotes & public info from TPEx Official OpenAPI JSON."""
    quotes: dict[str, TPExDailyQuote] = {}
    dashboard: dict[str, TPExDashboardInfo] = {}
    found_date = ""

    try:
        r_sw = requests.get(
            TPEX_OPENAPI_SWAGGER_URL, headers=HTTP_HEADERS, timeout=15, verify=False
        )
        if r_sw.status_code != 200:
            _record_diag(f"[tpex-openapi] swagger HTTP {r_sw.status_code}")
            return quotes, dashboard, found_date
        sw_text = r_sw.text.strip()
        if not sw_text.startswith("{"):
            _record_diag(f"[tpex-openapi] Non-JSON swagger response: {sw_text[:80]}")
            return quotes, dashboard, found_date
        paths = r_sw.json().get("paths", {}) or {}
        cb_paths: list[tuple[str, str]] = []
        for p_path, p_obj in paths.items():
            summary = str((p_obj.get("get") or {}).get("summary", ""))
            low_p = p_path.lower()
            if "warrant" in low_p or "權證" in summary or "牛熊證" in summary:
                continue
            if any(k in summary for k in ("轉換", "轉(交)換", "可轉債", "交換債", "轉債")) or (
                any(k in low_p for k in ("_cb", "cb_", "bond_", "/bond", "rsdrs", "rsta"))
            ):
                cb_paths.append((p_path, summary))
        _record_diag(
            f"[tpex-openapi] Discovered {len(cb_paths)} bond/CB endpoints: "
            f"{[(p, s[:18]) for p, s in cb_paths[:16]]}"
        )

        for p_path, summary in cb_paths:
            full_url = f"https://www.tpex.org.tw/openapi{p_path}" if p_path.startswith("/v1") else f"{TPEX_OPENAPI_BASE_URL}{p_path}"
            try:
                r_ep = requests.get(full_url, headers=HTTP_HEADERS, timeout=15, verify=False)
                if r_ep.status_code != 200:
                    continue
                data = r_ep.json()
                if not isinstance(data, list) or not data:
                    continue
                sample_keys = list(data[0].keys())[:10] if isinstance(data[0], dict) else []
                _record_diag(f"[tpex-openapi] {p_path} ({summary[:25]}): {len(data)} rows, keys={sample_keys}")

                for rec in data:
                    if not isinstance(rec, dict):
                        continue
                    cid = _pick_field(
                        rec,
                        ("BondCode", "Code", "SecuritiesCompanyCode", "債券代號", "轉換公司債代號", "代號"),
                    )
                    if not re.match(r"^[0-9A-Za-z]{5,6}$", cid):
                        continue
                    cname = _pick_field(rec, ("BondName", "Name", "債券簡稱", "簡稱", "名稱")) or cid
                    t_date_raw = _pick_field(rec, ("Date", "TradingDate", "資料日期", "日期"))
                    t_date = parse_roc_or_iso_date(t_date_raw) or base_dt.strftime("%Y-%m-%d")

                    close_p = parse_float(_pick_field(rec, ("Close", "ClosingPrice", "收盤", "收盤價")))
                    ref_p = parse_float(_pick_field(rec, ("ReferencePrice", "RefPrice", "參考價", "日參考價")))
                    eff_p = close_p if (close_p and close_p > 0) else ref_p
                    if eff_p and eff_p > 0 and cid not in quotes:
                        vol_gen = parse_float(
                            _pick_field(rec, ("TradeVolume", "TradingUnits", "Volume", "一般交易成交張數", "成交張數", "單位"))
                        ) or 0.0
                        vol_neg = parse_float(_pick_field(rec, ("NegotiatedVolume", "議價交易成交張數"))) or 0.0
                        quotes[cid] = TPExDailyQuote(
                            cb_id=cid,
                            cb_name=cname,
                            cb_price=eff_p,
                            ref_price=ref_p,
                            cb_volume=vol_gen + vol_neg,
                            trade_date=t_date,
                        )
                        if not found_date:
                            found_date = t_date

                    conv_p = parse_float(_pick_field(rec, ("ConversionPrice", "LatestConversionPrice", "最新轉換價格", "轉換價格", "轉換價")))
                    if conv_p and conv_p > 0 and cid not in dashboard:
                        sid = _pick_field(rec, ("UnderlyingStockCode", "CompanyCode", "標的股代號", "發行公司代號", "股票代號")) or cid[:4]
                        due = parse_roc_or_iso_date(_pick_field(rec, ("MaturityDate", "DueDate", "到期日")))
                        call_s = parse_roc_or_iso_date(_pick_field(rec, ("CallStartDate", "強制贖回起日", "強贖起日")))
                        delist = parse_roc_or_iso_date(_pick_field(rec, ("DelistDate", "終止櫃檯買賣日", "終止掛牌日")))
                        out_pct = parse_float(_pick_field(rec, ("OutstandingRatio", "流通在外餘額比率", "餘額比率")))
                        ref_stk = parse_float(_pick_field(rec, ("RefStockPrice", "參考股價")))
                        dashboard[cid] = TPExDashboardInfo(
                            cb_id=cid,
                            cb_name=cname,
                            stock_id=sid,
                            conv_price=conv_p,
                            due_date=due,
                            call_start_date=call_s,
                            delist_date=delist,
                            outstanding_pct=out_pct,
                            ref_stock_price=ref_stk,
                        )
            except Exception as ep_exc:
                _record_diag(f"[tpex-openapi] {p_path} error: {type(ep_exc).__name__}")
    except Exception as exc:
        _record_diag(f"[tpex-openapi] Swagger failed: {type(exc).__name__}: {str(exc)[:80]}")

    return quotes, dashboard, found_date


def _fetch_finmind_cb_fallback(
    base_dt: datetime,
) -> tuple[dict[str, TPExDailyQuote], dict[str, TPExDashboardInfo], str]:
    """Fallback to FinMind public CB datasets if TPEx endpoints are unavailable."""
    quotes: dict[str, TPExDailyQuote] = {}
    dashboard: dict[str, TPExDashboardInfo] = {}
    found_date = ""

    try:
        r_info = requests.get(
            FINMIND_API_URL,
            params={"dataset": "TaiwanStockConvertibleBondInfo"},
            headers=HTTP_HEADERS,
            timeout=15,
            verify=False,
        )
        if r_info.status_code == 200:
            payload = r_info.json()
            rows_info = payload.get("data", []) or []
            for item in rows_info:
                cid = str(item.get("cb_id", "")).strip()
                cp = parse_float(item.get("ConversionPrice") or item.get("InitialPricePerShare"))
                if cid and cp and cp > 0:
                    cname = str(item.get("cb_name", "") or cid).strip()
                    due = parse_roc_or_iso_date(str(item.get("DueDate", "") or ""))
                    sid = str(item.get("stock_id", "") or "").strip() or cid[:4]
                    dashboard[cid] = TPExDashboardInfo(
                        cb_id=cid,
                        cb_name=cname,
                        stock_id=sid,
                        conv_price=cp,
                        due_date=due,
                        call_start_date="",
                        delist_date="",
                        outstanding_pct=None,
                        ref_stock_price=None,
                    )
            _record_diag(
                f"[finmind] Info HTTP 200: {len(dashboard)} parsed (msg={payload.get('msg', 'ok')})"
            )
        else:
            _record_diag(f"[finmind] Info HTTP {r_info.status_code}: {r_info.text[:80]}")
    except Exception as exc:
        _record_diag(f"[finmind] Info error: {type(exc).__name__}")

    try:
        start_str = (base_dt - timedelta(days=14)).strftime("%Y-%m-%d")
        r_daily = requests.get(
            FINMIND_API_URL,
            params={"dataset": "TaiwanStockConvertibleBondDaily", "start_date": start_str},
            headers=HTTP_HEADERS,
            timeout=15,
            verify=False,
        )
        if r_daily.status_code == 200:
            payload_d = r_daily.json()
            rows = payload_d.get("data", []) or []
            if rows:
                latest_dt = max(str(r.get("date", "")) for r in rows if r.get("date"))
                found_date = latest_dt
                for r in rows:
                    if str(r.get("date", "")) != latest_dt:
                        continue
                    cid = str(r.get("cb_id", "")).strip()
                    cprice = parse_float(r.get("close"))
                    if not cid or not cprice or cprice <= 0:
                        continue
                    cvol = parse_float(r.get("unit")) or 0.0
                    quotes[cid] = TPExDailyQuote(
                        cb_id=cid,
                        cb_name=str(r.get("cb_name", "") or cid).strip(),
                        cb_price=cprice,
                        ref_price=cprice,
                        cb_volume=cvol,
                        trade_date=latest_dt,
                    )
                _record_diag(f"[finmind] Loaded {len(quotes)} daily quotes from {latest_dt}")
            else:
                _record_diag(f"[finmind] Daily HTTP 200 empty (msg={payload_d.get('msg', '')})")
        else:
            _record_diag(f"[finmind] Daily HTTP {r_daily.status_code}: {r_daily.text[:80]}")
    except Exception as exc:
        _record_diag(f"[finmind] Daily error: {type(exc).__name__}")

    return quotes, dashboard, found_date


def fetch_tpex_trading_day_csvs(
    ref_date: datetime | None = None,
) -> tuple[dict[str, TPExDailyQuote], dict[str, TPExDashboardInfo], str]:
    """Search backwards up to 14 calendar days (skipping Sat/Sun) for latest TPEx CB CSVs."""
    base_dt = ref_date or get_tpex_reference_date()
    daily_quotes: dict[str, TPExDailyQuote] = {}
    dashboard: dict[str, TPExDashboardInfo] = {}
    found_date = ""

    for offset in range(0, 15):
        candidate = base_dt - timedelta(days=offset)
        if candidate.weekday() >= 5:
            continue
        year = candidate.strftime("%Y")
        ym = candidate.strftime("%Y%m")
        ymd = candidate.strftime("%Y%m%d")
        iso_date = candidate.strftime("%Y-%m-%d")
        roc_date = f"{candidate.year - 1911}/{candidate.strftime('%m/%d')}"

        if not daily_quotes:
            daily_urls = (
                TPEX_CB_DAILY_RSTA3104.format(year=year, ym=ym, ymd=ymd),
                TPEX_CB_DAILY_RSTA0113.format(year=year, ym=ym, ymd=ymd),
                TPEX_CB_DAILY_PHP.format(roc_date=roc_date),
            )
            for url in daily_urls:
                rows = _download_tpex_csv_rows(url)
                if rows:
                    parsed = parse_tpex_daily_quotes_csv(rows, iso_date)
                    if parsed:
                        daily_quotes = parsed
                        found_date = iso_date
                        _record_diag(f"[tpex] Loaded {len(parsed)} daily CB quotes from {iso_date}")
                        break

        if not dashboard:
            dash_rows = _download_tpex_csv_rows(
                TPEX_CB_PUBLIC_RSDRS001.format(year=year, ym=ym, ymd=ymd)
            )
            if dash_rows:
                parsed_dash = parse_tpex_dashboard_csv(dash_rows)
                if parsed_dash:
                    dashboard = parsed_dash
                    if not found_date:
                        found_date = iso_date
                    _record_diag(f"[tpex] Loaded {len(parsed_dash)} dashboard CB records from {iso_date}")

        if daily_quotes and dashboard:
            break

    if not daily_quotes or not dashboard:
        oa_quotes, oa_dash, oa_date = _fetch_tpex_openapi_cb_fallback(base_dt)
        if not daily_quotes and oa_quotes:
            daily_quotes = oa_quotes
            if not found_date:
                found_date = oa_date
        if not dashboard and oa_dash:
            dashboard = oa_dash

    if not daily_quotes or not dashboard:
        fm_quotes, fm_dash, fm_date = _fetch_finmind_cb_fallback(base_dt)
        if not daily_quotes and fm_quotes:
            daily_quotes = fm_quotes
            if not found_date:
                found_date = fm_date
        if not dashboard and fm_dash:
            dashboard = fm_dash

    return daily_quotes, dashboard, found_date


def fetch_historical_called_cases() -> list[str]:
    """Probe historical TPEx RSdrs001 snapshots (20260615, 20251015) for forced-call case context."""
    cases: list[str] = []
    for ymd in HISTORICAL_CALL_DATES:
        url = TPEX_CB_PUBLIC_RSDRS001.format(year=ymd[:4], ym=ymd[:6], ymd=ymd)
        rows = _download_tpex_csv_rows(url, timeout=10)
        if not rows:
            continue
        parsed = parse_tpex_dashboard_csv(rows)
        for info in parsed.values():
            if info.call_start_date or info.delist_date:
                cases.append(
                    f"{info.cb_id} {info.cb_name}（強贖起日：{info.call_start_date or '—'} / 終止掛牌：{info.delist_date or '—'}）"
                )
            if len(cases) >= 6:
                return cases
    return cases


def _fetch_yf_history(symbol: str, period: str = "3mo") -> pd.DataFrame | None:
    if yf is None:
        return None
    try:
        hist = yf.Ticker(symbol).history(period=period, interval="1d", auto_adjust=False)
        if hist is None or hist.empty or "Close" not in hist.columns:
            return None
        hist = hist.dropna(subset=["Close"])
        return hist if not hist.empty else None
    except Exception:
        return None


def _series_to_float_list(series: Any) -> list[float]:
    n = len(series)
    out: list[float] = []
    for i in range(n):
        v = parse_float(series.iloc[i])
        if v is not None and v > 0:
            out.append(v)
    return out


def _extract_dates_list(hist: Any, length: int) -> list[str]:
    idx = getattr(hist, "index", None)
    if idx is None:
        return [""] * length
    dates: list[str] = []
    try:
        for item in idx:
            if hasattr(item, "strftime"):
                dates.append(item.strftime("%Y-%m-%d"))
            else:
                dates.append(str(item)[:10])
    except Exception:
        return [""] * length
    if len(dates) < length:
        dates.extend([""] * (length - len(dates)))
    return dates[:length]


def fetch_yfinance_cb_price(cb_id: str) -> float | None:
    """Secondary CB close lookup via Yahoo Finance ({cb_id}.TWO / .TW, period=1mo)."""
    for suffix in (".TWO", ".TW"):
        hist = _fetch_yf_history(f"{cb_id}{suffix}", period="1mo")
        if hist is not None and not hist.empty:
            val = parse_float(hist["Close"].iloc[-1])
            if val is not None and val > 0:
                return val
    return None


def fetch_cb_history_yfinance(cb_id: str) -> tuple[list[float], list[str]]:
    """Fetch 6-month daily CB closes & dates via yfinance for prior-high comparison."""
    for suffix in (".TWO", ".TW"):
        hist = _fetch_yf_history(f"{cb_id}{suffix}", period="6mo")
        if hist is None or hist.empty:
            hist = _fetch_yf_history(f"{cb_id}{suffix}", period="3mo")
        if hist is not None and len(hist) >= 10:
            closes = _series_to_float_list(hist["Close"].astype(float))
            dates = _extract_dates_list(hist, len(closes))
            if closes:
                return closes, dates
    return [], []


def fetch_stock_metrics_yfinance(
    stock_id: str,
    conv_price: float,
    fallback_ref_price: float | None = None,
) -> tuple[float | None, float | None, float, int, str, list[float], list[str]]:
    """Fetch underlying stock daily K via yfinance (6mo/3mo, >=15 bars) and compute metrics.

    Returns (stock_price, ma20, vol_ratio, days_above_130, source, closes_list, dates_list).
    """
    code = str(stock_id or "").strip()
    if not code:
        return None, None, 1.0, 0, "無母股代號", [], []

    suffix_order = (".TWO", ".TW") if code in KNOWN_TWO_STOCKS else (".TW", ".TWO")
    call_threshold = conv_price * 1.30 if conv_price > 0 else None

    for suffix in suffix_order:
        symbol = f"{code}{suffix}"
        hist = _fetch_yf_history(symbol, period="6mo")
        if hist is None or len(hist) < 15:
            hist = _fetch_yf_history(symbol, period="3mo")
        if hist is None or len(hist) < 15:
            continue

        closes = hist["Close"].astype(float)
        latest_price = parse_float(closes.iloc[-1])
        if latest_price is None or latest_price <= 0:
            continue

        ma20 = parse_float(closes.tail(20).mean()) if len(closes) >= 20 else parse_float(closes.mean())

        vol_ratio = 1.0
        if "Volume" in hist.columns:
            vols = hist["Volume"].dropna().astype(float)
            if len(vols) >= 6:
                latest_vol = parse_float(vols.iloc[-1]) or 0.0
                avg_vol = parse_float(vols.iloc[-21:-1].mean() if len(vols) > 21 else vols.iloc[:-1].mean())
                if avg_vol and avg_vol > 0:
                    vol_ratio = latest_vol / avg_vol

        days_above_130 = 0
        if call_threshold and call_threshold > 0:
            recent_30 = closes.tail(30)
            days_above_130 = int((recent_30 >= call_threshold).sum())

        close_list = _series_to_float_list(closes)
        date_list = _extract_dates_list(hist, len(close_list))
        return latest_price, ma20, vol_ratio, days_above_130, f"yfinance ({symbol})", close_list, date_list

    if fallback_ref_price is not None and fallback_ref_price > 0:
        days_130 = 1 if (call_threshold and fallback_ref_price >= call_threshold) else 0
        return fallback_ref_price, None, 1.0, days_130, "TPEx 參考股價", [], []

    return None, None, 1.0, 0, "無法取得現股報價", [], []


def detect_prior_high_with_pullback(
    closes: list[float],
    dates: list[str] | None = None,
    min_pullback_pct: float = 10.0,
) -> tuple[float | None, str, float | None]:
    """Find the most recent local peak that subsequently experienced >= min_pullback_pct pullback.

    Returns (prev_high_price, prev_high_date, max_pullback_pct_negative).
    """
    n = len(closes)
    if n < 8:
        return None, "", None

    date_seq = dates if (dates and len(dates) == n) else [""] * n
    best_idx: int | None = None
    best_peak: float | None = None
    best_pullback: float | None = None

    # Scan candidate peaks up to n-3 so there is room for pullback and recovery/breakout
    for i in range(0, n - 2):
        peak = closes[i]
        if peak <= 0:
            continue
        win_start = max(0, i - 4)
        win_end = min(n - 1, i + 5)
        if peak < max(closes[win_start:win_end]):
            continue

        # Minimum trough occurring after this peak and before today
        subsequent = closes[i + 1 : n - 1]
        if not subsequent:
            continue
        trough = min(subsequent)
        pullback_pct = ((peak - trough) / peak) * 100.0
        if pullback_pct >= min_pullback_pct:
            best_idx = i
            best_peak = peak
            best_pullback = -round(pullback_pct, 2)

    if best_idx is None or best_peak is None:
        return None, "", None
    return best_peak, date_seq[best_idx], best_pullback


def evaluate_breakout_and_cb_lag(
    stock_price: float,
    stock_closes: list[float],
    stock_dates: list[str],
    cb_price: float,
    cb_closes: list[float],
    cb_dates: list[str],
) -> dict[str, Any]:
    """Evaluate: stock just broke prior high (>=10% pullback) while CB has NOT broken prior high."""
    s_closes = list(stock_closes)
    if s_closes and abs(s_closes[-1] - stock_price) > 1e-6:
        s_closes[-1] = stock_price

    s_high, s_high_date, s_pullback = detect_prior_high_with_pullback(
        s_closes, stock_dates, min_pullback_pct=10.0
    )

    s_vs_high_pct: float | None = None
    s_just_broke = False
    if s_high and s_high > 0:
        s_vs_high_pct = ((stock_price - s_high) / s_high) * 100.0
        recent_below = any(c <= s_high for c in s_closes[max(0, len(s_closes) - 6) : -1])
        if 0.0 < s_vs_high_pct <= 8.0 and (recent_below or len(s_closes) < 6):
            s_just_broke = True

    c_closes = list(cb_closes)
    if c_closes and cb_price > 0:
        c_closes[-1] = cb_price

    c_high, c_high_date, _ = detect_prior_high_with_pullback(
        c_closes, cb_dates, min_pullback_pct=10.0
    )
    if c_high is None and len(c_closes) >= 10:
        # CBs have a 100-par bond floor so pullbacks are shallower than underlying stocks; fall back to >=3% pullback
        c_high, c_high_date, _ = detect_prior_high_with_pullback(
            c_closes, cb_dates, min_pullback_pct=3.0
        )

    c_vs_high_pct: float | None = None
    c_not_broken = False
    if c_high and c_high > 0 and cb_price > 0:
        c_vs_high_pct = ((cb_price - c_high) / c_high) * 100.0
        c_not_broken = cb_price < c_high

    if s_just_broke and c_not_broken:
        signal = "⚡母股破前高・CB未過(建議權證)"
    elif s_just_broke and (c_high is not None and not c_not_broken):
        signal = "▲母股破前高(CB已同步)"
    elif s_just_broke:
        signal = "▲母股破前高(CB前高資料缺)"
    elif s_vs_high_pct is not None and -3.0 <= s_vs_high_pct <= 0.0 and c_not_broken:
        signal = "👀母股逼近前高(CB未過)"
    else:
        signal = "—"

    return {
        "stock_prev_high": s_high,
        "stock_prev_high_date": s_high_date,
        "stock_pullback_pct": s_pullback,
        "stock_vs_prev_high_pct": s_vs_high_pct,
        "stock_just_broke_prev_high": s_just_broke,
        "cb_prev_high": c_high,
        "cb_prev_high_date": c_high_date,
        "cb_vs_prev_high_pct": c_vs_high_pct,
        "cb_not_broken_prev_high": c_not_broken,
        "warrant_opportunity_signal": signal,
    }


_WARRANT_MARKET_CACHE: dict[str, list[dict[str, Any]]] = {}


def _fetch_twse_rwd_warrants() -> list[dict[str, Any]]:
    """Fetch TWSE daily warrant summary from official RWD endpoint."""
    rows_out: list[dict[str, Any]] = []
    try:
        resp = requests.get(
            "https://www.twse.com.tw/rwd/zh/warrant/stock",
            params={"response": "json"},
            headers=HTTP_HEADERS,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        if resp.status_code != 200:
            return []
        payload = resp.json()
        fields = payload.get("fields") or []
        data = payload.get("data") or []
        if not fields or not data:
            return []
        for row in data:
            if not isinstance(row, list) or len(row) != len(fields):
                continue
            item = {str(fields[i]).strip(): str(row[i]).strip() for i in range(len(fields))}
            item["_market"] = "TWSE"
            rows_out.append(item)
    except Exception as exc:
        print(f"[warrant] TWSE RWD warrant fetch failed: {exc}")
    return rows_out


def _fetch_twse_openapi_warrants() -> list[dict[str, Any]]:
    """Fetch TWSE warrant OpenAPI (t187ap42_L + basic info discovered via swagger)."""
    rows_out: list[dict[str, Any]] = []
    vol_map: dict[str, float] = {}
    try:
        r_vol = requests.get(
            "https://openapi.twse.com.tw/v1/opendata/t187ap42_L",
            headers=HTTP_HEADERS,
            timeout=15,
        )
        if r_vol.status_code == 200 and isinstance(r_vol.json(), list):
            for rec in r_vol.json():
                wcode = str(rec.get("權證代號") or "").strip()
                qty = parse_float(rec.get("成交數量")) or 0.0
                if wcode:
                    # t187ap42_L reports shares; convert to 1000-share lots if >=1000
                    vol_map[wcode] = qty / 1000.0 if qty >= 1000 else qty
    except Exception:
        pass

    try:
        sw = requests.get(
            "https://openapi.twse.com.tw/v1/swagger.json",
            headers=HTTP_HEADERS,
            timeout=12,
        )
        if sw.status_code == 200:
            paths = sw.json().get("paths", {})
            for p_path, p_obj in paths.items():
                summary = str((p_obj.get("get") or {}).get("summary", ""))
                if "權證" in summary and ("基本" in summary or "收盤" in summary or "彙總" in summary):
                    if "t187ap36_L" in p_path:
                        continue
                    r_w = requests.get(
                        f"https://openapi.twse.com.tw/v1{p_path}",
                        headers=HTTP_HEADERS,
                        timeout=15,
                    )
                    if r_w.status_code == 200 and isinstance(r_w.json(), list):
                        for rec in r_w.json():
                            if isinstance(rec, dict):
                                wcode = str(
                                    rec.get("權證代號") or rec.get("代號") or ""
                                ).strip()
                                if wcode and wcode in vol_map and "成交張數" not in rec:
                                    rec["成交張數"] = vol_map[wcode]
                                rec["_market"] = "TWSE"
                                rows_out.append(rec)
                        if rows_out:
                            break
    except Exception as exc:
        print(f"[warrant] TWSE OpenAPI warrant discovery failed: {exc}")
    return rows_out


def _fetch_tpex_openapi_warrants() -> list[dict[str, Any]]:
    """Auto-discover and fetch TPEx OTC warrant basic + daily close quotes from OpenAPI."""
    rows_out: list[dict[str, Any]] = []
    try:
        sw = requests.get(
            "https://www.tpex.org.tw/openapi/swagger.json",
            headers=HTTP_HEADERS,
            timeout=12,
        )
        if sw.status_code != 200:
            return []
        paths = sw.json().get("paths", {})
        basic_paths: list[str] = []
        quote_paths: list[str] = []
        for p_path, p_obj in paths.items():
            summary = str((p_obj.get("get") or {}).get("summary", ""))
            low_p = p_path.lower()
            if "權證" in summary or "warrant" in low_p:
                if "收盤" in summary or "quote" in low_p or "daily" in low_p:
                    quote_paths.append(p_path)
                elif "基本" in summary or "basic" in low_p:
                    basic_paths.append(p_path)

        quote_map: dict[str, dict[str, Any]] = {}
        for qp in quote_paths[:2]:
            try:
                rq = requests.get(
                    f"https://www.tpex.org.tw/openapi{qp}" if qp.startswith("/v1") else f"https://www.tpex.org.tw/openapi/v1{qp}",
                    headers=HTTP_HEADERS,
                    timeout=15,
                )
                if rq.status_code == 200 and isinstance(rq.json(), list):
                    for rec in rq.json():
                        if not isinstance(rec, dict):
                            continue
                        wcode = str(
                            rec.get("WarrantCode") or rec.get("SecuritiesCompanyCode") or rec.get("代號") or rec.get("權證代號") or ""
                        ).strip()
                        if wcode:
                            quote_map[wcode] = rec
                    if quote_map:
                        break
            except Exception:
                continue

        for bp in basic_paths[:2]:
            try:
                rb = requests.get(
                    f"https://www.tpex.org.tw/openapi{bp}" if bp.startswith("/v1") else f"https://www.tpex.org.tw/openapi/v1{bp}",
                    headers=HTTP_HEADERS,
                    timeout=15,
                )
                if rb.status_code == 200 and isinstance(rb.json(), list):
                    for rec in rb.json():
                        if not isinstance(rec, dict):
                            continue
                        wcode = str(
                            rec.get("WarrantCode") or rec.get("Code") or rec.get("代號") or rec.get("權證代號") or ""
                        ).strip()
                        merged = dict(rec)
                        if wcode in quote_map:
                            merged.update(quote_map[wcode])
                        merged["_market"] = "TPEx"
                        rows_out.append(merged)
                    if rows_out:
                        break
            except Exception:
                continue

        if not rows_out and quote_map:
            for rec in quote_map.values():
                rec["_market"] = "TPEx"
                rows_out.append(rec)
    except Exception as exc:
        print(f"[warrant] TPEx OpenAPI warrant fetch failed: {exc}")
    return rows_out


def _get_all_market_warrants() -> list[dict[str, Any]]:
    if "all" in _WARRANT_MARKET_CACHE:
        return _WARRANT_MARKET_CACHE["all"]

    combined: list[dict[str, Any]] = []
    twse_rwd = _fetch_twse_rwd_warrants()
    if twse_rwd:
        combined.extend(twse_rwd)
    else:
        combined.extend(_fetch_twse_openapi_warrants())

    combined.extend(_fetch_tpex_openapi_warrants())
    _WARRANT_MARKET_CACHE["all"] = combined
    print(f"[warrant] Loaded {len(combined)} market warrant records.")
    return combined


def _pick_field(rec: dict[str, Any], candidates: tuple[str, ...]) -> str:
    for cand in candidates:
        for k, v in rec.items():
            if cand in str(k).replace(" ", ""):
                s = str(v or "").strip()
                if s:
                    return s
    return ""


def filter_short_term_liquid_warrants(
    stock_id: str,
    stock_price: float,
    executed_at: datetime,
    market_records: list[dict[str, Any]] | None = None,
    max_results: int = 5,
) -> list[WarrantCandidate]:
    """Screen real call warrants suitable for 1-3 day swing holding with good liquidity."""
    if not stock_id or stock_price <= 0:
        return []

    records = market_records if market_records is not None else _get_all_market_warrants()
    if not records:
        return []

    scored: list[tuple[float, WarrantCandidate]] = []
    for rec in records:
        underlying = _pick_field(rec, ("標的代號", "標的股票代號", "UnderlyingCode", "StockCode"))
        if underlying != stock_id:
            continue

        w_id = _pick_field(rec, ("權證代號", "WarrantCode", "SecuritiesCompanyCode", "代號"))
        w_name = _pick_field(rec, ("權證簡稱", "權證名稱", "WarrantName", "CompanyName", "名稱"))
        if not w_id:
            continue

        w_type = _pick_field(rec, ("權證類型", "類型", "認購/認售", "WarrantType", "Type"))
        if any(bad in (w_name + w_type) for bad in ("售", "Put", "put", "熊")):
            continue

        close_price = parse_float(_pick_field(rec, ("收盤價", "收盤", "成交價", "Close", "參考價")))
        vol_raw = parse_float(_pick_field(rec, ("成交張數", "成交量", "TradingVolume", "TradingShares", "成交股數")))
        if vol_raw is None:
            vol_lots = 0.0
        elif "股" in "".join(rec.keys()) and vol_raw >= 1000:
            vol_lots = vol_raw / 1000.0
        else:
            vol_lots = vol_raw

        strike = parse_float(_pick_field(rec, ("最新履約價", "履約價", "StrikePrice", "Strike")))
        ratio = parse_float(_pick_field(rec, ("最新行使比例", "行使比例", "ExerciseRatio", "Ratio")))
        due_raw = _pick_field(rec, ("最後交易日", "到期日", "MaturityDate", "ExpiryDate"))
        due_iso = parse_roc_or_iso_date(due_raw)
        issuer = _pick_field(rec, ("發行人", "Issuer")) or (w_name[:2] if len(w_name) >= 2 else "")
        market = str(rec.get("_market") or "TWSE")

        days_left: int | None = None
        if due_iso and len(due_iso) >= 10:
            try:
                due_dt = datetime.strptime(due_iso[:10], "%Y-%m-%d").date()
                days_left = (due_dt - executed_at.date()).days
            except ValueError:
                days_left = None

        # Short-term (1-3 days) & liquidity filter
        if days_left is not None and days_left < 45:
            continue
        if close_price is not None and not (0.30 <= close_price <= 5.50):
            continue
        if vol_lots < 50:
            continue

        moneyness_pct: float | None = None
        if strike and strike > 0:
            moneyness_pct = ((stock_price - strike) / strike) * 100.0
            if not (-15.0 <= moneyness_pct <= 12.0):
                continue

        est_leverage: float | None = None
        if close_price and close_price > 0 and ratio and ratio > 0:
            m_pct = moneyness_pct if moneyness_pct is not None else 0.0
            approx_delta = clamp(0.50 + m_pct / 40.0, 0.20, 0.85)
            est_leverage = (stock_price * ratio / close_price) * approx_delta

        liq_note = "高流動性" if vol_lots >= 200 else "流動性佳"
        if days_left is not None:
            liq_note += f" / 剩{days_left}天"

        score = min(vol_lots, 3000.0) / 30.0
        if moneyness_pct is not None:
            score += max(0.0, 25.0 - abs(moneyness_pct + 2.0))
        if days_left is not None:
            score += 15.0 if 60 <= days_left <= 150 else 5.0
        if close_price is not None and 0.50 <= close_price <= 2.50:
            score += 10.0

        scored.append(
            (
                score,
                WarrantCandidate(
                    warrant_id=w_id,
                    warrant_name=w_name or w_id,
                    underlying_id=stock_id,
                    issuer=issuer,
                    market=market,
                    close_price=close_price,
                    volume_lots=vol_lots,
                    strike_price=strike,
                    exercise_ratio=ratio,
                    due_date=due_iso,
                    days_to_maturity=days_left,
                    moneyness_pct=moneyness_pct,
                    est_leverage=est_leverage,
                    liquidity_note=liq_note,
                ),
            )
        )

    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [cand for _, cand in scored[:max_results]]


def fetch_mops_announcements(stock_id: str, executed_at: datetime) -> list[str]:
    """Query MOPS t05st01 ROC-year material announcements and filter CB/capex keywords."""
    if not stock_id:
        return []
    roc_year = str(executed_at.year - 1911)
    payload = {
        "encodeURIComponent": "1",
        "step": "1",
        "firstin": "1",
        "off": "1",
        "keyword4": "",
        "code1": "",
        "TYPEK2": "",
        "checkbtn": "",
        "queryName": "co_id",
        "inpuType": "co_id",
        "TYPEK": "all",
        "co_id": stock_id,
        "year": roc_year,
    }
    try:
        resp = requests.post(
            MOPS_AJAX_URL, data=payload, headers=HTTP_HEADERS, timeout=12
        )
        if resp.status_code != 200 or not resp.text:
            return []
        soup = BeautifulSoup(resp.text, "lxml")
        matched: list[str] = []
        total_chars = 0
        for tr in soup.find_all("tr"):
            cells = [td.get_text(" ", strip=True) for td in tr.find_all(["td", "th"])]
            line = "｜".join(c for c in cells if c)
            if not line or len(line) < 8:
                continue
            if any(kw in line for kw in MOPS_KEYWORDS):
                snippet = line[:200]
                if snippet in matched:
                    continue
                if total_chars + len(snippet) > 750:
                    break
                matched.append(snippet)
                total_chars += len(snippet)
                if len(matched) >= 4:
                    break
        return matched
    except Exception:
        return []


def _init_story_cache(db_path: str | Path = STORY_CACHE_DB) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS news_cache (
            cache_key TEXT PRIMARY KEY,
            payload_json TEXT NOT NULL,
            fetched_at INTEGER NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def fetch_google_news_rss(
    stock_id: str,
    stock_name: str,
    cache_db_path: str | Path = STORY_CACHE_DB,
) -> tuple[list[dict[str, str]], list[str]]:
    """Fetch up to 5 Google News RSS (when:7d) items with 1-day SQLite cache and scan bad news."""
    query_label = f"{stock_name} {stock_id}".strip()
    cache_key = f"news:{stock_id}:{stock_name}"
    now_ts = int(time.time())

    try:
        with _init_story_cache(cache_db_path) as conn:
            row = conn.execute(
                "SELECT payload_json, fetched_at FROM news_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
            if row and (now_ts - int(row[1])) < STORY_CACHE_TTL_SECONDS:
                cached_items = json.loads(row[0])
                hits = scan_bad_news_keywords(cached_items)
                return cached_items, hits
    except Exception:
        pass

    q = f'({stock_name} OR {stock_id}) (營收 OR 財報 OR 法說會 OR 可轉債 OR 擴產 OR 砍單 OR 處置) when:7d'
    items: list[dict[str, str]] = []
    try:
        resp = requests.get(
            GOOGLE_NEWS_RSS_URL,
            params={"q": q, "hl": "zh-TW", "gl": "TW", "ceid": "TW:zh-Hant"},
            headers=HTTP_HEADERS,
            timeout=12,
        )
        if resp.status_code == 200 and resp.content:
            root = ET.fromstring(resp.content)
            for item_el in root.findall(".//item")[:5]:
                title = html.unescape((item_el.findtext("title") or "").strip())
                link = (item_el.findtext("link") or "").strip()
                pub_date = (item_el.findtext("pubDate") or "").strip()
                if title:
                    items.append(
                        {"title": title, "link": link, "pub_date": pub_date}
                    )
    except Exception:
        pass

    if items:
        try:
            with _init_story_cache(cache_db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO news_cache (cache_key, payload_json, fetched_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(cache_key) DO UPDATE SET
                        payload_json = excluded.payload_json,
                        fetched_at = excluded.fetched_at
                    """,
                    (cache_key, json.dumps(items, ensure_ascii=False), now_ts),
                )
                conn.commit()
        except Exception:
            pass

    return items, scan_bad_news_keywords(items)


def scan_bad_news_keywords(news_items: list[dict[str, str]]) -> list[str]:
    """Scan news headlines against the 14 risk/bad-news keywords."""
    joined = " ".join(item.get("title", "") for item in news_items)
    return [kw for kw in BAD_NEWS_KEYWORDS if kw in joined]


def classify_neckline_status(stock_vs_conv_pct: float) -> str:
    if abs(stock_vs_conv_pct) <= 5.0:
        return "🚨頸線亮燈警戒"
    if 5.0 < stock_vs_conv_pct <= 20.0:
        return "★剛突破轉換價頸線"
    if stock_vs_conv_pct > 20.0:
        return "▲深度站上轉換價"
    if -15.0 <= stock_vs_conv_pct < -5.0:
        return "◆逼近轉換價頸線"
    return "●轉換價頸線下方 (債底保護)"


def classify_call_risk(
    stock_price: float,
    conv_price: float,
    days_above_130: int,
    call_start_date: str,
    delist_date: str,
) -> str:
    if call_start_date or delist_date:
        return "🚨已公告強贖"
    call_threshold = conv_price * 1.30
    if stock_price >= call_threshold or days_above_130 >= 15:
        return "🚨強贖高警戒!"
    if 1 <= days_above_130 <= 14:
        return "⚠️強贖留意"
    return "安全"


def clamp(val: float, low: float, high: float) -> float:
    return max(low, min(high, val))


def build_cb_analytics(
    cb_id: str,
    cb_name: str,
    stock_id: str,
    cb_price: float,
    cb_volume: float,
    conv_price: float,
    due_date: str,
    tcri: float,
    in_watchlist: bool,
    trade_date: str,
    call_start_date: str,
    delist_date: str,
    outstanding_pct: float | None,
    ref_stock_price: float | None,
    executed_at: datetime,
    fetch_external_stories: bool = True,
) -> CBAnalytics | None:
    """Calculate all quantitative CB / CBAS / 130% call / momentum metrics for one CB."""
    if cb_price <= 0 or conv_price <= 0:
        return None

    stock_price, ma20, vol_ratio, days_above_130, stock_source, stock_closes, stock_dates = fetch_stock_metrics_yfinance(
        stock_id=stock_id,
        conv_price=conv_price,
        fallback_ref_price=ref_stock_price,
    )
    if stock_price is None or stock_price <= 0:
        return None

    cb_closes, cb_dates = fetch_cb_history_yfinance(cb_id)
    breakout_info = evaluate_breakout_and_cb_lag(
        stock_price=stock_price,
        stock_closes=stock_closes,
        stock_dates=stock_dates,
        cb_price=cb_price,
        cb_closes=cb_closes,
        cb_dates=cb_dates,
    )

    parity = (100.0 / conv_price) * stock_price
    premium_rate = ((cb_price - parity) / parity) * 100.0 if parity > 0 else 0.0
    stock_vs_conv_pct = ((stock_price - conv_price) / conv_price) * 100.0
    neckline_status = classify_neckline_status(stock_vs_conv_pct)

    years_to_maturity = compute_years_to_maturity(due_date, executed_at)
    annual_opt_rate = 1.6 + (tcri * 0.22)
    cbas_time_cost = min(years_to_maturity, 3.0) * annual_opt_rate
    cbas_premium = max(2.0, max(0.0, cb_price - 100.0) + cbas_time_cost)
    cbas_cost_per_lot = cbas_premium * 1000.0
    nominal_leverage = 100.0 / cbas_premium
    effective_leverage = parity / cbas_premium
    breakeven_price = conv_price * (100.0 + cbas_premium) / 100.0

    call_threshold = conv_price * 1.30
    call_risk_status = classify_call_risk(
        stock_price=stock_price,
        conv_price=conv_price,
        days_above_130=days_above_130,
        call_start_date=call_start_date,
        delist_date=delist_date,
    )

    ma20_bonus = 8.0 if (ma20 is not None and stock_price >= ma20) else 0.0
    if abs(stock_vs_conv_pct) <= 5.0:
        neck_bonus = 18.0
    elif 5.0 < stock_vs_conv_pct <= 25.0:
        neck_bonus = 12.0
    else:
        neck_bonus = 0.0
    warrant_bonus = (
        10.0
        if "建議權證" in breakout_info["warrant_opportunity_signal"]
        else (4.0 if "逼近前高" in breakout_info["warrant_opportunity_signal"] else 0.0)
    )

    momentum_score = (
        (25.0 - clamp(premium_rate, -15.0, 40.0)) * 0.8
        + min(vol_ratio, 3.0) * 10.0
        + min(cb_volume, 1000.0) / 40.0
        + ma20_bonus
        + neck_bonus
        + warrant_bonus
    )

    clean_stock_name = re.sub(r"[一二三四五六七八九十甲乙丙丁\d]+$", "", cb_name).strip() or cb_name
    recommended_warrants: list[WarrantCandidate] = []
    if fetch_external_stories and (
        breakout_info["stock_just_broke_prev_high"]
        or "逼近前高" in breakout_info["warrant_opportunity_signal"]
    ):
        recommended_warrants = filter_short_term_liquid_warrants(
            stock_id=stock_id,
            stock_price=stock_price,
            executed_at=executed_at,
        )

    mops_summary: list[str] = []
    news_items: list[dict[str, str]] = []
    bad_news_hits: list[str] = []
    if fetch_external_stories:
        mops_summary = fetch_mops_announcements(stock_id, executed_at)
        news_items, bad_news_hits = fetch_google_news_rss(stock_id, clean_stock_name)

    return CBAnalytics(
        cb_id=cb_id,
        cb_name=cb_name,
        stock_id=stock_id,
        stock_name=clean_stock_name,
        in_watchlist=in_watchlist,
        tcri=tcri,
        trade_date=trade_date,
        cb_price=cb_price,
        cb_volume=cb_volume,
        conv_price=conv_price,
        due_date=due_date,
        years_to_maturity=years_to_maturity,
        call_start_date=call_start_date,
        delist_date=delist_date,
        outstanding_pct=outstanding_pct,
        stock_price=stock_price,
        ma20=ma20,
        vol_ratio=vol_ratio,
        stock_source=stock_source,
        parity=parity,
        premium_rate=premium_rate,
        stock_vs_conv_pct=stock_vs_conv_pct,
        neckline_status=neckline_status,
        annual_opt_rate=annual_opt_rate,
        cbas_time_cost=cbas_time_cost,
        cbas_premium=cbas_premium,
        cbas_cost_per_lot=cbas_cost_per_lot,
        nominal_leverage=nominal_leverage,
        effective_leverage=effective_leverage,
        breakeven_price=breakeven_price,
        call_threshold=call_threshold,
        days_above_130=days_above_130,
        call_risk_status=call_risk_status,
        momentum_score=momentum_score,
        stock_prev_high=breakout_info["stock_prev_high"],
        stock_prev_high_date=breakout_info["stock_prev_high_date"],
        stock_pullback_pct=breakout_info["stock_pullback_pct"],
        stock_vs_prev_high_pct=breakout_info["stock_vs_prev_high_pct"],
        stock_just_broke_prev_high=breakout_info["stock_just_broke_prev_high"],
        cb_prev_high=breakout_info["cb_prev_high"],
        cb_prev_high_date=breakout_info["cb_prev_high_date"],
        cb_vs_prev_high_pct=breakout_info["cb_vs_prev_high_pct"],
        cb_not_broken_prev_high=breakout_info["cb_not_broken_prev_high"],
        warrant_opportunity_signal=breakout_info["warrant_opportunity_signal"],
        recommended_warrants=recommended_warrants,
        mops_summary=mops_summary,
        news_items=news_items,
        bad_news_hits=bad_news_hits,
    )


def fetch_tpex_cb_market_data(
    watchlist_path: str | Path = DEFAULT_WATCHLIST_PATH,
    executed_at: datetime | None = None,
) -> tuple[list[CBAnalytics], str, dict[str, TPExDailyQuote], dict[str, TPExDashboardInfo]]:
    """Build weekly CB pool: Tier 1 watchlist + Tier 2 up to 10 active market focus CBs."""
    now_dt = executed_at or get_taiwan_now()
    watchlist = load_my_watchlist(watchlist_path)
    ref_date = get_tpex_reference_date()
    daily_quotes, dashboard, trade_date = fetch_tpex_trading_day_csvs(ref_date)

    results: list[CBAnalytics] = []
    seen_ids: set[str] = set()

    # Tier 1: Watchlist items (never use fake prices if real market price/conv missing)
    for cb_id, w_entry in watchlist.items():
        dq = daily_quotes.get(cb_id)
        dash = dashboard.get(cb_id)

        cb_price = dq.cb_price if dq else fetch_yfinance_cb_price(cb_id)
        conv_price = dash.conv_price if dash else w_entry.conv_price
        if cb_price is None or cb_price <= 0 or conv_price is None or conv_price <= 0:
            print(f"[watchlist] Skip {cb_id} {w_entry.cb_name}: missing real market price/conv_price.")
            continue

        analytics = build_cb_analytics(
            cb_id=cb_id,
            cb_name=(dash.cb_name if dash else None) or (dq.cb_name if dq else None) or w_entry.cb_name,
            stock_id=dash.stock_id if dash else cb_id[:4],
            cb_price=cb_price,
            cb_volume=dq.cb_volume if dq else 0.0,
            conv_price=conv_price,
            due_date=(dash.due_date if dash and dash.due_date else w_entry.due_date),
            tcri=w_entry.tcri,
            in_watchlist=True,
            trade_date=(dq.trade_date if dq else trade_date) or now_dt.strftime("%Y-%m-%d"),
            call_start_date=dash.call_start_date if dash else "",
            delist_date=dash.delist_date if dash else "",
            outstanding_pct=dash.outstanding_pct if dash else None,
            ref_stock_price=dash.ref_stock_price if dash else None,
            executed_at=now_dt,
            fetch_external_stories=True,
        )
        if analytics is not None:
            results.append(analytics)
            seen_ids.add(cb_id)

    # Tier 2: Active focus pool across full TPEx market (max 10 non-watchlist)
    candidates: list[tuple[bool, float, str, TPExDailyQuote, TPExDashboardInfo]] = []
    for cb_id, dq in daily_quotes.items():
        if cb_id in seen_ids:
            continue
        dash = dashboard.get(cb_id)
        if dash is None:
            continue
        if not (95.0 <= dq.cb_price <= 145.0):
            continue
        if dash.conv_price <= 0 or dq.cb_volume < 80:
            continue

        near_neck = False
        if dash.ref_stock_price and dash.ref_stock_price > 0:
            dist = abs((dash.ref_stock_price - dash.conv_price) / dash.conv_price)
            near_neck = dist <= 0.065

        candidates.append((near_neck, dq.cb_volume, cb_id, dq, dash))

    candidates.sort(key=lambda row: (row[0], row[1]), reverse=True)
    for _, _, cb_id, dq, dash in candidates[:10]:
        analytics = build_cb_analytics(
            cb_id=cb_id,
            cb_name=dash.cb_name or dq.cb_name,
            stock_id=dash.stock_id or cb_id[:4],
            cb_price=dq.cb_price,
            cb_volume=dq.cb_volume,
            conv_price=dash.conv_price,
            due_date=dash.due_date,
            tcri=5.0,
            in_watchlist=False,
            trade_date=dq.trade_date or trade_date,
            call_start_date=dash.call_start_date,
            delist_date=dash.delist_date,
            outstanding_pct=dash.outstanding_pct,
            ref_stock_price=dash.ref_stock_price,
            executed_at=now_dt,
            fetch_external_stories=True,
        )
        if analytics is not None:
            results.append(analytics)
            seen_ids.add(cb_id)

    # Final sort: Watchlist first, then momentum_score descending
    results.sort(key=lambda x: (x.in_watchlist, x.momentum_score), reverse=True)
    return results, trade_date or now_dt.strftime("%Y-%m-%d"), daily_quotes, dashboard


def select_candidate_gemini_models(client: Any) -> list[str]:
    """Dynamically build ranked list of generateContent-capable Gemini/Gemma models."""
    extra_skip = GEMINI_SKIP_TOKENS + ("robotics", "live", "computer-use", "deep-research")
    preferred_hits: list[str] = []
    other_gemini3: list[str] = []
    other_valid: list[str] = []
    fallback_25: list[str] = []

    try:
        for m in client.models.list():
            name = str(getattr(m, "name", "") or "").replace("models/", "")
            if not name:
                continue
            actions = getattr(m, "supported_actions", None)
            if actions and "generateContent" not in actions:
                continue

            low = name.lower()
            if any(skip in low for skip in extra_skip):
                continue
            if "gemini" not in low and "gemma" not in low:
                continue

            if "2.5-" in low:
                fallback_25.append(name)
                continue

            matched_pref = False
            for pref in GEMINI_PREFERRED_MODELS:
                if name == pref or name.startswith(pref):
                    preferred_hits.append(name)
                    matched_pref = True
                    break
            if matched_pref:
                continue

            if "gemini-3" in low:
                other_gemini3.append(name)
            else:
                other_valid.append(name)
    except Exception as exc:
        _record_diag(f"[gemini] models.list() failed: {type(exc).__name__}: {str(exc)[:100]}")

    ordered_pref: list[str] = []
    for pref in GEMINI_PREFERRED_MODELS:
        for hit in preferred_hits:
            if (hit == pref or hit.startswith(pref)) and hit not in ordered_pref:
                ordered_pref.append(hit)

    ranked: list[str] = []
    for candidate in ordered_pref + sorted(other_gemini3) + other_valid + sorted(fallback_25):
        if candidate not in ranked:
            ranked.append(candidate)
    return ranked


def select_best_gemini_model(client: Any) -> str | None:
    """Dynamically pick highest-priority Gemini/Gemma model excluding deprecated/non-text models."""
    candidates = select_candidate_gemini_models(client)
    return candidates[0] if candidates else None


def _build_quant_markdown_table(items: list[CBAnalytics]) -> str:
    lines = [
        "| 自選 | 代號 | 名稱 | CB價 | 轉換價 | 母股價 | 距轉換價 | Parity | 溢價率 | CBAS權利金 | 實質槓桿 | 兩平股價 | 強贖風險 | 量(張) | 動能分 | 頸線雷達 | 前高/權證訊號 |",
        "| :---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | --- | --- |",
    ]
    for it in items:
        wl = "⭐" if it.in_watchlist else "—"
        lines.append(
            f"| {wl} | {it.cb_id} | {it.cb_name} | {it.cb_price:.2f} | {it.conv_price:.2f} | "
            f"{it.stock_price:.2f} | {it.stock_vs_conv_pct:+.1f}% | {it.parity:.1f} | "
            f"{it.premium_rate:+.1f}% | {it.cbas_premium:.2f} | {it.effective_leverage:.2f}x | "
            f"{it.breakeven_price:.1f} | {it.call_risk_status} | {it.cb_volume:,.0f} | "
            f"{it.momentum_score:.1f} | {it.neckline_status} | {it.warrant_opportunity_signal} |"
        )
    return "\n".join(lines)


def _format_warrant_radar_section(items: list[CBAnalytics]) -> list[str]:
    """Render Chapter 6: Stock broke prior high (>=10% pullback) while CB hasn't + liquid 1-3d warrants."""
    lines: list[str] = [
        "",
        "## 六、 母股破前高・CB未過高（1-3天高流動性權證短線雷達）",
        "",
    ]
    opportunities = [
        it
        for it in items
        if it.stock_just_broke_prev_high or "逼近前高" in it.warrant_opportunity_signal
    ]
    if not opportunities:
        lines.append(
            "- 本週標的池暫無符合「母股剛突破前高（上一個有 ≥10% 回落的高點）且 CB 尚未突破前高」之短線權證追價訊號。"
        )
        return lines

    lines.extend(
        [
            "| 代號 | 名稱 | 母股現價 / 前高(回落%) | CB現價 / CB前高 | 訊號判讀 | 操作建議 |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
    )
    for it in opportunities:
        s_high_str = (
            f"{it.stock_price:.2f} / {it.stock_prev_high:.2f} ({it.stock_pullback_pct:+.1f}%)"
            if it.stock_prev_high and it.stock_pullback_pct is not None
            else f"{it.stock_price:.2f} / N/A"
        )
        c_high_str = (
            f"{it.cb_price:.2f} / {it.cb_prev_high:.2f} ({it.cb_vs_prev_high_pct:+.1f}%)"
            if it.cb_prev_high and it.cb_vs_prev_high_pct is not None
            else f"{it.cb_price:.2f} / N/A"
        )
        advice = (
            "母股已突破前高、CB尚未跟上，具補漲動能，建議以高流動性認購權證短線操作 1-3 天"
            if "建議權證" in it.warrant_opportunity_signal
            else "觀察後續量能與 CB 補漲節奏"
        )
        lines.append(
            f"| {it.cb_id} | {it.cb_name} | {s_high_str} | {c_high_str} | {it.warrant_opportunity_signal} | {advice} |"
        )

    for it in opportunities:
        if "建議權證" not in it.warrant_opportunity_signal and not it.recommended_warrants:
            continue
        lines.extend(
            [
                "",
                f"### {it.stock_id} {it.stock_name}（{it.cb_id} {it.cb_name}）1-3天高流動性認購權證精選",
                "",
            ]
        )
        if it.recommended_warrants:
            lines.extend(
                [
                    "| 權證代號 | 權證名稱 | 市場 | 收盤價 | 成交張數 | 履約價 | 價內外 | 剩餘天數 | 預估槓桿 | 篩選備註 |",
                    "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
                ]
            )
            for w in it.recommended_warrants:
                cp_str = f"{w.close_price:.2f}" if w.close_price is not None else "N/A"
                st_str = f"{w.strike_price:.2f}" if w.strike_price is not None else "N/A"
                m_str = f"{w.moneyness_pct:+.1f}%" if w.moneyness_pct is not None else "N/A"
                d_str = f"{w.days_to_maturity}天" if w.days_to_maturity is not None else "N/A"
                lev_str = f"{w.est_leverage:.1f}x" if w.est_leverage is not None else "N/A"
                lines.append(
                    f"| {w.warrant_id} | {w.warrant_name} | {w.market} | {cp_str} | {w.volume_lots:,.0f} | "
                    f"{st_str} | {m_str} | {d_str} | {lev_str} | {w.liquidity_note} |"
                )
        else:
            lines.append(
                f"- 公開市場彙總暫未查得 `{it.stock_id}` 符合「日量 ≥50 張、剩餘 ≥45 天、價外15%~價內12%、單價 0.3~5.5 元」之認購權證數據，實單挑選建議優先鎖定價平附近（-8%~+5%）、剩餘 60~150 天且委買賣價差 1 檔內之造市積極權證。"
            )
    return lines


def _generate_fallback_weekly_report(
    items: list[CBAnalytics],
    trade_date: str,
    historical_cases: list[str],
) -> str:
    table_md = _build_quant_markdown_table(items)
    neck_alerts = [it for it in items if abs(it.stock_vs_conv_pct) <= 5.0]
    breakouts = [it for it in items if 5.0 < it.stock_vs_conv_pct <= 20.0]
    bond_floor = [it for it in items if it.cb_price <= 105.0 and it.stock_vs_conv_pct < -5.0]
    call_risks = [it for it in items if it.call_risk_status != "安全" or it.bad_news_hits]

    wl_count = sum(1 for i in items if i.in_watchlist)
    mkt_count = sum(1 for i in items if not i.in_watchlist)

    lines = [
        f"## 一、 本週市場資金共振與焦點 CB 總覽（資料日：{trade_date}）",
        "",
        f"報告生成日期：{trade_date} ｜ 研究團隊：TW-CB-Bot 量化策略分析模組",
        "",
        f"本週共納入 **{len(items)}** 檔台股可轉債標的（含自選觀察池 `{wl_count}` 檔與全市場高動能/頸線焦點 `{mkt_count}` 檔）。",
        f"- **🚨 頸線 ±5% 亮燈警戒群（{len(neck_alerts)} 檔）**：{'、'.join(f'{i.cb_name}({i.cb_id})' for i in neck_alerts) if neck_alerts else '本週暫無'}",
        f"- **★ 剛突破轉換價主升群（{len(breakouts)} 檔）**：{'、'.join(f'{i.cb_name}({i.cb_id})' for i in breakouts) if breakouts else '本週暫無'}",
        f"- **● 低位債底防禦高槓桿群（{len(bond_floor)} 檔）**：{'、'.join(f'{i.cb_name}({i.cb_id})' for i in bond_floor) if bond_floor else '本週暫無'}",
        "",
        "## 二、 轉換價頸線突破雷達（±5% 亮燈警戒）與 Price Action 解析",
        "",
    ]
    if neck_alerts or breakouts:
        lines.extend(
            [
                "| 代號 | 名稱 | CB價 | 轉換價 | 母股價 | 距轉換價 | Parity | 溢價率 | CBAS實質槓桿 | 雷達狀態 |",
                "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
            ]
        )
        for it in neck_alerts + breakouts:
            lines.append(
                f"| {it.cb_id} | {it.cb_name} | {it.cb_price:.2f} | {it.conv_price:.2f} | {it.stock_price:.2f} | "
                f"{it.stock_vs_conv_pct:+.1f}% | {it.parity:.1f} | {it.premium_rate:+.1f}% | {it.effective_leverage:.2f}x | {it.neckline_status} |"
            )
    else:
        lines.append("- 本週池中暫無位於 ±5% 頸線或剛突破 5%~20% 之標的。")

    lines.extend(["", "### Price Action 與主力操盤意圖解析"])
    if neck_alerts:
        names = "、".join(f"{i.cb_name}（{i.stock_vs_conv_pct:+.1f}%）" for i in neck_alerts)
        lines.append(f"- **🚨 亮燈警戒群（{names}）**：現股緊貼轉換價 ±5% 決戰甜蜜區，Delta 加速放大，適合以 CBAS 追蹤放量突破訊號。")
    if breakouts:
        names = "、".join(f"{i.cb_name}（{i.stock_vs_conv_pct:+.1f}%）" for i in breakouts)
        lines.append(f"- **★ 突破主升區（{names}）**：母股已放量站上轉換價進入實質連動區，建議沿 20MA 移動防守操作。")
    if bond_floor:
        names = "、".join(f"{i.cb_name}（CB {i.cb_price:.1f} / 槓桿 {i.effective_leverage:.1f}x）" for i in bond_floor[:5])
        lines.append(f"- **● 債底防禦群（{names}）**：CB 貼近百元債底、CBAS 時間成本低且名目槓桿高，適合低風險波段埋伏。")

    lines.extend(["", "## 三、 焦點可轉債逐檔深度週報", ""])
    for it in items:
        ma20_txt = f"{it.ma20:.2f}" if it.ma20 else "N/A"
        mops_txt = "；".join(it.mops_summary[:2]) if it.mops_summary else "近一年無特定 CB/資本支出重訊"
        news_txt = "；".join(n["title"][:65] for n in it.news_items[:3]) if it.news_items else "近 7 日無重大新聞"
        bad_txt = "、".join(it.bad_news_hits) if it.bad_news_hits else "無"
        lines.extend(
            [
                f"### 【{it.cb_id} {it.cb_name}｜母股 {it.stock_id} {it.stock_name}】",
                f"**市場關鍵數據**：CB收盤價 `${it.cb_price:.2f}`｜轉換價 `${it.conv_price:.2f}`｜母股現價 `${it.stock_price:.2f}`（20MA `{ma20_txt}`）｜Parity `{it.parity:.2f}`｜轉換溢價率 `{it.premium_rate:+.2f}%`｜TCRI `{it.tcri:.0f}`｜到期日 `{it.due_date or 'N/A'}`（剩餘 `{it.years_to_maturity:.2f}` 年）",
                f"- **📈 當週重訊與新聞動態**：MOPS 重訊「{mops_txt}」；近期新聞「{news_txt}」（利空掃描：`{bad_txt}`）。",
                f"- **🚀 CBAS 權利金與 130% 強贖風控**：每張權利金約 `${it.cbas_cost_per_lot:,.0f}` 元（實質槓桿 `{it.effective_leverage:.2f}x`、名目 `{it.nominal_leverage:.2f}x`、兩平股價 `${it.breakeven_price:.2f}`）；130% 強贖門檻 `${it.call_threshold:.2f}`（近 30 日達標 `{it.days_above_130}` 天 ➔ **{it.call_risk_status}**），雷達判讀：**{it.neckline_status}**。",
                "",
            ]
        )

    if historical_cases:
        lines.extend(
            [
                "### 【歷史強贖與極端對比個案解析】",
                f"- 歷史下櫃/強贖參考案例：{'；'.join(historical_cases[:4])}",
                "",
            ]
        )

    lines.extend(["## 四、 交易員實戰觀察與 CBAS 試算結構化總表", "", table_md, ""])

    lines.extend(["## 五、 下週實戰交易紀律與關鍵盯盤價位", ""])
    if neck_alerts:
        lines.append("### 下週焦點盯盤頸線價位（決戰突破區）")
        for it in neck_alerts:
            lines.append(
                f"- **{it.cb_name}（{it.cb_id}）**：關鍵頸線 `${it.conv_price:.2f}`（現股 `${it.stock_price:.2f}`，距頸線 `{it.stock_vs_conv_pct:+.1f}%`），放量站穩即觸發 Delta 加速。"
            )
    if call_risks:
        lines.append("### 強贖與利空警戒盯盤")
        for it in call_risks[:6]:
            bad = "、".join(it.bad_news_hits) if it.bad_news_hits else "無利空字眼"
            lines.append(
                f"- **{it.cb_name}（{it.cb_id}）**：強贖門檻 `${it.call_threshold:.2f}`（近30日達標 `{it.days_above_130}` 天｜{it.call_risk_status}｜新聞：{bad}）。"
            )
    lines.extend(
        [
            "### CBAS 停利停損與風控紀律",
            "- **突破部位停損原則**：買進 ±5% 亮燈突破部位之 CBAS，若母股跌破 20MA 或反轉回落轉換價 3% 以下，嚴格執行停損。",
            "- **價內主升段停利原則**：近 30 個交易日達 130% 強贖門檻達 15 天以上者，須防範公司公告提前強贖導致溢價歸零。",
            "- **債底防禦埋伏原則**：百元附近低溢價高槓桿標的，以低時間成本等待族群輪動點火。",
        ]
    )

    lines.extend(_format_warrant_radar_section(items))
    lines.append("")
    lines.append("> 註：本報告由規則量化引擎產出（Gemini AI 未啟用或暫時無回應），數據皆來自真實市場來源，不構成投資建議。")
    return "\n".join(lines)


def generate_gemini_weekly_report(
    items: list[CBAnalytics],
    trade_date: str,
    historical_cases: list[str],
) -> tuple[str, str]:
    """Call Gemini (dynamic model selection + RAG injection) for institutional-grade 6-chapter CB & warrant weekly report."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key or genai is None:
        _record_diag(f"[gemini] Skipped: api_key_present={bool(api_key)}, genai_installed={genai is not None}")
        return _generate_fallback_weekly_report(items, trade_date, historical_cases), "Rule-Based Fallback"

    query_terms = " ".join(
        [
            f"{it.cb_id} {it.cb_name} {it.stock_id} {it.neckline_status} {it.call_risk_status} {it.warrant_opportunity_signal}"
            for it in items
        ]
    )
    expert_ctx = knowledge_base.format_knowledge_prompt(query_terms, mode="weekly")

    structured_rows = []
    for it in items:
        structured_rows.append(
            {
                "cb_id": it.cb_id,
                "cb_name": it.cb_name,
                "stock_id": it.stock_id,
                "stock_name": it.stock_name,
                "in_watchlist": it.in_watchlist,
                "tcri": round(it.tcri, 1),
                "due_date": it.due_date,
                "years_to_maturity": round(it.years_to_maturity, 2),
                "cb_price": round(it.cb_price, 2),
                "cb_volume": round(it.cb_volume, 0),
                "conv_price": round(it.conv_price, 2),
                "stock_price": round(it.stock_price, 2),
                "ma20": round(it.ma20, 2) if it.ma20 else None,
                "vol_ratio": round(it.vol_ratio, 2),
                "parity": round(it.parity, 2),
                "premium_rate_pct": round(it.premium_rate, 2),
                "stock_vs_conv_pct": round(it.stock_vs_conv_pct, 2),
                "neckline_status": it.neckline_status,
                "cbas_premium": round(it.cbas_premium, 2),
                "cbas_cost_ntd": round(it.cbas_cost_per_lot, 0),
                "nominal_leverage": round(it.nominal_leverage, 2),
                "effective_leverage": round(it.effective_leverage, 2),
                "breakeven_price": round(it.breakeven_price, 2),
                "call_threshold": round(it.call_threshold, 2),
                "days_above_130": it.days_above_130,
                "call_risk_status": it.call_risk_status,
                "outstanding_pct": it.outstanding_pct,
                "momentum_score": round(it.momentum_score, 2),
                "stock_prev_high": round(it.stock_prev_high, 2) if it.stock_prev_high else None,
                "stock_prev_high_date": it.stock_prev_high_date,
                "stock_pullback_pct": it.stock_pullback_pct,
                "stock_vs_prev_high_pct": round(it.stock_vs_prev_high_pct, 2) if it.stock_vs_prev_high_pct is not None else None,
                "cb_prev_high": round(it.cb_prev_high, 2) if it.cb_prev_high else None,
                "cb_vs_prev_high_pct": round(it.cb_vs_prev_high_pct, 2) if it.cb_vs_prev_high_pct is not None else None,
                "warrant_opportunity_signal": it.warrant_opportunity_signal,
                "recommended_warrants": [
                    {
                        "warrant_id": w.warrant_id,
                        "warrant_name": w.warrant_name,
                        "market": w.market,
                        "close_price": w.close_price,
                        "volume_lots": round(w.volume_lots, 0),
                        "strike_price": w.strike_price,
                        "moneyness_pct": round(w.moneyness_pct, 2) if w.moneyness_pct is not None else None,
                        "days_to_maturity": w.days_to_maturity,
                        "est_leverage": round(w.est_leverage, 2) if w.est_leverage is not None else None,
                    }
                    for w in it.recommended_warrants
                ],
                "mops": it.mops_summary,
                "news": [n["title"] for n in it.news_items],
                "bad_news_hits": it.bad_news_hits,
            }
        )

    prompt = f"""你是一位資深台股可轉債（CB）、可轉債選擇權（CBAS）量化策略分析師、產業研究總監與實戰交易員。請根據以下真實市場數據（資料日：{trade_date}）、歷史強贖對照案例與專家知識庫，撰寫一份機構級深度的《台股焦點可轉債與 CBAS 實戰策略與產業深度週報》（繁體中文）。

### 嚴格架構與寫作規範
請在開頭簡短列出「報告生成日期：{trade_date}｜研究團隊：量化策略分析師 / 產業研究總監 / CBAS 實戰交易團隊」，並嚴格分成以下 **6 大章節**（標題須完全一致且使用 `## `，表格須使用標準 Markdown 表格，嚴禁樹狀字元或 ASCII 框線）：

1. `## 一、 本週市場資金共振與焦點 CB 總覽`
   - 依產業主線歸納資金流向與主題共振（例如 AI 伺服器、高速網通/低軌衛星、散熱與高階 CCL、半導體通路/控制 IC、利基成長突破股等），逐一串連自選觀察池與全市場活躍焦點標的之表現與輪動邏輯。
2. `## 二、 轉換價頸線突破雷達（±5% 亮燈警戒）與 Price Action 解析`
   - 先用標準 Markdown 表格整理轉換價頸線位階分組雷達表（欄位：`代號 | 名稱 | CB價 | 轉換價 | 母股現價 | 距轉換價(%) | Parity | 溢價率(%) | CBAS實質槓桿 | 雷達狀態`）。
   - 接續撰寫 `### Price Action 與主力操盤意圖解析`，依實際標的明確拆解：**🚨 亮燈警戒群（±5%）**、**★ 突破主升區**、**● 債底防禦群** 的主力操盤與 Delta/Gamma 轉換機制。
3. `## 三、 焦點可轉債逐檔深度週報`
   - 針對 JSON 中**每一檔重要標的**（自選與全市場焦點皆需覆蓋，同母股可轉債如雙軌結構可並列或逐檔拆解），嚴格使用以下格式深入剖析：
     - `### 【代號 名稱｜核心產業與應用標籤】`
     - `市場關鍵數據：CB收盤價 $X｜轉換價 $Y｜母股現價 $Z｜理論價值 Parity P｜轉換溢價率 R%｜TCRI 評等 T｜到期日 D（剩餘 N 年）`
     - `🏭 產業定位與供應鏈競爭力分析`：深度說明公司在供應鏈中的技術壁壘、關鍵客戶或產能布局。
     - `📈 產業趨勢與當週消息面深度解讀`：結合 MOPS 重訊與近 7 日新聞標題，解讀業績催化劑、20MA 位階與籌碼動能。
     - `🚀 CBAS 權利金槓桿試算與 130% 強贖風控建議`：明確寫出每張權利金成本（元）、實質與名目槓桿、損益兩平股價、130% 強贖門檻與近 30 日達標天數，並給出具體進場、加碼、停損/停利價位。
   - 最後附上 `### 【歷史強贖與極端對比個案解析】`，引用下方「歷史強贖／下櫃參考案例」說明主升段翻倍與強贖收斂邏輯。
4. `## 四、 交易員實戰觀察與 CBAS 試算結構化總表`
   - 務必提供一張涵蓋**全數入選標的**之完整標準 Markdown 量化總表（欄位：`自選 | 代號 | 名稱 | CB價 | 轉換價 | 母股價 | 距轉換價 | Parity | 溢價率 | CBAS權利金 | 實質槓桿 | 兩平股價 | 強贖風險 | 量(張) | 動能分 | 頸線雷達 | 前高/權證訊號`）。
5. `## 五、 下週實戰交易紀律與關鍵盯盤價位`
   - `### 下週焦點盯盤頸線價位（決戰突破區）`：點名距轉換價 ±5% 或蓄勢突破之關鍵價位與加碼觸發點。
   - `### CBAS 停利停損與風控紀律`：明確分列「突破部位停損原則」、「價內主升段停利原則（130% 強贖前停利）」、「債底防禦埋伏原則」。
6. `## 六、 母股破前高・CB未過高（1-3天高流動性權證短線雷達）`
   - 檢查 JSON 中 `warrant_opportunity_signal`：凡觸發 `⚡母股破前高・CB未過(建議權證)` 或 `👀母股逼近前高(CB未過)` 者，列出表格式對照並說明短線 1–3 天權證補漲操作策略，**只允許引用 JSON 中 `recommended_warrants` 提供的真實權證代號與數據**；若本週無標的觸發，也必須保留本章節並明確說明原因。

### 鐵律
- 嚴禁編造任何未出現在 JSON 或歷史案例中的價格、日期、營收數字或權證代號。
- 請自然融入專家知識庫中的實戰心法。

### 專家知識庫（RAG 注入）
{expert_ctx}

### 歷史強贖／下櫃參考案例
{chr(10).join(historical_cases) if historical_cases else "（無額外歷史下櫃範例）"}

### 本週真實量化數據（JSON）
```json
{json.dumps(structured_rows, ensure_ascii=False, indent=2)}
```
"""

    clean_key = api_key.strip().strip('"').strip("'")
    client_modes: list[tuple[str, dict[str, Any]]] = [("AIStudio", {"api_key": clean_key})]
    if clean_key.startswith("AQ."):
        client_modes.append(("VertexExpress", {"vertexai": True, "api_key": clean_key}))

    gen_cfg = (
        genai_types.GenerateContentConfig(temperature=0.25)
        if genai_types is not None and hasattr(genai_types, "GenerateContentConfig")
        else None
    )

    for mode_label, client_kwargs in client_modes:
        try:
            client = genai.Client(**client_kwargs)
            candidates = select_candidate_gemini_models(client)
            if not candidates:
                candidates = ["gemini-3-flash-preview", "gemini-3.0-flash", "gemini-2.5-flash"]
            _record_diag(f"[gemini:{mode_label}] Candidate models: {candidates[:8]}")
            for model_name in candidates[:8]:
                try:
                    if gen_cfg is not None:
                        response = client.models.generate_content(
                            model=model_name, contents=prompt, config=gen_cfg
                        )
                    else:
                        response = client.models.generate_content(model=model_name, contents=prompt)
                    text = str(getattr(response, "text", "") or "").strip()
                    if text:
                        _record_diag(
                            f"[gemini:{mode_label}] Generated report with model: {model_name} ({len(text)} chars)"
                        )
                        return text, model_name
                    _record_diag(f"[gemini:{mode_label}] Model '{model_name}' returned empty text")
                except Exception as model_exc:
                    err_str = str(model_exc)[:120]
                    _record_diag(
                        f"[gemini:{mode_label}] Model '{model_name}' failed: {type(model_exc).__name__}: {err_str}"
                    )
                    if "API key not valid" in err_str or "UNAUTHENTICATED" in err_str:
                        break
        except Exception as exc:
            _record_diag(
                f"[gemini:{mode_label}] Client init failed ({type(exc).__name__}: {str(exc)[:120]})"
            )

    return _generate_fallback_weekly_report(items, trade_date, historical_cases), "Rule-Based Fallback"


def _convert_tree_text_to_table(text: str) -> str:
    """Normalize ASCII tree bullets (├── / └──) into clean markdown bullets or table rows."""
    out_lines: list[str] = []
    for line in text.splitlines():
        cleaned = re.sub(r"^[│\s]*[├└]──\s*", "- ", line)
        out_lines.append(cleaned)
    return "\n".join(out_lines)


def _render_md_table_to_png_bytes(md_table_lines: list[str]) -> bytes | None:
    """Render a Markdown table block into a 180 DPI dark-theme PNG with automatic status colors."""
    rows: list[list[str]] = []
    for line in md_table_lines:
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if all(re.match(r"^:?-{2,}:?$", c.replace(" ", "")) for c in cells if c):
            continue
        if cells:
            rows.append(cells)

    if len(rows) < 2:
        return None

    configure_matplotlib_chinese_font()
    headers = rows[0]
    body = rows[1:18]  # cap height for clean mobile readability
    col_count = max(len(r) for r in [headers] + body)
    headers = headers + [""] * (col_count - len(headers))
    normalized_body = [r + [""] * (col_count - len(r)) for r in body]

    max_lens = [
        max(len(str(r[c])) for r in [headers] + normalized_body) for c in range(col_count)
    ]
    fig_w = clamp(sum(max(5, l * 1.15) for l in max_lens) * 0.14 + 1.2, 8.5, 20.0)
    fig_h = clamp(0.65 + len(normalized_body) * 0.44, 2.2, 14.0)

    fig, ax = plt.subplots(figsize=(fig_w, fig_h), dpi=180)
    fig.patch.set_facecolor("#0f172a")
    ax.set_facecolor("#0f172a")
    ax.axis("off")

    col_widths = [max(l, 4) for l in max_lens]
    total_w = sum(col_widths)
    norm_widths = [w / total_w for w in col_widths]

    table = ax.table(
        cellText=normalized_body,
        colLabels=headers,
        colWidths=norm_widths,
        loc="center",
        cellLoc="center",
    )
    table.auto_set_font_size(False)
    table.set_fontsize(9.0)
    table.scale(1.0, 1.45)

    for (r_idx, c_idx), cell in table.get_celld().items():
        cell.set_edgecolor("#334155")
        cell.set_linewidth(0.8)
        if r_idx == 0:
            cell.set_facecolor("#1e293b")
            cell.set_text_props(color="#38bdf8", weight="bold")
        else:
            row_text = " ".join(normalized_body[r_idx - 1])
            bg = "#0f172a" if r_idx % 2 == 1 else "#162033"
            fg = "#e2e8f0"
            if "建議權證" in row_text or "⚡母股破前高" in row_text:
                bg = "#082f49"
                fg = "#38bdf8"
            elif "頸線亮燈" in row_text or "🚨頸線" in row_text:
                bg = "#422006"
                fg = "#fde047"
            elif "剛突破" in row_text or "★" in row_text:
                bg = "#052e16"
                fg = "#86efac"
            if any(flag in row_text for flag in ("強贖", "🚨已公告", "🚨強贖", "砍單", "處置", "注意股")):
                fg = "#f87171"
            cell.set_facecolor(bg)
            cell.set_text_props(color=fg)

    buf = io.BytesIO()
    plt.tight_layout(pad=0.35)
    fig.savefig(buf, format="png", dpi=180, facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    return buf.getvalue()


def render_summary_table_png(items: list[CBAnalytics], out_path: str | Path) -> Path:
    """Render 16-column structured summary PNG (TW_CB_Table_*.png)."""
    md_table = _build_quant_markdown_table(items)
    png_bytes = _render_md_table_to_png_bytes(md_table.splitlines())
    path = Path(out_path)
    if png_bytes:
        path.write_bytes(png_bytes)
    return path


def render_dual_radar_chart_png(items: list[CBAnalytics], out_path: str | Path) -> Path:
    """Render Parity scatter plot + Neckline Breakout Radar horizontal bar chart (TW_CB_Chart_*.png)."""
    configure_matplotlib_chinese_font()
    path = Path(out_path)
    if not items:
        return path

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15, 7), dpi=180)
    fig.patch.set_facecolor("#0f172a")
    for ax in (ax1, ax2):
        ax.set_facecolor("#111827")
        ax.tick_params(colors="#cbd5e1", labelsize=9)
        for spine in ax.spines.values():
            spine.set_color("#334155")

    # Left: Parity vs CB Close Price Scatter
    parities = [it.parity for it in items]
    cb_prices = [it.cb_price for it in items]
    colors = []
    for it in items:
        if "強贖" in it.call_risk_status or it.bad_news_hits:
            colors.append("#ef4444")
        elif abs(it.stock_vs_conv_pct) <= 5.0:
            colors.append("#facc15")
        elif 5.0 < it.stock_vs_conv_pct <= 20.0:
            colors.append("#22c55e")
        else:
            colors.append("#38bdf8")

    ax1.scatter(parities, cb_prices, c=colors, s=90, alpha=0.9, edgecolors="#f8fafc", linewidths=0.8)
    max_xy = max(max(parities, default=120), max(cb_prices, default=120), 130) + 10
    min_xy = max(50, min(min(parities, default=80), min(cb_prices, default=80)) - 10)
    ax1.plot([min_xy, max_xy], [min_xy, max_xy], "--", color="#94a3b8", linewidth=1.2, label="平價線 (CB=Parity)")
    ax1.axhline(100.0, color="#64748b", linestyle=":", linewidth=1.1, label="百元債底 (100)")
    for it in items:
        ax1.annotate(
            f"{it.cb_id} {it.cb_name}",
            (it.parity, it.cb_price),
            textcoords="offset points",
            xytext=(5, 4),
            fontsize=8,
            color="#e2e8f0",
        )
    ax1.set_title("CB 轉換價值 (Parity) vs 市價分布", color="#f8fafc", fontsize=12, fontweight="bold")
    ax1.set_xlabel("轉換價值 Parity", color="#cbd5e1")
    ax1.set_ylabel("CB 收盤價", color="#cbd5e1")
    ax1.grid(True, color="#1e293b", linestyle="--", alpha=0.7)
    ax1.legend(facecolor="#1e293b", edgecolor="#334155", labelcolor="#e2e8f0", fontsize=8)

    # Right: Neckline Breakout Radar Horizontal Bar Chart
    sorted_items = sorted(items, key=lambda x: x.stock_vs_conv_pct)
    labels = [f"{it.cb_id} {it.cb_name}" for it in sorted_items]
    pcts = [it.stock_vs_conv_pct for it in sorted_items]
    bar_colors = []
    for it in sorted_items:
        if "強贖" in it.call_risk_status or it.bad_news_hits:
            bar_colors.append("#ef4444")
        elif abs(it.stock_vs_conv_pct) <= 5.0:
            bar_colors.append("#facc15")
        elif 5.0 < it.stock_vs_conv_pct <= 20.0:
            bar_colors.append("#22c55e")
        else:
            bar_colors.append("#38bdf8")

    y_pos = range(len(sorted_items))
    ax2.barh(list(y_pos), pcts, color=bar_colors, alpha=0.9)
    ax2.axvspan(-5.0, 5.0, color="#facc15", alpha=0.12, label="±5% 頸線警戒帶")
    ax2.axvline(0.0, color="#f8fafc", linewidth=1.0)
    ax2.axvline(30.0, color="#ef4444", linestyle="--", linewidth=1.0, label="+30% 強贖線")
    ax2.set_yticks(list(y_pos))
    ax2.set_yticklabels(labels, fontsize=8.5, color="#e2e8f0")
    for idx, val in enumerate(pcts):
        ax2.text(
            val + (0.8 if val >= 0 else -0.8),
            idx,
            f"{val:+.1f}%",
            va="center",
            ha="left" if val >= 0 else "right",
            color="#f8fafc",
            fontsize=8,
        )
    ax2.set_title("轉換價頸線突破雷達（母股距轉換價 %）", color="#f8fafc", fontsize=12, fontweight="bold")
    ax2.set_xlabel("母股相對轉換價乖離 (%)", color="#cbd5e1")
    ax2.grid(True, axis="x", color="#1e293b", linestyle="--", alpha=0.7)
    ax2.legend(facecolor="#1e293b", edgecolor="#334155", labelcolor="#e2e8f0", fontsize=8)

    plt.tight_layout(pad=1.4)
    fig.savefig(path, format="png", dpi=180, facecolor=fig.get_facecolor())
    plt.close(fig)
    return path


def _encode_png_b64(path: str | Path) -> str:
    p = Path(path)
    if not p.exists():
        return ""
    return base64.b64encode(p.read_bytes()).decode("ascii")


def _markdown_to_basic_html(md_text: str) -> str:
    """Lightweight Markdown-to-HTML converter for interactive mobile report body."""
    lines = md_text.splitlines()
    html_parts: list[str] = []
    in_table = False
    table_header_done = False
    in_list = False

    def close_blocks() -> None:
        nonlocal in_table, table_header_done, in_list
        if in_table:
            html_parts.append("</tbody></table></div>")
            in_table = False
            table_header_done = False
        if in_list:
            html_parts.append("</ul>")
            in_list = False

    def fmt_inline(txt: str) -> str:
        escaped = html.escape(txt)
        escaped = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escaped)
        escaped = re.sub(r"`(.+?)`", r"<code>\1</code>", escaped)
        return escaped

    for raw in lines:
        s = raw.strip()
        if not s:
            close_blocks()
            continue
        if s.startswith("|"):
            cells = [c.strip() for c in s.strip("|").split("|")]
            if all(re.match(r"^:?-{2,}:?$", c.replace(" ", "")) for c in cells if c):
                continue
            if not in_table:
                if in_list:
                    html_parts.append("</ul>")
                    in_list = False
                html_parts.append('<div class="table-wrap"><table class="md-table"><thead><tr>')
                for c in cells:
                    html_parts.append(f"<th>{fmt_inline(c)}</th>")
                html_parts.append("</tr></thead><tbody>")
                in_table = True
                table_header_done = True
            else:
                html_parts.append("<tr>")
                for c in cells:
                    html_parts.append(f"<td>{fmt_inline(c)}</td>")
                html_parts.append("</tr>")
            continue

        if in_table and table_header_done:
            html_parts.append("</tbody></table></div>")
            in_table = False
            table_header_done = False

        if s.startswith("### "):
            close_blocks()
            html_parts.append(f"<h3>{fmt_inline(s[4:])}</h3>")
        elif s.startswith("## "):
            close_blocks()
            html_parts.append(f"<h2>{fmt_inline(s[3:])}</h2>")
        elif s.startswith("# "):
            close_blocks()
            html_parts.append(f"<h1>{fmt_inline(s[2:])}</h1>")
        elif s.startswith(("- ", "* ")):
            if not in_list:
                html_parts.append("<ul>")
                in_list = True
            html_parts.append(f"<li>{fmt_inline(s[2:])}</li>")
        elif s.startswith("> "):
            close_blocks()
            html_parts.append(f"<blockquote>{fmt_inline(s[2:])}</blockquote>")
        else:
            close_blocks()
            html_parts.append(f"<p>{fmt_inline(s)}</p>")

    close_blocks()
    return "\n".join(html_parts)


def render_interactive_html(
    title: str,
    subtitle: str,
    items: list[CBAnalytics],
    report_md: str,
    table_png_path: str | Path,
    chart_png_path: str | Path,
    out_html_path: str | Path,
    gdrive_logs: list[dict[str, Any]] | None = None,
) -> Path:
    """Generate mobile-friendly interactive HTML report with search/filter + embedded PNGs."""
    table_b64 = _encode_png_b64(table_png_path)
    chart_b64 = _encode_png_b64(chart_png_path)
    report_html = _markdown_to_basic_html(report_md)

    rows_html: list[str] = []
    for it in items:
        tags = ["all"]
        if it.in_watchlist:
            tags.append("watchlist")
        if abs(it.stock_vs_conv_pct) <= 5.0:
            tags.append("neck")
        if 5.0 < it.stock_vs_conv_pct <= 20.0:
            tags.append("breakout")
        if "建議權證" in it.warrant_opportunity_signal or "逼近前高" in it.warrant_opportunity_signal:
            tags.append("warrant")
        if it.call_risk_status != "安全" or it.bad_news_hits:
            tags.append("risk")

        row_cls = ""
        if "risk" in tags:
            row_cls = "row-risk"
        elif "warrant" in tags:
            row_cls = "row-warrant"
        elif "neck" in tags:
            row_cls = "row-neck"
        elif "breakout" in tags:
            row_cls = "row-breakout"

        rows_html.append(
            f'<tr class="{row_cls}" data-tags="{" ".join(tags)}" '
            f'data-search="{html.escape(f"{it.cb_id} {it.cb_name} {it.stock_id}")}">'
            f'<td>{"⭐" if it.in_watchlist else "—"}</td>'
            f"<td><strong>{html.escape(it.cb_id)}</strong></td>"
            f"<td>{html.escape(it.cb_name)}</td>"
            f"<td>{it.cb_price:.2f}</td>"
            f"<td>{it.conv_price:.2f}</td>"
            f"<td>{it.stock_price:.2f}</td>"
            f"<td>{it.stock_vs_conv_pct:+.1f}%</td>"
            f"<td>{it.parity:.1f}</td>"
            f"<td>{it.premium_rate:+.1f}%</td>"
            f"<td>{it.cbas_premium:.2f}</td>"
            f"<td>{it.effective_leverage:.2f}x</td>"
            f"<td>{it.breakeven_price:.1f}</td>"
            f"<td>{html.escape(it.call_risk_status)}</td>"
            f"<td>{it.cb_volume:,.0f}</td>"
            f"<td>{it.momentum_score:.1f}</td>"
            f"<td>{html.escape(it.neckline_status)}</td>"
            f"<td>{html.escape(it.warrant_opportunity_signal)}</td>"
            f"</tr>"
        )

    diag_blocks: list[str] = []
    if gdrive_logs:
        diag_items = []
        for entry in gdrive_logs:
            status_txt = (
                f"HTTP {entry.get('status_code')} ({entry.get('response') or 'OK'})"
                if entry.get("ok")
                else f"SKIPPED ({entry.get('reason', 'N/A')})"
            )
            diag_items.append(
                f"<li><code>{html.escape(str(entry.get('subfolder', '')))}/{html.escape(str(entry.get('filename', '')))}</code> → {html.escape(status_txt)}</li>"
            )
        diag_blocks.append(
            '<div class="card"><details><summary style="cursor:pointer;color:#9ca3af;font-size:0.85rem;">'
            'Google Drive 備份歸檔紀錄</summary>'
            f'<ul style="font-size:0.82rem;color:#cbd5e1;margin-top:8px;">{"".join(diag_items)}</ul>'
            "</details></div>"
        )
    if RUNTIME_DIAGNOSTICS:
        rt_items = "".join(f"<li><code>{html.escape(line)}</code></li>" for line in RUNTIME_DIAGNOSTICS)
        diag_blocks.append(
            '<div class="card"><details><summary style="cursor:pointer;color:#9ca3af;font-size:0.85rem;">'
            '系統抓取與模型診斷日誌</summary>'
            f'<ul style="font-size:0.82rem;color:#cbd5e1;margin-top:8px;">{rt_items}</ul>'
            "</details></div>"
        )
    gdrive_diag_html = "\n  ".join(diag_blocks)

    full_html = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>{html.escape(title)}</title>
<style>
  :root {{ --bg:#0b1120; --card:#111827; --border:#1f2937; --text:#e5e7eb; --muted:#9ca3af; --accent:#38bdf8; }}
  * {{ box-sizing: border-box; }}
  body {{ margin:0; font-family: -apple-system, BlinkMacSystemFont, "Noto Sans TC", "Microsoft JhengHei", sans-serif; background:var(--bg); color:var(--text); line-height:1.6; }}
  .wrap {{ max-width: 1180px; margin: 0 auto; padding: 16px; }}
  .hero {{ background: linear-gradient(135deg, #0f172a, #1e293b); border:1px solid var(--border); border-radius:14px; padding:18px; margin-bottom:16px; }}
  .hero h1 {{ margin:0 0 6px; font-size:1.35rem; color:#f8fafc; }}
  .hero p {{ margin:0; color:var(--muted); font-size:0.92rem; }}
  .controls {{ display:flex; flex-wrap:wrap; gap:8px; margin-bottom:14px; align-items:center; }}
  .pill {{ background:#1e293b; color:#cbd5e1; border:1px solid #334155; border-radius:999px; padding:6px 12px; font-size:0.85rem; cursor:pointer; }}
  .pill.active {{ background:#0284c7; color:#fff; border-color:#38bdf8; }}
  .search {{ flex:1; min-width:180px; background:#111827; border:1px solid #334155; color:#f8fafc; border-radius:8px; padding:7px 12px; font-size:0.9rem; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:14px; margin-bottom:16px; }}
  .table-wrap {{ overflow-x:auto; }}
  table {{ width:100%; border-collapse:collapse; font-size:0.82rem; white-space:nowrap; }}
  th, td {{ border:1px solid #1f2937; padding:7px 8px; text-align:right; }}
  th {{ background:#1e293b; color:#38bdf8; position:sticky; top:0; text-align:center; cursor:pointer; user-select:none; }}
  th:hover {{ background:#334155; }}
  td:nth-child(1), td:nth-child(2), td:nth-child(3), td:nth-child(13), td:nth-child(16), td:nth-child(17) {{ text-align:center; }}
  tr.row-warrant {{ background: rgba(56, 189, 248, 0.14); color:#7dd3fc; }}
  tr.row-neck {{ background: rgba(250, 204, 21, 0.12); color:#fde047; }}
  tr.row-breakout {{ background: rgba(34, 197, 94, 0.12); color:#86efac; }}
  tr.row-risk {{ background: rgba(239, 68, 68, 0.14); color:#fca5a5; }}
  .charts img {{ width:100%; height:auto; border-radius:10px; margin-top:10px; border:1px solid #1f2937; }}
  .report h2 {{ color:#38bdf8; border-bottom:1px solid #1f2937; padding-bottom:6px; font-size:1.12rem; margin-top:20px; }}
  .report h3 {{ color:#facc15; font-size:1rem; }}
  .report blockquote {{ border-left:3px solid #38bdf8; margin:10px 0; padding:6px 12px; background:#0f172a; color:#cbd5e1; }}
  @media (max-width:640px) {{ .hero h1 {{ font-size:1.12rem; }} table {{ font-size:0.75rem; }} }}
</style>
</head>
<body>
<div class="wrap">
  <div class="hero">
    <h1>{html.escape(title)}</h1>
    <p>{html.escape(subtitle)}</p>
  </div>

  <div class="card">
    <div class="controls">
      <button class="pill active" onclick="filterRows('all', this)">全部 ({len(items)})</button>
      <button class="pill" onclick="filterRows('watchlist', this)">⭐ 自選清單</button>
      <button class="pill" onclick="filterRows('warrant', this)">⚡ 破前高權證</button>
      <button class="pill" onclick="filterRows('neck', this)">🚨 ±5%頸線警戒</button>
      <button class="pill" onclick="filterRows('breakout', this)">★ 剛突破頸線</button>
      <button class="pill" onclick="filterRows('risk', this)">⚠️ 強贖/利空</button>
      <input id="q" class="search" type="search" placeholder="搜尋代號或名稱…" oninput="filterSearch(this.value)" />
    </div>
    <div class="table-wrap">
      <table id="cbTable">
        <thead>
          <tr><th>自選</th><th>代號</th><th>名稱</th><th>CB價</th><th>轉換價</th><th>母股價</th><th>距轉換價</th><th>Parity</th><th>溢價率</th><th>CBAS權利金</th><th>實質槓桿</th><th>兩平股價</th><th>強贖風險</th><th>量(張)</th><th>動能分</th><th>頸線雷達</th><th>前高/權證訊號</th></tr>
        </thead>
        <tbody>{"".join(rows_html)}</tbody>
      </table>
    </div>
  </div>

  <div class="card charts">
    <h2 style="margin-top:0;color:#38bdf8;">量化結構圖表</h2>
    {f'<img src="data:image/png;base64,{table_b64}" alt="CB Summary Table" />' if table_b64 else ''}
    {f'<img src="data:image/png;base64,{chart_b64}" alt="CB Dual Radar Chart" />' if chart_b64 else ''}
  </div>

  <div class="card report">
    {report_html}
  </div>
  {gdrive_diag_html}
</div>
<script>
let currentTag = 'all';
function applyFilters() {{
  const kw = (document.getElementById('q').value || '').trim().toLowerCase();
  document.querySelectorAll('#cbTable tbody tr').forEach(tr => {{
    const tags = tr.getAttribute('data-tags') || '';
    const hay = (tr.getAttribute('data-search') || '').toLowerCase();
    const okTag = currentTag === 'all' || tags.includes(currentTag);
    const okKw = !kw || hay.includes(kw);
    tr.style.display = (okTag && okKw) ? '' : 'none';
  }});
}}
function filterRows(tag, btn) {{
  currentTag = tag;
  document.querySelectorAll('.pill').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  applyFilters();
}}
function filterSearch() {{ applyFilters(); }}
document.querySelectorAll('#cbTable thead th').forEach((th, idx) => {{
  let asc = false;
  th.addEventListener('click', () => {{
    asc = !asc;
    const tbody = document.querySelector('#cbTable tbody');
    const rows = Array.from(tbody.querySelectorAll('tr'));
    rows.sort((a, b) => {{
      const ta = (a.children[idx]?.innerText || '').trim();
      const tb = (b.children[idx]?.innerText || '').trim();
      const na = parseFloat(ta.replace(/[,%+x]/g, ''));
      const nb = parseFloat(tb.replace(/[,%+x]/g, ''));
      if (!Number.isNaN(na) && !Number.isNaN(nb)) {{
        return asc ? na - nb : nb - na;
      }}
      return asc ? ta.localeCompare(tb, 'zh-Hant') : tb.localeCompare(ta, 'zh-Hant');
    }});
    rows.forEach(r => tbody.appendChild(r));
  }});
}});
</script>
</body>
</html>
"""
    path = Path(out_html_path)
    path.write_text(full_html, encoding="utf-8")
    return path


def _classify_watchlist_valuation(it: CBAnalytics) -> tuple[str, str]:
    """Give explicit status & valuation assessment for each watchlist CB."""
    if it.call_risk_status != "安全" or it.bad_news_hits:
        reasons = []
        if it.call_risk_status != "安全":
            reasons.append(it.call_risk_status)
        if it.bad_news_hits:
            reasons.append(f"利空關鍵字({','.join(it.bad_news_hits)})")
        return "⚠️ 風險注意", f"觸發風控警示（{'；'.join(reasons)}），建議檢查強贖條款或基本面。"
    if "建議權證" in it.warrant_opportunity_signal:
        return "⚡ 破前高權證機會", "母股剛突破前高且 CB 尚未過前高，具補漲動能，可搭配高流動性認購權證短線操作 1–3 天。"
    if abs(it.stock_vs_conv_pct) <= 5.0:
        return "🚨 價平頸線警戒", f"母股距轉換價 {it.stock_vs_conv_pct:+.1f}%（±5% 亮燈警戒區），溢價率 {it.premium_rate:+.1f}%，留意放量表態。"
    if 5.0 < it.stock_vs_conv_pct <= 25.0:
        return "🔥 強勢突破區", f"母股站穩轉換價之上 {it.stock_vs_conv_pct:+.1f}%，CBAS 實質槓桿 {it.effective_leverage:.2f}x。"
    if -15.0 <= it.stock_vs_conv_pct < -5.0:
        return "👀 逼近頸線觀察", f"母股距轉換價 {it.stock_vs_conv_pct:+.1f}%，逼近轉換價頸線。"
    return "💎 折價債底區", f"母股低於轉換價 {it.stock_vs_conv_pct:+.1f}%，具百元債底保護優勢，溢價率 {it.premium_rate:+.1f}%。"


def generate_watchlist_status_markdown(
    watchlist_entries: dict[str, WatchlistEntry],
    analytics_items: list[CBAnalytics],
    trade_date: str,
    executed_at: datetime,
) -> str:
    """Render cb_watchlist_status.md with valuation, radar signals, and skipped-target diagnostics."""
    timestamp_str = executed_at.strftime("%Y-%m-%d %H:%M:%S %Z (UTC%z)")
    subfolder = cb_publisher.get_gdrive_subfolder()
    version = cb_publisher.get_project_version()

    lines: list[str] = [
        "# 台股可轉債（CB）收藏清單評價與狀態",
        "",
        f"- **產出時間 (Taiwan Time)**: `{timestamp_str}`",
        f"- **資料交易日**: `{trade_date}`",
        f"- **專案版本 / 歸檔路徑**: `{version}` (`AI_Hub/04_Output/{subfolder}/`)",
        "",
    ]

    if not watchlist_entries:
        lines.extend(
            [
                "## 目前清單狀態：📭 收藏清單為空",
                "",
                f"> `{DEFAULT_WATCHLIST_PATH}` 目前沒有任何有效標的，請加入 `cb_id,cb_name,conv_price,due_date,tcri` 後重新執行。",
                "",
            ]
        )
        return "\n".join(lines)

    by_cb_id = {it.cb_id: it for it in analytics_items if it.in_watchlist}
    priced_items = [by_cb_id[cid] for cid in watchlist_entries if cid in by_cb_id]
    missing_entries = [entry for cid, entry in watchlist_entries.items() if cid not in by_cb_id]

    lines.extend(
        [
            "## 一、 自選清單追蹤總覽",
            "",
            f"- **清單總檔數**: `{len(watchlist_entries)}` 檔（成功取得即時市場報價：`{len(priced_items)}` 檔；暫缺報價／已下櫃：`{len(missing_entries)}` 檔）",
            "",
        ]
    )

    if priced_items:
        lines.extend(
            [
                "| CB代號 | 名稱 | 母股 | CB價 | 轉換價 | 母股價 | 距轉換價 | Parity | 溢價率 | CBAS權利金 | 實質槓桿 | 強贖風險 | 頸線雷達 | 破前高/權證 | 評價與狀態 |",
                "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | --- | --- |",
            ]
        )
        for it in priced_items:
            status_label, _ = _classify_watchlist_valuation(it)
            lines.append(
                f"| {it.cb_id} | {it.cb_name} | {it.stock_id} | {it.cb_price:.2f} | {it.conv_price:.2f} | "
                f"{it.stock_price:.2f} | {it.stock_vs_conv_pct:+.1f}% | {it.parity:.1f} | {it.premium_rate:+.1f}% | "
                f"{it.cbas_premium:.2f} | {it.effective_leverage:.2f}x | {it.call_risk_status} | "
                f"{it.neckline_status} | {it.warrant_opportunity_signal} | {status_label} |"
            )
        lines.extend(["", "## 二、 各收藏標的明細與操作判讀", ""])
        for it in priced_items:
            status_label, reason = _classify_watchlist_valuation(it)
            lines.extend(
                [
                    f"### {it.cb_id} {it.cb_name}（母股：{it.stock_id}） — {status_label}",
                    f"- **狀態判讀**: {reason}",
                    (
                        f"- **核心量化**: CB `{it.cb_price:.2f}`｜轉換價 `{it.conv_price:.2f}`｜母股 `{it.stock_price:.2f}`"
                        f"（距轉換價 `{it.stock_vs_conv_pct:+.1f}%`）｜Parity `{it.parity:.1f}`｜溢價率 `{it.premium_rate:+.1f}%`｜動能分 `{it.momentum_score:.1f}`"
                    ),
                    (
                        f"- **CBAS 與強贖**: TCRI `{it.tcri:.0f}`｜權利金 `{it.cbas_premium:.2f}`（每張 `{it.cbas_cost_per_lot:,.0f}` 元）｜"
                        f"實質槓桿 `{it.effective_leverage:.2f}x`｜兩平股價 `{it.breakeven_price:.2f}`｜強贖風險 `{it.call_risk_status}`（近30日達標 `{it.days_above_130}` 日）"
                    ),
                    f"- **資料來源**: `{it.stock_source}`",
                ]
            )
            if it.recommended_warrants:
                w_txt = "；".join(
                    f"`{w.warrant_id}` {w.warrant_name}（價 {w.close_price or 0:.2f} / 量 {w.volume_lots:,.0f}張 / 剩{w.days_to_maturity}天）"
                    for w in it.recommended_warrants[:3]
                )
                lines.append(f"- **1-3 天高流動性權證候選**: {w_txt}")
            lines.append("")

    if missing_entries:
        lines.extend(["## 三、 暫缺報價或已到期下櫃標的", ""])
        for m in missing_entries:
            lines.append(
                f"- **{m.cb_id} {m.cb_name}**（參考轉換價 `{m.conv_price or 'N/A'}`｜到期日 `{m.due_date or 'N/A'}`）：目前公開行情來源查無有效收盤價，已依規則略過計價（不編造假價格）。"
            )
        lines.append("")

    lines.append("> 本報告由 TW-CB-Bot 自動產出並歸檔，僅供研究追蹤參考。")
    lines.append("")
    return "\n".join(lines)


def generate_cb_error_log_markdown(
    executed_at: datetime,
    source_script: str,
    exc: Exception,
    tb_str: str,
) -> str:
    """Render cb_error_log.md when a fatal pipeline error occurs."""
    timestamp_str = executed_at.strftime("%Y-%m-%d %H:%M:%S %Z (UTC%z)")
    subfolder = cb_publisher.get_gdrive_subfolder()
    return f"""# TW-CB-Bot Execution Error Log

- **執行狀態 (Status)**: ❌ FAILED
- **發生時間 (Taiwan Time)**: `{timestamp_str}`
- **執行程式 (Script)**: `{source_script}`
- **專案版本 / 目標資料夾**: `{cb_publisher.get_project_version()}` (`{subfolder}`)
- **錯誤類型 (Exception Type)**: `{type(exc).__name__}`
- **錯誤摘要 (Error Message)**: `{exc}`

## 詳細堆疊追蹤 (Traceback)

```text
{tb_str.strip()}
```
"""


def _split_sections_with_tables(md_text: str, max_len: int = 3500) -> list[dict[str, Any]]:
    """Split Markdown report by major chapters (## ) and 3,500-char limit, extracting table PNGs."""
    normalized = _convert_tree_text_to_table(md_text)
    sections = re.split(r"(?m)(?=^##\s+)", normalized.strip())
    chunks: list[dict[str, Any]] = []

    for sec in sections:
        sec = sec.strip()
        if not sec:
            continue
        lines = sec.splitlines()
        title = lines[0].lstrip("#").strip() if lines[0].startswith("#") else "CB 量化報告"
        body_lines = lines[1:] if lines[0].startswith("#") else lines

        # Extract first contiguous Markdown table if present
        table_lines: list[str] = []
        non_table_lines: list[str] = []
        in_tbl = False
        tbl_captured = False
        for ln in body_lines:
            if not tbl_captured and ln.strip().startswith("|"):
                in_tbl = True
                table_lines.append(ln)
            else:
                if in_tbl:
                    in_tbl = False
                    tbl_captured = True
                    non_table_lines.append(
                        "📊 （本節結構化對齊表格已繪製於下方卡片圖中，點擊表格可放大檢視）"
                    )
                non_table_lines.append(ln)
        if in_tbl and table_lines:
            non_table_lines.append(
                "📊 （本節結構化對齊表格已繪製於下方卡片圖中，點擊表格可放大檢視）"
            )

        table_png = _render_md_table_to_png_bytes(table_lines) if table_lines else None
        text_body = "\n".join(non_table_lines).strip() or "（請見下方內嵌圖表）"

        # Split over 3,500 chars cleanly by line
        part_buf: list[str] = []
        part_len = 0
        part_idx = 1
        for ln in text_body.splitlines():
            if part_len + len(ln) + 1 > max_len and part_buf:
                chunks.append(
                    {
                        "title": title if part_idx == 1 else f"{title}（續 {part_idx}）",
                        "description": "\n".join(part_buf),
                        "table_png": table_png if part_idx == 1 else None,
                    }
                )
                part_buf = [ln]
                part_len = len(ln) + 1
                part_idx += 1
            else:
                part_buf.append(ln)
                part_len += len(ln) + 1

        if part_buf:
            chunks.append(
                {
                    "title": title if part_idx == 1 else f"{title}（續 {part_idx}）",
                    "description": "\n".join(part_buf),
                    "table_png": table_png if part_idx == 1 else None,
                }
            )

    return chunks


def _embed_color_for_text(title: str, desc: str) -> int:
    combined = f"{title}\n{desc}"
    if any(k in combined for k in ("強贖", "風險", "砍單", "處置")):
        return 0xEF4444
    if "頸線亮燈" in combined or "🚨頸線" in combined:
        return 0xFACC15
    if "剛突破" in combined or "CBAS" in combined:
        return 0x22C55E
    return 0x38BDF8


def send_discord_report(
    webhook_url: str,
    report_title: str,
    report_md: str,
    table_png_path: str | Path,
    chart_png_path: str | Path,
    report_url: str | None,
    publisher_name: str,
) -> None:
    """Send rich chapter embeds (with inline section_table_*.png), final 2 PNGs, and HTML URL."""
    if not webhook_url:
        print("[discord] DISCORD_WEBHOOK_URL not set; skipping Discord delivery.")
        return

    chunks = _split_sections_with_tables(report_md, max_len=3500)
    total_sections = len(chunks) + 1
    for idx, chunk in enumerate(chunks):
        embed: dict[str, Any] = {
            "title": chunk["title"][:256],
            "description": chunk["description"][:4000],
            "color": _embed_color_for_text(chunk["title"], chunk["description"]),
            "footer": {
                "text": (
                    f"TW-CB-Bot 量化產業戰情室 ｜ 第 {idx + 1}/{total_sections} 節 ｜ "
                    "真實數據源: TPEx + Yahoo Finance"
                )
            },
        }
        if idx == 0:
            embed["author"] = {"name": report_title[:256]}

        table_bytes: bytes | None = chunk.get("table_png")
        if table_bytes:
            fname = f"section_table_{idx}.png"
            embed["image"] = {"url": f"attachment://{fname}"}
            payload_json = json.dumps({"embeds": [embed]}, ensure_ascii=False)
            resp = requests.post(
                webhook_url,
                data={"payload_json": payload_json},
                files={"file": (fname, table_bytes, "image/png")},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        else:
            resp = requests.post(
                webhook_url,
                json={"embeds": [embed]},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        resp.raise_for_status()
        time.sleep(0.4)

    # Final summary message: 2 PNG charts + interactive HTML report URL (NO .html attachment)
    summary_lines = [
        f"TW-CB-Bot 量化產業戰情室 ｜ 第 {total_sections}/{total_sections} 節 ｜ 真實數據源: TPEx + Yahoo Finance",
        f"📊 **{report_title}**",
    ]
    if report_url:
        summary_lines.append("🌐 完整互動週報網址（手機直接點開，支援 17 項指標排序與逐檔產業研究）：")
        summary_lines.append(f"👉 {report_url} ({publisher_name})")
    else:
        summary_lines.append("ℹ️ 本次互動 HTML 已保留於 GitHub Actions Artifact。")
    summary_lines.append("🔹 圖 1：CB/CBAS 結構化總表 ｜ 🔹 圖 2：CB 價 vs Parity 散佈圖 + 頸線雷達")

    files_payload: list[tuple[str, tuple[str, bytes, str]]] = []
    for key_idx, p in enumerate((Path(table_png_path), Path(chart_png_path))):
        if p.exists():
            files_payload.append((f"files[{key_idx}]", (p.name, p.read_bytes(), "image/png")))

    if files_payload:
        resp = requests.post(
            webhook_url,
            data={"payload_json": json.dumps({"content": "\n".join(summary_lines)}, ensure_ascii=False)},
            files=files_payload,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
    else:
        resp = requests.post(
            webhook_url,
            json={"content": "\n".join(summary_lines)},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
    resp.raise_for_status()


def run_weekly_pipeline(
    watchlist_path: str | Path = DEFAULT_WATCHLIST_PATH,
    output_dir: str | Path = ".",
    dry_run: bool = False,
    mode: str = "all",
) -> int:
    valid_modes = ("all", "weekly_only", "watchlist_only")
    if mode not in valid_modes:
        raise ValueError(f"Unsupported mode '{mode}'. Valid modes: {valid_modes}")

    RUNTIME_DIAGNOSTICS.clear()
    executed_at = get_taiwan_now()
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    configure_matplotlib_chinese_font()

    version = cb_publisher.get_project_version()
    subfolder = cb_publisher.get_gdrive_subfolder()
    print(
        f"[{executed_at.isoformat()}] Starting TW-CB-Bot Weekly Master Pipeline "
        f"(mode={mode}, version={version}, gdrive_subfolder={subfolder})..."
    )

    if os.environ.get("SIMULATE_ERROR", "").lower() in {"1", "true", "yes"}:
        raise RuntimeError("Simulated execution error triggered by SIMULATE_ERROR.")

    watchlist_entries = load_my_watchlist(watchlist_path)
    items, trade_date, _, _ = fetch_tpex_cb_market_data(
        watchlist_path=watchlist_path, executed_at=executed_at
    )
    if not items and mode != "watchlist_only":
        raise RuntimeError(
            "Unable to retrieve any valid CB market items from TPEx / yfinance."
        )

    ymd = trade_date.replace("-", "")
    gdrive_uploads: list[tuple[str, str]] = []
    gdrive_logs: list[dict[str, Any]] = []

    watchlist_md = ""
    if mode in ("all", "watchlist_only"):
        watchlist_md = generate_watchlist_status_markdown(
            watchlist_entries=watchlist_entries,
            analytics_items=items,
            trade_date=trade_date,
            executed_at=executed_at,
        )
        (out_dir / "cb_watchlist_status.md").write_text(watchlist_md, encoding="utf-8")
        gdrive_uploads.append(("cb_watchlist_status.md", watchlist_md))

    report_md = ""
    ai_model = "Watchlist-Mode"
    if mode in ("all", "weekly_only"):
        historical_cases = fetch_historical_called_cases()
        report_md, ai_model = generate_gemini_weekly_report(
            items=items, trade_date=trade_date, historical_cases=historical_cases
        )
        (out_dir / "cb_weekly_report.md").write_text(report_md, encoding="utf-8")
        (out_dir / f"TW_CB_Weekly_Report_{ymd}.md").write_text(report_md, encoding="utf-8")
        gdrive_uploads.insert(0, ("cb_weekly_report.md", report_md))

    # Upload .md reports to Google Drive (CB_Radar/{PROJECT_VERSION} with YYYY-MM-DD_ prefix)
    if not dry_run:
        for base_name, md_content in gdrive_uploads:
            res = cb_publisher.upload_markdown_to_gdrive(
                base_filename=base_name,
                content=md_content,
                taiwan_now=executed_at,
                subfolder=subfolder,
            )
            gdrive_logs.append(res)

    chart_items = [it for it in items if it.in_watchlist] if mode == "watchlist_only" else items
    if not chart_items:
        chart_items = items

    table_png = render_summary_table_png(chart_items, out_dir / f"TW_CB_Table_{ymd}.png")
    chart_png = render_dual_radar_chart_png(chart_items, out_dir / f"TW_CB_Chart_{ymd}.png")

    active_md = report_md or watchlist_md
    active_title = (
        f"台股可轉債（CB / CBAS）量化週報 — {trade_date}"
        if mode != "watchlist_only"
        else f"台股可轉債（CB）自選清單評價 — {trade_date}"
    )
    html_path = render_interactive_html(
        title=active_title,
        subtitle=f"資料日：{trade_date} ｜ 追蹤標的：{len(chart_items)} 檔 ｜ 版本：{version} ｜ 生成模型：{ai_model}",
        items=chart_items,
        report_md=active_md,
        table_png_path=table_png,
        chart_png_path=chart_png,
        out_html_path=out_dir / f"TW_CB_Weekly_Report_{ymd}.html",
        gdrive_logs=gdrive_logs,
    )

    report_url: str | None = None
    publisher_name = "Dry-Run"
    if not dry_run:
        report_url, publisher_name = cb_publisher.publish_weekly_report(html_path, ymd)
        webhook_url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
        send_discord_report(
            webhook_url=webhook_url,
            report_title=active_title,
            report_md=active_md,
            table_png_path=table_png,
            chart_png_path=chart_png,
            report_url=report_url,
            publisher_name=publisher_name,
        )

    print(
        f"Done! mode={mode}, trade_date={trade_date}, items={len(chart_items)}, model={ai_model}, "
        f"gdrive_uploads={len(gdrive_logs)}, publisher={publisher_name}, url={report_url}"
    )
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="TW-CB-Bot Weekly Master Pipeline (Discord + GitHub Pages + Google Drive)"
    )
    parser.add_argument(
        "--mode",
        choices=("all", "weekly_only", "watchlist_only"),
        default=os.environ.get("CB_PIPELINE_MODE", "all").strip().lower() or "all",
        help="Pipeline mode: all, weekly_only, or watchlist_only.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Skip external publishing, Google Drive webhook, and Discord push.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    executed_at = get_taiwan_now()
    try:
        return run_weekly_pipeline(dry_run=args.dry_run, mode=args.mode)
    except Exception as exc:
        tb = traceback.format_exc()
        print(f"Weekly pipeline error: {exc}\n{tb}", file=sys.stderr)
        err_md = generate_cb_error_log_markdown(
            executed_at=executed_at,
            source_script="cb_master_pipeline.py",
            exc=exc,
            tb_str=tb,
        )
        Path("cb_error_log.md").write_text(err_md, encoding="utf-8")
        if not args.dry_run:
            try:
                cb_publisher.upload_markdown_to_gdrive(
                    base_filename="cb_error_log.md",
                    content=err_md,
                    taiwan_now=executed_at,
                )
            except Exception as upload_exc:
                print(
                    f"[gdrive] Failed to upload cb_error_log.md: {upload_exc}",
                    file=sys.stderr,
                )
        return 1


if __name__ == "__main__":
    sys.exit(main())
