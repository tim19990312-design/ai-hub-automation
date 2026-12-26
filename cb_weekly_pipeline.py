from __future__ import annotations

import argparse
import csv
import math
import os
import sys
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests

try:
    import pandas as pd
except ImportError:  # pragma: no cover - graceful degradation if pandas is absent
    pd = None  # type: ignore[assignment]

try:
    import yfinance as yf
except ImportError:  # pragma: no cover - graceful degradation if yfinance is absent
    yf = None  # type: ignore[assignment]

WEEKLY_REPORT_FILENAME = "cb_weekly_report.md"
WATCHLIST_REPORT_FILENAME = "cb_watchlist_status.md"
ERROR_LOG_FILENAME = "cb_error_log.md"
DEFAULT_WATCHLIST_PATH = "watchlist_cb.csv"

REQUEST_TIMEOUT_SECONDS = 25
HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}

TWSE_STOCK_DAY_ALL_URL = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
TPEX_STOCK_QUOTES_URL = (
    "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"
)
TPEX_CB_OPENAPI_URL = "https://www.tpex.org.tw/openapi/v1/tpex_cb_daily_quotes"
TPEX_CB_WEB_QUOTES_URL = "https://www.tpex.org.tw/www/zh-tw/bond/cbDailyQuotes"

VALID_MODES = ("all", "weekly_only", "watchlist_only")

# Curated high-growth themes frequently associated with active Taiwan CB issuance.
HIGH_GROWTH_THEMES: list[dict[str, Any]] = [
    {
        "theme": "AI 伺服器與高速 CCL / 散熱",
        "thesis": "AI 運算規格升級帶動高階 CCL、液冷散熱與伺服器代工擴產，為近年 CB 發行與股性連動最活躍族群。",
        "stocks": [
            ("2383", "台光電"),
            ("3017", "奇鋐"),
            ("2317", "鴻海"),
            ("3324", "雙鴻"),
        ],
    },
    {
        "theme": "半導體先進封裝與設備耗材",
        "thesis": "CoWoS 與先進製程資本支出持續擴大，中小型設備廠常透過 CB 籌資擴廠，具高成長彈性。",
        "stocks": [
            ("3131", "弘塑"),
            ("6187", "萬潤"),
            ("3583", "辛耘"),
            ("6223", "旺矽"),
        ],
    },
    {
        "theme": "重電儲能與電網強韌",
        "thesis": "台電強韌電網計畫與北美變壓器需求支撐訂單能見度，族群波動大、適合留意 CB 折溢價輪動。",
        "stocks": [
            ("1519", "華城"),
            ("1513", "中興電"),
            ("1503", "士電"),
            ("1504", "東元"),
        ],
    },
    {
        "theme": "矽光子 CPO 與高速光通訊",
        "thesis": "資料中心 800G/1.6T 升級與矽光子題材吸金，股價彈性高但波動劇烈，需嚴控 CB 溢價風險。",
        "stocks": [
            ("3363", "上詮"),
            ("4979", "華星光"),
            ("3450", "聯鈞"),
            ("3163", "波若威"),
        ],
    },
]

# Representative benchmark symbols for Taiwan market overview.
MARKET_BENCHMARKS: list[tuple[str, str]] = [
    ("^TWII", "台灣加權指數 (TAIEX)"),
    ("0050.TW", "元大台灣50 (0050)"),
    ("^TWOII", "櫃買指數 (TPEx)"),
]


@dataclass
class WatchlistItem:
    cb_code: str
    stock_code: str
    name: str
    conversion_price: float | None
    cost_price: float | None
    notes: str


@dataclass
class StockQuote:
    stock_code: str
    name: str = ""
    price: float | None = None
    prev_close: float | None = None
    daily_change_pct: float | None = None
    week_change_pct: float | None = None
    volume: float | None = None
    avg_volume_5d: float | None = None
    trade_date: str = ""
    source: str = "unavailable"
    error: str | None = None


@dataclass
class CBMarketQuote:
    cb_code: str
    name: str
    close_price: float | None = None
    change: float | None = None
    volume: float | None = None
    amount: float | None = None
    conversion_price: float | None = None
    trade_date: str = ""
    source: str = "TPEx"


@dataclass
class WatchlistEvaluation:
    item: WatchlistItem
    stock_quote: StockQuote
    cb_quote: CBMarketQuote | None
    theoretical_value: float | None
    bias_pct: float | None
    cb_market_price: float | None
    conversion_premium_pct: float | None
    estimated_pnl_pct: float | None
    pnl_basis: str
    status_label: str
    evaluation_reason: str


@dataclass
class MarketDataContext:
    twse_quotes: dict[str, StockQuote] = field(default_factory=dict)
    tpex_quotes: dict[str, StockQuote] = field(default_factory=dict)
    cb_quotes: dict[str, CBMarketQuote] = field(default_factory=dict)
    stock_cache: dict[str, StockQuote] = field(default_factory=dict)
    source_status: dict[str, str] = field(default_factory=dict)
    twse_breadth: dict[str, int] = field(default_factory=dict)
    tpex_breadth: dict[str, int] = field(default_factory=dict)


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
        raise ValueError("GDRIVE_WEBHOOK_URL must be a valid HTTP/HTTPS URL.")
    return webhook_url


def send_to_webhook(
    webhook_url: str, filename: str, content: str
) -> requests.Response:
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


