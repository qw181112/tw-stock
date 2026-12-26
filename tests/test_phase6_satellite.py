"""Meridian 子午線 · 衛星 v2（動態母池＋月營收降換手引擎）離線驗證測試。

純 Python 標準庫、零網路依賴，驗證以下 6 項核心不變量：
1. 動態母池無前視、已下市股納入／移出、ETF/00631L 排除與 summarize_universe_turnover。
2. 下市強制清算（含 haircut_pct=0.2 折價）入現金與 delisted_exits 紀錄。
3. 零前視截斷一致性測試（Truncation Test）：母池、rebalance_log、equity_curve 前段 100% 一致。
4. 降換手緩衝帶驗證：排名震盪下 hold_rank_buffer=15 之 trade_count 與 total_cost_twd 嚴格低於 5。
5. 大盤風險開關（regime_ma_period=60）於空頭段暫停開新倉。
6. simulate_core_satellite_blend（80/20 年度再平衡）與 format_satellite_v2_markdown 報表輸出。

執行方式：
    python -m unittest discover -s desktop_dev -p "verify_*.py" -v
"""

from __future__ import annotations

import datetime
import os
import sys
import unittest
from typing import Any, Dict, List, Tuple

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from research.phase6_satellite_universe import (  # noqa: E402
    build_pit_universe_by_date,
    calc_delisting_settlement_price,
    detect_delisting_dates,
    summarize_universe_turnover,
)
from research.phase6_satellite_engine import (  # noqa: E402
    format_price_anomalies_markdown,
    format_satellite_v2_markdown,
    scan_price_anomalies,
    simulate_core_satellite_blend,
    simulate_random_monkey_benchmark,
    simulate_revenue_satellite_v2,
)


def _gen_weekdays(start: str, end: str) -> List[str]:
    """產生指定區間內之工作日（模擬台股交易日）。"""
    d0 = datetime.date.fromisoformat(start)
    d1 = datetime.date.fromisoformat(end)
    out: List[str] = []
    cur = d0
    while cur <= d1:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += datetime.timedelta(days=1)
    return out


def _make_bar(price: float, volume: float) -> Dict[str, float]:
    return {
        "open": float(price),
        "high": float(price) * 1.01,
        "low": float(price) * 0.99,
        "close": float(price),
        "volume": float(volume),
    }


def _gen_monthly_revenues(
    start_year: int,
    end_year: int,
    base_rev: float,
    yoy_fn=None,
) -> List[Dict[str, Any]]:
    """產生連續月份之合成營收資料。

    yoy_fn(year, month) 回傳目標 YoY 百分比（例如 30.0 代表年增 30%）；
    前一年當作基準期固定為 base_rev。
    """
    rows: List[Dict[str, Any]] = []
    rev_map: Dict[Tuple[int, int], float] = {}
    for y in range(start_year, end_year + 1):
        for m in range(1, 13):
            prev = rev_map.get((y - 1, m), base_rev)
            if y == start_year or yoy_fn is None:
                rev = float(base_rev)
            else:
                yoy_pct = float(yoy_fn(y, m))
                rev = max(1.0, prev * (1.0 + yoy_pct / 100.0))
            rev_map[(y, m)] = rev
            rows.append(
                {
                    "year": y,
                    "month": m,
                    "revenue": rev,
                    "date": f"{y:04d}-{m:02d}-01",
                }
            )
    return rows


