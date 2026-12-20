"""Meridian 子午線 · Phase 5 路線 A（20 年台美 ETF 全週期壓力測試）單元與整合驗證測試。

執行方式：
    python -m unittest tests/test_phase5_long_cycle.py -v
"""

from __future__ import annotations

import datetime
import math
import os
import sys
import unittest
from typing import Any, Dict, List, Tuple

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from research.phase5_long_cycle import (  # noqa: E402
    DEFAULT_CRISIS_WINDOWS,
    SYNTHETIC_US_BASE_PRICE_TWD,
    build_fx_adjusted_tr_series,
    calc_crisis_drawdowns,
    calc_multi_horizon_rolling,
    calc_whipsaw_stats,
    check_data_coverage,
    run_phase5_long_cycle,
    sanitize_yf_0050_split_glitch,
    simulate_buy_and_hold_reinvest,
    simulate_static_allocation,
)


def _gen_weekdays(start: str, end: str) -> List[str]:
    d0 = datetime.date.fromisoformat(start)
    d1 = datetime.date.fromisoformat(end)
    out: List[str] = []
    cur = d0
    while cur <= d1:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += datetime.timedelta(days=1)
    return out


class TestPhase5LongCycle(unittest.TestCase):
    def test_01_forbidden_00631l_and_invalid_weights_blocked(self) -> None:
        dates = _gen_weekdays("2020-01-02", "2020-02-28")
        bars = {
            "00631L": {d: {"open": 50.0, "high": 51.0, "low": 49.0, "close": 50.0, "volume": 1000.0} for d in dates}
        }
        with self.assertRaises(ValueError):
            check_data_coverage(dates, bars)
        with self.assertRaises(ValueError):
            simulate_buy_and_hold_reinvest(dates, bars["00631L"], code="00631L")
        with self.assertRaises(ValueError):
            run_phase5_long_cycle(dates, bars)

        # 非核定靜態比例（如 65/35）應被防過度擬合紅線攔截
        ok_bars = {
            "0050": {d: {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1000.0} for d in dates},
            "QQQ": {d: {"open": 200.0, "high": 201.0, "low": 199.0, "close": 200.0, "volume": 1000.0} for d in dates},
        }
        fx = {d: 30.0 for d in dates}
        aligned = build_fx_adjusted_tr_series(dates, ok_bars, fx_bars=fx)
        with self.assertRaises(ValueError):
            simulate_static_allocation(dates, aligned, tw_weight=0.65, us_weight=0.35)
        with self.assertRaises(ValueError):
            simulate_static_allocation(dates, aligned, tw_weight=0.80, us_weight=0.20, rebalance_freq="monthly")

    def test_02_data_coverage_health_check_honest_span(self) -> None:
        dates = _gen_weekdays("2006-01-02", "2008-12-31")
        bars_0050 = {
            d: {"open": 50.0, "high": 51.0, "low": 49.0, "close": 50.0, "volume": 1000.0}
            for d in dates
            if d >= "2008-01-02"  # 模擬 0050 缺少 2006–2007 早期資料
        }
        bars_qqq = {
            d: {"open": 40.0, "high": 41.0, "low": 39.0, "close": 40.0, "volume": 1000.0}
            for d in dates
        }
        fx = {d: 32.0 for d in dates}
        divs = {"0050": {"2008-10-20": 2.0}, "QQQ": {}}

        cov = check_data_coverage(
            trading_dates=dates,
            bars_by_code={"0050": bars_0050, "QQQ": bars_qqq},
            dividends_by_code=divs,
            fx_bars=fx,
            required_codes=["0050", "QQQ"],
        )
        self.assertEqual(cov["common_start_date"], "2008-01-02")
        self.assertEqual(cov["common_end_date"], dates[-1])
        # 應誠實發出 0050 晚於 2008-01-01 與 QQQ 配息為 0 的提醒
        self.assertTrue(any("0050" in w for w in cov["warnings"]))
        self.assertTrue(any("QQQ" in w and "配息" in w for w in cov["warnings"]))

    def test_03_fx_conversion_and_25bps_fee_drag_precision(self) -> None:
        # 構造 253 個交易日（剛好 252 個日報酬區間 = 1 年）
        dates = _gen_weekdays("2020-01-01", "2021-01-15")[:253]
        bars = {
            "0050": {d: {"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "volume": 1000.0} for d in dates},
            "QQQ": {d: {"open": 200.0, "high": 200.0, "low": 200.0, "close": 200.0, "volume": 1000.0} for d in dates},
        }
        # 匯率固定 30.0，中間刻意留一日缺值測試前值填補
        fx: Dict[str, Any] = {d: {"close": 30.0} for d in dates}
        del fx[dates[10]]

        aligned = build_fx_adjusted_tr_series(
            trading_dates=dates,
            bars_by_code=bars,
            fx_bars=fx,
            usd_codes=("QQQ",),
            annual_fee_drag_bps=25.0,
        )
        qqq = aligned["QQQ"]
        self.assertEqual(qqq["currency"], "USD_TO_TWD")
        # 缺值日由前值填補為 30.0
        self.assertAlmostEqual(qqq["fx_rate"][dates[10]], 30.0, places=6)
        # 經過 252 個交易日，平盤價格＋固定匯率下，25 bps 年化費用差額應精準扣減 0.25%
        ratio = qqq["tr_close_twd"][dates[-1]] / qqq["tr_close_twd"][dates[0]]
        self.assertAlmostEqual(ratio, 1.0 - 0.0025, places=6)
        self.assertAlmostEqual(qqq["synthetic_twd_price"][dates[0]], SYNTHETIC_US_BASE_PRICE_TWD, places=6)

        # 測試台幣貶值（USD/TWD 由 30 -> 33，+10%）反映在台幣含息價
        fx_weak = {d: (30.0 if i < 126 else 33.0) for i, d in enumerate(dates)}
        aligned_weak = build_fx_adjusted_tr_series(
            trading_dates=dates,
            bars_by_code=bars,
            fx_bars=fx_weak,
            usd_codes=("QQQ",),
            annual_fee_drag_bps=0.0,
        )
        ratio_weak = aligned_weak["QQQ"]["tr_close_twd"][dates[-1]] / aligned_weak["QQQ"]["tr_close_twd"][dates[0]]
        self.assertAlmostEqual(ratio_weak, 1.10, places=6)

    def test_04_buy_and_hold_reinvests_dividends(self) -> None:
        dates = _gen_weekdays("2020-01-02", "2020-03-31")
        bars = {}
        for i, d in enumerate(dates):
            px = 100.0 + i * 0.5
            bars[d] = {"open": px, "high": px, "low": px, "close": px, "volume": 5000.0}
        divs = {dates[15]: 10.0}  # 大額除息觸發次日開盤再投入

        res_reinv = simulate_buy_and_hold_reinvest(dates, bars, dividends_etf=divs, initial_capital=200000.0)
        res_nodiv = simulate_buy_and_hold_reinvest(dates, bars, dividends_etf={}, initial_capital=200000.0)

        # 除息再投入後持股數必須增加，且上漲市場下期末淨值明顯高於無息版本
        self.assertGreater(res_reinv["closed_trades"][0]["shares"], res_nodiv["closed_trades"][0]["shares"])
        self.assertGreater(res_reinv["equity_curve"][-1]["equity"], res_nodiv["equity_curve"][-1]["equity"])

    def test_05_static_allocation_annual_rebalance_and_holiday_defer(self) -> None:
        dates = _gen_weekdays("2020-01-02", "2022-02-28")
        bars_0050 = {}
        bars_qqq = {}
        fx = {}
        for i, d in enumerate(dates):
            # 0050 緩漲、QQQ 強漲，逼出年度再平衡（賣 QQQ 補 0050）
            p50 = 100.0 * (1.0 + 0.0002 * i)
            pqq = 200.0 * (1.0 + 0.0015 * i)
            bars_0050[d] = {"open": p50, "high": p50, "low": p50, "close": p50, "volume": 10000.0}
            bars_qqq[d] = {"open": pqq, "high": pqq, "low": pqq, "close": pqq, "volume": 10000.0}
            fx[d] = 30.0

        # 刻意讓 2021 第一個交易日 QQQ 休市（volume=0），驗證再平衡順延至次日而不失敗
        first_2021 = next(d for d in dates if d.startswith("2021-"))
        bars_qqq[first_2021]["volume"] = 0.0

        aligned = build_fx_adjusted_tr_series(
            trading_dates=dates,
            bars_by_code={"0050": bars_0050, "QQQ": bars_qqq},
            fx_bars=fx,
            annual_fee_drag_bps=25.0,
        )
        res = simulate_static_allocation(
            trading_dates=dates,
            aligned_series=aligned,
            tw_code="0050",
            us_code="QQQ",
            tw_weight=0.80,
            us_weight=0.20,
            rebalance_freq="annual",
            initial_capital=200000.0,
        )
        # 2021 與 2022 兩次跨年應觸發 2 次年度再平衡，且沒有在休市日成交
        self.assertEqual(res["rebalance_count"], 2)
        exit_dates = {t["exit_date"] for t in res["closed_trades"]}
        self.assertNotIn(first_2021, exit_dates)
        self.assertGreater(res["metrics"]["total_cost_twd"], 0.0)

    def test_06_crisis_drawdowns_and_whipsaw_stats(self) -> None:
        # 構造涵蓋 2008（腰斬 -50%）與 2020（回撤 -25%）之淨值曲線
        curve: List[Dict[str, Any]] = []
        for i, d in enumerate(_gen_weekdays("2008-01-02", "2008-06-30")):
            eq = 200000.0 if i < 20 else 100000.0
            curve.append({"date": d, "equity": eq})
        for i, d in enumerate(_gen_weekdays("2020-01-02", "2020-04-30")):
            eq = 200000.0 if i < 20 else 150000.0
            curve.append({"date": d, "equity": eq})

        crises = {c["label"]: c for c in calc_crisis_drawdowns(curve, DEFAULT_CRISIS_WINDOWS)}
        self.assertAlmostEqual(crises["2008 金融海嘯"]["mdd_pct"], -50.0, places=2)
        self.assertAlmostEqual(crises["2020 疫情熔斷"]["mdd_pct"], -25.0, places=2)
        self.assertIsNone(crises["2011 歐債危機"]["mdd_pct"])

        # 鞭打統計：4 筆交易中 3 筆虧損（2015 佔 2 筆、2018 佔 1 筆）
        trades = [
            {"exit_date": "2015-05-10", "net_pnl": -3000.0},
            {"exit_date": "2015-08-20", "net_pnl": -2000.0},
            {"exit_date": "2018-10-15", "net_pnl": -1500.0},
            {"exit_date": "2020-12-01", "net_pnl": 40000.0},
        ]
        ws = calc_whipsaw_stats(trades, initial_capital=200000.0)
        self.assertEqual(ws["n_trades"], 4)
        self.assertEqual(ws["whipsaw_count"], 3)
        self.assertAlmostEqual(ws["whipsaw_rate_pct"], 75.0, places=1)
        self.assertAlmostEqual(ws["whipsaw_loss_twd"], -6500.0, places=1)
        self.assertEqual(ws["worst_whipsaw_year"], "2015")
        self.assertEqual(ws["worst_whipsaw_year_count"], 2)

    def test_07_end_to_end_20y_long_cycle_report(self) -> None:
        # 構造 2007–2023 完整多空與盤整合成日線（涵蓋全部 6 次危機與 1Y/3Y/5Y 滾動視窗）
        dates = _gen_weekdays("2007-06-01", "2023-06-30")
        bars_0050: Dict[str, Dict[str, float]] = {}
        bars_qqq: Dict[str, Dict[str, float]] = {}
        bars_spy: Dict[str, Dict[str, float]] = {}
        fx: Dict[str, float] = {}
        divs_0050: Dict[str, float] = {}
        divs_qqq: Dict[str, float] = {}

        p50 = 60.0
        pqq = 50.0
        psp = 150.0
        for i, d in enumerate(dates):
            yr = int(d[:4])
            # 模擬 2008 / 2011 / 2015 / 2018 / 2020 / 2022 震盪下跌與多頭復甦
            if yr == 2008:
                r50, rqq, rsp = -0.0022, -0.0018, -0.0016
            elif yr == 2011:
                r50, rqq, rsp = -0.0008 + 0.003 * math.sin(i / 8.0), 0.0002, 0.0001
            elif yr == 2015:
                r50, rqq, rsp = -0.0005 + 0.004 * math.sin(i / 7.0), 0.0003, 0.0001
            elif yr == 2018:
                r50, rqq, rsp = -0.0006 + 0.003 * math.sin(i / 9.0), 0.0001, -0.0001
            elif yr == 2020 and d <= "2020-03-31":
                r50, rqq, rsp = -0.0045, -0.0035, -0.0040
            elif yr == 2022:
                r50, rqq, rsp = -0.0010, -0.0012, -0.0008
            else:
                r50, rqq, rsp = 0.00075, 0.00090, 0.00060

            p50 = max(15.0, p50 * (1.0 + r50))
            pqq = max(15.0, pqq * (1.0 + rqq))
            psp = max(40.0, psp * (1.0 + rsp))

            bars_0050[d] = {"open": p50, "high": p50 * 1.01, "low": p50 * 0.99, "close": p50, "volume": 20000.0}
            bars_qqq[d] = {"open": pqq, "high": pqq * 1.01, "low": pqq * 0.99, "close": pqq, "volume": 50000.0}
            bars_spy[d] = {"open": psp, "high": psp * 1.01, "low": psp * 0.99, "close": psp, "volume": 80000.0}
            fx[d] = 30.0 + 1.5 * math.sin(i / 180.0)

            if d[5:7] == "07" and d[8:10] in ("15", "16", "17") and f"{yr}-07" not in {k[:7] for k in divs_0050}:
                divs_0050[d] = round(p50 * 0.03, 2)
                divs_qqq[d] = round(pqq * 0.008, 2)

        report = run_phase5_long_cycle(
            trading_dates=dates,
            bars_by_code={"0050": bars_0050, "QQQ": bars_qqq, "SPY": bars_spy},
            dividends_by_code={"0050": divs_0050, "QQQ": divs_qqq},
            fx_bars=fx,
            include_spy_ref=True,
        )

        # 應產出 7 組策略（BH + 2day + band15 + QQQ 80/20 & 70/30 + SPY 80/20 & 70/30）
        keys = [r["key"] for r in report["results"]]
        self.assertEqual(len(keys), 7)
        self.assertIn("0050_bh", keys)
        self.assertIn("0050_120ma_2day", keys)
        self.assertIn("0050_120ma_band15", keys)
        self.assertIn("static_80_20_qqq_annual", keys)
        self.assertIn("static_70_30_qqq_annual", keys)
        self.assertIn("static_80_20_spy_annual", keys)
        self.assertIn("static_70_30_spy_annual", keys)

        # 檢查 1Y / 3Y / 5Y 滾動與六次危機皆完整產出
        for res in report["results"]:
            self.assertEqual(len(res["crises"]), 6)
            for h in ("1Y", "3Y", "5Y"):
                self.assertGreater(res["rolling"][h]["n_windows"], 0)
            if res["category"] == "trend_120ma":
                self.assertIsNotNone(res["whipsaw"])

        md = report["markdown"]
        for heading in ("表 1｜", "表 2｜", "表 3｜", "表 4｜", "表 5｜", "2008 金融海嘯", "2022 暴力升息"):
            self.assertIn(heading, md)

    def test_08_stock_split_1_for_4_safeguard_and_anomaly_detection(self) -> None:
        # 模擬 0050 發生 1 拆 4（股價自 200 元降為 50 元）
        dates = _gen_weekdays("2025-01-02", "2025-08-29")
        split_day = dates[130]  # 超過 120MA 暖機期後才拆股
        bars_0050: Dict[str, Dict[str, float]] = {}
        bars_qqq: Dict[str, Dict[str, float]] = {}
        fx: Dict[str, float] = {}
        for i, d in enumerate(dates):
            px50 = 200.0 if i < 130 else 50.0
            bars_0050[d] = {"open": px50, "high": px50, "low": px50, "close": px50, "volume": 20000.0}
            bars_qqq[d] = {"open": 400.0, "high": 400.0, "low": 400.0, "close": 400.0, "volume": 50000.0}
            fx[d] = 32.0

        # 1) 未傳 splits_by_code 時，check_data_coverage 應立刻抓到 -75% 疑似漏調拆股異常並告警
        cov_unadj = check_data_coverage(
            trading_dates=dates,
            bars_by_code={"0050": bars_0050, "QQQ": bars_qqq},
            fx_bars=fx,
        )
        row_0050 = next(r for r in cov_unadj["rows"] if r["code"] == "0050")
        self.assertEqual(row_0050["anomaly_count"], 1)
        self.assertAlmostEqual(row_0050["anomalies"][0]["ret_pct"], -75.0, places=1)
        self.assertTrue(any("單日異常跳空" in w for w in cov_unadj["warnings"]))

        # 2) 傳入 splits_by_code={"0050": {split_day: 4.0}} 後，不應誤報異常，且全組策略皆無假腰斬
        splits = {"0050": {split_day: 4.0}}
        report = run_phase5_long_cycle(
            trading_dates=dates,
            bars_by_code={"0050": bars_0050, "QQQ": bars_qqq},
            fx_bars=fx,
            splits_by_code=splits,
            include_spy_ref=False,
        )
        row_adj = next(r for r in report["coverage"]["rows"] if r["code"] == "0050")
        self.assertEqual(row_adj["anomaly_count"], 0)
        for res in report["results"]:
            # 拆股日平盤（200 -> 50，1 拆 4），任何策略 MDD 都不應超過 -2%（絕無 -75% 假虧損）
            self.assertGreater(res["metrics"]["mdd_pct"], -2.0, f"{res['key']} 拆股出現假回撤")

    def test_09_sanitize_yf_0050_split_glitch_and_div_anomaly_guard(self) -> None:
        # 完整重現 Yahoo Finance 0050.TW 實測髒資料：
        # 1) < 2014-01-02 股價漏除以 4（58.7 -> 14.6375）
        # 2) 2013-10-24 (1.35) 與 2014-10-24 (1.55) 配息漏除以 4；2015-10-26 (0.50) 已除以 4
        dates = _gen_weekdays("2013-10-01", "2015-12-31")
        bars_0050: Dict[str, Dict[str, float]] = {}
        bars_qqq: Dict[str, Dict[str, float]] = {}
        fx: Dict[str, float] = {}
        for d in dates:
            px50 = 58.7 if d < "2014-01-02" else 14.6375
            bars_0050[d] = {"open": px50, "high": px50, "low": px50, "close": px50, "volume": 20000.0}
            bars_qqq[d] = {"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "volume": 50000.0}
            fx[d] = 30.0

        divs_0050 = {
            "2013-10-24": 1.35,
            "2014-10-24": 1.55,
            "2015-10-26": 0.50,
        }

        # 清洗前：健檢應同時抓到 1 筆單日異常跳空 + 1 筆 2014-10-24 異常高配息（1.55 / 14.6375 = 10.6%）
        cov_raw = check_data_coverage(
            trading_dates=dates,
            bars_by_code={"0050": bars_0050, "QQQ": bars_qqq},
            dividends_by_code={"0050": divs_0050},
            fx_bars=fx,
        )
        row_raw = next(r for r in cov_raw["rows"] if r["code"] == "0050")
        self.assertEqual(row_raw["anomaly_count"], 1)
        self.assertEqual(row_raw["div_anomaly_count"], 1)
        self.assertTrue(any("單筆異常高配息" in w for w in cov_raw["warnings"]))

        # 清洗後：2014-01-02 前股價除以 4、2013/2014 配息除以 4、2015-10-26 維持 0.50
        clean_b, clean_d, info = sanitize_yf_0050_split_glitch(bars_0050, divs_0050)
        self.assertTrue(info["applied"])
        self.assertEqual(info["price_split_date"], "2014-01-02")
        self.assertGreater(info["price_fixed_days"], 50)
        self.assertEqual(info["div_fixed_count"], 2)
        self.assertAlmostEqual(clean_b["2013-12-31"]["close"], 58.7 / 4.0, places=4)
        self.assertAlmostEqual(clean_b["2014-01-02"]["close"], 14.6375, places=4)
        self.assertAlmostEqual(clean_d["2013-10-24"], 0.3375, places=6)
        self.assertAlmostEqual(clean_d["2014-10-24"], 0.3875, places=6)
        self.assertAlmostEqual(clean_d["2015-10-26"], 0.50, places=6)

        # 冪等防呆：再執行一次絕不可重複縮放
        clean_b2, clean_d2, info2 = sanitize_yf_0050_split_glitch(clean_b, clean_d)
        self.assertFalse(info2["applied"])
        self.assertAlmostEqual(clean_b2["2013-12-31"]["close"], 58.7 / 4.0, places=4)
        self.assertAlmostEqual(clean_d2["2014-10-24"], 0.3875, places=6)

        # 清洗後健檢應完全乾淨（0 筆跳空、0 筆異常配息）
        cov_clean = check_data_coverage(
            trading_dates=dates,
            bars_by_code={"0050": clean_b, "QQQ": bars_qqq},
            dividends_by_code={"0050": clean_d},
            fx_bars=fx,
        )
        row_clean = next(r for r in cov_clean["rows"] if r["code"] == "0050")
        self.assertEqual(row_clean["anomaly_count"], 0)
        self.assertEqual(row_clean["div_anomaly_count"], 0)

    def test_10_twii_2008_crisis_reference_when_0050_starts_2009(self) -> None:
        # 驗證當 0050 自 2009 起算、^TWII 自 2008 起算時，報表附註會誠實呈現 ^TWII 2008 海嘯 MDD
        dates = _gen_weekdays("2008-01-02", "2009-06-30")
        bars_twii: Dict[str, Dict[str, float]] = {}
        bars_0050: Dict[str, Dict[str, float]] = {}
        bars_qqq: Dict[str, Dict[str, float]] = {}
        fx: Dict[str, float] = {}
        for d in dates:
            # 模擬 2008 大盤從 9000 腰斬至 4500（MDD -50%）
            if d < "2008-11-20":
                tw_px = 9000.0 if d < "2008-06-01" else 4500.0
            else:
                tw_px = 5000.0
            bars_twii[d] = {"open": tw_px, "high": tw_px, "low": tw_px, "close": tw_px, "volume": 100000.0}
            bars_qqq[d] = {"open": 40.0, "high": 40.0, "low": 40.0, "close": 40.0, "volume": 50000.0}
            fx[d] = 32.0
            if d >= "2009-01-02":
                bars_0050[d] = {"open": 10.0, "high": 10.0, "low": 10.0, "close": 10.0, "volume": 20000.0}

        report = run_phase5_long_cycle(
            trading_dates=dates,
            bars_by_code={"0050": bars_0050, "QQQ": bars_qqq, "^TWII": bars_twii},
            fx_bars=fx,
            include_spy_ref=False,
        )
        self.assertIsNotNone(report["twii_2008_reference"])
        self.assertAlmostEqual(report["twii_2008_reference"]["mdd_pct"], -50.0, places=1)
        self.assertIn("2008 金融海嘯大盤參考", report["markdown"])
        self.assertIn("-50.00%", report["markdown"])

    def test_11_fx_single_day_outlier_spike_filtered(self) -> None:
        # 模擬 Yahoo Finance TWD=X 單日異常暴跌針刺（30.0 -> 15.0 -> 30.0），驗證自動過濾防假回撤
        dates = _gen_weekdays("2011-09-01", "2011-12-30")
        bars_0050 = {d: {"open": 20.0, "high": 20.0, "low": 20.0, "close": 20.0, "volume": 10000.0} for d in dates}
        bars_qqq = {d: {"open": 60.0, "high": 60.0, "low": 60.0, "close": 60.0, "volume": 20000.0} for d in dates}
        fx = {d: 30.0 for d in dates}
        spike_day = dates[30]
        fx[spike_day] = 15.0  # 單日驟降 50% 髒報價

        report = run_phase5_long_cycle(
            trading_dates=dates,
            bars_by_code={"0050": bars_0050, "QQQ": bars_qqq},
            fx_bars=fx,
            include_spy_ref=False,
        )
        fx_row = next(r for r in report["coverage"]["rows"] if r["code"] == "USD/TWD")
        self.assertEqual(fx_row["anomaly_count"], 1)
        self.assertTrue(any("單日離群髒報價" in w for w in report["coverage"]["warnings"]))
        static_70_30 = next(r for r in report["results"] if r["key"] == "static_70_30_qqq_annual")
        # 若沒過濾會出現 -15% 假回撤；過濾後 MDD 應接近 0%
        self.assertGreater(static_70_30["metrics"]["mdd_pct"], -1.5)


if __name__ == "__main__":
    unittest.main()
