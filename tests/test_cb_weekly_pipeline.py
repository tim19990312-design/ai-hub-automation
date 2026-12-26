from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

try:
    import requests  # noqa: F401
except ImportError:  # pragma: no cover - offline test sandbox fallback
    _fake_requests = types.ModuleType("requests")
    _fake_requests.Response = object  # type: ignore[attr-defined]
    _fake_requests.get = MagicMock()  # type: ignore[attr-defined]
    _fake_requests.post = MagicMock()  # type: ignore[attr-defined]
    sys.modules["requests"] = _fake_requests

try:
    import pandas as pd
except ImportError:  # pragma: no cover - offline test sandbox fallback
    pd = None  # type: ignore[assignment]

import cb_weekly_pipeline as pipeline


class _FakeIloc:
    def __init__(self, values: list[float]) -> None:
        self._values = values

    def __getitem__(self, idx: int) -> float:
        return self._values[idx]


class _FakeSeries:
    def __init__(self, values: list[float]) -> None:
        self._values = [float(v) for v in values]
        self.iloc = _FakeIloc(self._values)
        self.empty = len(self._values) == 0

    def __len__(self) -> int:
        return len(self._values)

    def astype(self, _dtype: Any) -> "_FakeSeries":
        return self

    def dropna(self) -> "_FakeSeries":
        return self

    def tail(self, n: int) -> "_FakeSeries":
        return _FakeSeries(self._values[-n:])

    def mean(self) -> float:
        return sum(self._values) / len(self._values)


class _FakeDataFrame:
    def __init__(self, closes: list[float], volumes: list[float]) -> None:
        self._data = {"Close": _FakeSeries(closes), "Volume": _FakeSeries(volumes)}
        self.columns = list(self._data.keys())
        self.empty = len(closes) == 0
        self.index = [
            datetime(2026, 12, 1) + timedelta(days=i) for i in range(len(closes))
        ]

    def __getitem__(self, key: str) -> _FakeSeries:
        return self._data[key]

    def dropna(self, subset: list[str] | None = None) -> "_FakeDataFrame":
        return self


def _make_hist_df(closes: list[float], volumes: list[float] | None = None):
    vols = volumes if volumes is not None else [1000.0] * len(closes)
    if pd is not None:
        dates = pd.date_range("2026-12-01", periods=len(closes), freq="B")
        return pd.DataFrame({"Close": closes, "Volume": vols}, index=dates)
    return _FakeDataFrame(closes, vols)


def _mock_ok_response(status_code: int = 200, text: str = '{"ok": true}') -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    resp.raise_for_status.return_value = None
    return resp


