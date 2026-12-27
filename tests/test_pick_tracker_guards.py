#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tests/test_pick_tracker_guards.py - pick_tracker 資料防呆與警示分類回歸測試（Batch 1）"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import pick_tracker as pt


class TestPickTrackerGuards(unittest.TestCase):
    def test_01_extract_warnings_does_not_misclassify_5d_inst_sell(self) -> None:
        item_sell = {
            "code": "2355",
            "chg5Pct": -7.57,
            "volSignal": "⚠️ 法人近5日賣超",
        }
        warns_sell = pt.extract_warnings(item_sell, for_breakout=False)
        self.assertNotIn("5日大漲", warns_sell)
        self.assertIn("警示", warns_sell)

        item_surge = {
            "code": "2330",
            "chg5Pct": 12.0,
            "volSignal": "⚠️ 5日已大漲",
        }
        warns_surge = pt.extract_warnings(item_surge, for_breakout=False)
        self.assertIn("5日大漲", warns_surge)

    def test_02_load_history_raises_on_corrupted_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing = root / "missing.json"
            empty = pt.load_history(str(missing))
            self.assertEqual(empty["days"], {})

            broken = root / "broken.json"
            broken.write_text("{not valid json", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                pt.load_history(str(broken))

            bad_schema = root / "bad_schema.json"
            bad_schema.write_text(json.dumps({"hello": "world"}), encoding="utf-8")
            with self.assertRaises(RuntimeError):
                pt.load_history(str(bad_schema))

    def test_03_date_normalization_and_stale_endpoint_rejection(self) -> None:
        self.assertEqual(pt._normalize_market_date("1151224"), "2026-12-24")
        self.assertEqual(pt._normalize_market_date("115/12/24"), "2026-12-24")
        self.assertEqual(pt._normalize_market_date("2026-12-24"), "2026-12-24")
        self.assertIsNone(pt._normalize_market_date("invalid"))

        # 來源日期為前一日 → 必須拒收
        stale_by_date = [
            {"Date": "1151223", "Code": "0050", "ClosingPrice": "90.00"},
            {"Date": "1151223", "Code": "2330", "ClosingPrice": "1000.00"},
        ]
        self.assertTrue(
            pt._is_endpoint_stale_for_date(
                stale_by_date, "2026-12-24", "Code", "ClosingPrice", {"0050": 93.15, "2330": 1020.0}
            )
        )

        # 無 Date 欄位但多數重疊收盤價明顯不符 → 必須拒收
        stale_by_price = [
            {"Code": "0050", "ClosingPrice": "90.00"},
            {"Code": "2330", "ClosingPrice": "1000.00"},
            {"Code": "2317", "ClosingPrice": "180.00"},
        ]
        self.assertTrue(
            pt._is_endpoint_stale_for_date(
                stale_by_price,
                "2026-12-24",
                "Code",
                "ClosingPrice",
                {"0050": 93.15, "2330": 1020.0, "2317": 188.0},
            )
        )

        # 同日且價格一致 → 通過
        fresh_rows = [
            {"Date": "1151224", "Code": "0050", "ClosingPrice": "93.15"},
            {"Date": "1151224", "Code": "2330", "ClosingPrice": "1020.00"},
            {"Date": "1151224", "Code": "2317", "ClosingPrice": "188.00"},
        ]
        self.assertFalse(
            pt._is_endpoint_stale_for_date(
                fresh_rows,
                "2026-12-24",
                "Code",
                "ClosingPrice",
                {"0050": 93.15, "2330": 1020.0, "2317": 188.0},
            )
        )


if __name__ == "__main__":
    unittest.main()
