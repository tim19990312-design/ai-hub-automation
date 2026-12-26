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


class TestBreakoutAndWarrantScreener(unittest.TestCase):
    def test_detect_prior_high_requires_10pct_pullback(self) -> None:
        # Wave 1: 120 -> 105 (-12.5%, qualifies), then recovers to 122
        closes = [100, 110, 120, 115, 108, 105, 112, 118, 122]
        dates = [f"2026-11-{i+1:02d}" for i in range(len(closes))]
        peak, p_date, pb = master.detect_prior_high_with_pullback(
            closes, dates, min_pullback_pct=10.0
        )
        self.assertEqual(peak, 120.0)
        self.assertEqual(p_date, "2026-11-03")
        self.assertAlmostEqual(pb or 0.0, -12.5, places=2)

        # Shallow 5% pullback should NOT trigger 10% prior high
        shallow = [100, 110, 120, 116, 114, 117, 122]
        peak2, _, _ = master.detect_prior_high_with_pullback(
            shallow, min_pullback_pct=10.0
        )
        self.assertIsNone(peak2)

    def test_evaluate_breakout_and_cb_lag_signal(self) -> None:
        stock_closes = [100, 112, 120, 112, 104, 110, 116, 119, 123]
        stock_dates = [f"2026-12-{i+1:02d}" for i in range(len(stock_closes))]
        # CB peaked at 130, dropped to 114 (-12.3%), currently 126 (< 130, hasn't broken prior high!)
        cb_closes = [110, 122, 130, 120, 114, 118, 122, 124, 126]
        cb_dates = [f"2026-12-{i+1:02d}" for i in range(len(cb_closes))]

        res = master.evaluate_breakout_and_cb_lag(
            stock_price=123.0,
            stock_closes=stock_closes,
            stock_dates=stock_dates,
            cb_price=126.0,
            cb_closes=cb_closes,
            cb_dates=cb_dates,
        )
        self.assertTrue(res["stock_just_broke_prev_high"])
        self.assertTrue(res["cb_not_broken_prev_high"])
        self.assertEqual(res["warrant_opportunity_signal"], "⚡母股破前高・CB未過(建議權證)")

        # If CB already broke 130 -> 133, should NOT advise catch-up warrant
        res_synced = master.evaluate_breakout_and_cb_lag(
            stock_price=123.0,
            stock_closes=stock_closes,
            stock_dates=stock_dates,
            cb_price=133.0,
            cb_closes=cb_closes,
            cb_dates=cb_dates,
        )
        self.assertFalse(res_synced["cb_not_broken_prev_high"])
        self.assertEqual(res_synced["warrant_opportunity_signal"], "▲母股破前高(CB已同步)")

    def test_filter_short_term_liquid_warrants(self) -> None:
        now_dt = datetime(2026, 12, 26, 14, 0, tzinfo=timezone(timedelta(hours=8)))
        mock_records = [
            # Ideal liquid call warrant (~95 days left, near ATM, 850 lots)
            {
                "權證代號": "081234",
                "權證簡稱": "台燿群益64購01",
                "標的代號": "6274",
                "權證類型": "認購",
                "收盤價": "1.25",
                "成交張數": "850",
                "最新履約價": "178.0",
                "最新行使比例": "0.10",
                "到期日": "2027-03-31",
                "_market": "TPEx",
            },
            # Put warrant -> excluded
            {
                "權證代號": "089999",
                "權證簡稱": "台燿元大64售01",
                "標的代號": "6274",
                "權證類型": "認售",
                "收盤價": "1.10",
                "成交張數": "1200",
                "最新履約價": "170.0",
                "最新行使比例": "0.10",
                "到期日": "2027-03-31",
                "_market": "TPEx",
            },
            # Too close to expiry (<45 days) -> excluded
            {
                "權證代號": "081111",
                "權證簡稱": "台燿凱基61購02",
                "標的代號": "6274",
                "權證類型": "認購",
                "收盤價": "0.80",
                "成交張數": "600",
                "最新履約價": "175.0",
                "最新行使比例": "0.10",
                "到期日": "2027-01-15",
                "_market": "TPEx",
            },
            # Too illiquid (10 lots) -> excluded
            {
                "權證代號": "082222",
                "權證簡稱": "台燿富邦65購01",
                "標的代號": "6274",
                "權證類型": "認購",
                "收盤價": "1.05",
                "成交張數": "10",
                "最新履約價": "175.0",
                "最新行使比例": "0.10",
                "到期日": "2027-04-30",
                "_market": "TPEx",
            },
        ]
        picks = master.filter_short_term_liquid_warrants(
            stock_id="6274",
            stock_price=175.0,
            executed_at=now_dt,
            market_records=mock_records,
        )
        self.assertEqual(len(picks), 1)
        self.assertEqual(picks[0].warrant_id, "081234")
        self.assertEqual(picks[0].volume_lots, 850.0)
        self.assertGreater(picks[0].est_leverage or 0.0, 2.0)


