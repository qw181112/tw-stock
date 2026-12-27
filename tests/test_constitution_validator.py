#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Meridian 子午線 · 2027/4 事前驗收憲法裁判腳本單元測試
純 Python 標準庫，驗證 5 日去重邊界、費稅與 0.3% 滑價算式、Bootstrap 90% CI 與憲法判決邏輯。
"""

import json
import os
import sys
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from research import constitution_validator as cv  # noqa: E402


def _make_synthetic_history(num_days: int, picks_by_day: dict, prices_fn, exdiv_by_day=None):
    """建構合成 pick_history.json 供邊界與憲法門檻測試。"""
    dates = [f"2027-01-{i + 1:02d}" if i < 28 else f"2027-02-{i - 27:02d}" for i in range(num_days)]
    days = {}
    for idx, d in enumerate(dates):
        pmap = prices_fn(idx, d)
        snap = {
            "date": d,
            "strategyVersion": "v6.1",
            "benchmark0050": pmap["0050"],
            "strategyA": picks_by_day.get(idx, {}).get("A", []),
            "strategyB": picks_by_day.get(idx, {}).get("B", []),
            "priceMap": pmap,
        }
        if exdiv_by_day and idx in exdiv_by_day:
            snap["exDivEvents"] = exdiv_by_day[idx]
        days[d] = snap
    return {"schemaVersion": 1, "updatedAt": "2027-02-28 16:30", "tradingDates": dates, "days": days}


class TestConstitutionValidator(unittest.TestCase):
    def test_01_net_return_friction_stock_vs_etf_and_exdiv(self):
        # 驗證個股（稅 0.3%）與 ETF（稅 0.1%）在 6 折手續費＋單邊 0.3% 滑價下之精準淨報酬
        gross_s, net_s = cv.calc_net_return_pct(100.0, 100.0, is_etf=False, slippage_one_way=0.003)
        self.assertEqual(gross_s, 0.0)
        # 買入成本 100 * 1.003 * (1 + 0.000855) ≈ 100.3857565
        # 賣出淨額 100 * 0.997 * (1 - 0.000855 - 0.003) ≈ 99.3156565 -> 淨報酬約 -1.066%
        self.assertAlmostEqual(net_s, -1.066, places=2)

        gross_e, net_e = cv.calc_net_return_pct(100.0, 100.0, is_etf=True, slippage_one_way=0.003)
        self.assertEqual(gross_e, 0.0)
        # ETF 證交稅少 0.2%，故淨報酬應比個股高約 0.20%
        self.assertAlmostEqual(net_e - net_s, 0.1986, places=2)

        # 驗證除息現金缺口還原：原價跌 5 元但配息 5 元，毛報酬為 0%
        gross_d, net_d = cv.calc_net_return_pct(100.0, 95.0, exdiv_gap=5.0, is_etf=False, slippage_one_way=0.003)
        self.assertEqual(gross_d, 0.0)
        # 現金股利 5 元不扣賣出滑價與證交稅，因此淨報酬略高於純平盤賣出
        self.assertGreater(net_d, net_s)

    def test_02_bootstrap_ci_reproducible_and_edges(self):
        self.assertEqual(cv.bootstrap_mean_ci([]), (None, None))
        self.assertEqual(cv.bootstrap_mean_ci([2.5]), (2.5, 2.5))

        sample = [1.5, 2.0, 2.5, 3.0, 1.8, 2.2, 2.7, 3.1, 1.9, 2.4]
        ci1 = cv.bootstrap_mean_ci(sample, n_boot=1000, seed=42)
        ci2 = cv.bootstrap_mean_ci(sample, n_boot=1000, seed=42)
        self.assertEqual(ci1, ci2)
        self.assertGreater(ci1[0], 0.0)
        self.assertGreater(ci1[1], ci1[0])

    def test_03_dedup_five_trading_days_boundary(self):
        # 2330 在第 0、2、4、5 天入選：第 2、4 天距第 0 天 < 5 交易日須略過；第 5 天 >= 5 須算第 2 筆獨立事件
        # 2317 在第 1 天入選：不同標的須算獨立事件
        picks = {
            0: {"A": [{"code": "2330", "name": "台積電", "isEtf": False, "hasWarning": False}]},
            1: {"A": [{"code": "2317", "name": "鴻海", "isEtf": False, "hasWarning": False}]},
            2: {"A": [{"code": "2330", "name": "台積電", "isEtf": False, "hasWarning": False}]},
            4: {"A": [{"code": "2330", "name": "台積電", "isEtf": False, "hasWarning": False}]},
            5: {"A": [{"code": "2330", "name": "台積電", "isEtf": False, "hasWarning": False}]},
        }
        hist = _make_synthetic_history(
            num_days=15,
            picks_by_day=picks,
            prices_fn=lambda idx, _d: {"0050": 100.0, "2330": 100.0 + idx, "2317": 100.0 + idx},
        )
        verdict, events = cv.evaluate_bucket(
            hist,
            bucket_key="A_clean",
            bucket_label="策略 A",
            extractor=lambda s: [p for p in s.get("strategyA") or [] if not p.get("hasWarning")],
            version_mode="v6.1",
            horizon_days=5,
            dedup_window_days=5,
            min_events_required=40,
        )
        self.assertEqual(verdict.raw_signals, 5)
        self.assertEqual(verdict.dedup_skipped, 2)
        self.assertEqual(verdict.matured_events, 3)
        self.assertEqual([(e.pick_date, e.code) for e in events], [
            ("2027-01-01", "2330"),
            ("2027-01-02", "2317"),
            ("2027-01-06", "2330"),
        ])
        # 未滿 40 筆獨立事件，即使全大漲仍強制判 PENDING
        self.assertEqual(verdict.status, "PENDING")

    def test_04_constitution_pass_when_ge_40_and_ci_positive(self):
        # 40 檔不同標的於第 0 天入選，持有 5 日全數穩健跑贏 0050 (+5% vs 0%) -> PASS
        codes = [f"{1100 + i}" for i in range(40)]
        picks = {
            0: {"B": [{"code": c, "name": f"股{c}", "isEtf": False, "breakoutTier": "MAIN", "coreWarning": False} for c in codes]}
        }

        def _prices(idx, _d):
            pm = {"0050": 100.0}
            for i, c in enumerate(codes):
                # T+1 (idx=1) 價 100，T+6 (idx=6) 價 105 + 微幅變異
                pm[c] = 100.0 if idx <= 1 else (105.0 + (i % 5) * 0.5)
            return pm

        hist = _make_synthetic_history(num_days=8, picks_by_day=picks, prices_fn=_prices)
        verdict, events = cv.evaluate_bucket(
            hist,
            bucket_key="B_main",
            bucket_label="策略 B MAIN",
            extractor=lambda s: list(s.get("strategyB") or []),
            version_mode="v6.1",
            horizon_days=5,
            min_events_required=40,
            n_boot=500,
            seed=42,
        )
        self.assertEqual(len(events), 40)
        self.assertEqual(verdict.status, "PASS")
        self.assertGreater(verdict.avg_net_excess_pct, 0.0)
        self.assertGreater(verdict.ci_low_pct, 0.0)

    def test_05_constitution_fail_when_ge_40_but_ci_crosses_zero(self):
        # 40 檔不同標的：一半 +2%、一半 -1%，扣完約 1.07% 摩擦後平均淨超額為負 -> FAIL
        codes = [f"{2100 + i}" for i in range(40)]
        picks = {
            0: {"A": [{"code": c, "name": f"股{c}", "isEtf": False, "hasWarning": False} for c in codes]}
        }

        def _prices(idx, _d):
            pm = {"0050": 100.0}
            for i, c in enumerate(codes):
                if idx <= 1:
                    pm[c] = 100.0
                else:
                    pm[c] = 102.0 if i % 2 == 0 else 99.0
            return pm

        hist = _make_synthetic_history(num_days=8, picks_by_day=picks, prices_fn=_prices)
        verdict, _ = cv.evaluate_bucket(
            hist,
            bucket_key="A_clean",
            bucket_label="策略 A",
            extractor=lambda s: list(s.get("strategyA") or []),
            version_mode="v6.1",
            horizon_days=5,
            min_events_required=40,
            n_boot=500,
            seed=42,
        )
        self.assertEqual(verdict.matured_events, 40)
        self.assertEqual(verdict.status, "FAIL")
        self.assertLessEqual(verdict.ci_low_pct, 0.0)

    def test_06_exdiv_restoration_in_bucket_evaluation(self):
        # 驗證 (T+1, T+6] 期間除息 6 元時，系統正確還原除息缺口，不會誤判成大跌
        picks = {0: {"A": [{"code": "2303", "name": "聯電", "isEtf": False, "hasWarning": False}]}}
        exdiv = {3: {"2303": {"date": "2027-01-04", "gap": 6.0}}}
        hist = _make_synthetic_history(
            num_days=8,
            picks_by_day=picks,
            prices_fn=lambda idx, _d: {"0050": 100.0, "2303": 50.0 if idx < 3 else 47.0},
            exdiv_by_day=exdiv,
        )
        _, events = cv.evaluate_bucket(
            hist,
            bucket_key="A_clean",
            bucket_label="策略 A",
            extractor=lambda s: list(s.get("strategyA") or []),
            version_mode="v6.1",
            horizon_days=5,
        )
        self.assertEqual(len(events), 1)
        # 50 買、47 賣 + 6 元息 = 53 -> 毛報酬 +6.0%
        self.assertAlmostEqual(events[0].gross_ret_pct, 6.0, places=2)
        self.assertGreater(events[0].net_excess_pct, 4.5)

    def test_07_real_pick_history_end_to_end_smoke(self):
        hist_path = ROOT_DIR / "pick_history.json"
        if not hist_path.exists():
            self.skipTest("缺少 pick_history.json")
        with open(hist_path, "r", encoding="utf-8") as f:
            history = json.load(f)
        report = cv.run_constitution_validation(history, n_boot=300, seed=42)
        self.assertGreaterEqual(report["totalTradingDays"], 10)
        self.assertEqual(len(report["sections"]), 4)
        md = cv.format_constitution_markdown(report)
        self.assertIn("2027/4 事前驗收憲法進度裁判表", md)
        self.assertIn("Bootstrap 90% CI", md)

    def test_08_v61_requires_60_trading_days_before_pass(self):
        # 驗證 #19：即使已累積 >= 40 筆正超額事件，v6.1 第 59 個交易日仍須判 PENDING，滿 60 日才可判 PASS
        codes = [f"{3100 + i}" for i in range(40)]
        picks = {
            0: {"B": [{"code": c, "name": f"股{c}", "isEtf": False, "breakoutTier": "MAIN", "coreWarning": False} for c in codes]}
        }

        def _prices(idx, _d):
            pm = {"0050": 100.0}
            for i, c in enumerate(codes):
                pm[c] = 100.0 if idx <= 1 else (106.0 + (i % 4) * 0.5)
            return pm

        # 建立 59 個與 60 個合法交易日
        def _make_n_days(n: int):
            dates = []
            y, m, d = 2027, 1, 1
            for _ in range(n):
                dates.append(f"{y:04d}-{m:02d}-{d:02d}")
                d += 1
                if d > 28:
                    d = 1
                    m += 1
            days = {}
            for idx, ds in enumerate(dates):
                pm = _prices(idx, ds)
                days[ds] = {
                    "date": ds,
                    "strategyVersion": "v6.1",
                    "benchmark0050": pm["0050"],
                    "strategyA": [],
                    "strategyB": picks.get(idx, {}).get("B", []),
                    "priceMap": pm,
                }
            return {"schemaVersion": 1, "updatedAt": "2027-04-01 16:30", "tradingDates": dates, "days": days}

        rep59 = cv.run_constitution_validation(_make_n_days(59), version_modes=("v6.1",), horizons=(5,), n_boot=300, seed=42)
        b_main_59 = [v for v in rep59["sections"][0]["verdicts"] if v["bucket_key"] == "B_main"][0]
        self.assertEqual(b_main_59["matured_events"], 40)
        self.assertEqual(b_main_59["status"], "PENDING")
        self.assertIn("59/60", b_main_59["status_label"])

        rep60 = cv.run_constitution_validation(_make_n_days(60), version_modes=("v6.1",), horizons=(5,), n_boot=300, seed=42)
        b_main_60 = [v for v in rep60["sections"][0]["verdicts"] if v["bucket_key"] == "B_main"][0]
        self.assertEqual(b_main_60["matured_events"], 40)
        self.assertEqual(b_main_60["status"], "PASS")


if __name__ == "__main__":
    unittest.main()