class TestSatelliteV2(unittest.TestCase):
    def test_01_pit_universe_no_lookahead_and_turnover_summary(self) -> None:
        """驗證動態母池無前視、已下市股納入／移出、ETF 排除與 summarize_universe_turnover。"""
        dates = _gen_weekdays("2022-01-03", "2022-06-30")
        mid_idx = len(dates) // 2

        bars: Dict[str, Dict[str, Dict[str, float]]] = {
            # 常青高流動性股（全程成交值 2 億）
            "2330": {d: _make_bar(500.0, 400_000.0) for d in dates},
            # 已下市股：前半段成交值 3 億（應入池），後半段無報價（應移出）
            "9999": {d: _make_bar(50.0, 6_000_000.0) for d in dates[:mid_idx]},
            # 低流動性股：成交值僅 5,000 萬（應未達標）
            "1234": {d: _make_bar(50.0, 1_000_000.0) for d in dates},
            # 後半段才爆量的股票：前半段 5,000 萬、後半段 4 億（檢驗無前視）
            "2454": {
                d: _make_bar(100.0, 500_000.0 if i < mid_idx else 4_000_000.0)
                for i, d in enumerate(dates)
            },
            # 禁買與 ETF 代碼（應自動排除）
            "0050": {d: _make_bar(130.0, 5_000_000.0) for d in dates},
            "00631L": {d: _make_bar(100.0, 5_000_000.0) for d in dates},
            # 手動排除代碼
            "2881": {d: _make_bar(60.0, 4_000_000.0) for d in dates},
        }

        pit = build_pit_universe_by_date(
            bars_by_code=bars,
            top_n=10,
            liquidity_window=20,
            min_avg_turnover=100_000_000.0,
            excluded_codes=["2881"],
        )

        # 前半段 9999 在池內、2454 尚未爆量不應在池內
        check_early = dates[mid_idx - 1]
        self.assertIn("2330", pit[check_early])
        self.assertIn("9999", pit[check_early])
        self.assertNotIn("2454", pit[check_early])
        self.assertNotIn("1234", pit[check_early])
        self.assertNotIn("0050", pit[check_early])
        self.assertNotIn("00631L", pit[check_early])
        self.assertNotIn("2881", pit[check_early])

        # 期末 9999 已無報價移出池外、2454 已達標入池
        final_date = dates[-1]
        self.assertIn("2330", pit[final_date])
        self.assertIn("2454", pit[final_date])
        self.assertNotIn("9999", pit[final_date])

        summary = summarize_universe_turnover(pit)
        self.assertEqual(summary["total_dates"], len(dates))
        self.assertEqual(summary["unique_codes_count"], 3)  # 2330, 9999, 2454
        self.assertEqual(summary["final_pool_size"], 2)  # 2330, 2454
        self.assertEqual(summary["non_survivor_codes_count"], 1)  # 9999
        self.assertGreater(summary["avg_pool_size"], 0.0)

    def test_02_delisting_forced_liquidation_with_haircut(self) -> None:
        """驗證下市偵測、haircut=0.2 折價公式與回測強制清算入現金及 delisted_exits。"""
        # 公式單元驗證
        self.assertAlmostEqual(calc_delisting_settlement_price(100.0, 0.0), 100.0, places=6)
        self.assertAlmostEqual(calc_delisting_settlement_price(100.0, 0.2), 80.0, places=6)
        self.assertAlmostEqual(calc_delisting_settlement_price(100.0, 1.5), 0.0, places=6)
        self.assertAlmostEqual(calc_delisting_settlement_price(100.0, -0.5), 100.0, places=6)

        dates = _gen_weekdays("2022-01-03", "2022-12-30")
        # 9999 在約 8 月中旬下市（距離期末超過 20 個交易日）
        delist_idx = 160
        last_valid_date = dates[delist_idx - 1]

        bars = {
            # 9999：穩步上漲至 100 元，於 delist_idx 之後停止報價
            "9999": {
                d: _make_bar(100.0, 3_000_000.0)
                for d in dates[:delist_idx]
            },
        }
        delisted = detect_delisting_dates(bars, dates, gap_days=20)
        self.assertEqual(delisted, {"9999": last_valid_date})

        revs = {
            "9999": _gen_monthly_revenues(
                2021, 2022, base_rev=1_000_000.0, yoy_fn=lambda y, m: 40.0
            )
        }
        res_no_cut = simulate_revenue_satellite_v2(
            bars_by_code=bars,
            raw_revenues_by_code=revs,
            market_dates=dates,
            top_k=1,
            hold_rank_buffer=5,
            buy_min_yoy=20.0,
            hold_min_yoy=0.0,
            ma_period=60,
            delisting_haircut=0.0,
            initial_capital=200_000.0,
        )
        res_haircut = simulate_revenue_satellite_v2(
            bars_by_code=bars,
            raw_revenues_by_code=revs,
            market_dates=dates,
            top_k=1,
            hold_rank_buffer=5,
            buy_min_yoy=20.0,
            hold_min_yoy=0.0,
            ma_period=60,
            delisting_haircut=0.2,
            initial_capital=200_000.0,
        )

        # 兩組皆須觸發 9999 強制下市清算紀錄
        self.assertEqual(len(res_no_cut["delisted_exits"]), 1)
        self.assertEqual(len(res_haircut["delisted_exits"]), 1)
        exit_rec = res_haircut["delisted_exits"][0]
        self.assertEqual(exit_rec["code"], "9999")
        self.assertEqual(exit_rec["date"], last_valid_date)

        # 含 20% 折價之期末現金淨值必須嚴格低於無折價版本
        final_no_cut = res_no_cut["equity_curve"][-1][1]
        final_haircut = res_haircut["equity_curve"][-1][1]
        self.assertLess(final_haircut, final_no_cut)
        self.assertLess(final_haircut, 200_000.0)

        # 清算完成後淨值應維持平盤（純現金，無其他持股）
        eq_after = [v for d, v in res_haircut["equity_curve"] if d > last_valid_date]
        self.assertTrue(len(eq_after) > 0)
        for v in eq_after:
            self.assertAlmostEqual(v, final_haircut, places=4)

    def test_03_truncation_zero_lookahead_consistency(self) -> None:
        """零前視截斷一致性測試：截斷資料至中段日期，前段母池、rebalance_log 與 equity_curve 100% 一致。"""
        dates = _gen_weekdays("2022-01-03", "2023-06-30")
        cut_date = "2022-11-30"
        trunc_dates = [d for d in dates if d <= cut_date]

        codes = ["2330", "2317", "2454", "2308", "2882"]
        bars_full: Dict[str, Dict[str, Dict[str, float]]] = {}
        revs_full: Dict[str, List[Dict[str, Any]]] = {}

        for idx, code in enumerate(codes):
            # 價格溫和走升並帶小幅波動，成交值均達標 2 億以上
            bars_full[code] = {
                d: _make_bar(100.0 + idx * 10.0 + i * 0.15 + ((i + idx) % 5) * 0.3, 3_000_000.0)
                for i, d in enumerate(dates)
            }
            # 交錯月營收 YoY，促使不同月份發生換股
            revs_full[code] = _gen_monthly_revenues(
                2021,
                2023,
                base_rev=1_000_000.0,
                yoy_fn=lambda y, m, c_idx=idx: 25.0 + ((m + c_idx) % 5) * 8.0,
            )

        # 建立截斷版資料（僅保留 <= cut_date 之報價，月營收也只保留 avail <= cut_date 相關月份）
        bars_trunc = {
            c: {d: b for d, b in cmap.items() if d <= cut_date}
            for c, cmap in bars_full.items()
        }
        revs_trunc = {
            c: [
                r for r in rlist
                if (r["year"], r["month"]) <= (2022, 11)
            ]
            for c, rlist in revs_full.items()
        }

        pit_full = build_pit_universe_by_date(bars_full, top_n=10, liquidity_window=20, min_avg_turnover=100_000_000.0)
        pit_trunc = build_pit_universe_by_date(bars_trunc, top_n=10, liquidity_window=20, min_avg_turnover=100_000_000.0)

        for d in trunc_dates:
            self.assertEqual(pit_full[d], pit_trunc[d], f"母池於 {d} 發生前視差異")

        res_full = simulate_revenue_satellite_v2(
            bars_by_code=bars_full,
            raw_revenues_by_code=revs_full,
            market_dates=dates,
            pit_universe_by_date=pit_full,
            top_k=2,
            hold_rank_buffer=4,
            buy_min_yoy=20.0,
            hold_min_yoy=0.0,
            ma_period=60,
            initial_capital=200_000.0,
        )
        res_trunc = simulate_revenue_satellite_v2(
            bars_by_code=bars_trunc,
            raw_revenues_by_code=revs_trunc,
            market_dates=trunc_dates,
            pit_universe_by_date=pit_trunc,
            top_k=2,
            hold_rank_buffer=4,
            buy_min_yoy=20.0,
            hold_min_yoy=0.0,
            ma_period=60,
            initial_capital=200_000.0,
        )

        # 前段每日權益曲線 100% 一致
        eq_full_prefix = [(d, v) for d, v in res_full["equity_curve"] if d <= cut_date]
        self.assertEqual(len(eq_full_prefix), len(res_trunc["equity_curve"]))
        for (d1, v1), (d2, v2) in zip(eq_full_prefix, res_trunc["equity_curve"]):
            self.assertEqual(d1, d2)
            self.assertAlmostEqual(v1, v2, places=6, msg=f"淨值於 {d1} 發生前視差異")

        # 前段 rebalance_log 100% 一致
        log_full_prefix = [
            entry for entry in res_full["rebalance_log"]
            if (entry.get("exec_date") or entry.get("signal_date") or "") <= cut_date
        ]
        log_trunc_prefix = [
            entry for entry in res_trunc["rebalance_log"]
            if (entry.get("exec_date") or entry.get("signal_date") or "") <= cut_date
        ]
        self.assertEqual(log_full_prefix, log_trunc_prefix)

    def test_04_hysteresis_buffer_reduces_turnover_and_cost(self) -> None:
        """驗證在排名震盪數據下，hold_rank_buffer=15 之交易次數與成本嚴格低於 hold_rank_buffer=5。"""
        dates = _gen_weekdays("2022-01-03", "2023-12-29")
        codes = [f"30{i:02d}" for i in range(1, 17)]  # 16 檔股票
        bars: Dict[str, Dict[str, Dict[str, float]]] = {}
        revs: Dict[str, List[Dict[str, Any]]] = {}

        for idx, code in enumerate(codes):
            # 全數價格穩定站上 60MA，流動性皆充沛
            bars[code] = {
                d: _make_bar(100.0 + i * 0.08, 3_000_000.0)
                for i, d in enumerate(dates)
            }

            # 奇偶月輪流震盪：讓原本前 5 名的股票掉到第 6~10 名（仍在 buffer=15 內，但在 buffer=5 外）
            def _make_yoy(y: int, m: int, c_idx: int = idx) -> float:
                if c_idx < 10:
                    # 偶數月 idx 0..4 較高；奇數月 idx 5..9 較高
                    if m % 2 == 0:
                        return 45.0 - c_idx * 0.5 if c_idx < 5 else 38.0 - (c_idx - 5) * 0.5
                    else:
                        return 38.0 - c_idx * 0.5 if c_idx < 5 else 45.0 - (c_idx - 5) * 0.5
                return 21.0 + (c_idx % 3)

            revs[code] = _gen_monthly_revenues(2021, 2023, base_rev=1_000_000.0, yoy_fn=_make_yoy)

        res_buf5 = simulate_revenue_satellite_v2(
            bars_by_code=bars,
            raw_revenues_by_code=revs,
            market_dates=dates,
            top_k=5,
            hold_rank_buffer=5,
            buy_min_yoy=20.0,
            hold_min_yoy=0.0,
            ma_period=60,
            initial_capital=200_000.0,
        )
        res_buf15 = simulate_revenue_satellite_v2(
            bars_by_code=bars,
            raw_revenues_by_code=revs,
            market_dates=dates,
            top_k=5,
            hold_rank_buffer=15,
            buy_min_yoy=20.0,
            hold_min_yoy=0.0,
            ma_period=60,
            initial_capital=200_000.0,
        )

        self.assertLess(
            res_buf15["metrics"]["trade_count"],
            res_buf5["metrics"]["trade_count"],
        )
        self.assertLess(
            res_buf15["metrics"]["total_cost_twd"],
            res_buf5["metrics"]["total_cost_twd"],
        )

    def test_05_regime_filter_pauses_new_entries_in_bear_market(self) -> None:
        """驗證大盤風險開關（regime_ma_period=60）於 0050 低於 60MA 空頭段暫停開新倉。"""
        dates = _gen_weekdays("2022-01-03", "2022-12-30")
        # 0050 全程單邊下跌，必定長期位於 60MA 下方
        bench_0050 = {
            d: _make_bar(max(50.0, 150.0 - i * 0.35), 10_000_000.0)
            for i, d in enumerate(dates)
        }
        # 個股逆勢上漲且 YoY 高達 50%（若無大盤風控一定會買進）
        bars = {
            "2330": {d: _make_bar(500.0 + i * 0.5, 5_000_000.0) for i, d in enumerate(dates)},
            "2454": {d: _make_bar(700.0 + i * 0.6, 5_000_000.0) for i, d in enumerate(dates)},
        }
        revs = {
            c: _gen_monthly_revenues(2021, 2022, base_rev=1_000_000.0, yoy_fn=lambda y, m: 50.0)
            for c in bars
        }

        res_no_regime = simulate_revenue_satellite_v2(
            bars_by_code=bars,
            raw_revenues_by_code=revs,
            market_dates=dates,
            bench_0050_bars=bench_0050,
            top_k=2,
            hold_rank_buffer=5,
            buy_min_yoy=20.0,
            ma_period=60,
            regime_ma_period=None,
            initial_capital=200_000.0,
        )
        res_with_regime = simulate_revenue_satellite_v2(
            bars_by_code=bars,
            raw_revenues_by_code=revs,
            market_dates=dates,
            bench_0050_bars=bench_0050,
            top_k=2,
            hold_rank_buffer=5,
            buy_min_yoy=20.0,
            ma_period=60,
            regime_ma_period=60,
            initial_capital=200_000.0,
        )

        # 無風控組會開倉買進；有風控組因 0050 全程在 60MA 下方應維持空倉現金
        self.assertGreater(res_no_regime["metrics"]["trade_count"], 0)
        self.assertEqual(res_with_regime["metrics"]["trade_count"], 0)
        for _, v in res_with_regime["equity_curve"]:
            self.assertAlmostEqual(v, 200_000.0, places=6)

    def test_06_core_satellite_blend_and_markdown_report(self) -> None:
        """驗證 simulate_core_satellite_blend（80/20 年度再平衡）與 format_satellite_v2_markdown。"""
        dates = _gen_weekdays("2022-01-03", "2024-12-31")
        core_eq = [(d, 200_000.0 * (1.0 + i * 0.0003)) for i, d in enumerate(dates)]
        sat_eq = [(d, 200_000.0 * (1.0 + i * 0.0008)) for i, d in enumerate(dates)]

        blend = simulate_core_satellite_blend(
            core_equity_curve=core_eq,
            satellite_equity_curve=sat_eq,
            core_weight=0.80,
            sat_weight=0.20,
            rebalance_freq="annual",
            initial_capital=200_000.0,
        )
        self.assertIn("equity_curve", blend)
        self.assertIn("metrics", blend)
        self.assertEqual(len(blend["equity_curve"]), len(dates))
        self.assertAlmostEqual(blend["equity_curve"][0][1], 200_000.0, places=4)
        # 組合最終淨值應介於純核心與純衛星之間
        self.assertGreater(blend["equity_curve"][-1][1], core_eq[-1][1])
        self.assertLess(blend["equity_curve"][-1][1], sat_eq[-1][1])

        # 報表輸出驗證
        fake_results = {
            "80/20 核心衛星組合": blend,
            "純月營收衛星 v2": {
                "equity_curve": sat_eq,
                "metrics": blend["metrics"],
                "subperiod_2022_2023": blend["metrics"],
            },
        }
        md = format_satellite_v2_markdown(fake_results)
        self.assertIsInstance(md, str)
        self.assertIn("80/20 核心衛星組合", md)
        self.assertIn("純月營收衛星 v2", md)
        self.assertIn("|", md)

    def test_07_blend_annual_rebalance_charges_friction_cost(self) -> None:
        """驗證 80/20 年度再平衡會誠實扣除移轉摩擦成本（total_cost_twd > 0）。"""
        dates = _gen_weekdays("2022-01-03", "2024-12-31")
        core_eq = [(d, 200_000.0 * (1.0 + i * 0.0002)) for i, d in enumerate(dates)]
        sat_eq = [(d, 200_000.0 * (1.0 + i * 0.0012)) for i, d in enumerate(dates)]

        blend_zero = simulate_core_satellite_blend(
            core_equity_curve=core_eq,
            satellite_equity_curve=sat_eq,
            rebalance_cost_rate=0.0,
        )
        blend_real = simulate_core_satellite_blend(
            core_equity_curve=core_eq,
            satellite_equity_curve=sat_eq,
            rebalance_cost_rate=0.004,
        )
        self.assertGreater(blend_real["rebalance_count"], 0)
        self.assertGreater(blend_real["metrics"]["total_cost_twd"], 0.0)
        self.assertGreater(blend_real["metrics"]["cost_pct_of_init"], 0.0)
        self.assertLess(blend_real["equity_curve"][-1][1], blend_zero["equity_curve"][-1][1])

    def test_08_warmup_period_eliminates_first_quarter_empty_hand(self) -> None:
        """驗證提供暖機日線＋backtest_start_date 後，起算首月（2021-01）即有完整 60MA 進場不空手。"""
        all_dates = _gen_weekdays("2020-06-01", "2021-06-30")
        bt_start = "2021-01-04"
        bars = {
            "2330": {d: _make_bar(100.0 + i * 0.1, 3_000_000.0) for i, d in enumerate(all_dates)}
        }
        revs = {
            "2330": _gen_monthly_revenues(2019, 2021, base_rev=1_000_000.0, yoy_fn=lambda y, m: 35.0)
        }
        pit = build_pit_universe_by_date(bars, top_n=10, liquidity_window=20, min_avg_turnover=100_000_000.0)

        res_warm = simulate_revenue_satellite_v2(
            bars_by_code=bars,
            raw_revenues_by_code=revs,
            market_dates=all_dates,
            pit_universe_by_date=pit,
            backtest_start_date=bt_start,
            top_k=1,
            hold_rank_buffer=5,
            ma_period=60,
        )
        # 淨值起算日必須精確為 bt_start（不含暖機期）
        self.assertEqual(res_warm["equity_curve"][0][0], bt_start)
        # 首月 2021-01 訊號日即完成進場（不再因 60MA 未滿 60 天而拖到 4 月）
        first_log = res_warm["rebalance_log"][0]
        self.assertTrue(first_log["signal_date"].startswith("2021-01"))
        self.assertIn("2330", first_log["new_buy_codes"])

    def test_09_dividends_credit_cash_and_prevent_false_ma_breakdown(self) -> None:
        """驗證除息日現金股利入帳，且含息還原 60MA 避免除息日假破季線誤賣。"""
        all_dates = _gen_weekdays("2020-06-01", "2021-08-31")
        bt_start = "2021-01-04"
        ex_div_date = "2021-06-10"  # 除息前一日為平盤 100 元，除息 8 元後名目價變 92 元（會低於名目 60MA）
        bars: Dict[str, Dict[str, Dict[str, float]]] = {"2330": {}}
        for d in all_dates:
            px = 100.0 if d < ex_div_date else 92.0
            bars["2330"][d] = _make_bar(px, 3_000_000.0)
        divs = {"2330": {ex_div_date: 8.0}}
        revs = {
            "2330": _gen_monthly_revenues(2019, 2021, base_rev=1_000_000.0, yoy_fn=lambda y, m: 30.0)
        }
        pit = build_pit_universe_by_date(bars, top_n=10, liquidity_window=20, min_avg_turnover=100_000_000.0)

        res_no_div = simulate_revenue_satellite_v2(
            bars_by_code=bars, raw_revenues_by_code=revs, market_dates=all_dates,
            pit_universe_by_date=pit, backtest_start_date=bt_start, top_k=1, hold_rank_buffer=5, ma_period=60,
        )
        res_with_div = simulate_revenue_satellite_v2(
            bars_by_code=bars, raw_revenues_by_code=revs, market_dates=all_dates,
            dividends_by_code=divs, pit_universe_by_date=pit, backtest_start_date=bt_start,
            top_k=1, hold_rank_buffer=5, ma_period=60,
        )
        # 未含息版本會於 2021-06 誤判跌破 60MA 賣出；含息版本會入帳股利且續抱不誤賣
        self.assertGreater(res_with_div["metrics"]["total_dividends_twd"], 0.0)
        self.assertEqual(len(res_with_div["dividend_events"]), 1)
        jun_log_with = next(x for x in res_with_div["rebalance_log"] if x["signal_date"].startswith("2021-06"))
        jun_log_no = next(x for x in res_no_div["rebalance_log"] if x["signal_date"].startswith("2021-06"))
        self.assertIn("2330", jun_log_with["kept_codes"])
        self.assertIn("2330", jun_log_no["sell_codes"])
        self.assertGreater(res_with_div["equity_curve"][-1][1], res_no_div["equity_curve"][-1][1])

    def test_10_scan_price_anomalies_detects_30pct_jump_without_dropping(self) -> None:
        """驗證 scan_price_anomalies 可正確偵測 >= ±30% 異常跳空並輸出健檢表。"""
        bars = {
            "2330": {
                "2022-01-03": _make_bar(100.0, 1_000_000.0),
                "2022-01-04": _make_bar(105.0, 1_000_000.0),
            },
            "2603": {
                "2022-09-16": _make_bar(80.0, 1_000_000.0),
                "2022-09-19": _make_bar(185.0, 1_000_000.0),  # 現金減資假跳空 +131.25%
            },
        }
        anomalies = scan_price_anomalies(bars, threshold_pct=30.0)
        self.assertEqual(len(anomalies), 1)
        self.assertEqual(anomalies[0]["code"], "2603")
        self.assertGreater(anomalies[0]["change_pct"], 100.0)
        md = format_price_anomalies_markdown(anomalies)
        self.assertIn("2603", md)
        self.assertIn("不自動剔除", md)

    def test_11_small_capital_40k_and_random_monkey_reproducible(self) -> None:
        """驗證 40,000 元衛星本金指標與 300 次（測試用 20 次）隨機猴子對照固定 seed 可重現。"""
        all_dates = _gen_weekdays("2020-06-01", "2022-06-30")
        bt_start = "2021-01-04"
        codes = ["2330", "2317", "2454", "2308", "2882"]
        bars = {
            c: {d: _make_bar(100.0 + idx * 30.0 + i * 0.05, 3_000_000.0) for i, d in enumerate(all_dates)}
            for idx, c in enumerate(codes)
        }
        revs = {
            c: _gen_monthly_revenues(2019, 2022, base_rev=1_000_000.0, yoy_fn=lambda y, m, k=idx: 25.0 + k * 5.0)
            for idx, c in enumerate(codes)
        }
        pit = build_pit_universe_by_date(bars, top_n=10, liquidity_window=20, min_avg_turnover=100_000_000.0)
        res_40k = simulate_revenue_satellite_v2(
            bars_by_code=bars, raw_revenues_by_code=revs, market_dates=all_dates,
            pit_universe_by_date=pit, backtest_start_date=bt_start, top_k=5,
            hold_rank_buffer=15, initial_capital=40_000.0, slippage_rate=0.003,
        )
        self.assertIn("avg_exposure_pct", res_40k["metrics"])
        self.assertIn("avg_idle_cash_pct", res_40k["metrics"])
        self.assertGreater(res_40k["metrics"]["avg_exposure_pct"], 0.0)

        m1 = simulate_random_monkey_benchmark(
            bars_by_code=bars, market_dates=all_dates, pit_universe_by_date=pit,
            backtest_start_date=bt_start, top_k=3, trials=20, seed=42,
        )
        m2 = simulate_random_monkey_benchmark(
            bars_by_code=bars, market_dates=all_dates, pit_universe_by_date=pit,
            backtest_start_date=bt_start, top_k=3, trials=20, seed=42,
        )
        self.assertEqual(m1["median"], m2["median"])
        self.assertEqual(m1["p90"], m2["p90"])


if __name__ == "__main__":
    unittest.main()
