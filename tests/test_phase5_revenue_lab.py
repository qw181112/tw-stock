"""Meridian 子午線 · Phase 5 衛星倉（近 5 年月營收基本面選股回測）單元與防前視截斷測試。

執行方式：
    python -m unittest tests/test_phase5_revenue_lab.py -v
"""

from __future__ import annotations

import copy
import datetime
import os
import sys
import unittest
from typing import Any, Dict, List

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from research.phase5_revenue_lab import (  # noqa: E402
    build_monthly_rebalance_dates,
    get_latest_known_revenue,
    index_monthly_revenues,
    revenue_available_date,
    run_phase5_revenue_comparison,
    screen_revenue_candidates,
    _precompute_price_features,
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


def _make_monthly_revs(start_year: int, end_year: int, base: float, growth_yoy: float) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for y in range(start_year, end_year + 1):
        yr_mult = (1.0 + growth_yoy) ** (y - start_year)
        for m in range(1, 13):
            # 逐月微幅墊高以便測試 12M 新高
            rev = round(base * yr_mult * (1.0 + m * 0.01), 2)
            rows.append({
                "year": y,
                "month": m,
                "revenue": rev,
                "date": f"{y:04d}-{m:02d}-01",  # 模擬 FinMind 的歸屬月份 1 號欄位，不可誤用來提早生效
            })
    return rows


class TestPhase5RevenueLab(unittest.TestCase):
    def test_01_revenue_available_date_statutory_and_late_announcement(self) -> None:
        # 3 月營收法定次月 11 日生效；即使資料源給 2024-04-01 也絕不可提早生效
        self.assertEqual(revenue_available_date(2024, 3, "2024-04-01"), "2024-04-11")
        # 12 月營收跨年至隔年 1 月 11 日
        self.assertEqual(revenue_available_date(2024, 12, None), "2025-01-11")
        # 若實際公告日更晚（例如遇連假順延至 15 日），取較晚者防前視
        self.assertEqual(revenue_available_date(2024, 2, "2024-03-15"), "2024-03-15")

    def test_02_index_monthly_revenues_yoy_and_12m_high_exact(self) -> None:
        revs = _make_monthly_revs(2021, 2023, base=1000.0, growth_yoy=0.25)
        idx = index_monthly_revenues({"2330": revs})
        recs = idx["2330"]
        # 2021 年尚無去年同期 -> yoy_pct 應為 None；前 11 個月不滿 12 筆 -> is_12m_high 應為 False
        r_2021_06 = next(r for r in recs if r["year"] == 2021 and r["month"] == 6)
        self.assertIsNone(r_2021_06["yoy_pct"])
        self.assertFalse(r_2021_06["is_12m_high"])

        # 2022-06 應精準算出 +25.0% YoY 且為 12M 新高
        r_2022_06 = next(r for r in recs if r["year"] == 2022 and r["month"] == 6)
        self.assertAlmostEqual(r_2022_06["yoy_pct"], 25.0, places=1)
        self.assertTrue(r_2022_06["is_12m_high"])

    def test_03_no_lookahead_before_statutory_day(self) -> None:
        revs = [
            {"year": 2023, "month": 3, "revenue": 100.0},
            {"year": 2024, "month": 2, "revenue": 110.0},
            {"year": 2024, "month": 3, "revenue": 150.0},  # +50% YoY，應於 2024-04-11 才生效
        ]
        idx = index_monthly_revenues({"2317": revs})["2317"]

        # 2024-04-10 只能看到 2 月營收，絕對看不到 3 月營收
        known_10 = get_latest_known_revenue(idx, "2024-04-10")
        self.assertIsNotNone(known_10)
        self.assertEqual((known_10["year"], known_10["month"]), (2024, 2))

        # 2024-04-11 才正式看到 3 月營收（YoY +50%）
        known_11 = get_latest_known_revenue(idx, "2024-04-11")
        self.assertIsNotNone(known_11)
        self.assertEqual((known_11["year"], known_11["month"]), (2024, 3))
        self.assertAlmostEqual(known_11["yoy_pct"], 50.0, places=1)

        # 過期防呆：距今超過 65 天未更新視為過期無效
        self.assertIsNone(get_latest_known_revenue(idx, "2024-07-01"))

    def test_04_liquidity_and_60ma_filter_enforcement(self) -> None:
        dates = _gen_weekdays("2023-01-03", "2023-06-30")
        bars_good = {}
        bars_low_liq = {}
        bars_below_ma = {}
        for i, d in enumerate(dates):
            px_up = 100.0 + i * 0.2
            px_down = 150.0 - i * 0.3
            bars_good[d] = {"open": px_up, "high": px_up, "low": px_up, "close": px_up, "volume": 2_000_000.0}
            bars_low_liq[d] = {"open": px_up, "high": px_up, "low": px_up, "close": px_up, "volume": 50_000.0}  # 成交值僅約 500 萬
            bars_below_ma[d] = {"open": px_down, "high": px_down, "low": px_down, "close": px_down, "volume": 2_000_000.0}

        revs = {
            "2330": _make_monthly_revs(2022, 2023, base=1000.0, growth_yoy=0.30),
            "9991": _make_monthly_revs(2022, 2023, base=1000.0, growth_yoy=0.40),
            "9992": _make_monthly_revs(2022, 2023, base=1000.0, growth_yoy=0.50),
        }
        idx = index_monthly_revenues(revs)
        feats = _precompute_price_features(dates, {"2330": bars_good, "9991": bars_low_liq, "9992": bars_below_ma})
        cands = screen_revenue_candidates(
            signal_date="2023-06-12",
            universe_codes=["2330", "9991", "9992"],
            indexed_revenues=idx,
            price_features=feats,
            min_yoy_pct=20.0,
            require_12m_high=True,
            min_avg_turnover_twd=100_000_000.0,
            require_above_ma=True,
            top_n=5,
        )
        # 只有 2330 同時通過流動性 >= 1 億與站上 60MA
        self.assertEqual([c["code"] for c in cands], ["2330"])

    def test_05_truncation_test_zero_lookahead_bias(self) -> None:
        # 截斷一致性測試：竄改 2023-06-01 之後所有股價與月營收，2023-05-31 以前淨值須 100% 相同
        dates = _gen_weekdays("2022-01-03", "2023-12-29")
        bars_a: Dict[str, Dict[str, Dict[str, float]]] = {"0050": {}, "2330": {}, "2454": {}}
        for i, d in enumerate(dates):
            p50 = 30.0 + i * 0.02
            p2330 = 500.0 + i * 0.25
            p2454 = 700.0 + (i * 0.15 if i < 200 else 30.0 - (i - 200) * 0.1)
            bars_a["0050"][d] = {"open": p50, "high": p50, "low": p50, "close": p50, "volume": 5_000_000.0}
            bars_a["2330"][d] = {"open": p2330, "high": p2330, "low": p2330, "close": p2330, "volume": 5_000_000.0}
            bars_a["2454"][d] = {"open": p2454, "high": p2454, "low": p2454, "close": p2454, "volume": 2_000_000.0}

        revs_a = {
            "2330": _make_monthly_revs(2021, 2023, base=1000.0, growth_yoy=0.30),
            "2454": _make_monthly_revs(2021, 2023, base=1000.0, growth_yoy=0.10),
        }

        # 建立竄改未來版本（2023-06-01 起股價暴漲 5 倍、2454 月營收暴增 10 倍）
        bars_b = copy.deepcopy(bars_a)
        for d in dates:
            if d >= "2023-06-01":
                for c in ("2330", "2454"):
                    for k in ("open", "high", "low", "close"):
                        bars_b[c][d][k] *= 5.0
        revs_b = copy.deepcopy(revs_a)
        for r in revs_b["2454"]:
            if r["year"] == 2023 and r["month"] >= 6:
                r["revenue"] *= 10.0

        rep_a = run_phase5_revenue_comparison(dates, ["2330", "2454"], bars_a, revs_a)
        rep_b = run_phase5_revenue_comparison(dates, ["2330", "2454"], bars_b, revs_b)

        for key in ("rev_yoy20_top5", "rev_yoy20_12mh_top5"):
            eq_a = [r["equity"] for r in next(x for x in rep_a["results"] if x["key"] == key)["equity_curve"] if r["date"] <= "2023-05-31"]
            eq_b = [r["equity"] for r in next(x for x in rep_b["results"] if x["key"] == key)["equity_curve"] if r["date"] <= "2023-05-31"]
            self.assertEqual(eq_a, eq_b, f"{key} 偵測到前視偏差！")

    def test_06_end_to_end_comparison_and_subperiod_report(self) -> None:
        dates = _gen_weekdays("2021-06-01", "2024-06-28")
        rebal_days = build_monthly_rebalance_dates(dates, anchor_day=11)
        self.assertGreaterEqual(len(rebal_days), 35)

        bars: Dict[str, Dict[str, Dict[str, float]]] = {"0050": {}, "2330": {}, "2308": {}, "2382": {}}
        for i, d in enumerate(dates):
            # 2022 模擬空頭回檔，2023–2024 模擬反彈
            yr = int(d[:4])
            drift = -0.0005 if yr == 2022 else 0.0008
            factor = (1.0 + drift) ** (i % 180)
            p50 = 35.0 * factor
            bars["0050"][d] = {"open": p50, "high": p50, "low": p50, "close": p50, "volume": 5_000_000.0}
            bars["2330"][d] = {"open": 500.0 * factor, "high": 500.0 * factor, "low": 500.0 * factor, "close": 500.0 * factor, "volume": 5_000_000.0}
            bars["2308"][d] = {"open": 250.0 * (1.0 + 0.0004 * i), "high": 250.0 * (1.0 + 0.0004 * i), "low": 250.0 * (1.0 + 0.0004 * i), "close": 250.0 * (1.0 + 0.0004 * i), "volume": 3_000_000.0}
            bars["2382"][d] = {"open": 100.0 * (1.0 + 0.0006 * i), "high": 100.0 * (1.0 + 0.0006 * i), "low": 100.0 * (1.0 + 0.0006 * i), "close": 100.0 * (1.0 + 0.0006 * i), "volume": 4_000_000.0}

        revs = {
            "2330": _make_monthly_revs(2020, 2024, base=1000.0, growth_yoy=0.25),
            "2308": _make_monthly_revs(2020, 2024, base=800.0, growth_yoy=0.30),
            "2382": _make_monthly_revs(2020, 2024, base=600.0, growth_yoy=0.35),
        }

        report = run_phase5_revenue_comparison(
            trading_dates=dates,
            universe_codes=["2330", "2308", "2382"],
            bars_by_code=bars,
            raw_revenues_by_code=revs,
        )
        self.assertEqual(len(report["results"]), 5)
        for res in report["results"]:
            self.assertIsNotNone(res["subperiod_metrics"])
        md = report["markdown"]
        for expected in ("表 1｜", "表 2｜", "存活者偏差", "次月 11 日", "衛星A｜", "衛星B｜", "衛星C｜"):
            self.assertIn(expected, md)


if __name__ == "__main__":
    unittest.main()
