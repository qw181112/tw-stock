#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Meridian 子午線 · 高價股張數＋金額雙軌制唯讀試算單元測試
純 Python 標準庫、零網路與零 Git 依賴。
"""

import sys
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from research import dual_track_liquidity_audit as dla  # noqa: E402


class TestDualTrackLiquidityAudit(unittest.TestCase):
    def test_01_low_liquidity_rescues_high_price_but_keeps_200_lot_floor(self):
        # 千金股 300 張、價 1000 元（成交值 3 億 >= 1.5 億）：舊口徑誤殺，新口徑平反
        self.assertTrue(dla.eval_low_liquidity_old(300))
        self.assertFalse(dla.eval_low_liquidity_new(300, 1000.0))

        # 雖然股價 2000 元、成交值 3 億，但僅 150 張 (< 200 張零股深度底線)：新口徑仍維持低流動性
        self.assertTrue(dla.eval_low_liquidity_old(150))
        self.assertTrue(dla.eval_low_liquidity_new(150, 2000.0))

        # 低價股 500 張、價 50 元（成交值 2,500 萬 < 1.5 億）：新舊皆維持低流動性
        self.assertTrue(dla.eval_low_liquidity_old(500))
        self.assertTrue(dla.eval_low_liquidity_new(500, 50.0))

        # 滿 1,000 張：新舊皆非低流動性
        self.assertFalse(dla.eval_low_liquidity_old(1000))
        self.assertFalse(dla.eval_low_liquidity_new(1000, 20.0))

    def test_02_heavy_sell_catches_high_price_large_amount(self):
        # 千金股：當日量 400 張、近 5 日法人賣超 -250 張（|net5| >= 200 且 賣超金額 2.5 億 >= 1 億）
        # 舊口徑漏抓（因未達 -1000 張），新口徑精準補抓
        self.assertFalse(dla.eval_heavy_sell_old(-250, 400))
        self.assertTrue(dla.eval_heavy_sell_new(-250, 400, 1000.0))

        # 若法人為正買超 +300 張（金額 3 億），絕不可誤判為重賣超
        self.assertFalse(dla.eval_heavy_sell_new(300, 400, 1000.0))

        # 若賣超金額達 1.5 億（-150 張 × 1000 元）但佔當日量未達 50%（當日量 500 張 -> 門檻 250）：不觸發
        self.assertFalse(dla.eval_heavy_sell_new(-150, 500, 1000.0))

        # 一般股票：-1200 張且當日量 2000 張：新舊皆觸發
        self.assertTrue(dla.eval_heavy_sell_old(-1200, 2000))
        self.assertTrue(dla.eval_heavy_sell_new(-1200, 2000, 30.0))

    def test_03_audit_snapshots_aggregates_counts_and_markdown(self):
        snap1 = {
            "macro": {"latestMarketDate": "2026-12-23"},
            "items": [
                {"code": "5274", "name": "信驊", "price": 4000.0, "volumeLots": 250, "chipNet5": -150, "score": 55},
                {"code": "2330", "name": "台積電", "price": 1000.0, "volumeLots": 20000, "chipNet5": 5000, "score": 85},
                {"code": "9999", "name": "小冷門", "price": 30.0, "volumeLots": 120, "chipNet5": -10, "score": 40},
            ],
        }
        snap2 = {
            "macro": {"latestMarketDate": "2026-12-24"},
            "items": [
                {"code": "5274", "name": "信驊", "price": 4100.0, "volumeLots": 300, "chipNet5": 20, "score": 70},
            ],
        }
        report = dla.audit_snapshots([("2026-12-23", snap1), ("2026-12-24", snap2)])
        self.assertEqual(report["snapshotDays"], 2)
        self.assertEqual(report["totalStockDays"], 4)
        # 5274 在兩天都被平反（250 張與 300 張、成交值皆 > 10 億）；9999 仍維持低量
        self.assertEqual(report["lowLiquidity"]["oldTotal"], 3)
        self.assertEqual(report["lowLiquidity"]["newTotal"], 1)
        self.assertEqual(report["lowLiquidity"]["rescuedTotal"], 2)
        self.assertEqual(report["lowLiquidity"]["uniqueStocksRescued"], 1)
        # 5274 第一天 -150 張（6 億 >= 1 億且 >= 250*0.5）被新口徑補抓
        self.assertEqual(report["heavySell"]["oldTotal"], 0)
        self.assertEqual(report["heavySell"]["newTotal"], 1)
        self.assertEqual(report["heavySell"]["newlyCaughtTotal"], 1)

        md = dla.format_audit_markdown(report)
        self.assertIn("高價股張數＋金額雙軌制歷史唯讀試算報告", md)
        self.assertIn("5274 信驊", md)


if __name__ == "__main__":
    unittest.main()
