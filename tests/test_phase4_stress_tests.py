"""Meridian 子午線 · Phase 4 D-05 附加壓力測試與新參數驗證（純 Python 標準庫）。

執行指令：
    python -m unittest discover -s desktop_dev -p "verify_*.py" -v
"""

from __future__ import annotations

import datetime
import math
import os
import sys
import unittest
from typing import Any, Dict, List

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from research.phase4_lab import (  # noqa: E402
    run_phase4_five_way_pk,
    simulate_0050_120ma_phase4,
    simulate_fixed_60_40,
)
from research.phase4_stress_tests import (  # noqa: E402
    build_rolling_1y_report,
    calc_panic_correlation_matrices,
    calc_rolling_1y_stats,
    format_panic_correlation_markdown,
    format_rolling_1y_markdown,
    format_sensitivity_markdown,
    run_phase4_d05_appendix,
    run_slippage_exec_sensitivity,
)


def _gen_trading_dates(start_date: str, n_days: int) -> List[str]:
    d = datetime.date.fromisoformat(start_date)
    out: List[str] = []
    while len(out) < n_days:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += datetime.timedelta(days=1)
    return out


def _make_bars_from_closes(
    dates: List[str],
    closes: List[float],
    open_offset_pct: float = 0.0,
    volume: float = 5_000_000.0,
) -> Dict[str, Dict[str, float]]:
    out: Dict[str, Dict[str, float]] = {}
    for i, d in enumerate(dates):
        c = float(closes[i])
        base_o = float(closes[i - 1]) if i > 0 else c
        o = base_o * (1.0 + open_offset_pct / 100.0)
        hi = max(o, c) * 1.005
        lo = min(o, c) * 0.995
        out[d] = {
            "open": round(o, 2),
            "high": round(hi, 2),
            "low": round(lo, 2),
            "close": round(c, 2),
            "volume": volume,
        }
    return out


class TestPhase4D04FlagUpdates(unittest.TestCase):
    """驗證三方定調之 allow_trim_0050_rebalance 與 exec_price_mode 參數。"""

    def test_allow_trim_0050_rebalance_default_false_preserves_winner_shares(self) -> None:
        dates = _gen_trading_dates("2022-01-03", 190)
        # 0050 大漲使被動池佔比突破 70%（觸發月底 PASSIVE_TO_ACTIVE 檢視）
        closes = [100.0] * 120 + [100.0 + (i - 119) * 2.0 for i in range(120, 190)]
        bars_0050 = _make_bars_from_closes(dates, closes)
        thermo = {d: {"above_ma20_pct": 50.0, "hi": 70.0} for d in dates}

        res_no_trim = simulate_fixed_60_40(
            trading_dates=dates,
            signals_by_date={},
            bar_lookup={},
            bars_0050=bars_0050,
            dividends_by_tk={},
            thermo_by_date=thermo,
            ma_filter_mode="direct",
            allow_trim_0050_rebalance=False,
        )
        res_allow_trim = simulate_fixed_60_40(
            trading_dates=dates,
            signals_by_date={},
            bar_lookup={},
            bars_0050=bars_0050,
            dividends_by_tk={},
            thermo_by_date=thermo,
            ma_filter_mode="direct",
            allow_trim_0050_rebalance=True,
        )
        # 預設 False 絕不強賣 0050，所以不會出現大額減碼轉出
        no_trim_amt = sum(ev["amount"] for ev in res_no_trim["rebalance_events"] if ev["direction"] == "PASSIVE_TO_ACTIVE")
        allow_trim_amt = sum(ev["amount"] for ev in res_allow_trim["rebalance_events"] if ev["direction"] == "PASSIVE_TO_ACTIVE")
        self.assertLess(no_trim_amt, 1000.0)
        self.assertGreater(allow_trim_amt, 10000.0)

    def test_exec_price_mode_validation_and_open_vs_close_diff(self) -> None:
        dates = _gen_trading_dates("2022-01-03", 160)
        closes = [100.0] * 120 + [100.0 + (i - 119) * 0.5 for i in range(120, 160)]
        # 刻意讓開盤價比前收低 1%，使 T+1 開盤進場與 T+1 收盤進場產生明確價差
        bars_0050 = _make_bars_from_closes(dates, closes, open_offset_pct=-1.0)

        res_open = simulate_0050_120ma_phase4(dates, bars_0050, exec_price_mode="open")
        res_close = simulate_0050_120ma_phase4(dates, bars_0050, exec_price_mode="close")
        self.assertNotEqual(res_open["closed_trades"][0]["entry_price"], res_close["closed_trades"][0]["entry_price"])

        with self.assertRaises(ValueError):
            simulate_0050_120ma_phase4(dates, bars_0050, exec_price_mode="vwap")


