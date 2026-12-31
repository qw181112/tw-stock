#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
trade_assistant.py 滿月報表升級單元測試：
1. 市價總資產 vs 清算淨值對帳恆等式（含股息、驗證預計賣出費稅差額對平）
2. 時間加權平均持股比例與雙因子歸因（Beta + Alpha == 總超額、空手／滿倉邊界）
3. 主動單真實 R 倍數（排除原型 ETF、自訂 riskBudget vs 預設 3,000 元）
4. 主動單獨立 HWM 高點回落（排除原型 ETF 底倉、正常／黃燈／紅燈三態）
5. summary 與 weekly 報表輸出冒煙測試
"""

import io
import unittest
from contextlib import redirect_stdout
from datetime import date
from unittest.mock import patch

import trade_assistant as ta


class TestTradeReportMetrics(unittest.TestCase):
    def test_reconciliation_market_vs_liquidation_identity(self):
        # 驗證滿月實測情境：市價損益 -338、預計賣出費稅 96 → 清算損益 -434 == 已實現 -562 + 未實現 +128
        rec = ta.calc_reconciliation_metrics(
            init_cap=200000.0,
            cash_bal=164625.0,
            total_mv=35037.0,
            est_sell_friction=96.0,
            total_realized=-562.0,
            total_unrealized=128.0,
            total_div=0.0,
        )
        self.assertEqual(rec["marketEquity"], 199662.0)
        self.assertEqual(rec["marketPnl"], -338.0)
        self.assertEqual(rec["liquidationEquity"], 199566.0)
        self.assertEqual(rec["liquidationPnl"], -434.0)
        self.assertEqual(rec["componentsSum"], -434.0)
        self.assertEqual(rec["reconcileDiff"], 0.0)

        # 含股息時同樣完全對平
        rec_div = ta.calc_reconciliation_metrics(
            init_cap=200000.0,
            cash_bal=165125.0,
            total_mv=35037.0,
            est_sell_friction=96.0,
            total_realized=-562.0,
            total_unrealized=128.0,
            total_div=500.0,
        )
        self.assertEqual(rec_div["liquidationPnl"], 66.0)
        self.assertEqual(rec_div["componentsSum"], 66.0)
        self.assertEqual(rec_div["reconcileDiff"], 0.0)

    def test_time_weighted_avg_exposure_and_two_factor_attribution(self):
        journal = {
            "initialCapital": 200000.0,
            "startDate": "2026-12-01",
            "trades": [
                {"time": "2026-12-01 10:00", "action": "BUY", "code": "2412", "shares": 200, "price": 200.0},
                {"time": "2026-12-06 10:00", "action": "SELL", "code": "2412", "shares": 100, "price": 210.0},
            ],
        }
        # 12/01~12/05（5 天）成本 40,000（20%）；12/06~12/10（5 天）成本 20,000（10%）→ 平均 15%
        avg_exp, days = ta.calc_time_weighted_avg_exposure(journal, end_date=date(2026, 12, 10))
        self.assertEqual(days, 10)
        self.assertAlmostEqual(avg_exp, 0.15, places=4)

        attr = ta.calc_two_factor_attribution(total_roi_pct=-0.17, bm_roi_pct=-7.15, avg_exposure=0.23)
        self.assertAlmostEqual(attr["betaContribPct"] + attr["alphaContribPct"], attr["excessPct"], places=1)
        self.assertAlmostEqual(attr["equalExposureBmPct"], -1.64, places=2)
        self.assertAlmostEqual(attr["betaContribPct"], 5.51, places=2)
        self.assertAlmostEqual(attr["alphaContribPct"], 1.47, places=2)
        self.assertIsNotNone(attr["investedRoiPct"])

        # 邊界：全期間空手（0% 曝險）不除以零
        attr_zero = ta.calc_two_factor_attribution(total_roi_pct=0.0, bm_roi_pct=-5.0, avg_exposure=0.0)
        self.assertEqual(attr_zero["betaContribPct"], 5.0)
        self.assertEqual(attr_zero["alphaContribPct"], 0.0)
        self.assertIsNone(attr_zero["investedRoiPct"])

        # 邊界：滿倉（100% 曝險）無低持股避險貢獻
        attr_full = ta.calc_two_factor_attribution(total_roi_pct=3.0, bm_roi_pct=1.0, avg_exposure=1.0)
        self.assertEqual(attr_full["betaContribPct"], 0.0)
        self.assertEqual(attr_full["alphaContribPct"], 2.0)

    def test_active_r_multiples_excludes_proto_etf_and_respects_custom_risk(self):
        trades = [
            # 原型 ETF 賣出不應計入主動單 R 倍數與 HWM
            {"time": "2026-12-05 10:00", "action": "SELL", "code": "0050", "name": "元大台灣50", "realizedPnl": -9000.0},
            {"time": "2026-12-10 10:00", "action": "SELL", "code": "2618", "name": "長榮航", "realizedPnl": -1800.0},
            {"time": "2026-12-15 10:00", "action": "SELL", "code": "2412", "name": "中華電", "realizedPnl": 1500.0, "riskBudget": 1500.0},
        ]
        positions = {
            "0050": {"name": "元大台灣50"},
            "2412": {"name": "中華電"},
        }
        unrealized = {"0050": -12000.0, "2412": 1800.0}
        res = ta.calc_active_r_and_hwm(trades, positions, unrealized, default_risk_r=3000.0)
        self.assertEqual(res["closedCount"], 2)
        # -1800/3000 = -0.60R, +1500/1500 = +1.00R -> total +0.40R, avg +0.20R
        self.assertEqual(res["totalR"], 0.4)
        self.assertEqual(res["avgR"], 0.2)
        self.assertEqual(res["bestR"], 1.0)
        self.assertEqual(res["worstR"], -0.6)
        # 0050 虧損完全被排除：主動已實現 -300 + 主動未實現 +1800 = +1500，創新高回落 0
        self.assertEqual(res["activeCumPnl"], 1500.0)
        self.assertEqual(res["hwm"], 1500.0)
        self.assertEqual(res["drawdown"], 0.0)
        self.assertEqual(res["statusLevel"], "OK")

    def test_active_hwm_drawdown_yellow_and_red_thresholds(self):
        # 曾創高 +4,000，之後連虧至 -4,500 → 回落 -8,500（觸發黃燈 <= -8,000）
        trades_y = [
            {"time": "2026-12-02 10:00", "action": "SELL", "code": "2330", "name": "台積電", "realizedPnl": 4000.0},
            {"time": "2026-12-10 10:00", "action": "SELL", "code": "2317", "name": "鴻海", "realizedPnl": -8500.0},
        ]
        res_y = ta.calc_active_r_and_hwm(trades_y, {}, {})
        self.assertEqual(res_y["hwm"], 4000.0)
        self.assertEqual(res_y["drawdown"], -8500.0)
        self.assertEqual(res_y["statusLevel"], "YELLOW")

        # 續虧至 -11,500（自 +4,000 回落 -15,500 → 觸發紅燈 <= -15,000）
        trades_r = trades_y + [
            {"time": "2026-12-15 10:00", "action": "SELL", "code": "2603", "name": "長榮", "realizedPnl": -7000.0},
        ]
        res_r = ta.calc_active_r_and_hwm(trades_r, {}, {})
        self.assertEqual(res_r["hwm"], 4000.0)
        self.assertEqual(res_r["drawdown"], -15500.0)
        self.assertEqual(res_r["statusLevel"], "RED")

    def test_print_report_weekly_and_summary_smoke(self):
        fake_journal = {
            "initialCapital": 200000.0,
            "cashBalance": 164625.0,
            "feeDiscount": 0.6,
            "minFee": 1,
            "startDate": "2026-12-01",
            "benchmarkCode": "0050",
            "benchmarkStartPrice": 97.9,
            "positions": {
                "0050": {"code": "0050", "name": "元大台灣50", "strategy": "ETF", "shares": 205, "avgCost": 97.0, "totalFee": 17},
                "2412": {"code": "2412", "name": "中華電", "strategy": "穩健", "shares": 94, "avgCost": 158.5, "totalFee": 12.43, "stopLoss": 149.9, "halfSold": True},
            },
            "trades": [
                {"time": "2026-12-02 13:08", "action": "BUY", "code": "0050", "name": "元大台灣50", "shares": 205, "price": 97.0},
                {"time": "2026-12-03 11:19", "action": "BUY", "code": "2412", "name": "中華電", "shares": 189, "price": 158.5},
                {"time": "2026-12-11 13:12", "action": "SELL", "code": "2618", "name": "長榮航", "strategy": "穩健", "shares": 660, "price": 42.75, "realizedPnl": -1816.0},
                {"time": "2026-12-15 13:14", "action": "SELL", "code": "2412", "name": "中華電", "strategy": "穩健", "shares": 95, "price": 172.5, "realizedPnl": 1254.43},
            ],
        }
        fake_quotes = {
            "0050": {"price": 90.9},
            "2412": {"price": 174.5},
        }
        with patch.object(ta, "load_journal", return_value=fake_journal), \
             patch.object(ta, "load_top100", return_value=({}, {}, {}, "mock")), \
             patch.object(ta, "fetch_live_quotes_batch", return_value=fake_quotes):
            buf_w = io.StringIO()
            with redirect_stdout(buf_w):
                ta.print_report(weekly_mode=True)
            out_w = buf_w.getvalue()
            self.assertIn("市價總資產", out_w)
            self.assertIn("清算淨值（對平口徑）", out_w)
            self.assertIn("雙因子歸因", out_w)
            self.assertIn("主動單真實 R 倍數", out_w)
            self.assertIn("主動單獨立回撤", out_w)

            buf_s = io.StringIO()
            with redirect_stdout(buf_s):
                ta.print_report(weekly_mode=False)
            out_s = buf_s.getvalue()
            self.assertIn("清算淨值（對平口徑）", out_s)
            self.assertIn("主動單獨立回撤", out_s)
            self.assertNotIn("雙因子歸因", out_s)


if __name__ == "__main__":
    unittest.main()
