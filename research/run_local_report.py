"""Meridian 子午線 · 本機一鍵研究報告產生器（免開 Colab、免截圖、自動輸出 Markdown + PNG）。

使用方式：
    python research/run_local_report.py --task phase5-etf
    python research/run_local_report.py --task phase5-rev
    python research/run_local_report.py --task all --no-chart

輸出位置（已納入 .gitignore，不會推送至公開 GitHub）：
    research/outputs/<YYYYMMDD_HHMM>_<task>/report_summary.md
    research/outputs/<YYYYMMDD_HHMM>_<task>/charts/*.png
    research/outputs/LATEST_REPORT.md（固定捷徑，直接請 AI 讀取即可）
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from research.phase5_long_cycle import run_phase5_long_cycle, sanitize_yf_0050_split_glitch
from research.phase5_revenue_lab import run_phase5_revenue_comparison
from research.phase6_satellite_engine import (
    calc_subperiod_metrics,
    format_satellite_v2_markdown,
    simulate_core_satellite_blend,
    simulate_revenue_satellite_v2,
)
from research.phase6_satellite_universe import (
    build_pit_universe_by_date,
    summarize_universe_turnover,
)
from research.report_exporter import ReportBundle, create_timestamped_bundle


def _import_market_deps(need_chart: bool = True, need_requests: bool = False) -> Dict[str, Any]:
    """延遲載入可選研究套件，缺少時輸出清楚的繁體中文安裝指引。"""
    missing: List[str] = []
    deps: Dict[str, Any] = {}

    for pkg, key in (("pandas", "pd"), ("yfinance", "yf")):
        try:
            deps[key] = __import__(pkg)
        except ImportError:
            missing.append(pkg)

    if need_requests:
        try:
            deps["requests"] = __import__("requests")
        except ImportError:
            missing.append("requests")

    if need_chart:
        try:
            import matplotlib

            matplotlib.use("Agg")  # 本機背景存圖，不跳出 GUI 視窗卡住腳本
            import matplotlib.pyplot as plt

            deps["plt"] = plt
        except ImportError:
            missing.append("matplotlib")

    if missing:
        pkg_list = " ".join(missing)
        raise SystemExit(
            f"[缺少研究套件] 本機尚未安裝：{pkg_list}\n"
            f"請先執行：pip install {pkg_list}\n"
            f"（若僅需純文字 Markdown 報表不想裝 matplotlib，可加上 --no-chart）"
        )
    return deps


def _setup_cjk_font(plt: Any) -> None:
    """自動套用 Windows / macOS / Linux 常見繁中字型，避免圖表中文變成方塊。"""
    plt.rcParams["font.family"] = "sans-serif"
    plt.rcParams["font.sans-serif"] = [
        "Microsoft JhengHei",
        "PingFang TC",
        "Noto Sans CJK TC",
        "Noto Sans TC",
        "SimHei",
        "DejaVu Sans",
    ]
    plt.rcParams["axes.unicode_minus"] = False


def _download_yf_bars_and_divs(
    yf: Any,
    pd: Any,
    yf_symbol: str,
    start_date: str,
) -> Tuple[Dict[str, Dict[str, float]], Dict[str, float]]:
    df = yf.download(
        yf_symbol,
        start=start_date,
        end=None,
        auto_adjust=False,
        actions=True,
        progress=False,
    )
    if df is None or df.empty:
        return {}, {}
    if hasattr(df.columns, "levels"):
        df.columns = [c[0] for c in df.columns]

    bars_out: Dict[str, Dict[str, float]] = {}
    divs_out: Dict[str, float] = {}
    for dt_idx, row in df.iterrows():
        ds = dt_idx.strftime("%Y-%m-%d")
        c_raw = row.get("Close")
        c_val = float(c_raw) if pd.notna(c_raw) else 0.0
        if c_val > 0:
            o_raw = row.get("Open")
            h_raw = row.get("High")
            l_raw = row.get("Low")
            v_raw = row.get("Volume")
            bars_out[ds] = {
                "open": float(o_raw) if pd.notna(o_raw) and float(o_raw) > 0 else c_val,
                "high": float(h_raw) if pd.notna(h_raw) and float(h_raw) > 0 else c_val,
                "low": float(l_raw) if pd.notna(l_raw) and float(l_raw) > 0 else c_val,
                "close": c_val,
                "volume": float(v_raw) if pd.notna(v_raw) else 0.0,
            }
        dv_raw = row.get("Dividends")
        dv = float(dv_raw) if pd.notna(dv_raw) else 0.0
        if dv > 0:
            divs_out[ds] = dv
    return bars_out, divs_out


def run_task_phase5_etf(
    bundle: ReportBundle,
    deps: Dict[str, Any],
    make_chart: bool = True,
) -> None:
    """執行 Phase 5 路線 A（18 年台美 ETF 全週期壓力測試）並寫入報告包。"""
    yf, pd = deps["yf"], deps["pd"]
    p5_start = "2006-01-01"
    tickers = {
        "0050": "0050.TW",
        "0051": "0051.TW",
        "0056": "0056.TW",
        "^TWII": "^TWII",
        "QQQ": "QQQ",
        "SPY": "SPY",
    }

    print("[Phase 5 路線 A] 正在下載台美 ETF 與 USD/TWD 歷史日線...")
    p5_bars: Dict[str, Dict[str, Dict[str, float]]] = {}
    p5_divs: Dict[str, Dict[str, float]] = {}
    for code, yf_sym in tickers.items():
        b_map, d_map = _download_yf_bars_and_divs(yf, pd, yf_sym, p5_start)
        p5_bars[code] = b_map
        if d_map:
            p5_divs[code] = d_map
    fx_bars, _ = _download_yf_bars_and_divs(yf, pd, "TWD=X", p5_start)

    fix_note = ""
    if "0050" in p5_bars:
        clean_b, clean_d, fix_info = sanitize_yf_0050_split_glitch(p5_bars["0050"], p5_divs.get("0050"))
        p5_bars["0050"] = clean_b
        p5_divs["0050"] = clean_d
        if fix_info["applied"]:
            fix_note = (
                f"> [0050 髒資料自動修復] 偵測到 {fix_info['price_split_date']} 假跳空 "
                f"({fix_info['price_jump_pct']}%)，已將其前 {fix_info['price_fixed_days']} 日股價除以 4；"
                f"配息修正 {fix_info['div_fixed_count']} 筆。\n\n"
            )

    trading_dates = sorted(set(p5_bars.get("0050", {}).keys()) | set(p5_bars.get("^TWII", {}).keys()))
    report = run_phase5_long_cycle(
        trading_dates=trading_dates,
        bars_by_code=p5_bars,
        dividends_by_code=p5_divs,
        fx_bars=fx_bars,
        initial_capital=200000.0,
        fee_discount=0.6,
        slippage_pct=0.1,
        annual_fee_drag_bps=25.0,
        us_fx_friction_pct=0.1,
        rebalance_freq="annual",
        ma_filter_modes=("2day", "band15"),
        include_spy_ref=True,
        use_common_span=True,
    )
    bundle.add_section(
        "Phase 5（路線 A）台美 ETF 全週期壓力測試",
        fix_note + report["markdown"],
    )

    if make_chart and "plt" in deps:
        plt = deps["plt"]
        _setup_cjk_font(plt)
        fig, ax = plt.subplots(figsize=(13, 5.5))
        for res in report["results"]:
            xs = pd.to_datetime([r["date"] for r in res["equity_curve"]])
            ys = [r["equity"] for r in res["equity_curve"]]
            m = res["metrics"]
            ax.plot(
                xs,
                ys,
                label=f"{res['name']} (CAGR {m['cagr_pct']:+.1f}%, MDD {m['mdd_pct']:.1f}%, Calmar {m['calmar_ratio']:.2f})",
                linewidth=1.6,
            )
        ax.set_yscale("log")
        ax.set_title("Phase 5 路線 A：台美 ETF 全週期壓力測試（對數座標 · 20 萬初始本金）")
        ax.set_ylabel("總資產 (TWD，對數座標)")
        ax.legend(loc="upper left", fontsize=8.5)
        ax.grid(True, which="both", alpha=0.25)
        plt.tight_layout()
        bundle.save_figure(fig, "phase5_long_cycle_equity.png", "Phase 5 路線 A 對數淨值對照圖")
        plt.close(fig)


def run_task_phase5_rev(
    bundle: ReportBundle,
    deps: Dict[str, Any],
    cache_dir: str,
    max_stocks: int = 80,
    finmind_token: str = "",
    make_chart: bool = True,
) -> None:
    """執行 Phase 5 衛星倉（近 5 年月營收基本面選股回測）並寫入報告包。"""
    yf, pd, requests = deps["yf"], deps["pd"], deps["requests"]
    rev_backtest_start = "2021-01-01"
    rev_data_start = "2019-12-01"
    os.makedirs(cache_dir, exist_ok=True)
    rev_cache_path = os.path.join(cache_dir, "finmind_month_revenue_cache.json")

    top100_path = os.path.join(ROOT_DIR, "top100.json")
    with open(top100_path, "r", encoding="utf-8") as f:
        top100_payload = json.load(f)

    universe_items: List[Tuple[str, str]] = []
    for item in top100_payload.get("items", []):
        code = str(item.get("code", "")).strip()
        if len(code) == 4 and code.isdigit() and not code.startswith("00"):
            universe_items.append((code, str(item.get("market", "TWSE")).upper()))
    universe_items = universe_items[:max_stocks]
    universe_codes = [c for c, _ in universe_items]
    print(f"[Phase 5 衛星倉] 載入股票池 {len(universe_codes)} 檔，準備 FinMind 月營收快取...")

    rev_cache: Dict[str, List[Dict[str, Any]]] = {}
    if os.path.exists(rev_cache_path):
        with open(rev_cache_path, "r", encoding="utf-8") as f:
            rev_cache = json.load(f)

    fetched_now = 0
    for code in universe_codes:
        if code in rev_cache and len(rev_cache[code]) >= 24:
            continue
        params: Dict[str, Any] = {
            "dataset": "TaiwanStockMonthRevenue",
            "data_id": code,
            "start_date": rev_data_start,
        }
        if finmind_token:
            params["token"] = finmind_token
        try:
            resp = requests.get("https://api.finmindtrade.com/api/v4/data", params=params, timeout=15)
            js = resp.json()
            if js.get("status") == 200 and js.get("data"):
                rev_cache[code] = [
                    {
                        "year": int(r["revenue_year"]),
                        "month": int(r["revenue_month"]),
                        "revenue": float(r["revenue"]),
                        "date": str(r.get("date", "")),
                    }
                    for r in js["data"]
                    if r.get("revenue") is not None
                ]
                fetched_now += 1
            elif resp.status_code == 402 or "limit" in str(js.get("msg", "")).lower():
                print(f"[Phase 5 衛星倉] FinMind 觸及每小時免費上限，先以已快取 {len(rev_cache)} 檔回測。")
                break
        except Exception as exc:
            print(f"[Phase 5 衛星倉] 下載 {code} 月營收失敗（略過）：{exc}")
        time.sleep(0.15)

    with open(rev_cache_path, "w", encoding="utf-8") as f:
        json.dump(rev_cache, f, ensure_ascii=False)

    valid_rev_codes = [c for c in universe_codes if len(rev_cache.get(c, [])) >= 24]
    print(f"[Phase 5 衛星倉] 月營收有效 {len(valid_rev_codes)}/{len(universe_codes)} 檔（本次新抓 {fetched_now} 檔），下載日線中...")

    p5r_bars: Dict[str, Dict[str, Dict[str, float]]] = {}
    p5r_divs: Dict[str, Dict[str, float]] = {}
    b50, d50 = _download_yf_bars_and_divs(yf, pd, "0050.TW", rev_backtest_start)
    p5r_bars["0050"] = b50
    p5r_divs["0050"] = d50

    mkt_map = dict(universe_items)
    for code in valid_rev_codes:
        suffix = ".TWO" if mkt_map.get(code) == "TPEX" else ".TW"
        b_c, d_c = _download_yf_bars_and_divs(yf, pd, f"{code}{suffix}", rev_backtest_start)
        if len(b_c) < 120 and suffix == ".TW":
            b_c, d_c = _download_yf_bars_and_divs(yf, pd, f"{code}.TWO", rev_backtest_start)
        if len(b_c) >= 120:
            p5r_bars[code] = b_c
            if d_c:
                p5r_divs[code] = d_c

    active_univ = [c for c in valid_rev_codes if c in p5r_bars]
    p5r_dates = sorted(p5r_bars["0050"].keys())
    report = run_phase5_revenue_comparison(
        trading_dates=p5r_dates,
        universe_codes=active_univ,
        bars_by_code=p5r_bars,
        raw_revenues_by_code=rev_cache,
        dividends_by_code=p5r_divs,
        initial_capital=200000.0,
        fee_discount=0.6,
        slippage_pct=0.1,
        min_avg_turnover_twd=100_000_000.0,
        subperiod_window=("2022-01-01", "2023-12-31"),
    )
    bundle.add_section(
        f"Phase 5（衛星倉）近 5 年月營收基本面選股回測（有效個股 {len(active_univ)} 檔）",
        report["markdown"],
    )

    if make_chart and "plt" in deps:
        plt = deps["plt"]
        _setup_cjk_font(plt)
        fig, ax = plt.subplots(figsize=(13, 5.5))
        for res in report["results"]:
            xs = pd.to_datetime([r["date"] for r in res["equity_curve"]])
            ys = [r["equity"] for r in res["equity_curve"]]
            m = res["metrics"]
            ax.plot(
                xs,
                ys,
                label=f"{res['name']} (CAGR {m['cagr_pct']:+.1f}%, MDD {m['mdd_pct']:.1f}%, Calmar {m['calmar_ratio']:.2f})",
                linewidth=1.7,
            )
        ax.set_title("Phase 5 衛星倉：近 5 年月營收基本面選股 vs 0050（20 萬初始本金）")
        ax.set_ylabel("總資產 (TWD)")
        ax.legend(loc="upper left", fontsize=8.5)
        ax.grid(True, alpha=0.3)
        plt.tight_layout()
        bundle.save_figure(fig, "phase5_revenue_equity.png", "Phase 5 衛星倉淨值對照圖")
        plt.close(fig)


def run_task_phase6_sat(
    bundle: ReportBundle,
    deps: Dict[str, Any],
    cache_dir: str,
    max_stocks: int = 60,
    finmind_token: str = "",
    make_chart: bool = True,
) -> None:
    """執行 Phase 6 月營收衛星倉 v2（去存活者偏差 PIT 母池＋降換手＋大盤開關＋穩健性對照）。"""
    yf, pd, requests = deps["yf"], deps["pd"], deps["requests"]
    start_data = "2020-06-01"
    start_bt = "2021-01-01"
    os.makedirs(cache_dir, exist_ok=True)
    # 同時相容既有 research/outputs/cache/finmind_month_revenue_cache.json 快取
    alt_cache = os.path.join(ROOT_DIR, "research", "outputs", "cache", "finmind_month_revenue_cache.json")
    rev_cache_path = alt_cache if os.path.exists(alt_cache) else os.path.join(cache_dir, "finmind_month_revenue_cache.json")

    top100_path = os.path.join(ROOT_DIR, "top100.json")
    with open(top100_path, "r", encoding="utf-8") as f:
        top100_payload = json.load(f)

    pool_items: List[Tuple[str, str]] = []
    for item in top100_payload.get("items", []):
        code = str(item.get("code", "")).strip()
        if len(code) == 4 and code.isdigit() and not code.startswith("00"):
            pool_items.append((code, str(item.get("market", "TWSE")).upper()))
    pool_items = pool_items[:max_stocks]

    print(f"[Phase 6 衛星倉 v2] 下載 {len(pool_items)} 檔台股與 0050 / QQQ / USD-TWD 近 5 年日線...", flush=True)
    bars_by_code: Dict[str, Dict[str, Dict[str, float]]] = {}
    for code, mkt in pool_items:
        suffix = ".TWO" if mkt == "TPEX" else ".TW"
        b_map, _ = _download_yf_bars_and_divs(yf, pd, f"{code}{suffix}", start_data)
        if not b_map:
            alt = ".TW" if suffix == ".TWO" else ".TWO"
            b_map, _ = _download_yf_bars_and_divs(yf, pd, f"{code}{alt}", start_data)
        if b_map:
            bars_by_code[code] = b_map

    b0050, d0050 = _download_yf_bars_and_divs(yf, pd, "0050.TW", start_data)
    b0050, d0050, _ = sanitize_yf_0050_split_glitch(b0050, d0050)
    bqqq, dqqq = _download_yf_bars_and_divs(yf, pd, "QQQ", start_data)
    bfx, _ = _download_yf_bars_and_divs(yf, pd, "TWD=X", start_data)

    market_dates = [d for d in sorted(b0050.keys()) if d >= start_bt]
    rev_cache: Dict[str, List[Dict[str, Any]]] = {}
    if os.path.exists(rev_cache_path):
        with open(rev_cache_path, "r", encoding="utf-8") as f:
            rev_cache = json.load(f)

    for code in bars_by_code.keys():
        if code in rev_cache and len(rev_cache[code]) >= 24:
            continue
        params: Dict[str, Any] = {
            "dataset": "TaiwanStockMonthRevenue",
            "data_id": code,
            "start_date": "2019-12-01",
        }
        if finmind_token:
            params["token"] = finmind_token
        try:
            resp = requests.get("https://api.finmindtrade.com/api/v4/data", params=params, timeout=20)
            if resp.status_code == 200:
                rows = (resp.json() or {}).get("data") or []
                cleaned = [
                    {
                        "year": int(r.get("revenue_year") or 0),
                        "month": int(r.get("revenue_month") or 0),
                        "revenue": float(r.get("revenue") or 0.0),
                        "announcement_date": str(r.get("date") or "")[:10],
                    }
                    for r in rows
                    if int(r.get("revenue_year") or 0) > 0 and float(r.get("revenue") or 0.0) > 0
                ]
                if cleaned:
                    rev_cache[code] = cleaned
        except Exception:
            pass
        time.sleep(0.15)

    os.makedirs(os.path.dirname(rev_cache_path), exist_ok=True)
    with open(rev_cache_path, "w", encoding="utf-8") as f:
        json.dump(rev_cache, f, ensure_ascii=False)
    revs_by_code = {c: rev_cache[c] for c in bars_by_code if c in rev_cache}

    pit_univ = build_pit_universe_by_date(
        bars_by_code=bars_by_code,
        top_n=120,
        liquidity_window=20,
        min_avg_turnover=100_000_000.0,
    )
    univ_summary = summarize_universe_turnover(pit_univ)

    p5_core = run_phase5_long_cycle(
        trading_dates=market_dates,
        bars_by_code={"0050": b0050, "QQQ": bqqq},
        dividends_by_code={"0050": d0050, "QQQ": dqqq},
        fx_bars=bfx,
        initial_capital=200000.0,
        fee_discount=0.6,
        slippage_pct=0.1,
        annual_fee_drag_bps=25.0,
        us_fx_friction_pct=0.1,
        rebalance_freq="annual",
        ma_filter_modes=(),
        include_spy_ref=False,
        use_common_span=True,
    )
    core_0050_res = next(r for r in p5_core["results"] if "0050" in r["name"] and "買進持有" in r["name"])
    core_7030_res = next(r for r in p5_core["results"] if "70/30" in r["name"])
    core_0050_curve = [(r["date"], float(r["equity"])) for r in core_0050_res["equity_curve"]]
    core_7030_curve = [(r["date"], float(r["equity"])) for r in core_7030_res["equity_curve"]]

    def _wrap_core(res: Dict[str, Any], curve: List[Tuple[str, float]]) -> Dict[str, Any]:
        m = res["metrics"]
        tot_ret = round(((curve[-1][1] / curve[0][1]) - 1.0) * 100.0, 2) if len(curve) >= 2 and curve[0][1] > 0 else 0.0
        return {
            "equity_curve": curve,
            "metrics": {
                "total_ret_pct": tot_ret,
                "cagr_pct": m.get("cagr_pct", 0.0),
                "mdd_pct": m.get("mdd_pct", 0.0),
                "calmar": m.get("calmar_ratio", 0.0),
                "total_cost_twd": m.get("total_cost_twd", 0.0),
                "cost_pct_of_init": m.get("cost_pct_of_initial", round((float(m.get("total_cost_twd", 0.0)) / 200000.0) * 100.0, 2)),
                "trade_count": m.get("total_trades", 0),
                "annual_trades": m.get("annual_trades", 0.0),
            },
            "subperiod_2022_2023": calc_subperiod_metrics(curve, "2022-01-01", "2023-12-31"),
        }

    sat_raw = simulate_revenue_satellite_v2(
        bars_by_code=bars_by_code, raw_revenues_by_code=revs_by_code, market_dates=market_dates,
        bench_0050_bars=b0050, pit_universe_by_date=pit_univ, top_k=5, hold_rank_buffer=5,
        buy_min_yoy=20.0, hold_min_yoy=20.0, ma_period=60, regime_ma_period=None,
    )
    sat_buf15 = simulate_revenue_satellite_v2(
        bars_by_code=bars_by_code, raw_revenues_by_code=revs_by_code, market_dates=market_dates,
        bench_0050_bars=b0050, pit_universe_by_date=pit_univ, top_k=5, hold_rank_buffer=15,
        buy_min_yoy=20.0, hold_min_yoy=0.0, ma_period=60, regime_ma_period=None,
    )
    sat_reg60 = simulate_revenue_satellite_v2(
        bars_by_code=bars_by_code, raw_revenues_by_code=revs_by_code, market_dates=market_dates,
        bench_0050_bars=b0050, pit_universe_by_date=pit_univ, top_k=5, hold_rank_buffer=15,
        buy_min_yoy=20.0, hold_min_yoy=0.0, ma_period=60, regime_ma_period=60,
    )
    sat_reg120 = simulate_revenue_satellite_v2(
        bars_by_code=bars_by_code, raw_revenues_by_code=revs_by_code, market_dates=market_dates,
        bench_0050_bars=b0050, pit_universe_by_date=pit_univ, top_k=5, hold_rank_buffer=15,
        buy_min_yoy=20.0, hold_min_yoy=0.0, ma_period=60, regime_ma_period=120,
    )
    blend_buf15 = simulate_core_satellite_blend(core_7030_curve, sat_buf15["equity_curve"], 0.80, 0.20, "annual", 200000.0, 0.004)
    blend_reg60 = simulate_core_satellite_blend(core_7030_curve, sat_reg60["equity_curve"], 0.80, 0.20, "annual", 200000.0, 0.004)

    results_main = {
        "基準 A｜0050 買進持有（含息）": _wrap_core(core_0050_res, core_0050_curve),
        "基準 B｜台美靜態 70/30（0050/QQQ 年調）": _wrap_core(core_7030_res, core_7030_curve),
        "對照 C｜原版月營收衛星（無緩衝 buf=5）": sat_raw,
        "改良 D｜降換手月營收衛星（緩衝 buf=15）": sat_buf15,
        "改良 E｜降換手＋大盤 60MA 開關（buf=15）": sat_reg60,
        "改良 F｜降換手＋大盤 120MA 開關（buf=15）": sat_reg120,
        "混合 G｜80% 台美 70/30 ＋ 20% 降換手衛星": blend_buf15,
        "混合 H｜80% 台美 70/30 ＋ 20% 降換手+60MA": blend_reg60,
    }

    # 表 3｜穩健性敏感度對照（buf=10/15/20 × 滑價 0.1% / 0.3%，均含大盤 60MA 開關）
    robust_lines = [
        "### 表 3｜穩健性敏感度對照（大盤 60MA 開關：`buf=10 / 15 / 20` × 滑價 `0.1% / 0.3%`）",
        "| 緩衝帶 / 滑價 | 總報酬 | CAGR | MDD | Calmar | 年化交易 | 成本佔比 | 2022–2023 報酬 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for buf_n in (10, 15, 20):
        for slip in (0.001, 0.003):
            r = simulate_revenue_satellite_v2(
                bars_by_code=bars_by_code, raw_revenues_by_code=revs_by_code, market_dates=market_dates,
                bench_0050_bars=b0050, pit_universe_by_date=pit_univ, top_k=5, hold_rank_buffer=buf_n,
                buy_min_yoy=20.0, hold_min_yoy=0.0, ma_period=60, regime_ma_period=60, slippage_rate=slip,
            )
            rm = r["metrics"]
            sp22 = r.get("subperiod_2022_2023") or {}
            robust_lines.append(
                f"| buf={buf_n} / 滑價 {slip*100:.1f}% | {rm['total_ret_pct']:+.2f}% | {rm['cagr_pct']:+.2f}% | "
                f"{rm['mdd_pct']:+.2f}% | {rm['calmar']:.2f} | {rm['annual_trades']:.1f} | "
                f"{rm['cost_pct_of_init']:.2f}% | {sp22.get('total_ret_pct', 0.0):+.2f}% |"
            )

    intro = (
        f"- **回測區間**：`{market_dates[0]}` ～ `{market_dates[-1]}`（共 {len(market_dates)} 個交易日，有效個股 {len(revs_by_code)} 檔，PIT 母池均 {univ_summary['avg_pool_size']} 檔）\n"
        "- **混合組年調成本口徑**：每次年度再平衡對實際移轉金額扣除 `0.40%` 綜合移轉摩擦（含元大 6 折手續費＋證交稅＋雙邊滑價），不再顯示 0 元。\n"
        "- **誠實偏差揭露**：母體取自現行 `top100.json` 前 60 檔非 ETF（含現行存活者偏差），重點檢驗降換手與大盤開關之相對結構穩健性，正式實盤待 2027/4 與線上 T86 數據同台評估。\n\n"
    )
    bundle.add_section(
        "Phase 6 月營收衛星倉 v2（去存活者偏差 PIT＋降換手＋大盤開關＋穩健性對照）",
        intro + format_satellite_v2_markdown(results_main) + "\n\n" + "\n".join(robust_lines),
    )

    if make_chart and "plt" in deps:
        plt = deps["plt"]
        _setup_cjk_font(plt)
        fig, ax = plt.subplots(figsize=(13, 5.5))
        for name in (
            "基準 B｜台美靜態 70/30（0050/QQQ 年調）",
            "對照 C｜原版月營收衛星（無緩衝 buf=5）",
            "改良 E｜降換手＋大盤 60MA 開關（buf=15）",
            "混合 H｜80% 台美 70/30 ＋ 20% 降換手+60MA",
        ):
            r = results_main[name]
            xs = pd.to_datetime([d for d, _ in r["equity_curve"]])
            ys = [eq for _, eq in r["equity_curve"]]
            m = r["metrics"]
            ax.plot(xs, ys, label=f"{name} (CAGR {m['cagr_pct']:+.1f}%, MDD {m['mdd_pct']:.1f}%, Calmar {m['calmar']:.2f})", linewidth=1.7)
        ax.set_title("Phase 6 月營收衛星倉 v2：降換手＋60MA 開關＋80/20 混合淨值對照（20 萬本金）")
        ax.set_ylabel("總資產 (TWD)")
        ax.legend(loc="upper left", fontsize=8.5)
        ax.grid(True, alpha=0.28)
        plt.tight_layout()
        bundle.save_figure(fig, "phase6_satellite_v2_equity.png", "Phase 6 月營收衛星倉 v2 淨值對照圖")
        plt.close(fig)


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Meridian 子午線 · 本機一鍵研究報告產生器（免開 Colab、自動存 Markdown + PNG）"
    )
    parser.add_argument(
        "--task",
        choices=("phase5-etf", "phase5-rev", "phase6-sat", "all"),
        default="phase5-etf",
        help="要執行的回測任務（預設 phase5-etf）",
    )
    parser.add_argument(
        "--output-dir",
        default=os.path.join(ROOT_DIR, "research", "outputs"),
        help="輸出根目錄（預設 research/outputs）",
    )
    parser.add_argument("--no-chart", action="store_true", help="略過 PNG 圖表繪製，僅輸出 Markdown 報表")
    parser.add_argument("--no-zip", action="store_true", help="不額外打包 .zip 壓縮檔")
    parser.add_argument("--max-stocks", type=int, default=80, help="衛星倉股票池上限（預設 80）")
    parser.add_argument("--finmind-token", default="", help="選填 FinMind 免費帳號 Token")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    need_requests = args.task in ("phase5-rev", "phase6-sat", "all")
    deps = _import_market_deps(need_chart=not args.no_chart, need_requests=need_requests)

    bundle = create_timestamped_bundle(
        base_dir=args.output_dir,
        run_name=args.task,
        title=f"Meridian 子午線 · 本機回測報告（{args.task}）",
        metadata={"執行環境": "本機 Python（零 Colab 額度消耗）", "任務模式": args.task},
    )

    if args.task in ("phase5-etf", "all"):
        run_task_phase5_etf(bundle, deps, make_chart=not args.no_chart)
    if args.task in ("phase5-rev", "all"):
        cache_dir = os.path.join(args.output_dir, "_cache")
        run_task_phase5_rev(
            bundle,
            deps,
            cache_dir=cache_dir,
            max_stocks=args.max_stocks,
            finmind_token=args.finmind_token,
            make_chart=not args.no_chart,
        )
    if args.task in ("phase6-sat", "all"):
        cache_dir = os.path.join(args.output_dir, "_cache")
        run_task_phase6_sat(
            bundle,
            deps,
            cache_dir=cache_dir,
            max_stocks=min(args.max_stocks, 60),
            finmind_token=args.finmind_token,
            make_chart=not args.no_chart,
        )

    latest_path = os.path.join(args.output_dir, "LATEST_REPORT.md")
    md_path = bundle.write_markdown(latest_copy_path=latest_path)
    zip_path = None if args.no_zip else bundle.build_zip()

    print("\n=== Meridian 本機報告產生完成 ===")
    print(f"- 完整報告：{md_path}")
    print(f"- 最新捷徑：{latest_path}")
    print(f"- 圖表數量：{len(bundle.charts)} 張（位於 {bundle.charts_dir}）")
    if zip_path:
        print(f"- 壓縮包　：{zip_path}")
    print("提示：直接請開發端或分析師讀取 research/outputs/LATEST_REPORT.md 即可，免截圖、免複製！")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