def parse_float(value: Any) -> float | None:
    """Safely parse numeric strings (including commas, +/- signs, dashes) into float."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        if math.isnan(value) or math.isinf(value):
            return None
        return float(value)
    text = str(value).strip()
    if not text or text in {"-", "--", "---", "N/A", "nan", "NaN", "None", "除權", "除息"}:
        return None
    cleaned = text.replace(",", "").replace("+", "").replace("%", "").strip()
    try:
        parsed = float(cleaned)
        if math.isnan(parsed) or math.isinf(parsed):
            return None
        return parsed
    except ValueError:
        return None


def parse_roc_date(raw_date: str) -> str:
    """Convert ROC date string (e.g. '1150731' or '115/07/31') into YYYY-MM-DD."""
    text = str(raw_date or "").strip()
    if not text:
        return ""
    if "/" in text:
        parts = text.split("/")
        if len(parts) == 3 and parts[0].isdigit():
            year = int(parts[0])
            if year < 1911:
                year += 1911
            return f"{year:04d}-{int(parts[1]):02d}-{int(parts[2]):02d}"
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) == 7:
        year = int(digits[:3]) + 1911
        return f"{year:04d}-{digits[3:5]}-{digits[5:7]}"
    if len(digits) == 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return text


def normalize_stock_code(stock_code: str) -> str:
    """Return canonical stock code without trailing .TW/.TWO for OpenAPI lookup."""
    code = str(stock_code or "").strip().upper()
    for suffix in (".TWO", ".TW"):
        if code.endswith(suffix):
            return code[: -len(suffix)]
    return code


def format_number(value: float | None, decimals: int = 2, suffix: str = "") -> str:
    if value is None:
        return "N/A"
    return f"{value:,.{decimals}f}{suffix}"


def format_signed_pct(value: float | None, decimals: int = 2) -> str:
    if value is None:
        return "N/A"
    sign = "+" if value > 0 else ""
    return f"{sign}{value:.{decimals}f}%"


def escape_md_cell(text: str) -> str:
    """Escape pipe characters and newlines so Markdown tables stay intact."""
    return str(text or "").replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def load_watchlist(csv_path: str | Path = DEFAULT_WATCHLIST_PATH) -> tuple[list[WatchlistItem], bool]:
    """Load watchlist items from CSV. Returns (items, file_exists)."""
    path = Path(csv_path)
    if not path.exists():
        return [], False

    items: list[WatchlistItem] = []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            return [], True

        for raw_row in reader:
            if not raw_row:
                continue
            normalized = {
                (k or "").strip().lower(): (v or "").strip()
                for k, v in raw_row.items()
                if k is not None
            }
            cb_code = normalized.get("cb_code", "")
            stock_code = normalized.get("stock_code", "")
            name = normalized.get("name", "")
            if not cb_code and not stock_code and not name:
                continue
            if cb_code.startswith("#"):
                continue

            items.append(
                WatchlistItem(
                    cb_code=cb_code,
                    stock_code=stock_code,
                    name=name or cb_code or stock_code,
                    conversion_price=parse_float(normalized.get("conversion_price")),
                    cost_price=parse_float(normalized.get("cost_price")),
                    notes=normalized.get("notes", ""),
                )
            )
    return items, True


def fetch_twse_stock_snapshot(
    timeout: int = REQUEST_TIMEOUT_SECONDS,
) -> tuple[dict[str, StockQuote], dict[str, int], str]:
    """Fetch official TWSE daily closing quotes for fallback and market breadth."""
    try:
        response = requests.get(
            TWSE_STOCK_DAY_ALL_URL, headers=HTTP_HEADERS, timeout=timeout
        )
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, list) or not data:
            return {}, {}, "⚠️ 回傳空資料"

        quotes: dict[str, StockQuote] = {}
        up = down = flat = 0
        latest_date = ""

        for row in data:
            if not isinstance(row, dict):
                continue
            code = str(row.get("Code", "")).strip()
            if not code:
                continue
            price = parse_float(row.get("ClosingPrice"))
            change = parse_float(row.get("Change"))
            volume = parse_float(row.get("TradeVolume"))
            trade_date = parse_roc_date(row.get("Date", ""))
            if trade_date and not latest_date:
                latest_date = trade_date

            prev_close: float | None = None
            daily_change_pct: float | None = None
            if price is not None and change is not None:
                prev_close = price - change
                if prev_close > 0:
                    daily_change_pct = (change / prev_close) * 100.0
                if change > 0:
                    up += 1
                elif change < 0:
                    down += 1
                else:
                    flat += 1

            quotes[code] = StockQuote(
                stock_code=code,
                name=str(row.get("Name", "")).strip(),
                price=price,
                prev_close=prev_close,
                daily_change_pct=daily_change_pct,
                volume=volume,
                trade_date=trade_date,
                source="TWSE OpenAPI",
            )

        breadth = {"up": up, "down": down, "flat": flat, "total": len(quotes)}
        status = f"✅ 正常 ({len(quotes)} 檔{f', {latest_date}' if latest_date else ''})"
        return quotes, breadth, status
    except Exception as exc:
        return {}, {}, f"⚠️ 抓取失敗 ({type(exc).__name__}: {exc})"


def fetch_tpex_stock_snapshot(
    timeout: int = REQUEST_TIMEOUT_SECONDS,
) -> tuple[dict[str, StockQuote], dict[str, int], str]:
    """Fetch official TPEx OTC daily closing quotes for fallback and market breadth."""
    try:
        response = requests.get(
            TPEX_STOCK_QUOTES_URL, headers=HTTP_HEADERS, timeout=timeout
        )
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, list) or not data:
            return {}, {}, "⚠️ 回傳空資料"

        quotes: dict[str, StockQuote] = {}
        up = down = flat = 0
        latest_date = ""

        for row in data:
            if not isinstance(row, dict):
                continue
            code = str(
                row.get("SecuritiesCompanyCode") or row.get("Code") or ""
            ).strip()
            if not code:
                continue
            price = parse_float(row.get("Close"))
            change = parse_float(row.get("Change"))
            volume = parse_float(row.get("TradingShares"))
            trade_date = parse_roc_date(row.get("Date", ""))
            if trade_date and not latest_date:
                latest_date = trade_date

            prev_close: float | None = None
            daily_change_pct: float | None = None
            if price is not None and change is not None:
                prev_close = price - change
                if prev_close > 0:
                    daily_change_pct = (change / prev_close) * 100.0
                if change > 0:
                    up += 1
                elif change < 0:
                    down += 1
                else:
                    flat += 1

            quotes[code] = StockQuote(
                stock_code=code,
                name=str(row.get("CompanyName") or row.get("Name") or "").strip(),
                price=price,
                prev_close=prev_close,
                daily_change_pct=daily_change_pct,
                volume=volume,
                trade_date=trade_date,
                source="TPEx OpenAPI",
            )

        breadth = {"up": up, "down": down, "flat": flat, "total": len(quotes)}
        status = f"✅ 正常 ({len(quotes)} 檔{f', {latest_date}' if latest_date else ''})"
        return quotes, breadth, status
    except Exception as exc:
        return {}, {}, f"⚠️ 抓取失敗 ({type(exc).__name__}: {exc})"


def _parse_cb_row(row: dict[str, Any], default_date: str = "") -> CBMarketQuote | None:
    """Normalize heterogeneous TPEx CB JSON/dict row schemas into CBMarketQuote."""
    cleaned = {str(k).strip(): v for k, v in row.items() if k is not None}
    cb_code = str(
        cleaned.get("BondCode")
        or cleaned.get("Code")
        or cleaned.get("債券代號")
        or cleaned.get("代號")
        or ""
    ).strip()
    if not cb_code:
        return None
    name = str(
        cleaned.get("BondName")
        or cleaned.get("Name")
        or cleaned.get("債券簡稱")
        or cleaned.get("名稱")
        or cb_code
    ).strip()
    close_price = parse_float(
        cleaned.get("Close")
        or cleaned.get("ClosingPrice")
        or cleaned.get("收盤")
        or cleaned.get("收盤價")
        or cleaned.get("參考價")
    )
    change = parse_float(
        cleaned.get("Change") or cleaned.get("漲跌") or cleaned.get("漲跌價")
    )
    volume = parse_float(
        cleaned.get("Volume")
        or cleaned.get("TradingVolume")
        or cleaned.get("成交張數")
        or cleaned.get("成交量")
        or cleaned.get("單位")
    )
    amount = parse_float(
        cleaned.get("Amount")
        or cleaned.get("TradingAmount")
        or cleaned.get("成交金額")
    )
    conversion_price = parse_float(
        cleaned.get("ConversionPrice") or cleaned.get("轉換價")
    )
    trade_date = parse_roc_date(
        cleaned.get("Date") or cleaned.get("日期") or default_date
    )
    return CBMarketQuote(
        cb_code=cb_code,
        name=name,
        close_price=close_price,
        change=change,
        volume=volume,
        amount=amount,
        conversion_price=conversion_price,
        trade_date=trade_date,
    )


def fetch_tpex_cb_market_quotes(
    executed_at: datetime,
    timeout: int = REQUEST_TIMEOUT_SECONDS,
) -> tuple[dict[str, CBMarketQuote], str]:
    """Fetch Taiwan CB market quotes from TPEx public endpoints with graceful fallback."""
    errors: list[str] = []

    # Tier 1: TPEx OpenAPI CB daily quotes endpoint
    try:
        response = requests.get(
            TPEX_CB_OPENAPI_URL, headers=HTTP_HEADERS, timeout=timeout
        )
        if response.status_code == 200:
            payload = response.json()
            if isinstance(payload, list) and payload:
                quotes: dict[str, CBMarketQuote] = {}
                for row in payload:
                    if isinstance(row, dict):
                        parsed = _parse_cb_row(row)
                        if parsed and parsed.close_price is not None:
                            quotes[parsed.cb_code] = parsed
                if quotes:
                    sample_date = next(
                        (q.trade_date for q in quotes.values() if q.trade_date), ""
                    )
                    return (
                        quotes,
                        f"✅ 正常 - TPEx OpenAPI ({len(quotes)} 檔"
                        f"{f', {sample_date}' if sample_date else ''})",
                    )
        errors.append(f"OpenAPI HTTP {response.status_code}")
    except Exception as exc:
        errors.append(f"OpenAPI {type(exc).__name__}")

    # Tier 2: TPEx Web JSON CB daily quotes (walk back recent calendar days for holidays/weekends)
    for offset in range(0, 6):
        target_day = executed_at.date() - timedelta(days=offset)
        roc_year = target_day.year - 1911
        roc_date_str = f"{roc_year}/{target_day.month:02d}/{target_day.day:02d}"
        iso_date_str = target_day.isoformat()
        try:
            response = requests.get(
                TPEX_CB_WEB_QUOTES_URL,
                params={"date": roc_date_str, "response": "json"},
                headers=HTTP_HEADERS,
                timeout=timeout,
            )
            if response.status_code != 200:
                continue
            payload = response.json()
            rows = None
            if isinstance(payload, dict):
                tables = payload.get("tables")
                if isinstance(tables, list) and tables and isinstance(tables[0], dict):
                    rows = tables[0].get("data")
                elif isinstance(payload.get("aaData"), list):
                    rows = payload.get("aaData")
            elif isinstance(payload, list):
                rows = payload

            if not rows:
                continue

            quotes = {}
            for row in rows:
                if isinstance(row, dict):
                    parsed = _parse_cb_row(row, default_date=iso_date_str)
                    if parsed and parsed.close_price is not None:
                        quotes[parsed.cb_code] = parsed
                elif isinstance(row, list) and len(row) >= 6:
                    cb_code = str(row[0]).strip()
                    name = str(row[1]).strip()
                    close_price = parse_float(row[2])
                    change = parse_float(row[3])
                    volume = parse_float(row[4])
                    amount = parse_float(row[5]) if len(row) > 5 else None
                    if cb_code and close_price is not None:
                        quotes[cb_code] = CBMarketQuote(
                            cb_code=cb_code,
                            name=name or cb_code,
                            close_price=close_price,
                            change=change,
                            volume=volume,
                            amount=amount,
                            trade_date=iso_date_str,
                            source="TPEx Web JSON",
                        )
            if quotes:
                return (
                    quotes,
                    f"✅ 正常 - TPEx ({len(quotes)} 檔, {iso_date_str})",
                )
        except Exception as exc:
            if offset == 0:
                errors.append(f"TPEx Web {type(exc).__name__}")
            continue

    detail = "; ".join(errors) if errors else "無最新交易日資料"
    return {}, f"⚠️ 暫時無法取得 ({detail})，已啟用現股與理論價值備援模式"


def _fetch_yfinance_history(symbol: str) -> Any:
    """Fetch ~1 month daily OHLCV DataFrame from yfinance with graceful error handling."""
    if yf is None:
        return None
    try:
        ticker = yf.Ticker(symbol)
        hist = ticker.history(period="1mo", interval="1d", auto_adjust=False)
        if hist is None or hist.empty:
            return None
        if "Close" not in hist.columns:
            return None
        hist = hist.dropna(subset=["Close"])
        if hist.empty:
            return None
        return hist
    except Exception:
        return None


def fetch_stock_quote_yfinance(stock_code: str, display_name: str = "") -> StockQuote | None:
    """Fetch a Taiwan stock or index quote via yfinance (.TW then .TWO fallback)."""
    raw_code = str(stock_code or "").strip().upper()
    if not raw_code:
        return None

    if raw_code.startswith("^") or raw_code.endswith((".TW", ".TWO")):
        candidates = [raw_code]
    else:
        candidates = [f"{raw_code}.TW", f"{raw_code}.TWO"]

    for symbol in candidates:
        hist = _fetch_yfinance_history(symbol)
        if hist is None or hist.empty:
            continue

        closes = hist["Close"].astype(float)
        latest_close = parse_float(closes.iloc[-1])
        if latest_close is None:
            continue

        prev_close = parse_float(closes.iloc[-2]) if len(closes) >= 2 else None
        daily_change_pct: float | None = None
        if prev_close and prev_close > 0:
            daily_change_pct = ((latest_close - prev_close) / prev_close) * 100.0

        # 5-trading-day (1-week) change percentage
        week_ref_idx = -6 if len(closes) >= 6 else 0
        week_ref_close = parse_float(closes.iloc[week_ref_idx])
        week_change_pct: float | None = None
        if week_ref_close and week_ref_close > 0 and len(closes) >= 2:
            week_change_pct = ((latest_close - week_ref_close) / week_ref_close) * 100.0

        volume: float | None = None
        avg_volume_5d: float | None = None
        if "Volume" in hist.columns:
            vols = hist["Volume"].dropna().astype(float)
            if not vols.empty:
                volume = parse_float(vols.iloc[-1])
                avg_volume_5d = parse_float(vols.tail(5).mean())

        last_idx = hist.index[-1]
        trade_date = (
            last_idx.strftime("%Y-%m-%d")
            if hasattr(last_idx, "strftime")
            else str(last_idx)[:10]
        )

        return StockQuote(
            stock_code=normalize_stock_code(raw_code),
            name=display_name or normalize_stock_code(raw_code),
            price=latest_close,
            prev_close=prev_close,
            daily_change_pct=daily_change_pct,
            week_change_pct=week_change_pct,
            volume=volume,
            avg_volume_5d=avg_volume_5d,
            trade_date=trade_date,
            source=f"yfinance ({symbol})",
        )
    return None


def get_stock_quote_with_fallback(
    stock_code: str,
    ctx: MarketDataContext,
    display_name: str = "",
) -> StockQuote:
    """Fetch stock quote using yfinance first, then TWSE/TPEx OpenAPI fallbacks."""
    raw = str(stock_code or "").strip().upper()
    canonical = normalize_stock_code(raw)
    cache_key = raw if raw.startswith("^") else canonical

    if cache_key in ctx.stock_cache:
        cached = ctx.stock_cache[cache_key]
        if display_name and not cached.name:
            cached.name = display_name
        return cached

    # 1. Primary: yfinance (provides weekly return & volume average)
    yf_quote = fetch_stock_quote_yfinance(raw, display_name=display_name)
    if yf_quote is not None and yf_quote.price is not None:
        # Enrich missing Chinese stock name from OpenAPI snapshots if available
        if not display_name:
            fallback_ref = ctx.twse_quotes.get(canonical) or ctx.tpex_quotes.get(canonical)
            if fallback_ref and fallback_ref.name:
                yf_quote.name = fallback_ref.name
        ctx.stock_cache[cache_key] = yf_quote
        return yf_quote

    # 2. Fallback: TWSE OpenAPI (listed)
    if canonical in ctx.twse_quotes and ctx.twse_quotes[canonical].price is not None:
        twse_q = ctx.twse_quotes[canonical]
        result = StockQuote(
            stock_code=canonical,
            name=display_name or twse_q.name or canonical,
            price=twse_q.price,
            prev_close=twse_q.prev_close,
            daily_change_pct=twse_q.daily_change_pct,
            week_change_pct=None,
            volume=twse_q.volume,
            trade_date=twse_q.trade_date,
            source="TWSE OpenAPI (備援)",
        )
        ctx.stock_cache[cache_key] = result
        return result

    # 3. Fallback: TPEx OpenAPI (OTC)
    if canonical in ctx.tpex_quotes and ctx.tpex_quotes[canonical].price is not None:
        tpex_q = ctx.tpex_quotes[canonical]
        result = StockQuote(
            stock_code=canonical,
            name=display_name or tpex_q.name or canonical,
            price=tpex_q.price,
            prev_close=tpex_q.prev_close,
            daily_change_pct=tpex_q.daily_change_pct,
            week_change_pct=None,
            volume=tpex_q.volume,
            trade_date=tpex_q.trade_date,
            source="TPEx OpenAPI (備援)",
        )
        ctx.stock_cache[cache_key] = result
        return result

    # 4. Graceful failure: return unavailable placeholder rather than crashing
    unavailable = StockQuote(
        stock_code=canonical or raw,
        name=display_name or canonical or raw,
        price=None,
        source="資料暫缺",
        error="yfinance / TWSE / TPEx 均無法取得最新報價",
    )
    ctx.stock_cache[cache_key] = unavailable
    return unavailable


def prepare_market_context(executed_at: datetime) -> MarketDataContext:
    """Load shared market snapshots once with graceful fallbacks."""
    ctx = MarketDataContext()

    ctx.source_status["yfinance"] = (
        "✅ 已載入（主要週行情來源）"
        if yf is not None
        else "⚠️ 未安裝 yfinance，改以官方 OpenAPI 備援"
    )

    twse_quotes, twse_breadth, twse_status = fetch_twse_stock_snapshot()
    ctx.twse_quotes = twse_quotes
    ctx.twse_breadth = twse_breadth
    ctx.source_status["TWSE OpenAPI"] = twse_status

    tpex_quotes, tpex_breadth, tpex_status = fetch_tpex_stock_snapshot()
    ctx.tpex_quotes = tpex_quotes
    ctx.tpex_breadth = tpex_breadth
    ctx.source_status["TPEx OpenAPI"] = tpex_status

    cb_quotes, cb_status = fetch_tpex_cb_market_quotes(executed_at)
    ctx.cb_quotes = cb_quotes
    ctx.source_status["TPEx CB 行情"] = cb_status

    return ctx


def classify_cb_status(
    stock_price: float | None,
    conversion_price: float | None,
    cb_market_price: float | None = None,
    cost_price: float | None = None,
) -> tuple[
    float | None,
    float | None,
    float | None,
    float | None,
    str,
    str,
    str,
]:
    """Compute CB theoretical metrics and assign an explicit status & evaluation.

    Returns:
        (
            theoretical_value,
            bias_pct,
            conversion_premium_pct,
            estimated_pnl_pct,
            pnl_basis,
            status_label,
            evaluation_reason,
        )
    """
    if stock_price is None or conversion_price is None or conversion_price <= 0:
        return (
            None,
            None,
            None,
            None,
            "無資料",
            "⚪ 資料不足",
            "現股報價或轉換價缺失，暫無法計算理論價值與狀態，請確認代號或稍後重試。",
        )

    theoretical_value = (stock_price / conversion_price) * 100.0
    bias_pct = ((stock_price - conversion_price) / conversion_price) * 100.0

    conversion_premium_pct: float | None = None
    if cb_market_price is not None and theoretical_value > 0:
        conversion_premium_pct = (
            (cb_market_price - theoretical_value) / theoretical_value
        ) * 100.0

    estimated_pnl_pct: float | None = None
    pnl_basis = "未填成本"
    if cost_price is not None and cost_price > 0:
        if cb_market_price is not None:
            ref_price = cb_market_price
            pnl_basis = "CB市價"
        else:
            # Conservative theoretical floor: max(100 par floor, theoretical conversion value)
            ref_price = max(100.0, theoretical_value)
            pnl_basis = "理論推估"
        estimated_pnl_pct = ((ref_price - cost_price) / cost_price) * 100.0

    # Risk checks take priority so high-risk states are never masked.
    risk_reasons: list[str] = []
    if bias_pct >= 30.0:
        risk_reasons.append(
            f"現股高於轉換價 {bias_pct:+.1f}%（≥ +30%），留意強制贖回條款與高檔震盪風險"
        )
    if bias_pct <= -25.0:
        risk_reasons.append(
            f"現股低於轉換價 {bias_pct:+.1f}%（≤ -25%），處於深度價外，轉換動能偏弱"
        )
    if (
        cb_market_price is not None
        and conversion_premium_pct is not None
        and cb_market_price >= 145.0
        and conversion_premium_pct > 25.0
    ):
        risk_reasons.append(
            f"CB 市價 {cb_market_price:.1f} 且溢價率達 {conversion_premium_pct:+.1f}%，追高風險偏高"
        )
    if estimated_pnl_pct is not None and estimated_pnl_pct <= -10.0:
        risk_reasons.append(
            f"相對持有成本回檔 {estimated_pnl_pct:+.1f}%（{pnl_basis}），建議檢視停損與基本面"
        )

    if risk_reasons:
        return (
            theoretical_value,
            bias_pct,
            conversion_premium_pct,
            estimated_pnl_pct,
            pnl_basis,
            "⚠️ 風險注意",
            "；".join(risk_reasons) + "。",
        )

    if bias_pct >= 10.0:
        extra = ""
        if conversion_premium_pct is not None and conversion_premium_pct > 20.0:
            extra = f"；但目前 CB 溢價率 {conversion_premium_pct:+.1f}% 偏高，勿過度追價"
        return (
            theoretical_value,
            bias_pct,
            conversion_premium_pct,
            estimated_pnl_pct,
            pnl_basis,
            "🔥 強勢區",
            f"現股站穩轉換價之上（乖離 {bias_pct:+.1f}%，理論價值 {theoretical_value:.1f}），股性連動強勢{extra}。",
        )

    if bias_pct >= -5.0:
        return (
            theoretical_value,
            bias_pct,
            conversion_premium_pct,
            estimated_pnl_pct,
            pnl_basis,
            "👀 價平觀察",
            f"現股位於轉換價附近（乖離 {bias_pct:+.1f}%，理論價值 {theoretical_value:.1f}），進可攻退可守，留意帶量突破訊號。",
        )

    return (
        theoretical_value,
        bias_pct,
        conversion_premium_pct,
        estimated_pnl_pct,
        pnl_basis,
        "💎 折價佈局",
        f"現股低於轉換價（乖離 {bias_pct:+.1f}%，理論價值 {theoretical_value:.1f}），貼近債底區間，適合逢低分批佈局並追蹤基本面。",
    )


def evaluate_watchlist(
    items: list[WatchlistItem],
    ctx: MarketDataContext,
) -> list[WatchlistEvaluation]:
    """Evaluate every watchlist CB item using stock quotes and optional TPEx CB quotes."""
    evaluations: list[WatchlistEvaluation] = []
    for item in items:
        stock_quote = get_stock_quote_with_fallback(
            item.stock_code, ctx, display_name=item.name
        )
        cb_quote = ctx.cb_quotes.get(item.cb_code)
        cb_market_price = cb_quote.close_price if cb_quote else None
        effective_conv_price = (
            item.conversion_price
            if item.conversion_price and item.conversion_price > 0
            else (cb_quote.conversion_price if cb_quote else None)
        )

        (
            theoretical_value,
            bias_pct,
            conversion_premium_pct,
            estimated_pnl_pct,
            pnl_basis,
            status_label,
            evaluation_reason,
        ) = classify_cb_status(
            stock_price=stock_quote.price,
            conversion_price=effective_conv_price,
            cb_market_price=cb_market_price,
            cost_price=item.cost_price,
        )

        evaluations.append(
            WatchlistEvaluation(
                item=item,
                stock_quote=stock_quote,
                cb_quote=cb_quote,
                theoretical_value=theoretical_value,
                bias_pct=bias_pct,
                cb_market_price=cb_market_price,
                conversion_premium_pct=conversion_premium_pct,
                estimated_pnl_pct=estimated_pnl_pct,
                pnl_basis=pnl_basis,
                status_label=status_label,
                evaluation_reason=evaluation_reason,
            )
        )
    return evaluations


def generate_watchlist_report(
    executed_at: datetime,
    evaluations: list[WatchlistEvaluation],
    watchlist_path: str | Path,
    file_exists: bool,
    ctx: MarketDataContext,
) -> str:
    """Render cb_watchlist_status.md with full valuation table, per-item cards, and rules."""
    timestamp_str = executed_at.strftime("%Y-%m-%d %H:%M:%S %Z (UTC%z)")
    github_run_id = os.environ.get("GITHUB_RUN_ID", "local")
    trigger_event = os.environ.get("GITHUB_EVENT_NAME", "manual/local")

    lines: list[str] = [
        "# 台股可轉債（CB）收藏清單評價與狀態",
        "",
        f"- **更新時間 (Taiwan Time)**: `{timestamp_str}`",
        f"- **收藏清單來源**: `{watchlist_path}`",
        f"- **觸發方式 (Event)**: `{trigger_event}` | **Run ID**: `{github_run_id}`",
        "",
        "## 資料來源健康度",
        "",
    ]
    for source_name, status_text in ctx.source_status.items():
        lines.append(f"- **{source_name}**: {status_text}")
    lines.append("")

    if not evaluations:
        reason = (
            f"找不到收藏清單檔案 `{watchlist_path}`。"
            if not file_exists
            else f"`{watchlist_path}` 目前沒有任何有效收藏標的（0 筆）。"
        )
        lines.extend(
            [
                "## 目前清單狀態：📭 收藏清單為空",
                "",
                f"> {reason}",
                "",
                "### 如何新增收藏標的",
                "",
                f"請編輯專案根目錄下的 `{watchlist_path}`，依以下欄位格式填入欲追蹤的 CB：",
                "",
                "```csv",
                "cb_code,stock_code,name,conversion_price,cost_price,notes",
                "23834,2383,台光電四,485.0,118.5,AI伺服器CCL題材，觀察站穩轉換價後動能",
                "```",
                "",
                "儲存並推送後，即可於 GitHub Actions 選擇 `mode = watchlist_only` 立即產出最新評價報告。",
                "",
            ]
        )
        return "\n".join(lines)

    # Summary distribution counts
    status_counts: dict[str, int] = {
        "🔥 強勢區": 0,
        "👀 價平觀察": 0,
        "💎 折價佈局": 0,
        "⚠️ 風險注意": 0,
        "⚪ 資料不足": 0,
    }
    priced_count = 0
    for ev in evaluations:
        status_counts[ev.status_label] = status_counts.get(ev.status_label, 0) + 1
        if ev.stock_quote.price is not None:
            priced_count += 1

    lines.extend(
        [
            "## 收藏總覽摘要",
            "",
            f"- **追蹤檔數**: `{len(evaluations)}` 檔（成功取得現股報價：`{priced_count}/{len(evaluations)}`）",
            (
                f"- **狀態分布**: "
                f"🔥 強勢區 `{status_counts['🔥 強勢區']}` ｜ "
                f"👀 價平觀察 `{status_counts['👀 價平觀察']}` ｜ "
                f"💎 折價佈局 `{status_counts['💎 折價佈局']}` ｜ "
                f"⚠️ 風險注意 `{status_counts['⚠️ 風險注意']}` ｜ "
                f"⚪ 資料不足 `{status_counts['⚪ 資料不足']}`"
            ),
            "",
            "## 收藏標的評價總表",
            "",
            "| CB代號 | 名稱 | 標的股號 | 現股價 | 轉換價 | 轉換價乖離 | 理論價值 | CB市價 / 成本 | 預估損益 | 目前狀態與評價 | 備註 |",
            "| --- | --- | --- | ---: | ---: | ---: | ---: | --- | ---: | --- | --- |",
        ]
    )

    for ev in evaluations:
        item = ev.item
        cb_vs_cost = (
            f"{format_number(ev.cb_market_price)} / {format_number(item.cost_price)}"
            if ev.cb_market_price is not None
            else f"N/A / {format_number(item.cost_price)}"
        )
        pnl_str = (
            f"{format_signed_pct(ev.estimated_pnl_pct)} ({ev.pnl_basis})"
            if ev.estimated_pnl_pct is not None
            else "N/A"
        )
        lines.append(
            "| "
            + " | ".join(
                [
                    escape_md_cell(item.cb_code),
                    escape_md_cell(item.name),
                    escape_md_cell(item.stock_code),
                    format_number(ev.stock_quote.price),
                    format_number(item.conversion_price),
                    format_signed_pct(ev.bias_pct),
                    format_number(ev.theoretical_value),
                    escape_md_cell(cb_vs_cost),
                    escape_md_cell(pnl_str),
                    escape_md_cell(ev.status_label),
                    escape_md_cell(item.notes or "—"),
                ]
            )
            + " |"
        )

    lines.extend(["", "## 各標的明細與操作檢核", ""])
    for ev in evaluations:
        item = ev.item
        sq = ev.stock_quote
        lines.extend(
            [
                f"### {item.cb_code} {item.name}（現股：{item.stock_code}） — {ev.status_label}",
                f"- **評價判讀**: {ev.evaluation_reason}",
                (
                    f"- **報價資訊**: 現股 `{format_number(sq.price)}`（週漲跌 `{format_signed_pct(sq.week_change_pct)}` / 日漲跌 `{format_signed_pct(sq.daily_change_pct)}`），"
                    f"轉換價 `{format_number(item.conversion_price)}`，理論價值 `{format_number(ev.theoretical_value)}`，乖離率 `{format_signed_pct(ev.bias_pct)}`"
                ),
            ]
        )
        if ev.cb_market_price is not None:
            lines.append(
                f"- **CB 行情**: 收盤價 `{format_number(ev.cb_market_price)}`｜轉換溢價率 `{format_signed_pct(ev.conversion_premium_pct)}`"
            )
        if item.cost_price is not None:
            lines.append(
                f"- **持有成本與試算**: 成本 `{format_number(item.cost_price)}`｜預估損益 `{format_signed_pct(ev.estimated_pnl_pct)}`（基準：{ev.pnl_basis}）"
            )
        lines.append(
            f"- **資料來源**: `{sq.source}`{f'（資料日：{sq.trade_date}）' if sq.trade_date else ''}"
        )
        lines.append(f"- **原始備註**: {item.notes or '（無備註）'}")
        lines.append("")

    lines.extend(
        [
            "## 狀態分級與計算規則說明",
            "",
            "- **理論價值（轉換價值）** = `(現股價 / 轉換價) × 100`",
            "- **轉換價乖離率** = `((現股價 - 轉換價) / 轉換價) × 100%`",
            "- **🔥 強勢區**：乖離率介於 `+10% ~ +30%`（理論價值 `110 ~ 130`），股性已啟動且具趨勢動能。",
            "- **👀 價平觀察**：乖離率介於 `-5% ~ +10%`（理論價值 `95 ~ 110`），處於轉換價關鍵轉折區，進可攻退可守。",
            "- **💎 折價佈局**：乖離率介於 `-25% ~ -5%`（理論價值 `75 ~ 95`），具百元債底保護優勢，適合逢低分批佈局。",
            "- **⚠️ 風險注意**：符合任一警戒條件——乖離率 `≥ +30%`（強制贖回／高檔波動）、乖離率 `≤ -25%`（深度價外）、CB 市價 `≥ 145` 且溢價率 `> +25%`，或相對持有成本回檔 `≤ -10%`。",
            "",
            "> 本報告僅供個人研究與資訊整理參考，不構成任何投資建議。",
            "",
        ]
    )
    return "\n".join(lines)


def _describe_market_regime(taiex_week_pct: float | None) -> str:
    if taiex_week_pct is None:
        return "資料不足，建議結合盤面量能與個股轉換價位階綜合判讀。"
    if taiex_week_pct >= 2.0:
        return "🔥 多頭動能強勁：市場風險偏好高，可優先關注剛站上轉換價、具股性聯動的強勢區 CB，同時嚴控高溢價追高風險。"
    if taiex_week_pct >= 0.0:
        return "🟢 溫和偏多震盪：大盤維持正向結構，適合於價平附近（-5% ~ +10%）篩選高成長題材與營收創高標的。"
    if taiex_week_pct >= -2.0:
        return "🟡 區間整理修正：個股輪動加快，建議強化下檔保護，以貼近債底、低溢價的折價佈局區 CB 為主。"
    return "🔻 市場回檔避險：大盤修正幅度較大，優先控管高價高溢價部位，留意 CB 債底防禦價值與跌深反彈機會。"


def _theme_heat_label(avg_return: float | None) -> str:
    if avg_return is None:
        return "⚪ 資料不足"
    if avg_return >= 3.0:
        return "🔥 強勢領漲"
    if avg_return >= 0.5:
        return "🟢 溫和偏多"
    if avg_return >= -2.0:
        return "🟡 區間整理"
    return "🔻 弱勢拉回"


def generate_weekly_report(
    executed_at: datetime,
    ctx: MarketDataContext,
    watchlist_evaluations: list[WatchlistEvaluation] | None = None,
) -> str:
    """Generate cb_weekly_report.md covering market overview, CB movers, and high-growth themes."""
    timestamp_str = executed_at.strftime("%Y-%m-%d %H:%M:%S %Z (UTC%z)")
    week_label = executed_at.strftime("%Y-W%W")
    github_run_id = os.environ.get("GITHUB_RUN_ID", "local")
    trigger_event = os.environ.get("GITHUB_EVENT_NAME", "manual/local")

    # 1. Fetch market benchmark indices
    benchmark_quotes: list[tuple[str, StockQuote]] = []
    taiex_week_pct: float | None = None
    for symbol, label in MARKET_BENCHMARKS:
        quote = get_stock_quote_with_fallback(symbol, ctx, display_name=label)
        benchmark_quotes.append((label, quote))
        if symbol == "^TWII":
            taiex_week_pct = quote.week_change_pct

    # 2. Fetch high-growth theme stocks & compute weekly momentum
    theme_summaries: list[dict[str, Any]] = []
    tracked_stock_rows: list[tuple[str, str, StockQuote]] = []
    seen_codes: set[str] = set()

    for theme_cfg in HIGH_GROWTH_THEMES:
        stock_quotes: list[tuple[str, str, StockQuote]] = []
        valid_returns: list[float] = []
        for code, cname in theme_cfg["stocks"]:
            sq = get_stock_quote_with_fallback(code, ctx, display_name=cname)
            stock_quotes.append((code, cname, sq))
            if code not in seen_codes:
                tracked_stock_rows.append((theme_cfg["theme"], cname, sq))
                seen_codes.add(code)
            ret = sq.week_change_pct if sq.week_change_pct is not None else sq.daily_change_pct
            if ret is not None:
                valid_returns.append(ret)

        avg_ret = sum(valid_returns) / len(valid_returns) if valid_returns else None
        leader = None
        scored = [
            (code, cname, sq, sq.week_change_pct if sq.week_change_pct is not None else sq.daily_change_pct)
            for code, cname, sq in stock_quotes
            if (sq.week_change_pct is not None or sq.daily_change_pct is not None)
        ]
        if scored:
            scored.sort(key=lambda x: x[3] or -9999.0, reverse=True)
            top = scored[0]
            leader = f"{top[0]} {top[1]} ({format_signed_pct(top[3])})"

        theme_summaries.append(
            {
                "theme": theme_cfg["theme"],
                "thesis": theme_cfg["thesis"],
                "avg_return": avg_ret,
                "heat": _theme_heat_label(avg_ret),
                "leader": leader or "N/A",
                "stocks": stock_quotes,
            }
        )

    lines: list[str] = [
        f"# 台股可轉債（CB）週報 — {week_label}",
        "",
        f"- **產出時間 (Taiwan Time)**: `{timestamp_str}`",
        f"- **觸發方式 (Event)**: `{trigger_event}` | **Run ID**: `{github_run_id}`",
        "",
        "## 一、資料來源狀態",
        "",
    ]
    for source_name, status_text in ctx.source_status.items():
        lines.append(f"- **{source_name}**: {status_text}")

    lines.extend(
        [
            "",
            "## 二、台股大盤與 CB 市場概況",
            "",
            "| 指數 / 指標 | 最新收盤 | 日漲跌幅 | 近一週漲跌幅 | 資料日 | 來源 |",
            "| --- | ---: | ---: | ---: | --- | --- |",
        ]
    )
    for label, bq in benchmark_quotes:
        lines.append(
            f"| {escape_md_cell(label)} | {format_number(bq.price)} | "
            f"{format_signed_pct(bq.daily_change_pct)} | {format_signed_pct(bq.week_change_pct)} | "
            f"{bq.trade_date or 'N/A'} | {escape_md_cell(bq.source)} |"
        )

    lines.append("")
    if ctx.twse_breadth:
        b = ctx.twse_breadth
        lines.append(
            f"- **上市家數漲跌概況 (TWSE)**: 上漲 `{b['up']}` / 下跌 `{b['down']}` / 平盤 `{b['flat']}`（共 `{b['total']}` 檔）"
        )
    if ctx.tpex_breadth:
        b = ctx.tpex_breadth
        lines.append(
            f"- **上櫃家數漲跌概況 (TPEx)**: 上漲 `{b['up']}` / 下跌 `{b['down']}` / 平盤 `{b['flat']}`（共 `{b['total']}` 檔）"
        )
    lines.append(f"- **CB 策略環境判讀**: {_describe_market_regime(taiex_week_pct)}")
    lines.append("")

    # 3. Key CB Movers section (TPEx live CB market quotes if available + tracked underlying movers)
    lines.extend(["## 三、本週重點 CB 異動總覽", ""])

    if ctx.cb_quotes:
        all_cbs = list(ctx.cb_quotes.values())
        above_par = sum(1 for c in all_cbs if c.close_price is not None and c.close_price >= 100.0)
        above_par_pct = (above_par / len(all_cbs) * 100.0) if all_cbs else 0.0
        lines.append(
            f"- **TPEx CB 市場溫度計**: 有效報價 `{len(all_cbs)}` 檔，其中收盤價 ≥ 100 元共 `{above_par}` 檔（`{above_par_pct:.1f}%`）。"
        )
        lines.append("")

        top_gainers = sorted(
            [c for c in all_cbs if c.change is not None],
            key=lambda c: c.change or -9999.0,
            reverse=True,
        )[:8]
        if top_gainers:
            lines.extend(
                [
                    "### TPEx 單日漲點領先 CB",
                    "",
                    "| CB代號 | 債券名稱 | 收盤價 | 漲跌 | 成交量 | 資料日 |",
                    "| --- | --- | ---: | ---: | ---: | --- |",
                ]
            )
            for cb in top_gainers:
                chg = f"{cb.change:+.2f}" if cb.change is not None else "N/A"
                lines.append(
                    f"| {escape_md_cell(cb.cb_code)} | {escape_md_cell(cb.name)} | "
                    f"{format_number(cb.close_price)} | {chg} | "
                    f"{format_number(cb.volume, decimals=0)} | {cb.trade_date or 'N/A'} |"
                )
            lines.append("")
    else:
        lines.append(
            "> 註：TPEx CB 盤後即時快照暫時無法直接取得，以下改以重點題材標的現股週漲跌幅與量能異動作為 CB 股性熱度參考。"
        )
        lines.append("")

    # Always include weekly mover table for tracked CB-active underlying stocks
    ranked_stocks = sorted(
        tracked_stock_rows,
        key=lambda row: (
            row[2].week_change_pct
            if row[2].week_change_pct is not None
            else (row[2].daily_change_pct if row[2].daily_change_pct is not None else -9999.0)
        ),
        reverse=True,
    )
    lines.extend(
        [
            "### 重點關注題材現股本週動能排行",
            "",
            "| 股號 | 名稱 | 所屬題材 | 最新收盤 | 週漲跌幅 | 日漲跌幅 | 量能狀態 | 來源 |",
            "| --- | --- | --- | ---: | ---: | ---: | --- | --- |",
        ]
    )
    for theme_name, cname, sq in ranked_stocks[:10]:
        vol_tag = "—"
        if sq.volume is not None and sq.avg_volume_5d and sq.avg_volume_5d > 0:
            ratio = sq.volume / sq.avg_volume_5d
            if ratio >= 1.5:
                vol_tag = f"🔥 放量 ({ratio:.1f}x)"
            elif ratio <= 0.6:
                vol_tag = f"💤 縮量 ({ratio:.1f}x)"
            else:
                vol_tag = f"平穩 ({ratio:.1f}x)"
        lines.append(
            f"| {escape_md_cell(sq.stock_code)} | {escape_md_cell(cname)} | "
            f"{escape_md_cell(theme_name)} | {format_number(sq.price)} | "
            f"{format_signed_pct(sq.week_change_pct)} | {format_signed_pct(sq.daily_change_pct)} | "
            f"{vol_tag} | {escape_md_cell(sq.source)} |"
        )
    lines.append("")

    # 4. High-growth themes section
    lines.extend(
        [
            "## 四、高成長題材族群追蹤",
            "",
            "| 高成長題材 | 族群平均漲跌 | 熱度評級 | 領漲代表股 | 題材觀察重點 |",
            "| --- | ---: | --- | --- | --- |",
        ]
    )
    theme_summaries.sort(
        key=lambda t: t["avg_return"] if t["avg_return"] is not None else -9999.0,
        reverse=True,
    )
    for ts in theme_summaries:
        lines.append(
            f"| {escape_md_cell(ts['theme'])} | {format_signed_pct(ts['avg_return'])} | "
            f"{ts['heat']} | {escape_md_cell(ts['leader'])} | {escape_md_cell(ts['thesis'])} |"
        )
    lines.append("")

    # 5. Optional Watchlist summary linkage
    if watchlist_evaluations is not None:
        lines.extend(["## 五、個人收藏清單快覽", ""])
        if not watchlist_evaluations:
            lines.append(
                f"- 目前收藏清單為空，詳細說明請參閱 `{WATCHLIST_REPORT_FILENAME}`。"
            )
        else:
            counts: dict[str, int] = {}
            for ev in watchlist_evaluations:
                counts[ev.status_label] = counts.get(ev.status_label, 0) + 1
            summary_parts = [f"{k}: `{v}`" for k, v in counts.items()]
            lines.append(
                f"- 本次共評估 `{len(watchlist_evaluations)}` 檔收藏 CB（{' ｜ '.join(summary_parts)}），完整表格與備註請見 `{WATCHLIST_REPORT_FILENAME}`。"
            )
        lines.append("")

    lines.extend(
        [
            "---",
            "> 本週報由自動化腳本 `cb_weekly_pipeline.py` 彙整免費公開行情產出，僅供投資研究與追蹤參考。",
            "",
        ]
    )
    return "\n".join(lines)


def generate_error_log(
    executed_at: datetime,
    mode: str,
    exc: Exception,
    tb_str: str,
) -> str:
    """Return cb_error_log.md content containing a structured error summary."""
    timestamp_str = executed_at.strftime("%Y-%m-%d %H:%M:%S %Z (UTC%z)")
    github_run_id = os.environ.get("GITHUB_RUN_ID", "local")
    trigger_event = os.environ.get("GITHUB_EVENT_NAME", "manual/local")

    return f"""# CB Weekly Automation Error Log