class TestWatchlistParsingAndValuation(unittest.TestCase):
    def test_load_sample_watchlist_csv(self) -> None:
        items, exists = pipeline.load_watchlist(
            Path(__file__).resolve().parent.parent / "watchlist_cb.csv"
        )
        self.assertTrue(exists)
        self.assertGreaterEqual(len(items), 2)
        self.assertEqual(items[0].cb_code, "23834")
        self.assertEqual(items[0].stock_code, "2383")
        self.assertIsNotNone(items[0].conversion_price)
        self.assertIn("範例", items[0].notes)

    def test_load_watchlist_bom_empty_and_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            missing_items, missing_exists = pipeline.load_watchlist(
                Path(tmpdir) / "does_not_exist.csv"
            )
            self.assertFalse(missing_exists)
            self.assertEqual(missing_items, [])

            empty_csv = Path(tmpdir) / "empty.csv"
            empty_csv.write_text(
                "\ufeffcb_code,stock_code,name,conversion_price,cost_price,notes\n\n#23834,2383,ignored,100,100,comment\n",
                encoding="utf-8",
            )
            empty_items, empty_exists = pipeline.load_watchlist(empty_csv)
            self.assertTrue(empty_exists)
            self.assertEqual(empty_items, [])

    def test_classify_cb_status_all_categories(self) -> None:
        # 1. 強勢區 (+15% bias)
        tv, bias, prem, pnl, basis, status, _ = pipeline.classify_cb_status(
            stock_price=115.0, conversion_price=100.0, cb_market_price=120.0, cost_price=110.0
        )
        self.assertAlmostEqual(tv or 0.0, 115.0)
        self.assertAlmostEqual(bias or 0.0, 15.0)
        self.assertAlmostEqual(prem or 0.0, (5.0 / 115.0) * 100.0, places=3)
        self.assertAlmostEqual(pnl or 0.0, (10.0 / 110.0) * 100.0, places=3)
        self.assertEqual(basis, "CB市價")
        self.assertEqual(status, "🔥 強勢區")

        # 2. 價平觀察 (+2% bias)
        _, _, _, _, _, status, _ = pipeline.classify_cb_status(
            stock_price=102.0, conversion_price=100.0
        )
        self.assertEqual(status, "👀 價平觀察")

        # 3. 折價佈局 (-12% bias)
        _, _, _, pnl, basis, status, _ = pipeline.classify_cb_status(
            stock_price=88.0, conversion_price=100.0, cost_price=102.0
        )
        self.assertEqual(basis, "理論推估")
        self.assertAlmostEqual(pnl or 0.0, ((100.0 - 102.0) / 102.0) * 100.0, places=3)
        self.assertEqual(status, "💎 折價佈局")

        # 4. 風險注意 - 高檔強制贖回區 (+35% bias)
        _, _, _, _, _, status, reason = pipeline.classify_cb_status(
            stock_price=135.0, conversion_price=100.0
        )
        self.assertEqual(status, "⚠️ 風險注意")
        self.assertIn("強制贖回", reason)

        # 5. 風險注意 - 深度價外 (-30% bias)
        _, _, _, _, _, status, reason = pipeline.classify_cb_status(
            stock_price=70.0, conversion_price=100.0
        )
        self.assertEqual(status, "⚠️ 風險注意")
        self.assertIn("深度價外", reason)

        # 6. 風險注意 - 高價高溢價
        _, _, _, _, _, status, reason = pipeline.classify_cb_status(
            stock_price=115.0, conversion_price=100.0, cb_market_price=150.0
        )
        self.assertEqual(status, "⚠️ 風險注意")
        self.assertIn("溢價率", reason)

        # 7. 資料不足
        tv, bias, _, _, _, status, _ = pipeline.classify_cb_status(
            stock_price=None, conversion_price=100.0
        )
        self.assertIsNone(tv)
        self.assertIsNone(bias)
        self.assertEqual(status, "⚪ 資料不足")


class TestDataFallback(unittest.TestCase):
    def test_yfinance_fails_gracefully_to_twse_and_tpex_fallback(self) -> None:
        ctx = pipeline.MarketDataContext(
            twse_quotes={
                "2383": pipeline.StockQuote(
                    stock_code="2383",
                    name="台光電",
                    price=540.0,
                    prev_close=520.0,
                    daily_change_pct=3.85,
                    trade_date="2026-12-25",
                    source="TWSE OpenAPI",
                )
            },
            tpex_quotes={
                "6223": pipeline.StockQuote(
                    stock_code="6223",
                    name="旺矽",
                    price=810.0,
                    prev_close=800.0,
                    daily_change_pct=1.25,
                    trade_date="2026-12-25",
                    source="TPEx OpenAPI",
                )
            },
        )
        with patch.object(pipeline, "fetch_stock_quote_yfinance", return_value=None):
            q_twse = pipeline.get_stock_quote_with_fallback("2383", ctx)
            q_tpex = pipeline.get_stock_quote_with_fallback("6223", ctx)
            q_missing = pipeline.get_stock_quote_with_fallback("9999", ctx)

        self.assertEqual(q_twse.price, 540.0)
        self.assertIn("TWSE OpenAPI", q_twse.source)
        self.assertEqual(q_tpex.price, 810.0)
        self.assertIn("TPEx OpenAPI", q_tpex.source)
        self.assertIsNone(q_missing.price)
        self.assertEqual(q_missing.source, "資料暫缺")

    def test_yfinance_two_suffix_fallback(self) -> None:
        df_two = _make_hist_df([100.0, 102.0, 104.0, 106.0, 108.0, 110.0], [500, 600, 700, 800, 900, 1500])

        def fake_hist(symbol: str):
            if symbol == "6223.TWO":
                return df_two
            return None

        with patch.object(pipeline, "_fetch_yfinance_history", side_effect=fake_hist):
            quote = pipeline.fetch_stock_quote_yfinance("6223", display_name="旺矽")

        self.assertIsNotNone(quote)
        assert quote is not None
        self.assertEqual(quote.price, 110.0)
        self.assertAlmostEqual(quote.week_change_pct or 0.0, 10.0, places=3)
        self.assertIn("6223.TWO", quote.source)

    def test_tpex_cb_fetch_graceful_fallback_on_network_error(self) -> None:
        now = datetime(2026, 12, 26, 8, 30, tzinfo=timezone(timedelta(hours=8)))
        with patch.object(pipeline.requests, "get", side_effect=ConnectionError("network down")):
            quotes, status = pipeline.fetch_tpex_cb_market_quotes(now)

        self.assertEqual(quotes, {})
        self.assertIn("備援", status)