class TestPhase4D05StressTests(unittest.TestCase):
    """驗證 D-05 三項附加壓力測試（滾動 1 年 / 滑價×執行價矩陣 / 恐慌日相關性）。"""

    def test_rolling_1y_stats_exact_metrics_and_short_curve(self) -> None:
        # 1) 不足 252 日應優雅回傳 n_windows=0
        short_eq = [{"date": f"2022-01-{i+1:02d}", "equity": 200000.0} for i in range(10)]
        st_short = calc_rolling_1y_stats(short_eq, window_days=252)
        self.assertEqual(st_short["n_windows"], 0)
        self.assertIsNone(st_short["p10_pct"])

        # 2) 構造 300 日曲線：前 150 日上漲、第 150~299 日走弱，測試 P10 / 中位數 / 正報酬機率 / 最差 1 年
        dates = _gen_trading_dates("2022-01-03", 300)
        eq_curve = []
        eq = 200000.0
        for i, d in enumerate(dates):
            eq *= 1.0012 if i < 150 else 0.9992
            eq_curve.append({"date": d, "equity": round(eq, 2)})

        st = calc_rolling_1y_stats(eq_curve, window_days=252)
        self.assertEqual(st["n_windows"], 300 - 252 + 1)
        self.assertIsNotNone(st["p10_pct"])
        self.assertIsNotNone(st["median_pct"])
        self.assertLessEqual(st["worst_ret_pct"], st["p10_pct"])
        self.assertLessEqual(st["p10_pct"], st["median_pct"])
        self.assertGreaterEqual(st["positive_prob_pct"], 0.0)
        self.assertLessEqual(st["positive_prob_pct"], 100.0)

        rows = build_rolling_1y_report([{"key": "demo", "name": "測試策略", "category": "測試", "equity_curve": eq_curve}])
        md = format_rolling_1y_markdown(rows)
        self.assertIn("D-05 附錄 1", md)
        self.assertIn("測試策略", md)

    def test_panic_correlation_daily_and_5d_rolling_with_0056_and_00631l_guard(self) -> None:
        dates = _gen_trading_dates("2022-01-03", 220)
        p0, p1, p2, p3, p56 = 100.0, 60.0, 50.0, 40.0, 30.0
        c0, c1, c2, c3, c56 = [], [], [], [], []
        for i in range(220):
            # 每 12 天製造一次連續兩日恐慌大跌，讓單日跌 >1.5% 與 5 日累計跌 >3% 皆有足夠樣本
            if i % 12 in (5, 6):
                r0 = -0.024
                r1 = -0.022
                r2 = -0.018
                r3 = -0.005  # 00713 抗跌低相關
                r56 = -0.014
            else:
                r0 = 0.004
                r1 = 0.0035
                r2 = 0.0045
                r3 = 0.002
                r56 = 0.0025
            p0 *= (1.0 + r0)
            p1 *= (1.0 + r1)
            p2 *= (1.0 + r2)
            p3 *= (1.0 + r3)
            p56 *= (1.0 + r56)
            c0.append(round(p0, 2))
            c1.append(round(p1, 2))
            c2.append(round(p2, 2))
            c3.append(round(p3, 2))
            c56.append(round(p56, 2))

        etf_bars = {
            "0050": _make_bars_from_closes(dates, c0),
            "0051": _make_bars_from_closes(dates, c1),
            "00662": _make_bars_from_closes(dates, c2),
            "00713": _make_bars_from_closes(dates, c3),
            "0056": _make_bars_from_closes(dates, c56),
        }
        res = calc_panic_correlation_matrices(dates, etf_bars)
        self.assertEqual(res["codes"], ["0050", "0051", "00662", "00713", "0056"])
        self.assertGreater(res["daily_panic"]["n_days"], 10)
        self.assertGreater(res["rolling_5d_panic"]["n_days"], 10)
        self.assertAlmostEqual(res["daily_panic"]["matrix"]["0050"]["0050"], 1.0, places=3)

        md = format_panic_correlation_markdown(res)
        self.assertIn("D-05 附錄 3", md)
        self.assertIn("5 日滾動週頻恐慌", md)
        self.assertIn("0056", md)

        # 紅線檢查：傳入 00631L 必須拋出 ValueError
        etf_bars["00631L"] = _make_bars_from_closes(dates, c0)
        with self.assertRaises(ValueError):
            calc_panic_correlation_matrices(dates, etf_bars, codes=("0050", "00631L"))

    def test_slippage_sensitivity_monotonicity_and_full_d05_appendix(self) -> None:
        # 構造 380 個交易日（超過 252 日供滾動 1 年測試），含多次趨勢切換與恐慌回檔
        dates = _gen_trading_dates("2022-01-03", 380)
        p0, p1, p2, p3 = 120.0, 60.0, 50.0, 42.0
        c0, c1, c2, c3 = [], [], [], []
        for i in range(380):
            if i % 40 in (10, 11, 12):
                p0 *= 0.978
                p1 *= 0.976
                p2 *= 0.980
                p3 *= 0.992
            elif i < 160:
                p0 *= 1.0018
                p1 *= 1.0012
                p2 *= 1.0022
                p3 *= 1.0008
            elif i < 230:
                p0 *= 0.9975
                p1 *= 0.9978
                p2 *= 0.9968
                p3 *= 0.9995
            else:
                p0 *= 1.0020
                p1 *= 1.0024
                p2 *= 1.0015
                p3 *= 1.0010
            c0.append(round(p0, 2))
            c1.append(round(p1, 2))
            c2.append(round(p2, 2))
            c3.append(round(p3, 2))

        etf_bars = {
            "0050": _make_bars_from_closes(dates, c0),
            "0051": _make_bars_from_closes(dates, c1),
            "00662": _make_bars_from_closes(dates, c2),
            "00713": _make_bars_from_closes(dates, c3),
        }
        thermo = {d: {"above_ma20_pct": 65.0, "hi": 85.0} for d in dates}

        pk = run_phase4_five_way_pk(
            trading_dates=dates,
            signals_by_date={},
            bar_lookup={},
            etf_bars_by_code=etf_bars,
            dividends_by_tk={},
            thermo_by_date=thermo,
        )
        appendix = run_phase4_d05_appendix(
            pk_results=pk["results"],
            trading_dates=dates,
            signals_by_date={},
            bar_lookup={},
            etf_bars_by_code=etf_bars,
            dividends_by_tk={},
            thermo_by_date=thermo,
        )

        # 驗證 5 條代表策略 × 6 格敏感度矩陣
        self.assertEqual(len(appendix["sensitivity"]), 5)
        for row in appendix["sensitivity"]:
            self.assertEqual(len(row["cells"]), 6)
            # 檢查同執行價下，高滑價 (0.5%) 之 CAGR 不得高於低滑價 (0.1%)
            open_cells = {c["slippage_pct"]: c for c in row["cells"] if c["exec_price_mode"] == "open"}
            self.assertLessEqual(open_cells[0.5]["cagr_pct"], open_cells[0.1]["cagr_pct"] + 0.05)

        md = appendix["markdown"]
        self.assertIn("D-05 附錄 1", md)
        self.assertIn("D-05 附錄 2", md)
        self.assertIn("D-05 附錄 3", md)


if __name__ == "__main__":
    unittest.main()
