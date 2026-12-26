from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path

import cb_master_pipeline as master
import cb_publisher
import knowledge_base

try:
    from google import genai
except ImportError:  # pragma: no cover
    genai = None  # type: ignore[assignment]

MAX_SINGLE_EXPANSION = 6


def find_matching_cb_ids(
    query: str,
    daily_quotes: dict[str, master.TPExDailyQuote],
    dashboard: dict[str, master.TPExDashboardInfo],
    watchlist: dict[str, master.WatchlistEntry],
) -> list[str]:
    """Resolve 5-digit CB code, 4-digit stock code, or Chinese name into up to 6 CB IDs."""
    q = str(query or "").strip()
    if not q:
        return []

    # 1. Exact 5+ char CB code match
    if q in daily_quotes or q in dashboard:
        # Also find sibling CBs of the same stock up to 6
        target_stock = dashboard[q].stock_id if q in dashboard else q[:4]
        siblings = [
            cid
            for cid, d in dashboard.items()
            if cid != q and (d.stock_id == target_stock or cid[:4] == target_stock)
        ]
        return ([q] + sorted(siblings))[:MAX_SINGLE_EXPANSION]

    # 2. 4-digit stock code match
    if q.isdigit() and len(q) == 4:
        matches: list[str] = []
        for cid in sorted(set(daily_quotes.keys()) | set(dashboard.keys())):
            dash = dashboard.get(cid)
            stock_id = dash.stock_id if dash else cid[:4]
            if stock_id == q or cid.startswith(q):
                matches.append(cid)
        return matches[:MAX_SINGLE_EXPANSION]

    # 3. Chinese name / partial substring match
    q_low = q.lower()
    matched_stocks: set[str] = set()
    direct_matches: list[str] = []

    for cid in sorted(set(daily_quotes.keys()) | set(dashboard.keys()) | set(watchlist.keys())):
        dq = daily_quotes.get(cid)
        dash = dashboard.get(cid)
        wl = watchlist.get(cid)
        names = [
            dq.cb_name if dq else "",
            dash.cb_name if dash else "",
            wl.cb_name if wl else "",
        ]
        if any(q_low in n.lower() for n in names if n):
            direct_matches.append(cid)
            stock_id = dash.stock_id if dash else cid[:4]
            matched_stocks.add(stock_id)

    # Expand sibling CBs for the matched underlying stocks
    expanded = list(direct_matches)
    for cid, dash in sorted(dashboard.items()):
        if cid not in expanded and dash.stock_id in matched_stocks:
            expanded.append(cid)

    return expanded[:MAX_SINGLE_EXPANSION]


def _generate_fallback_single_report(
    query: str,
    items: list[master.CBAnalytics],
    trade_date: str,
) -> str:
    table_md = master._build_quant_markdown_table(items)
    lines = [
        f"## 一、 標的總覽與同公司可轉債比較（查詢：`{query}`｜資料日：{trade_date}）",
        "",
        f"共檢索到 **{len(items)}** 檔關聯可轉債標的：",
        "",
        table_md,
        "",
        "## 二、 轉換價頸線突破雷達（±5% 亮燈警戒）",
        "",
    ]
    for it in items:
        lines.append(
            f"- **{it.cb_id} {it.cb_name}**（母股 `{it.stock_id}` `{it.stock_price:.2f}` vs 轉換價 `{it.conv_price:.2f}`）："
            f"乖離 `{it.stock_vs_conv_pct:+.1f}%` ➔ **{it.neckline_status}**｜Parity `{it.parity:.1f}`｜溢價率 `{it.premium_rate:+.1f}%`"
        )

    lines.extend(["", "## 三、 CBAS 選擇權拆解與槓桿試算", ""])
    for it in items:
        lines.append(
            f"- **{it.cb_id} {it.cb_name}**：TCRI `{it.tcri:.0f}`｜剩餘年限 `{it.years_to_maturity:.2f}` 年｜"
            f"權利金 `{it.cbas_premium:.2f}`（每張 `{it.cbas_cost_per_lot:,.0f}` 元）｜"
            f"實質槓桿 `{it.effective_leverage:.2f}x`｜損益兩平股價 `{it.breakeven_price:.2f}`"
        )

    lines.extend(["", "## 四、 130% 強贖風險與籌碼流通檢核", ""])
    for it in items:
        out_str = f"{it.outstanding_pct:.1f}%" if it.outstanding_pct is not None else "N/A"
        bad_str = "、".join(it.bad_news_hits) if it.bad_news_hits else "無"
        lines.append(
            f"- **{it.cb_id} {it.cb_name}**：強贖門檻 `{it.call_threshold:.2f}`｜近30日達標 `{it.days_above_130}` 日｜"
            f"強贖風險 `{it.call_risk_status}`｜流通餘額 `{out_str}`｜利空掃描 `{bad_str}`"
        )

    lines.extend(["", "## 五、 近期重訊、新聞與操作檢核建議", ""])
    for it in items:
        mops_txt = "；".join(it.mops_summary[:2]) if it.mops_summary else "近一年無特定 CB/資本支出重訊"
        news_txt = "；".join(n["title"] for n in it.news_items[:3]) if it.news_items else "近 7 日無重大新聞"
        lines.append(f"- **{it.cb_id} {it.cb_name}**")
        lines.append(f"  - MOPS 重訊：{mops_txt}")
        lines.append(f"  - 7 日新聞：{news_txt}")

    lines.extend(master._format_warrant_radar_section(items))
    lines.append("")
    return "\n".join(lines)