class TestPipelineEndToEndMocked(unittest.TestCase):
    def _build_mock_context(self) -> pipeline.MarketDataContext:
        return pipeline.MarketDataContext(
            twse_quotes={
                "2383": pipeline.StockQuote("2383", "台光電", 550.0, 540.0, 1.85, 5.2, 3200, 2000, "2026-12-25", "TWSE OpenAPI"),
                "2317": pipeline.StockQuote("2317", "鴻海", 188.0, 187.0, 0.53, 1.1, 40000, 38000, "2026-12-25", "TWSE OpenAPI"),
                "3017": pipeline.StockQuote("3017", "奇鋐", 550.0, 560.0, -1.79, -3.5, 5000, 5200, "2026-12-25", "TWSE OpenAPI"),
            },
            tpex_quotes={},
            cb_quotes={
                "23834": pipeline.CBMarketQuote("23834", "台光電四", 124.5, 2.5, 320.0, 39840.0, 485.0, "2026-12-25", "TPEx"),
            },
            source_status={
                "yfinance": "✅ 已載入（主要週行情來源）",
                "TWSE OpenAPI": "✅ 正常 (3 檔, 2026-12-25)",
                "TPEx OpenAPI": "⚠️ 抓取失敗 (mock)",
                "TPEx CB 行情": "✅ 正常 - TPEx (1 檔, 2026-12-25)",
            },
            twse_breadth={"up": 620, "down": 310, "flat": 70, "total": 1000},
        )

    def _fake_yf_quote(self, stock_code: str, display_name: str = "") -> pipeline.StockQuote | None:
        prices = {
            "^TWII": (23250.0, 0.85, 2.35),
            "0050.TW": (198.5, 0.90, 2.50),
            "^TWOII": (262.4, 0.40, 1.20),
            "2383": (550.0, 1.85, 6.10),
            "2317": (188.0, 0.53, 1.20),
            "3017": (550.0, -1.79, -4.10),
        }
        key = stock_code.strip().upper()
        if key in prices:
            p, dchg, wchg = prices[key]
            return pipeline.StockQuote(
                stock_code=pipeline.normalize_stock_code(key),
                name=display_name or key,
                price=p,
                daily_change_pct=dchg,
                week_change_pct=wchg,
                volume=3000.0,
                avg_volume_5d=1500.0,
                trade_date="2026-12-25",
                source=f"yfinance ({key})",
            )
        return None

    def test_run_pipeline_mode_all_uploads_both_reports(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            watchlist_csv = Path(tmpdir) / "watchlist_cb.csv"
            watchlist_csv.write_text(
                "cb_code,stock_code,name,conversion_price,cost_price,notes\n"
                "23834,2383,台光電四,485.0,118.5,AI CCL 測試備註\n"
                "23175,2317,鴻海五,185.0,106.0,價平測試備註\n"
                "30173,3017,奇鋐三,620.0,101.2,折價測試備註\n",
                encoding="utf-8",
            )
            mock_post = MagicMock(return_value=_mock_ok_response())

            with (
                patch.dict(os.environ, {"GDRIVE_WEBHOOK_URL": "https://script.google.com/macros/s/test/exec"}, clear=False),
                patch.object(pipeline, "prepare_market_context", return_value=self._build_mock_context()),
                patch.object(pipeline, "fetch_stock_quote_yfinance", side_effect=self._fake_yf_quote),
                patch.object(pipeline.requests, "post", mock_post),
            ):
                rc = pipeline.run_pipeline(
                    mode="all",
                    watchlist_path=watchlist_csv,
                    output_dir=tmpdir,
                )

            self.assertEqual(rc, 0)
            weekly_file = Path(tmpdir) / pipeline.WEEKLY_REPORT_FILENAME
            watchlist_file = Path(tmpdir) / pipeline.WATCHLIST_REPORT_FILENAME
            self.assertTrue(weekly_file.exists())
            self.assertTrue(watchlist_file.exists())

            weekly_text = weekly_file.read_text(encoding="utf-8")
            watchlist_text = watchlist_file.read_text(encoding="utf-8")

            self.assertIn("台股可轉債（CB）週報", weekly_text)
            self.assertIn("AI 伺服器與高速 CCL / 散熱", weekly_text)
            self.assertIn("23834", weekly_text)

            self.assertIn("🔥 強勢區", watchlist_text)
            self.assertIn("👀 價平觀察", watchlist_text)
            self.assertIn("💎 折價佈局", watchlist_text)
            self.assertIn("AI CCL 測試備註", watchlist_text)

            # Verify webhook called twice with exact JSON schema
            self.assertEqual(mock_post.call_count, 2)
            uploaded_filenames = [call.kwargs["json"]["filename"] for call in mock_post.call_args_list]
            self.assertEqual(
                uploaded_filenames,
                [pipeline.WEEKLY_REPORT_FILENAME, pipeline.WATCHLIST_REPORT_FILENAME],
            )

    def test_run_pipeline_watchlist_only_and_empty_watchlist(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            empty_csv = Path(tmpdir) / "watchlist_cb.csv"
            empty_csv.write_text(
                "cb_code,stock_code,name,conversion_price,cost_price,notes\n",
                encoding="utf-8",
            )
            mock_post = MagicMock(return_value=_mock_ok_response())

            with (
                patch.dict(os.environ, {"GDRIVE_WEBHOOK_URL": "https://script.google.com/macros/s/test/exec"}, clear=False),
                patch.object(pipeline, "prepare_market_context", return_value=self._build_mock_context()),
                patch.object(pipeline.requests, "post", mock_post),
            ):
                rc = pipeline.run_pipeline(
                    mode="watchlist_only",
                    watchlist_path=empty_csv,
                    output_dir=tmpdir,
                )

            self.assertEqual(rc, 0)
            self.assertFalse((Path(tmpdir) / pipeline.WEEKLY_REPORT_FILENAME).exists())
            watchlist_file = Path(tmpdir) / pipeline.WATCHLIST_REPORT_FILENAME
            self.assertTrue(watchlist_file.exists())
            content = watchlist_file.read_text(encoding="utf-8")
            self.assertIn("收藏清單為空", content)
            self.assertEqual(mock_post.call_count, 1)
            self.assertEqual(
                mock_post.call_args.kwargs["json"]["filename"],
                pipeline.WATCHLIST_REPORT_FILENAME,
            )

    def test_run_pipeline_weekly_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            mock_post = MagicMock(return_value=_mock_ok_response())

            with (
                patch.dict(os.environ, {"GDRIVE_WEBHOOK_URL": "https://script.google.com/macros/s/test/exec"}, clear=False),
                patch.object(pipeline, "prepare_market_context", return_value=self._build_mock_context()),
                patch.object(pipeline, "fetch_stock_quote_yfinance", side_effect=self._fake_yf_quote),
                patch.object(pipeline.requests, "post", mock_post),
            ):
                rc = pipeline.run_pipeline(
                    mode="weekly_only",
                    output_dir=tmpdir,
                )

            self.assertEqual(rc, 0)
            self.assertTrue((Path(tmpdir) / pipeline.WEEKLY_REPORT_FILENAME).exists())
            self.assertFalse((Path(tmpdir) / pipeline.WATCHLIST_REPORT_FILENAME).exists())
            self.assertEqual(mock_post.call_count, 1)
            self.assertEqual(
                mock_post.call_args.kwargs["json"]["filename"],
                pipeline.WEEKLY_REPORT_FILENAME,
            )

    def test_run_pipeline_error_generates_and_uploads_cb_error_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            mock_post = MagicMock(return_value=_mock_ok_response())

            with (
                patch.dict(
                    os.environ,
                    {
                        "GDRIVE_WEBHOOK_URL": "https://script.google.com/macros/s/test/exec",
                        "SIMULATE_ERROR": "true",
                    },
                    clear=False,
                ),
                patch.object(pipeline.requests, "post", mock_post),
            ):
                rc = pipeline.run_pipeline(mode="all", output_dir=tmpdir)

            self.assertEqual(rc, 1)
            error_file = Path(tmpdir) / pipeline.ERROR_LOG_FILENAME
            self.assertTrue(error_file.exists())
            error_text = error_file.read_text(encoding="utf-8")
            self.assertIn("FAILED", error_text)
            self.assertIn("SIMULATE_ERROR", error_text)
            self.assertEqual(mock_post.call_count, 1)
            self.assertEqual(
                mock_post.call_args.kwargs["json"]["filename"],
                pipeline.ERROR_LOG_FILENAME,
            )


if __name__ == "__main__":
    unittest.main()