class TestGDriveSubfolderAndWatchlistArchive(unittest.TestCase):
    def test_subfolder_and_dated_filename(self) -> None:
        tw_dt = datetime(2026, 12, 26, 18, 30, tzinfo=timezone(timedelta(hours=8)))
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(cb_publisher.get_project_version(), "v1.0")
            self.assertEqual(cb_publisher.get_gdrive_subfolder(), "CB_Radar/v1.0")

        with patch.dict(os.environ, {"PROJECT_VERSION": "v2.3"}, clear=True):
            self.assertEqual(cb_publisher.get_project_version(), "v2.3")
            self.assertEqual(cb_publisher.get_gdrive_subfolder(), "CB_Radar/v2.3")

        self.assertEqual(
            cb_publisher.build_dated_filename("cb_weekly_report.md", taiwan_now=tw_dt),
            "2026-12-26_cb_weekly_report.md",
        )
        self.assertEqual(
            cb_publisher.build_dated_filename("2026-12-26_cb_weekly_report.md", taiwan_now=tw_dt),
            "2026-12-26_cb_weekly_report.md",
        )

    def test_upload_markdown_to_gdrive_payload_and_error_handling(self) -> None:
        tw_dt = datetime(2026, 12, 26, 18, 30, tzinfo=timezone(timedelta(hours=8)))
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = '{"status":"success","path":"AI_Hub/04_Output/CB_Radar/v1.0/2026-12-26_cb_weekly_report.md"}'
        mock_resp.raise_for_status.return_value = None

        with (
            patch.dict(
                os.environ,
                {"GDRIVE_WEBHOOK_URL": "https://script.google.com/macros/s/abc/exec"},
                clear=True,
            ),
            patch.object(cb_publisher.requests, "post", return_value=mock_resp) as mock_post,
        ):
            res = cb_publisher.upload_markdown_to_gdrive(
                base_filename="cb_weekly_report.md",
                content="# Weekly CB Report",
                taiwan_now=tw_dt,
            )

        self.assertTrue(res["ok"])
        self.assertEqual(res["filename"], "2026-12-26_cb_weekly_report.md")
        self.assertEqual(res["subfolder"], "CB_Radar/v1.0")
        sent_json = mock_post.call_args.kwargs["json"]
        self.assertEqual(
            sent_json,
            {
                "filename": "2026-12-26_cb_weekly_report.md",
                "content": "# Weekly CB Report",
                "subfolder": "CB_Radar/v1.0",
            },
        )

        # Apps Script logical error JSON must raise
        err_resp = MagicMock()
        err_resp.status_code = 200
        err_resp.text = '{"status":"error","message":"Permission denied"}'
        err_resp.raise_for_status.return_value = None
        with (
            patch.dict(
                os.environ,
                {"GDRIVE_WEBHOOK_URL": "https://script.google.com/macros/s/abc/exec"},
                clear=True,
            ),
            patch.object(cb_publisher.requests, "post", return_value=err_resp),
        ):
            with self.assertRaises(RuntimeError):
                cb_publisher.upload_markdown_to_gdrive(
                    base_filename="cb_weekly_report.md",
                    content="# Fail",
                    taiwan_now=tw_dt,
                )

    def test_generate_watchlist_status_markdown_and_error_log_upload(self) -> None:
        tw_dt = datetime(2026, 12, 26, 18, 30, tzinfo=timezone(timedelta(hours=8)))
        wl = {
            "62746": master.WatchlistEntry("62746", "台燿六", 170.0, "2028-09-10", 5.0),
            "99991": master.WatchlistEntry("99991", "下櫃測試", 100.0, "2026-01-01", 5.0),
        }
        item = master.CBAnalytics(
            cb_id="62746",
            cb_name="台燿六",
            stock_id="6274",
            stock_name="台燿",
            in_watchlist=True,
            tcri=5.0,
            trade_date="2026-12-25",
            cb_price=118.5,
            cb_volume=280.0,
            conv_price=170.0,
            due_date="2028-09-10",
            years_to_maturity=2.7,
            call_start_date="",
            delist_date="",
            outstanding_pct=88.0,
            stock_price=175.0,
            ma20=168.0,
            vol_ratio=1.8,
            stock_source="yfinance (6274.TWO)",
            parity=102.94,
            premium_rate=15.11,
            stock_vs_conv_pct=2.94,
            neckline_status="🚨頸線亮燈警戒",
            annual_opt_rate=2.7,
            cbas_time_cost=7.29,
            cbas_premium=25.79,
            cbas_cost_per_lot=25790.0,
            nominal_leverage=3.88,
            effective_leverage=3.99,
            breakeven_price=213.84,
            call_threshold=221.0,
            days_above_130=0,
            call_risk_status="安全",
            momentum_score=72.5,
        )
        md = master.generate_watchlist_status_markdown(
            watchlist_entries=wl,
            analytics_items=[item],
            trade_date="2026-12-25",
            executed_at=tw_dt,
        )
        self.assertIn("62746", md)
        self.assertIn("99991", md)
        self.assertIn("CB_Radar/v1.0", md)
        self.assertIn("🚨 價平頸線警戒", md)

        # Simulated fatal error in main() must upload 2026-12-26_cb_error_log.md to CB_Radar/v1.0
        with tempfile.TemporaryDirectory() as tmpdir:
            orig_cwd = os.getcwd()
            os.chdir(tmpdir)
            try:
                with (
                    patch.dict(os.environ, {"SIMULATE_ERROR": "true"}, clear=False),
                    patch.object(master, "get_taiwan_now", return_value=tw_dt),
                    patch.object(cb_publisher, "upload_markdown_to_gdrive") as mock_up,
                ):
                    rc = master.main(["--mode", "all"])
                self.assertEqual(rc, 1)
                self.assertTrue((Path(tmpdir) / "cb_error_log.md").exists())
                mock_up.assert_called_once()
                self.assertEqual(mock_up.call_args.kwargs["base_filename"], "cb_error_log.md")
            finally:
                os.chdir(orig_cwd)