def generate_gemini_single_report(
    query: str,
    items: list[master.CBAnalytics],
    trade_date: str,
) -> tuple[str, str]:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key or genai is None:
        return _generate_fallback_single_report(query, items, trade_date), "Rule-Based Fallback"

    query_terms = f"{query} " + " ".join(
        f"{it.cb_id} {it.cb_name} {it.stock_id} {it.neckline_status} {it.warrant_opportunity_signal}"
        for it in items
    )
    expert_ctx = knowledge_base.format_knowledge_prompt(query_terms, mode="single")

    payload_rows = [
        {
            "cb_id": it.cb_id,
            "cb_name": it.cb_name,
            "stock_id": it.stock_id,
            "cb_price": round(it.cb_price, 2),
            "cb_volume": round(it.cb_volume, 0),
            "conv_price": round(it.conv_price, 2),
            "due_date": it.due_date,
            "years_to_maturity": round(it.years_to_maturity, 2),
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
        for it in items
    ]

    prompt = f"""你是一位專精台股可轉債（CB）、CBAS 選擇權與認購權證的量化分析師，請針對使用者查詢標的「{query}」（資料日：{trade_date}），根據以下真實數據與專家知識庫，撰寫一份同規格 6 大章節的單一標的深度研究報告（繁體中文、適合手機閱讀）。

### 嚴格規範
1. **必須使用標準 Markdown 表格**，不可使用樹狀文字或憑空編造價格／權證代號。
2. 嚴格分成 6 個章節：
   - `## 一、 標的總覽與同公司各期 CB 比較`
   - `## 二、 轉換價頸線突破與量價動能判讀`
   - `## 三、 CBAS 選擇權拆解、槓桿與兩平試算`
   - `## 四、 130% 強贖條款、餘額籌碼與利空掃描`
   - `## 五、 MOPS 重訊題材彙整與實戰觀察重點`
   - `## 六、 母股破前高・CB未過高（1-3天高流動性權證短線雷達）`（若有權證資料請僅列 JSON `recommended_warrants` 中提供的真實高流動性權證）

### 專家知識庫（RAG 注入）
{expert_ctx}

### 查詢標的量化數據（JSON）
```json
{json.dumps(payload_rows, ensure_ascii=False, indent=2)}
```
"""
    try:
        client = genai.Client(api_key=api_key)
        candidates = master.select_candidate_gemini_models(client)
        if not candidates:
            candidates = ["gemini-3-flash-preview", "gemini-3.0-flash", "gemini-2.5-flash"]
        for model_name in candidates[:8]:
            try:
                resp = client.models.generate_content(model=model_name, contents=prompt)
                text = str(getattr(resp, "text", "") or "").strip()
                if text:
                    return text, model_name
            except Exception as model_exc:
                print(f"[gemini] Single model '{model_name}' failed: {model_exc}")
    except Exception as exc:
        print(f"[gemini] Single analyzer client failed ({exc}); using fallback.")

    return _generate_fallback_single_report(query, items, trade_date), "Rule-Based Fallback"


def run_single_analysis(
    query: str,
    watchlist_path: str | Path = master.DEFAULT_WATCHLIST_PATH,
    output_dir: str | Path = ".",
    dry_run: bool = False,
) -> int:
    executed_at = master.get_taiwan_now()
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    master.configure_matplotlib_chinese_font()

    watchlist = master.load_my_watchlist(watchlist_path)
    ref_date = master.get_tpex_reference_date()
    daily_quotes, dashboard, trade_date = master.fetch_tpex_trading_day_csvs(ref_date)
    trade_date = trade_date or executed_at.strftime("%Y-%m-%d")

    matched_ids = find_matching_cb_ids(query, daily_quotes, dashboard, watchlist)
    if not matched_ids:
        raise ValueError(f"在 TPEx 全市場 CB 中找不到符合「{query}」的標的。")

    items: list[master.CBAnalytics] = []
    for cb_id in matched_ids:
        dq = daily_quotes.get(cb_id)
        dash = dashboard.get(cb_id)
        wl = watchlist.get(cb_id)

        cb_price = dq.cb_price if dq else master.fetch_yfinance_cb_price(cb_id)
        conv_price = dash.conv_price if dash else (wl.conv_price if wl else None)
        if cb_price is None or cb_price <= 0 or conv_price is None or conv_price <= 0:
            continue

        analytics = master.build_cb_analytics(
            cb_id=cb_id,
            cb_name=(dash.cb_name if dash else None)
            or (dq.cb_name if dq else None)
            or (wl.cb_name if wl else cb_id),
            stock_id=dash.stock_id if dash else cb_id[:4],
            cb_price=cb_price,
            cb_volume=dq.cb_volume if dq else 0.0,
            conv_price=conv_price,
            due_date=(dash.due_date if dash and dash.due_date else (wl.due_date if wl else "")),
            tcri=wl.tcri if wl else 5.0,
            in_watchlist=cb_id in watchlist,
            trade_date=(dq.trade_date if dq else trade_date),
            call_start_date=dash.call_start_date if dash else "",
            delist_date=dash.delist_date if dash else "",
            outstanding_pct=dash.outstanding_pct if dash else None,
            ref_stock_price=dash.ref_stock_price if dash else None,
            executed_at=executed_at,
            fetch_external_stories=True,
        )
        if analytics is not None:
            items.append(analytics)

    if not items:
        raise RuntimeError(f"標的「{query}」查無有效市場收盤價或轉換價，無法完成分析。")

    report_md, ai_model = generate_gemini_single_report(query, items, trade_date)
    primary_id = items[0].cb_id
    ts_tag = executed_at.strftime("%Y%m%d_%H%M%S")

    table_png = master.render_summary_table_png(
        items, out_dir / f"TW_CB_Single_Table_{primary_id}_{ts_tag}.png"
    )
    chart_png = master.render_dual_radar_chart_png(
        items, out_dir / f"TW_CB_Single_Chart_{primary_id}_{ts_tag}.png"
    )
    html_path = master.render_interactive_html(
        title=f"台股 CB 單一標的深度解析 — {query}（{items[0].cb_id} {items[0].cb_name}）",
        subtitle=f"資料日：{trade_date} ｜ 展開檔數：{len(items)} 檔 ｜ 生成模型：{ai_model}",
        items=items,
        report_md=report_md,
        table_png_path=table_png,
        chart_png_path=chart_png,
        out_html_path=out_dir / f"TW_CB_Single_{primary_id}_{ts_tag}.html",
    )

    md_path = out_dir / f"TW_CB_Single_{primary_id}_{ts_tag}.md"
    md_path.write_text(report_md, encoding="utf-8")
    (out_dir / f"cb_single_{primary_id}.md").write_text(report_md, encoding="utf-8")

    gdrive_logs: list[dict] = []
    report_url: str | None = None
    publisher_name = "Dry-Run"
    if not dry_run:
        gdrive_logs.append(
            cb_publisher.upload_markdown_to_gdrive(
                base_filename=f"cb_single_{primary_id}.md",
                content=report_md,
                taiwan_now=executed_at,
            )
        )
        # Re-render HTML with Google Drive diagnostics if any
        html_path = master.render_interactive_html(
            title=f"台股 CB 單一標的深度解析 — {query}（{items[0].cb_id} {items[0].cb_name}）",
            subtitle=f"資料日：{trade_date} ｜ 展開檔數：{len(items)} 檔 ｜ 版本：{cb_publisher.get_project_version()} ｜ 生成模型：{ai_model}",
            items=items,
            report_md=report_md,
            table_png_path=table_png,
            chart_png_path=chart_png,
            out_html_path=out_dir / f"TW_CB_Single_{primary_id}_{ts_tag}.html",
            gdrive_logs=gdrive_logs,
        )
        report_url, publisher_name = cb_publisher.publish_single_report(
            html_path, primary_id, ts_tag
        )
        webhook_url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
        master.send_discord_report(
            webhook_url=webhook_url,
            report_title=f"CB 單股深度解析：{query} ({items[0].cb_id})",
            report_md=report_md,
            table_png_path=table_png,
            chart_png_path=chart_png,
            report_url=report_url,
            publisher_name=publisher_name,
        )

    print(
        f"Single analysis done! query={query}, matched={len(items)}, model={ai_model}, "
        f"gdrive_uploads={len(gdrive_logs)}, publisher={publisher_name}, url={report_url}"
    )
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Taiwan CB Single-Target Deep Analyzer")
    parser.add_argument("query", help="5-digit CB code, 4-digit stock code, or Chinese name")
    parser.add_argument("--dry-run", action="store_true", help="Skip external publishing and Discord push")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    executed_at = master.get_taiwan_now()
    try:
        return run_single_analysis(query=args.query, dry_run=args.dry_run)
    except Exception as exc:
        tb = traceback.format_exc()
        print(f"Single analysis error: {exc}\n{tb}", file=sys.stderr)
        err_md = master.generate_cb_error_log_markdown(
            executed_at=executed_at,
            source_script="cb_single_analyzer.py",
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
