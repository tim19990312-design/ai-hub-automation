from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

# Provide lightweight stubs only if external dependencies are absent in an offline test environment.
if "requests" not in sys.modules:
    try:
        import requests  # noqa: F401
    except ImportError:
        _req = types.ModuleType("requests")
        _req.get = MagicMock()  # type: ignore[attr-defined]
        _req.post = MagicMock()  # type: ignore[attr-defined]
        _req.put = MagicMock()  # type: ignore[attr-defined]
        _req.head = MagicMock()  # type: ignore[attr-defined]
        sys.modules["requests"] = _req

if "dotenv" not in sys.modules:
    try:
        import dotenv  # noqa: F401
    except ImportError:
        _dotenv = types.ModuleType("dotenv")
        _dotenv.load_dotenv = lambda *a, **kw: False  # type: ignore[attr-defined]
        sys.modules["dotenv"] = _dotenv

if "bs4" not in sys.modules:
    try:
        import bs4  # noqa: F401
    except ImportError:
        _bs4 = types.ModuleType("bs4")
        _bs4.BeautifulSoup = MagicMock()  # type: ignore[attr-defined]
        sys.modules["bs4"] = _bs4

if "pandas" not in sys.modules:
    try:
        import pandas  # noqa: F401
    except ImportError:
        _pd = types.ModuleType("pandas")
        _pd.DataFrame = object  # type: ignore[attr-defined]
        sys.modules["pandas"] = _pd

if "matplotlib" not in sys.modules:
    try:
        import matplotlib  # noqa: F401
    except ImportError:
        _mpl = types.ModuleType("matplotlib")
        _mpl.use = lambda *a, **kw: None  # type: ignore[attr-defined]
        _fm = types.ModuleType("matplotlib.font_manager")
        _fm.fontManager = SimpleNamespace(ttflist=[], addfont=lambda *a, **kw: None)  # type: ignore[attr-defined]
        _plt = types.ModuleType("matplotlib.pyplot")
        _plt.rcParams = {}  # type: ignore[attr-defined]
        _plt.subplots = MagicMock()  # type: ignore[attr-defined]
        _plt.tight_layout = MagicMock()  # type: ignore[attr-defined]
        _plt.close = MagicMock()  # type: ignore[attr-defined]
        sys.modules["matplotlib"] = _mpl
        sys.modules["matplotlib.font_manager"] = _fm
        sys.modules["matplotlib.pyplot"] = _plt

import cb_master_pipeline as master
import cb_publisher
import cb_single_analyzer as single
import knowledge_base as kb


class _FakeSeries:
    def __init__(self, values: list[float]) -> None:
        self._values = [float(v) for v in values]
        self.iloc = self._Iloc(self._values)
        self.empty = len(self._values) == 0

    class _Iloc:
        def __init__(self, vals: list[float]) -> None:
            self._vals = vals

        def __getitem__(self, idx):
            if isinstance(idx, slice):
                return _FakeSeries(self._vals[idx])
            return self._vals[idx]

    def __len__(self) -> int:
        return len(self._values)

    def astype(self, _t):
        return self

    def dropna(self):
        return self

    def tail(self, n: int):
        return _FakeSeries(self._values[-n:])

    def mean(self) -> float:
        return sum(self._values) / len(self._values)

    def __ge__(self, other: float):
        return _FakeSeries([1.0 if v >= other else 0.0 for v in self._values])

    def sum(self) -> float:
        return sum(self._values)


class _FakeDF:
    def __init__(self, closes: list[float], volumes: list[float]) -> None:
        self._cols = {"Close": _FakeSeries(closes), "Volume": _FakeSeries(volumes)}
        self.columns = ["Close", "Volume"]
        self.empty = len(closes) == 0

    def __len__(self) -> int:
        return len(self._cols["Close"])

    def __getitem__(self, key: str):
        return self._cols[key]

    def dropna(self, subset=None):
        return self