class TestRichReportAndFallbacks(unittest.TestCase):
    def test_finmind_fallback_used_when_tpex_csv_empty(self) -> None:
        info_resp = SimpleNamespace(
            status_code=200,
            json=lambda: {
                "data": [
                    {
                        "cb_id": "62746",
                        "cb_name": "台燿六",
                        "stock_id": "6274",
                        "ConversionPrice": "1655.8",
                        "DueDate": "2031-10-29",
                    }
                ]
            },
        )
        daily_resp = SimpleNamespace(
            status_code=200,
            json=lambda: {
                "data": [
                    {
                        "date": "2026-12-24",
                        "cb_id": "62746",
                        "cb_name": "台燿六",
                        "close": "93.75",
                        "unit": "210",
                    }
                ]
            },
        )

        def fake_get(url, params=None, **kwargs):
            if "swagger.json" in url:
                return SimpleNamespace(status_code=404, text="")
            ds = (params or {}).get("dataset")
            if ds == "TaiwanStockConvertibleBondInfo":
                return info_resp
            return daily_resp

        ref_dt = datetime(2026, 12, 26, 12, 0, tzinfo=timezone(timedelta(hours=8)))
        with (
            patch.object(master, "_download_tpex_csv_rows", return_value=None),
            patch.object(master.requests, "get", side_effect=fake_get),
        ):
            quotes, dash, found_dt = master.fetch_tpex_trading_day_csvs(ref_date=ref_dt)

        self.assertEqual(found_dt, "2026-12-24")
        self.assertIn("62746", quotes)
        self.assertEqual(quotes["62746"].cb_price, 93.75)
        self.assertEqual(quotes["62746"].cb_volume, 210.0)
        self.assertIn("62746", dash)
        self.assertEqual(dash["62746"].conv_price, 1655.8)

    def test_tpex_openapi_cb_fallback_discovers_and_parses(self) -> None:
        swagger_resp = SimpleNamespace(
            status_code=200,
            text="{",
            json=lambda: {
                "paths": {
                    "/tpex_cb_daily": {"get": {"summary": "轉換公司債每日收盤行情"}},
                    "/tpex_cb_info": {"get": {"summary": "轉換公司債基本資料"}},
                }
            },
        )
        daily_resp = SimpleNamespace(
            status_code=200,
            json=lambda: [
                {
                    "Date": "1151225",
                    "BondCode": "49067",
                    "BondName": "正文七",
                    "Close": "106.00",
                    "TradeVolume": "320",
                }
            ],
        )
        info_resp = SimpleNamespace(
            status_code=200,
            json=lambda: [
                {
                    "BondCode": "49067",
                    "BondName": "正文七",
                    "UnderlyingStockCode": "4906",
                    "ConversionPrice": "38.00",
                    "MaturityDate": "1181119",
                }
            ],
        )

        def fake_get(url, **kwargs):
            if "swagger.json" in url:
                return swagger_resp
            if "tpex_cb_daily" in url:
                return daily_resp
            return info_resp

        ref_dt = datetime(2026, 12, 26, 12, 0, tzinfo=timezone(timedelta(hours=8)))
        with patch.object(master.requests, "get", side_effect=fake_get):
            quotes, dash, found_dt = master._fetch_tpex_openapi_cb_fallback(ref_dt)

        self.assertEqual(found_dt, "2026-12-25")
        self.assertIn("49067", quotes)
        self.assertEqual(quotes["49067"].cb_price, 106.0)
        self.assertEqual(quotes["49067"].cb_volume, 320.0)
        self.assertIn("49067", dash)
        self.assertEqual(dash["49067"].conv_price, 38.0)

    def test_gemini_candidates_keep_25_flash_as_fallback(self) -> None:
        fake_client = SimpleNamespace(
            models=SimpleNamespace(
                list=lambda: [
                    SimpleNamespace(name="models/gemini-2.5-flash"),
                    SimpleNamespace(name="models/gemini-3.5-flash"),
                    SimpleNamespace(name="models/gemma-4-31b-it"),
                ]
            )
        )
        ranked = master.select_candidate_gemini_models(fake_client)
        self.assertEqual(ranked[0], "gemini-3.5-flash")
        self.assertIn("gemini-2.5-flash", ranked)
        self.assertLess(ranked.index("gemini-3.5-flash"), ranked.index("gemini-2.5-flash"))

    def test_discord_embeds_include_warroom_footer_and_table_caption(self) -> None:
        sample_md = (
            "## 一、 本週市場資金共振與焦點 CB 總覽\n\n摘要內容。\n\n"
            "## 四、 交易員實戰觀察與 CBAS 試算結構化總表\n\n"
            "| 代號 | 名稱 |\n| --- | --- |\n| 62746 | 台燿六 |\n"
        )
        with patch.object(master, "_render_md_table_to_png_bytes", return_value=b"PNG"):
            chunks = master._split_sections_with_tables(sample_md, max_len=3500)
        self.assertEqual(len(chunks), 2)
        self.assertIn("本節結構化對齊表格已繪製於下方卡片圖中", chunks[1]["description"])

        posted_jsons: list[dict] = []

        def fake_post(url, json=None, data=None, files=None, **kwargs):
            if json:
                posted_jsons.append(json)
            elif data and "payload_json" in data:
                import json as _json
                posted_jsons.append(_json.loads(data["payload_json"]))
            return SimpleNamespace(raise_for_status=lambda: None)

        with tempfile.TemporaryDirectory() as tmpdir:
            t_png = Path(tmpdir) / "t.png"
            c_png = Path(tmpdir) / "c.png"
            t_png.write_bytes(b"PNG")
            c_png.write_bytes(b"PNG")
            with (
                patch.object(master, "_render_md_table_to_png_bytes", return_value=b"PNG"),
                patch.object(master.requests, "post", side_effect=fake_post),
                patch.object(master.time, "sleep", return_value=None),
            ):
                master.send_discord_report(
                    webhook_url="https://discord.test/webhook",
                    report_title="台股可轉債週報",
                    report_md=sample_md,
                    table_png_path=t_png,
                    chart_png_path=c_png,
                    report_url="https://tim19990312-design.github.io/ai-hub-automation/",
                    publisher_name="GitHub Pages",
                )

        self.assertEqual(len(posted_jsons), 3)
        self.assertEqual(
            posted_jsons[0]["embeds"][0]["footer"]["text"],
            "TW-CB-Bot 量化產業戰情室 ｜ 第 1/3 節 ｜ 真實數據源: TPEx + Yahoo Finance",
        )
        self.assertIn("完整互動週報網址", posted_jsons[2]["content"])


if __name__ == "__main__":
    unittest.main()

