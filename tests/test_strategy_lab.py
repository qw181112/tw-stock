"""Meridian 子午線 · 階段三研究實驗室（strategy_lab.py）離線單元測試。

驗證重點：
1. 防 Overfitting 粗顆粒參數硬紅線（非法參數必拋 ValueError）。
2. 方案 3（0050 趨勢濾網 60MA / 120MA）於空頭段避險降 MDD。
3. 方案 2（策略 C 動能輪動）強制動能崩盤防線：大盤破 60MA 清倉避險、單檔硬停損、
   以及 T+1 暴漲 > +5% 不追高／處置股排除。
4. 方案 1（改良 B 的 buf2 / 2day 防洗盤，改良 A 的 15 日時間停損與偏多 12% 減半）。
5. 同台並列總表與三段子期間無崩潰檢核格式。
"""

import datetime
import os
import sys
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from research.strategy_lab import (
    _ImprovedPosition,
    build_comparison_table,
    evaluate_subperiod_stability,
    format_comparison_markdown,
    simulate_0050_buy_and_hold,
    simulate_0050_trend_filter,
    simulate_ab_improved,
    simulate_momentum_rotation,
)


def _gen_dates(start_str: str, n_days: int):
    cur = datetime.date.fromisoformat(start_str)
    out = []
    while len(out) < n_days:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += datetime.timedelta(days=1)
    return out