class TestWatchlistAndKnowledgeBase(unittest.TestCase):
    def test_load_my_watchlist_has_8_targets(self) -> None:
        wl = master.load_my_watchlist(
            Path(__file__).resolve().parent.parent / "my_watchlist.csv"
        )
        expected_ids = {"37024", "62855", "62746", "62745", "82993", "24922", "33244", "23604"}
        self.assertEqual(set(wl.keys()), expected_ids)
        self.assertEqual(wl["62746"].cb_name, "台燿六")

    def test_knowledge_base_stateless_sync_and_limits(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            posts_dir = Path(tmpdir) / "expert_posts"
            posts_dir.mkdir()
            db_path = Path(tmpdir) / "expert_knowledge.db"

            for idx in range(12):
                (posts_dir / f"note_{idx:02d}.md").write_text(
                    f"# 台燿頸線突破心得 {idx}\n標籤：轉換價頸線, CBAS\n\n第 {idx} 則筆記：" + ("內容測試" * 120),
                    encoding="utf-8",
                )

            synced = kb.sync_expert_posts(posts_dir=posts_dir, db_path=db_path)
            self.assertEqual(synced, 12)

            weekly_notes = kb.search_relevant_notes("台燿 轉換價", limit=10, db_path=db_path, posts_dir=posts_dir)
            single_notes = kb.search_relevant_notes("台燿 轉換價", limit=8, db_path=db_path, posts_dir=posts_dir)
            self.assertLessEqual(len(weekly_notes), 10)
            self.assertLessEqual(len(single_notes), 8)

            prompt_block = kb.format_knowledge_prompt("台燿 頸線", mode="weekly", db_path=db_path, posts_dir=posts_dir)
            self.assertLessEqual(len(prompt_block), kb.MAX_CONTEXT_CHARS)
            self.assertIn("台燿頸線突破心得", prompt_block)


class TestTPExParsersAndQuantMath(unittest.TestCase):
    def test_parse_tpex_daily_and_dashboard_csv(self) -> None:
        daily_rows = [
            ["轉換公司債每日行情表"],
            ["債券代號", "債券簡稱", "收盤", "參考價", "一般交易成交張數", "議價交易成交張數"],
            ['="62746"', "台燿六", "118.50", "116.00", "250", "30"],
            ["37024", "大聯大四", "--", "103.20", "0", "0"],
        ]
        parsed_daily = master.parse_tpex_daily_quotes_csv(daily_rows, "2026-12-25")
        self.assertEqual(parsed_daily["62746"].cb_price, 118.5)
        self.assertEqual(parsed_daily["62746"].cb_volume, 280.0)
        # Fallback to ref_price when close is '--'
        self.assertEqual(parsed_daily["37024"].cb_price, 103.2)

        dash_rows = [
            ["公開轉債資訊看板"],
            ["債券代號", "債券簡稱", "標的股代號", "最新轉換價格", "到期日", "強制贖回起日", "終止櫃檯買賣日", "流通在外餘額比率", "參考股價"],
            ["62746", "台燿六", "6274", "170.00", "117/09/10", "", "", "88.5%", "175.00"],
        ]
        parsed_dash = master.parse_tpex_dashboard_csv(dash_rows)
        self.assertIn("62746", parsed_dash)
        self.assertEqual(parsed_dash["62746"].conv_price, 170.0)
        self.assertEqual(parsed_dash["62746"].due_date, "2028-09-10")
        self.assertEqual(parsed_dash["62746"].outstanding_pct, 88.5)

    def test_quant_formulas_and_radars(self) -> None:
        now_dt = datetime(2026, 12, 26, 13, 0, tzinfo=timezone(timedelta(hours=8)))
        closes = [175.0] * 30
        vols = [1000.0] * 29 + [2200.0]
        fake_df = _FakeDF(closes, vols)

        with patch.object(master, "_fetch_yf_history", return_value=fake_df):
            analytics = master.build_cb_analytics(
                cb_id="62746",
                cb_name="台燿六",
                stock_id="6274",
                cb_price=118.5,
                cb_volume=280.0,
                conv_price=170.0,
                due_date="2028-12-26",
                tcri=5.0,
                in_watchlist=True,
                trade_date="2026-12-25",
                call_start_date="",
                delist_date="",
                outstanding_pct=88.5,
                ref_stock_price=175.0,
                executed_at=now_dt,
                fetch_external_stories=False,
            )

        assert analytics is not None
        self.assertAlmostEqual(analytics.parity, (100.0 / 170.0) * 175.0, places=3)
        self.assertEqual(analytics.neckline_status, "🚨頸線亮燈警戒")
        self.assertEqual(analytics.call_risk_status, "安全")
        expected_annual_rate = 1.6 + 5.0 * 0.22
        self.assertAlmostEqual(analytics.annual_opt_rate, expected_annual_rate, places=4)
        self.assertGreater(analytics.effective_leverage, 1.0)
        self.assertGreater(analytics.momentum_score, 40.0)

    def test_call_risk_and_bad_news_scan(self) -> None:
        self.assertEqual(
            master.classify_call_risk(130.0, 100.0, 0, "", ""), "🚨強贖高警戒!"
        )
        self.assertEqual(
            master.classify_call_risk(110.0, 100.0, 15, "", ""), "🚨強贖高警戒!"
        )
        self.assertEqual(
            master.classify_call_risk(110.0, 100.0, 5, "", ""), "⚠️強贖留意"
        )
        self.assertEqual(
            master.classify_call_risk(110.0, 100.0, 0, "2026-12-20", ""), "🚨已公告強贖"
        )
        hits = master.scan_bad_news_keywords(
            [{"title": "某公司傳砍單與匯損，股價遭列注意股"}]
        )
        self.assertEqual(set(hits), {"砍單", "匯損", "注意股"})


class TestGeminiSelectorSingleMatchAndPublisher(unittest.TestCase):
    def test_select_best_gemini_model_skips_legacy(self) -> None:
        fake_client = SimpleNamespace(
            models=SimpleNamespace(
                list=lambda: [
                    SimpleNamespace(name="models/gemini-2.5-flash"),
                    SimpleNamespace(name="models/gemini-2.0-flash"),
                    SimpleNamespace(name="models/text-embedding-004"),
                    SimpleNamespace(name="models/gemini-3.5-flash"),
                    SimpleNamespace(name="models/gemini-3.7-flash"),
                ]
            )
        )
        chosen = master.select_best_gemini_model(fake_client)
        self.assertEqual(chosen, "gemini-3.7-flash")

    def test_single_analyzer_matching_and_sibling_expansion(self) -> None:
        daily = {
            "62745": master.TPExDailyQuote("62745", "台燿五", 120.0, 119.0, 50.0, "2026-12-25"),
            "62746": master.TPExDailyQuote("62746", "台燿六", 118.0, 117.0, 220.0, "2026-12-25"),
            "33244": master.TPExDailyQuote("33244", "雙鴻四", 110.0, 110.0, 90.0, "2026-12-25"),
        }
        dash = {
            "62745": master.TPExDashboardInfo("62745", "台燿五", "6274", 155.0, "2027-11-25", "", "", 50.0, 175.0),
            "62746": master.TPExDashboardInfo("62746", "台燿六", "6274", 170.0, "2028-09-10", "", "", 88.0, 175.0),
            "33244": master.TPExDashboardInfo("33244", "雙鴻四", "3324", 680.0, "2028-10-15", "", "", 95.0, 690.0),
        }
        self.assertEqual(set(single.find_matching_cb_ids("62746", daily, dash, {})), {"62746", "62745"})
        self.assertEqual(set(single.find_matching_cb_ids("6274", daily, dash, {})), {"62745", "62746"})
        self.assertEqual(set(single.find_matching_cb_ids("台燿", daily, dash, {})), {"62745", "62746"})

    def test_publisher_github_pages_and_fallback(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            with (
                patch.object(cb_publisher, "_upload_catbox", return_value=None),
                patch.object(cb_publisher, "_upload_litterbox", return_value="https://litterbox.test/abc.html"),
            ):
                url, name = cb_publisher.publish_html_with_fallback(
                    "<html></html>", "report.html", ["index.html"]
                )
        self.assertEqual(url, "https://litterbox.test/abc.html")
        self.assertEqual(name, "Litterbox")

        with (
            patch.dict(
                os.environ,
                {"GITHUB_TOKEN": "tok", "GITHUB_REPO": "tim19990312-design/ai-hub-automation"},
                clear=True,
            ),
            patch.object(cb_publisher, "_ensure_gh_pages_branch", return_value=True),
            patch.object(cb_publisher, "_upsert_github_file", return_value=True) as mock_upsert,
            patch.object(
                cb_publisher,
                "_ensure_github_pages_enabled",
                return_value="https://tim19990312-design.github.io/ai-hub-automation",
            ),
        ):
            url, name = cb_publisher.publish_html_with_fallback(
                "<html></html>", "weekly.html", ["index.html", "reports/weekly_20261225.html"]
            )
        self.assertEqual(url, "https://tim19990312-design.github.io/ai-hub-automation/")
        self.assertEqual(name, "GitHub Pages")
        self.assertEqual(mock_upsert.call_count, 2)

        with (
            patch.dict(
                os.environ,
                {"GITHUB_TOKEN": "tok", "GITHUB_REPO": "tim19990312-design/ai-hub-automation"},
                clear=True,
            ),
            patch.object(cb_publisher, "_ensure_gh_pages_branch", return_value=True),
            patch.object(cb_publisher, "_upsert_github_file", return_value=True),
            patch.object(cb_publisher, "_ensure_github_pages_enabled", return_value=None),
            patch.object(cb_publisher, "_upload_catbox", return_value="https://files.catbox.moe/test.html"),
        ):
            url2, name2 = cb_publisher.publish_html_with_fallback(
                "<html></html>", "weekly.html", ["index.html"]
            )
        self.assertEqual(url2, "https://files.catbox.moe/test.html")
        self.assertEqual(name2, "Catbox")


if __name__ == "__main__":
    unittest.main()