- **執行狀態 (Status)**: ❌ FAILED
- **發生時間 (Taiwan Time)**: `{timestamp_str}`
- **執行模式 (Mode)**: `{mode}`
- **觸發方式 (Event)**: `{trigger_event}`
- **GitHub Run ID**: `{github_run_id}`
- **錯誤類型 (Exception Type)**: `{type(exc).__name__}`
- **錯誤摘要 (Error Message)**: `{exc}`

## 詳細堆疊追蹤 (Traceback)

```text
{tb_str.strip()}
```
"""


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Taiwan CB Weekly Report & Watchlist Valuation Pipeline"
    )
    parser.add_argument(
        "--mode",
        choices=VALID_MODES,
        default=os.environ.get("CB_PIPELINE_MODE", "all").strip().lower() or "all",
        help="Execution mode: all, weekly_only, or watchlist_only.",
    )
    parser.add_argument(
        "--watchlist",
        default=os.environ.get("WATCHLIST_CB_PATH", DEFAULT_WATCHLIST_PATH),
        help=f"Path to CB watchlist CSV file (default: {DEFAULT_WATCHLIST_PATH}).",
    )
    parser.add_argument(
        "--output-dir",
        default=".",
        help="Directory where generated Markdown reports will be saved.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Generate Markdown reports locally without posting to GDRIVE_WEBHOOK_URL.",
    )
    return parser.parse_args(argv)


def run_pipeline(
    mode: str = "all",
    watchlist_path: str | Path = DEFAULT_WATCHLIST_PATH,
    output_dir: str | Path = ".",
    dry_run: bool = False,
) -> int:
    """Execute the CB weekly report and/or watchlist valuation pipeline."""
    if mode not in VALID_MODES:
        raise ValueError(f"Unsupported mode '{mode}'. Valid modes: {VALID_MODES}")

    executed_at = get_taiwan_now()
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    error_log_path = out_dir / ERROR_LOG_FILENAME
    webhook_url: str | None = None

    try:
        print(
            f"[{executed_at.isoformat()}] Starting CB weekly pipeline "
            f"(mode={mode}, dry_run={dry_run})..."
        )
        if not dry_run:
            webhook_url = get_webhook_url()

        if os.environ.get("SIMULATE_ERROR", "").lower() in {"1", "true", "yes"}:
            raise RuntimeError(
                "Simulated execution error triggered by SIMULATE_ERROR."
            )

        ctx = prepare_market_context(executed_at)
        generated_files: list[tuple[str, str]] = []
        watchlist_evaluations: list[WatchlistEvaluation] | None = None

        if mode in ("all", "watchlist_only"):
            items, file_exists = load_watchlist(watchlist_path)
            watchlist_evaluations = evaluate_watchlist(items, ctx)
            watchlist_md = generate_watchlist_report(
                executed_at=executed_at,
                evaluations=watchlist_evaluations,
                watchlist_path=watchlist_path,
                file_exists=file_exists,
                ctx=ctx,
            )
            watchlist_report_path = out_dir / WATCHLIST_REPORT_FILENAME
            watchlist_report_path.write_text(watchlist_md, encoding="utf-8")
            generated_files.append((WATCHLIST_REPORT_FILENAME, watchlist_md))
            print(
                f"Generated '{watchlist_report_path}' "
                f"({len(watchlist_evaluations)} watchlist items)."
            )

        if mode in ("all", "weekly_only"):
            weekly_md = generate_weekly_report(
                executed_at=executed_at,
                ctx=ctx,
                watchlist_evaluations=watchlist_evaluations,
            )
            weekly_report_path = out_dir / WEEKLY_REPORT_FILENAME
            weekly_report_path.write_text(weekly_md, encoding="utf-8")
            generated_files.insert(0, (WEEKLY_REPORT_FILENAME, weekly_md))
            print(f"Generated '{weekly_report_path}'.")

        if not dry_run and webhook_url:
            for filename, content in generated_files:
                response = send_to_webhook(webhook_url, filename, content)
                print(
                    f"Successfully sent '{filename}' to webhook "
                    f"(HTTP {response.status_code})."
                )
                if response.text.strip():
                    print(f"Webhook response ({filename}): {response.text.strip()[:300]}")
        else:
            print("Dry-run enabled; skipped webhook upload.")

        return 0

    except Exception as exc:
        tb_str = traceback.format_exc()
        print(f"CB weekly pipeline failed ({type(exc).__name__}): {exc}", file=sys.stderr)

        error_content = generate_error_log(executed_at, mode, exc, tb_str)
        error_log_path.write_text(error_content, encoding="utf-8")
        print(f"Generated error log at '{error_log_path}'.", file=sys.stderr)

        if not dry_run:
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
                    f"Failed to send {ERROR_LOG_FILENAME} to webhook: {upload_exc}",
                    file=sys.stderr,
                )

        return 1


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    return run_pipeline(
        mode=args.mode,
        watchlist_path=args.watchlist,
        output_dir=args.output_dir,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    sys.exit(main())