class TestStrategyLab(unittest.TestCase):
    def test_anti_overfitting_guardrails_reject_arbitrary_params(self):
        dates = _gen_dates("2024-01-02", 80)
        bars_0050 = {d: {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 100000} for d in dates}
        with self.assertRaises(ValueError):
            simulate_0050_trend_filter(dates, bars_0050, ma_period=73)
        with self.assertRaises(ValueError):
            simulate_momentum_rotation(dates, {}, bars_0050, {}, {}, rebalance_days=14)
        with self.assertRaises(ValueError):
            simulate_ab_improved(dates, {}, {}, {}, {}, mode="B", b_stop_mode="buf3")

    def test_plan3_0050_trend_filter_reduces_mdd_in_downtrend(self):
        # 200 天：前 110 天緩漲至 155，後 90 天一路跌至 90
        dates = _gen_dates("2023-01-03", 200)
        bars_0050 = {}
        px = 100.0
        for i, d in enumerate(dates):
            px = px + 0.5 if i < 110 else max(70.0, px - 0.8)
            bars_0050[d] = {"open": px, "high": px * 1.01, "low": px * 0.99, "close": px, "volume": 500000}

        bh = simulate_0050_buy_and_hold(dates, bars_0050)
        tf60 = simulate_0050_trend_filter(dates, bars_0050, ma_period=60)

        self.assertGreater(tf60["metrics"]["mdd_pct"], bh["metrics"]["mdd_pct"])
        self.assertGreater(tf60["metrics"]["total_ret_pct"], bh["metrics"]["total_ret_pct"])
        self.assertIn("calmar_ratio", tf60["metrics"])

    def test_plan2_strategy_c_crash_guard_and_chase_limit(self):
        # 140 天：前 90 天多頭，第 95 天起大盤急跌破 60MA，驗證策略 C 不死等調倉日即清倉避險
        dates = _gen_dates("2024-01-02", 140)
        bars_0050 = {}
        bars_strong = {}
        bars_spike = {}
        thermo = {}

        p0, ps, pk = 100.0, 50.0, 40.0
        for i, d in enumerate(dates):
            if i < 90:
                p0 *= 1.003
                ps *= 1.006
                pk *= 1.007
                thermo[d] = {"above20Ratio": 70.0, "hi": 85}
            else:
                p0 *= 0.985  # 大盤急殺破 60MA
                ps *= 0.980
                pk *= 0.980
                thermo[d] = {"above20Ratio": 15.0, "hi": 30}

            bars_0050[d] = {"open": p0, "high": p0 * 1.01, "low": p0 * 0.99, "close": p0, "volume": 1000000}
            bars_strong[d] = {"open": ps, "high": ps * 1.01, "low": ps * 0.99, "close": ps, "volume": 300000}
            # 模擬某檔在第 81 天（調倉隔日）開盤跳空暴漲 +7%，驗證 >+5% 不追高
            open_k = pk * 1.07 if i == 81 else pk
            bars_spike[d] = {"open": open_k, "high": open_k * 1.01, "low": pk * 0.99, "close": pk, "volume": 300000}

        bar_lookup = {"2330.TW": bars_strong, "2454.TW": bars_spike}
        res = simulate_momentum_rotation(
            dates, bar_lookup, bars_0050, {}, thermo, rebalance_days=20
        )
        # 應有進場並於大盤破 60MA / 偏空時觸發動能崩盤防線清倉
        crash_exits = [t for t in res["closed_trades"] if "動能崩盤防線" in t["reason"]]
        self.assertGreaterEqual(len(crash_exits), 1)
        # 最後一日在空頭段，持股應已清空
        self.assertEqual(res["equity_curve"][-1]["open_positions"], 0)
        # 驗證跳空 +7% 的第 81 天未買進 2454.TW
        bought_spike_on_81 = [
            t for t in res["closed_trades"] if t["code"] == "2454" and t["entry_date"] == dates[81]
        ]
        self.assertEqual(len(bought_spike_on_81), 0)

    def test_plan1_improved_position_b_buf2_and_2day(self):
        # 測試 buf2：MA10=100，收 98.5（破 10MA 但未逾 2%）不出場；收 97.5（破逾 2%）全出
        pos_buf = _ImprovedPosition(
            code="2330", name="台積電", strategy="B", entry_date="2025-01-02",
            entry_price=100.0, shares=100, stop_loss=94.0, breakout_stop=95.0,
            b_stop_mode="buf2",
        )
        act1, _ = pos_buf.evaluate_close_v3(curr_price=98.5, ma10=100.0)
        self.assertIsNone(act1)
        act2, reason2 = pos_buf.evaluate_close_v3(curr_price=97.5, ma10=100.0)
        self.assertEqual(act2, "FULL")
        self.assertIn("-2%緩衝", reason2)

        # 測試 2day：第 1 日收 99（破 10MA）續抱；第 2 日再收 98.5（連 2 日破 10MA）全出
        pos_2d = _ImprovedPosition(
            code="2330", name="台積電", strategy="B", entry_date="2025-01-02",
            entry_price=100.0, shares=100, stop_loss=94.0, breakout_stop=95.0,
            b_stop_mode="2day",
        )
        act_d1, _ = pos_2d.evaluate_close_v3(curr_price=99.0, ma10=100.0)
        self.assertIsNone(act_d1)
        act_d2, reason_d2 = pos_2d.evaluate_close_v3(curr_price=98.5, ma10=100.0)
        self.assertEqual(act_d2, "FULL")
        self.assertIn("連2日", reason_d2)

    def test_plan1_improved_position_a_time_stop_and_bull_relax(self):
        # 測試策略 A 滿 15 日殭屍股破 20MA 時間停損
        pos_a = _ImprovedPosition(
            code="2317", name="鴻海", strategy="A", entry_date="2025-01-02",
            entry_price=100.0, shares=100, stop_loss=92.0,
        )
        pos_a.holding_days = 14
        act, reason = pos_a.evaluate_close_v3(curr_price=99.0, ma20=101.0, above20_ratio=50.0)
        self.assertEqual(act, "FULL")
        self.assertIn("時間停損", reason)

        # 測試策略 A 偏多市 (>=60%) 放寬減半門檻至 +12%：+9% 不減半，+12.5% 才減半
        pos_bull = _ImprovedPosition(
            code="2317", name="鴻海", strategy="A", entry_date="2025-01-02",
            entry_price=100.0, shares=100, stop_loss=92.0, target_sell=108.0,
        )
        act9, _ = pos_bull.evaluate_close_v3(curr_price=109.0, ma10=100.0, above20_ratio=68.0)
        self.assertIsNone(act9)
        act12, reason12 = pos_bull.evaluate_close_v3(curr_price=112.5, ma10=100.0, above20_ratio=68.0)
        self.assertEqual(act12, "HALF")
        self.assertIn("+12%", reason12)

    def test_plan1_simulate_ab_improved_regime_end_to_end(self):
        dates = _gen_dates("2025-01-02", 25)
        bar_lookup = {"2330.TW": {}}
        signals_by_date = {}
        thermo = {}
        px = 100.0
        for i, d in enumerate(dates):
            px = px + 1.0 if i < 12 else px - 1.5
            bar_lookup["2330.TW"][d] = {
                "open": px, "high": px * 1.01, "low": px * 0.99, "close": px, "volume": 200000
            }
            thermo[d] = {"above20Ratio": 70.0, "hi": 85}
            signals_by_date[d] = [{
                "yf_ticker": "2330.TW",
                "code": "2330",
                "name": "台積電",
                "price": px,
                "score": 85,
                "action": "BUY",
                "volSignal": "",
                "isBreakout": i == 2,
                "breakoutTier": "MAIN" if i == 2 else "",
                "breakoutReasons": "",
                "momentumScore": 88,
                "stopLoss": round(px * 0.94, 1),
                "breakoutStop": round(px * 0.95, 1),
                "targetSell": round(px * 1.12, 1),
                "ma5": px,
                "ma10": 108.0 if i >= 10 else px * 0.98,
                "ma20": px * 0.97,
                "isEtf": False,
                "isLevInv": False,
            }]
        res = simulate_ab_improved(
            dates, signals_by_date, bar_lookup, {}, thermo,
            mode="REGIME", b_stop_mode="buf2",
        )
        self.assertEqual(len(res["equity_curve"]), len(dates))
        self.assertGreaterEqual(len(res["closed_trades"]), 1)

        # 驗證真實 Colab 格式：THERMO_BY_DATE 使用 above_ma20_pct 且訊號不含 action 欄位時，改良 A 能正常進場
        thermo_colab = {d: {"above_ma20_pct": 45.0, "hi": 70} for d in dates}
        sigs_no_action = {
            d: [{k: v for k, v in s.items() if k != "action"} for s in sigs]
            for d, sigs in signals_by_date.items()
        }
        res_a = simulate_ab_improved(
            dates, sigs_no_action, bar_lookup, {}, thermo_colab,
            mode="A", b_stop_mode="buf2",
        )
        self.assertGreaterEqual(len(res_a["closed_trades"]), 1)
        res_reg = simulate_ab_improved(
            dates, sigs_no_action, bar_lookup, {}, thermo_colab,
            mode="REGIME", b_stop_mode="buf2",
        )
        self.assertGreaterEqual(len(res_reg["closed_trades"]), 1)

    def test_comparison_table_and_subperiod_stability(self):
        stab_ok = evaluate_subperiod_stability([
            {"period": "2022-2023", "strategy_ret_pct": 8.0, "mdd_pct": -12.0},
            {"period": "2024-2025", "strategy_ret_pct": 18.0, "mdd_pct": -10.5},
            {"period": "近1年", "strategy_ret_pct": 5.0, "mdd_pct": -9.0},
        ])
        self.assertTrue(stab_ok["passed"])

        stab_fail = evaluate_subperiod_stability([
            {"period": "2022-2023", "strategy_ret_pct": -28.0, "mdd_pct": -31.0},
            {"period": "2024-2025", "strategy_ret_pct": 60.0, "mdd_pct": -8.0},
        ])
        self.assertFalse(stab_fail["passed"])

        mock_results = [
            {
                "key": "0050_trend_60ma",
                "name": "方案3｜0050趨勢(60MA)",
                "category": "方案3基準",
                "metrics": {
                    "total_ret_pct": 45.0, "cagr_pct": 10.0, "mdd_pct": -10.0, "calmar_ratio": 1.0,
                    "win_rate_pct": 60.0, "profit_loss_ratio": 2.0, "avg_r_multiple": 0.0,
                    "annualized_trades": 4.0, "cost_pct_of_capital": 1.5, "avg_exposure_pct": 70.0,
                    "yearly_breakdown": [{"period": "2022-2023", "strategy_ret_pct": 5.0, "mdd_pct": -10.0}],
                },
            },
            {
                "key": "strategy_c_20d",
                "name": "方案2｜策略C動能(月調倉20D)",
                "category": "方案2策略C",
                "metrics": {
                    "total_ret_pct": 70.0, "cagr_pct": 14.0, "mdd_pct": -11.0, "calmar_ratio": 1.27,
                    "win_rate_pct": 55.0, "profit_loss_ratio": 2.2, "avg_r_multiple": 0.35,
                    "annualized_trades": 16.0, "cost_pct_of_capital": 4.2, "avg_exposure_pct": 68.0,
                    "yearly_breakdown": [{"period": "2022-2023", "strategy_ret_pct": 8.0, "mdd_pct": -11.0}],
                },
            },
        ]
        tbl = build_comparison_table(mock_results, benchmark_key="0050_trend_60ma")
        self.assertEqual(len(tbl), 2)
        self.assertTrue(tbl[1]["beats_trend_bench"])
        md = format_comparison_markdown(tbl)
        self.assertIn("方案2｜策略C動能(月調倉20D)", md)
        self.assertIn("PASS", md)


if __name__ == "__main__":
    unittest.main()
