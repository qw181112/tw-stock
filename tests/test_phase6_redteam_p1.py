"""Meridian 子午線 · 紅隊審查 P1 補強模組離線單元測試（純標準庫、零網路依賴）。

驗證項目：
1. 2020-12 歷史母池解析器（TWSE / TPEx JSON 格式）與合併排名過濾 ETF。
2. 家庭總曝險穿透速算（3 組情境對照表＋自訂庫存參數，且輸出絕不含「現金水位」禁詞）。
3. ^TWII 反向接合補齊 0050 2008 金融海嘯日線（接合處無跳空、日報酬率 100% 一致）。
4. 台幣急升 10% 靜態衝擊試算。
"""

from __future__ import annotations

import os
import sys
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from research.household_exposure import (  # noqa: E402
    build_household_exposure_scenarios,
    calc_household_exposure,
    format_household_exposure_markdown,
)
from research.phase5_long_cycle import (  # noqa: E402
    calc_twd_appreciation_shock,
    splice_twii_backfill_0050,
)
from research.phase6_historical_universe import (  # noqa: E402
    format_universe_load_stats_markdown,
    merge_rank_historical_universe,
    parse_tpex_daily_close_turnover,
    parse_twse_mi_index_turnover,
)


class TestPhase6RedteamP1(unittest.TestCase):
    def test_01_historical_universe_parsing_and_ranking(self) -> None:
        twse_payload = {
            "tables": [
                {
                    "fields": ["證券代號", "證券名稱", "成交股數", "成交筆數", "成交金額"],
                    "data": [
                        ["0050", "元大台灣50", "1,000", "10", "999,999,999"],
                        ["2330", "台積電", "1,000", "10", "500,000,000"],
                        ["2317", "鴻海", "1,000", "10", "200,000,000"],
                        ["030001", "某權證", "1,000", "10", "300,000,000"],
                    ],
                }
            ]
        }
        tpex_payload = {
            "aaData": [
                ["6488", "環球晶", "600", "10", "590", "610", "585", "100", "50", "350,000,000"],
                ["00679B", "美債ETF", "40", "0", "40", "40", "40", "100", "50", "800,000,000"],
            ]
        }
        s1 = parse_twse_mi_index_turnover(twse_payload)
        s2 = parse_tpex_daily_close_turnover(tpex_payload)
        self.assertIn("2330", s1)
        self.assertNotIn("0050", s1)
        self.assertNotIn("030001", s1)
        self.assertIn("6488", s2)
        self.assertNotIn("00679B", s2)

        ranked = merge_rank_historical_universe([s1, s2], top_n=2)
        self.assertEqual([x["code"] for x in ranked], ["2330", "6488"])
        self.assertEqual(ranked[0]["market"], "TWSE")
        self.assertEqual(ranked[1]["market"], "TPEX")

        md = format_universe_load_stats_markdown({
            "target_count": 120,
            "yf_loaded_count": 115,
            "finmind_fallback_codes": ["2474"],
            "total_loaded_count": 116,
            "with_revenue_count": 116,
            "delisted_codes": ["2474"],
            "missing_codes": [],
            "rate_limited": False,
        })
        self.assertIn("120 檔", md)
        self.assertIn("2474", md)

    def test_02_household_exposure_scenarios_and_no_forbidden_term(self) -> None:
        rows = build_household_exposure_scenarios(active_capital_twd=200_000.0)
        self.assertEqual(len(rows), 3)
        # 滿 3 年（定額 108 萬＋主動 20 萬＝128 萬）台幣占比必然高於起跑期（20 萬 70/30）
        twd_start = rows[0]["core_70_30"]["twd_asset_pct"]
        twd_3y = rows[2]["core_70_30"]["twd_asset_pct"]
        self.assertAlmostEqual(twd_start, 70.0, places=2)
        self.assertGreater(twd_3y, 90.0)

        # 支援自訂庫存參數
        custom = calc_household_exposure(
            dca_total_twd=0.0,
            active_capital_twd=200_000.0,
            custom_dca_holdings={"0050": 500_000.0},
        )
        self.assertEqual(custom["total_assets_twd"], 700_000.0)
        self.assertGreater(custom["tsmc_pct"], 40.0)

        md = format_household_exposure_markdown(rows)
        self.assertIn("情境 1", md)
        self.assertIn("情境 3", md)
        self.assertNotIn("現金水位", md)

    def test_03_splice_twii_backfill_0050_preserves_daily_returns(self) -> None:
        bars_0050 = {
            "2009-01-05": {"open": 32.0, "high": 33.0, "low": 31.0, "close": 32.0, "volume": 1000.0},
            "2009-01-06": {"open": 32.5, "high": 33.5, "low": 32.0, "close": 33.0, "volume": 1000.0},
        }
        bars_twii = {
            "2008-05-02": {"open": 9000.0, "high": 9100.0, "low": 8900.0, "close": 9000.0, "volume": 1000.0},
            "2008-11-20": {"open": 4500.0, "high": 4600.0, "low": 4400.0, "close": 4500.0, "volume": 1000.0},
            "2009-01-05": {"open": 4600.0, "high": 4700.0, "low": 4500.0, "close": 4600.0, "volume": 1000.0},
        }
        spliced, info = splice_twii_backfill_0050(bars_0050, bars_twii)
        self.assertTrue(info["applied"])
        self.assertEqual(info["backfilled_days"], 2)
        # 2008-05-02 -> 2008-11-20 跌幅應與 ^TWII 完全一致（-50.0%）
        ret_spliced = (spliced["2008-11-20"]["close"] / spliced["2008-05-02"]["close"]) - 1.0
        self.assertAlmostEqual(ret_spliced, -0.50, places=5)
        # 既有 0050 資料不可被覆蓋
        self.assertAlmostEqual(spliced["2009-01-05"]["close"], 32.0, places=5)

    def test_04_twd_appreciation_shock(self) -> None:
        rows = calc_twd_appreciation_shock([("70/30", 0.30), ("80/20", 0.20)], twd_appreciation_pct=10.0)
        self.assertAlmostEqual(rows[0]["portfolio_impact_pct"], -3.0, places=4)
        self.assertAlmostEqual(rows[1]["portfolio_impact_pct"], -2.0, places=4)


if __name__ == "__main__":
    unittest.main()
