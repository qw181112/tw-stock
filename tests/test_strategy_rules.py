"""Meridian 子午線 · 策略核心規則純邏輯單元測試（零外部套件、免網路）

涵蓋 9 大防呆群組：
1. RS 加減分與低流動性 59 分上限
2. 近 15 日除息含息價假破線豁免
3. 融資接刀高低價雙軌門檻（純標記不扣分）
4. 無 PE／虧損股與 ETF 區隔
5. 策略 A／B 移動停利與成本保本階梯
6. 大盤風險溫度計匯率／價差邊界與 10%–85% 上下限鎖定
7. 策略 B 籌碼金額制雙條件（3,000 萬＋當日量 1.5%）
8. 策略 B 緊鄰前波壓力扣 8 分、排序在後、且歸類 pressureWarning 不混入 coreWarning
9. 原型 ETF vs 槓桿／反向 ETF 停損分流
"""

import os
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

if "requests" not in sys.modules:
    try:
        import requests  # noqa: F401
    except ImportError:
        _req_stub = types.ModuleType("requests")
        _req_stub.get = MagicMock()
        sys.modules["requests"] = _req_stub

import pick_tracker
import scan_top100
import trade_assistant


def _make_fake_finmind_rows(closes, highs=None, lows=None, opens=None, vols_lots=None):
    """建立 FinMind TaiwanStockPrice 格式的假日線資料。"""
    n = len(closes)
    rows = []
    for i in range(n):
        c = float(closes[i])
        o = float(opens[i]) if opens is not None else round(c * 0.99, 2)
        h = float(highs[i]) if highs is not None else round(max(o, c) * 1.01, 2)
        lo = float(lows[i]) if lows is not None else round(min(o, c) * 0.99, 2)
        v_lots = float(vols_lots[i]) if vols_lots is not None else 2500.0
        rows.append(
            {
                "date": f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}",
                "open": o,
                "max": h,
                "min": lo,
                "close": c,
                "Trading_Volume": int(v_lots * 1000),
            }
        )
    return rows


def _mock_requests_response(rows):
    resp = MagicMock()
    resp.json.return_value = {"data": rows}
    return resp


class TestRsBonusAndLowLiquidityCap(unittest.TestCase):
    def test_calc_rs_bonus_tiers_and_etf_zero(self):
        # 雙強勢：RS5 >= 2 且 RS20 >= 3 -> +6
        bonus, tag = scan_top100.calc_rs_bonus(2.5, 4.0, 1.0, 0.2, False)
        self.assertEqual(bonus, 6)
        self.assertIn("相對強勢", tag)

        # 大盤重挫 <= -0.8% 且個股收紅/平盤 -> 逆勢抗跌 +6
        bonus, tag = scan_top100.calc_rs_bonus(0.5, 0.5, 0.0, -1.2, False)
        self.assertEqual(bonus, 6)
        self.assertEqual(tag, "逆勢抗跌")

        # 單邊達標 -> +3
        bonus, tag = scan_top100.calc_rs_bonus(0.5, 3.2, 0.2, 0.1, False)
        self.assertEqual(bonus, 3)
        self.assertEqual(tag, "")

        # 雙弱勢：RS5 <= -3 且 RS20 <= -5 -> -5
        bonus, tag = scan_top100.calc_rs_bonus(-3.5, -6.0, -1.0, 0.5, False)
        self.assertEqual(bonus, -5)

        # ETF 一律不加減分
        bonus, tag = scan_top100.calc_rs_bonus(-10.0, -15.0, -2.0, 1.0, True)
        self.assertEqual((bonus, tag), (0, ""))

    def test_low_liquidity_cap_59_not_broken_by_rs_bonus(self):
        # 建構 250 天多頭走勢（站上年線/季線、貼近買進區、收紅K），但最後一天低量 300 張
        closes = [100.0 + i * 0.05 for i in range(245)] + [112.0, 111.5, 111.2, 111.0, 112.0]
        opens = [c - 0.5 for c in closes]
        vols = [400] * 249 + [300]  # 300 張 < 1000 張低流動性（量比 0.75x 不觸發量縮窒息）
        rows = _make_fake_finmind_rows(closes, opens=opens, vols_lots=vols)
        meta = {"2330": {"name": "測試股", "cat": "TECH", "sector": "半導體", "subSector": "半導體"}}
        bench = {"taiexChg5Pct": -5.0, "taiexChg20Pct": -8.0, "taiexLastChgPct": -1.5}

        with patch("scan_top100.requests.get", return_value=_mock_requests_response(rows)):
            res = scan_top100.analyze_stock("2330", "測試股", meta, "2025-01-01", market_bench=bench)

        self.assertIsNotNone(res)
        self.assertLessEqual(res["score"], 59, "低流動性個股即使加上 RS +6 也不得突破 59 分上限")
        self.assertIn("低量", res["volSignal"])


class TestRecentExDivExemption(unittest.TestCase):
    def test_strategy_a_ex_div_gap_exempts_false_breakdown(self):
        pos = {"name": "台積電", "avgCost": 100.0, "strategy": "穩健", "stopLoss": 95.0}
        item = {
            "ma20": 98.0,
            "stopLoss": 95.0,
            "recentExDiv": {"date": "2026-12-10", "gap": 4.0},
        }
        # 現價 93.0 跌破防守 95.0 逾 2%，但含息價 93 + 4 = 97.0 > 95.0 -> 豁免
        level, status, _ = trade_assistant.evaluate_position_health("2330", pos, item, 93.0)
        self.assertEqual(level, "OK")
        self.assertIn("除息貼息觀察中", status)

        # 若現價 90.0，連含息價 94.0 也破防守 95.0 -> 照常觸發 ALERT
        level2, status2, _ = trade_assistant.evaluate_position_health("2330", pos, item, 90.0)
        self.assertEqual(level2, "ALERT")
        self.assertIn("急殺安全閥", status2)

    def test_strategy_b_ex_div_gap_exempts_10ma_break(self):
        pos = {"name": "強勢股", "avgCost": 100.0, "strategy": "強勢", "stopLoss": 96.0}
        item = {
            "ma5": 102.0,
            "ma10": 100.0,
            "breakoutStop": 96.0,
            "recentExDiv": {"date": "2026-12-10", "gap": 3.0},
        }
        # 現價 98.0 破 10MA (100)，但含息價 101.0 >= 100 -> 豁免
        level, status, _ = trade_assistant.evaluate_position_health("2454", pos, item, 98.0)
        self.assertEqual(level, "OK")
        self.assertIn("除息貼息觀察中", status)

        # 若現價 95.0，含息價 98.0 仍破 10MA -> 觸發全出 ALERT
        level2, status2, _ = trade_assistant.evaluate_position_health("2454", pos, item, 95.0)
        self.assertEqual(level2, "ALERT")
        self.assertIn("全出", status2)


class TestMarginKnifeDualTrack(unittest.TestCase):
    def test_dual_track_lots_and_amount_thresholds(self):
        # 低價股達 400 張且佔 5 日均量 >= 10% -> True
        self.assertTrue(scan_top100.evaluate_margin_knife(net5=-500, margin_net5=400, curr_px=25.0, avg_vol5_lots=3500))
        # 399 張且金額不足 2,500 萬 -> False
        self.assertFalse(scan_top100.evaluate_margin_knife(net5=-500, margin_net5=399, curr_px=25.0, avg_vol5_lots=3500))
        # 高價股（1,000 元）僅 25 張但金額達 2,500 萬且佔 5 日均量 12.5% -> True
        self.assertTrue(scan_top100.evaluate_margin_knife(net5=-100, margin_net5=25, curr_px=1000.0, avg_vol5_lots=200))
        # 佔 5 日均量不足 10% -> False
        self.assertFalse(scan_top100.evaluate_margin_knife(net5=-500, margin_net5=450, curr_px=50.0, avg_vol5_lots=5000))
        # 法人買超（net5 >= 0）-> False
        self.assertFalse(scan_top100.evaluate_margin_knife(net5=100, margin_net5=600, curr_px=50.0, avg_vol5_lots=2000))
        # ETF 豁免 -> False
        self.assertFalse(scan_top100.evaluate_margin_knife(net5=-800, margin_net5=1000, curr_px=50.0, avg_vol5_lots=2000, etf_mode=True))

    def test_margin_knife_pure_tag_does_not_deduct_score(self):
        items = [
            {
                "code": "2317",
                "price": 200.0,
                "volumeLots": 3000,
                "avgVol5Lots": 3000,
                "etfMode": False,
                "score": 82,
                "volSignal": "",
                "reasonText": "站穩年線",
                "isBreakout": False,
                "breakoutTier": "",
                "momentumScore": 0,
            }
        ]
        # net5 = -500（未達 heavy_sell -1000），但融資淨增 450 張觸發融資接刀
        chips = {"2317": {"f": [-300], "t": [-200]}}
        margin_map = {"2317": 450}
        scan_top100.apply_t86_chip_filter(items, chips, margin_net5_map=margin_map)
        self.assertTrue(items[0]["isMarginKnife"])
        self.assertEqual(items[0]["score"], 82, "融資接刀目前為純標記，不得扣減選股分數")


class TestNoPeAndEtfDistinction(unittest.TestCase):
    def test_no_pe_flag_distinguishes_loss_stock_from_etf(self):
        closes = [50.0 + i * 0.1 for i in range(60)]
        rows = _make_fake_finmind_rows(closes)
        # 建立超過 100 檔的模擬 val_map 讓 has_val_universe = True
        val_map = {f"{1000 + i}": {"pe": 15.0, "dy": 3.0, "pb": 1.5} for i in range(120)}
        val_map["3001"] = {"pe": None, "dy": 0.0, "pb": 1.2}  # 無 PE 虧損個股
        val_map["2330"] = {"pe": 20.5, "dy": 2.0, "pb": 5.0}  # 正常有 PE 個股
        val_map["0050"] = {"pe": None, "dy": 3.5, "pb": None}  # 原型 ETF

        meta = {
            "3001": {"name": "虧損股", "cat": "TECH", "sector": "電子", "subSector": "電子"},
            "2330": {"name": "台積電", "cat": "TECH", "sector": "半導體", "subSector": "半導體"},
            "0050": {"name": "元大台灣50", "cat": "ETF", "sector": "ETF", "subSector": "ETF"},
        }
        with patch("scan_top100.requests.get", return_value=_mock_requests_response(rows)):
            res_loss = scan_top100.analyze_stock("3001", "虧損股", meta, "2026-01-01", val_map=val_map)
            res_ok = scan_top100.analyze_stock("2330", "台積電", meta, "2026-01-01", val_map=val_map)
            res_etf = scan_top100.analyze_stock("0050", "元大台灣50", meta, "2026-01-01", val_map=val_map)

        self.assertTrue(res_loss["isNoPe"])
        self.assertFalse(res_ok["isNoPe"])
        self.assertFalse(res_etf["isNoPe"], "ETF 不得被誤標為無PE/虧損股")


class TestStrategyABTrailingStopLadder(unittest.TestCase):
    def test_strategy_a_take_profit_and_breakeven_ladder(self):
        # 獲利 +5% 尚未達 +8% -> 不提早拉保本，正常續抱
        pos = {"name": "穩健股", "avgCost": 100.0, "strategy": "穩健", "stopLoss": 92.0, "targetSell": 115.0}
        item = {"ma10": 103.0, "ma20": 101.0, "stopLoss": 92.0, "targetSell": 115.0, "volPeak60": 120.0}
        lvl, st, _ = trade_assistant.evaluate_position_health("2317", pos, item, 105.0)
        self.assertEqual(lvl, "OK")
        self.assertIn("站穩月線續抱", st)

        # 10MA 正乖離 >= +8% -> ACTION 減碼 50% 落袋
        lvl2, st2, _ = trade_assistant.evaluate_position_health("2317", pos, item, 112.0)
        self.assertEqual(lvl2, "ACTION")
        self.assertIn("減碼50%", st2)

        # 獲利 >= +8%（尚未達目標與乖離）-> 防守上移成本保本
        item_calm = {"ma10": 105.0, "ma20": 102.0, "stopLoss": 92.0, "targetSell": 125.0, "volPeak60": 130.0}
        lvl3, st3, _ = trade_assistant.evaluate_position_health("2317", pos, item_calm, 108.5)
        self.assertEqual(lvl3, "OK")
        self.assertIn("防守上移成本保本", st3)

        # 已減碼 (halfSold=True) 回測成本 -> ALERT
        pos_half = dict(pos, halfSold=True)
        lvl4, st4, _ = trade_assistant.evaluate_position_health("2317", pos_half, item_calm, 100.1)
        self.assertEqual(lvl4, "ALERT")
        self.assertIn("成本保本線", st4)

    def test_strategy_b_overheat_5ma_and_10ma_rules(self):
        pos = {"name": "突破股", "avgCost": 100.0, "strategy": "強勢", "stopLoss": 96.0}
        item = {"ma5": 108.0, "ma10": 102.0, "breakoutStop": 96.0, "keyBullLow20": 97.0}

        # 10MA 正乖離 >= +15% -> 過熱停利
        lvl, st, _ = trade_assistant.evaluate_position_health("2382", pos, item, 118.0)
        self.assertEqual(lvl, "ACTION")
        self.assertIn("過熱停利", st)

        # 跌破 5MA 但守住 10MA -> 減碼 50%+保本
        lvl2, st2, _ = trade_assistant.evaluate_position_health("2382", pos, item, 105.0)
        self.assertEqual(lvl2, "ACTION")
        self.assertIn("跌破5MA", st2)

        # 跌破 10MA -> 全出 ALERT
        lvl3, st3, _ = trade_assistant.evaluate_position_health("2382", pos, item, 101.0)
        self.assertEqual(lvl3, "ALERT")
        self.assertIn("全出", st3)


class TestThermometerBoundaries(unittest.TestCase):
    def test_fx_penalty_spread_bonus_and_clamps(self):
        # 1) 中性震盪 (50%) + 匯率 >= 32.9 -> 下調 10% (55-70 -> 45-60)
        txt, cap, _ = trade_assistant.get_thermometer_info(
            {"breadth": {"total": 100, "aboveMa20Count": 50}},
            {"usdTwd": 32.95, "txSpread": 50, "txDayDate": "2026-12-15", "latestMarketDate": "2026-12-15"},
        )
        self.assertIn("45%–60%", txt)
        self.assertAlmostEqual(cap, 0.60)

        # 2) 偏多順勢 (80%) + 匯率 < 32.9 且正價差 > +30 -> 上調 5% 但上限鎖 85%
        txt2, cap2, _ = trade_assistant.get_thermometer_info(
            {"breadth": {"total": 100, "aboveMa20Count": 80}},
            {"usdTwd": 32.50, "txSpread": 45, "txDayDate": "2026-12-15", "latestMarketDate": "2026-12-15"},
        )
        self.assertIn("75%–85%", txt2)
        self.assertLessEqual(cap2, 0.85)

        # 3) 極端偏空 (10%) + 匯率 >= 32.9 -> 下限鎖 10%–20%，不可扣成負值
        txt3, cap3, _ = trade_assistant.get_thermometer_info(
            {"breadth": {"total": 100, "aboveMa20Count": 10}},
            {"usdTwd": 33.20, "txSpread": -120, "txDayDate": "2026-12-15", "latestMarketDate": "2026-12-15"},
        )
        self.assertIn("10%–20%", txt3)
        self.assertAlmostEqual(cap3, 0.20)

        # 同步驗證 pick_tracker.calc_thermo_range 極端偏空下限
        lo, hi, regime = pick_tracker.calc_thermo_range(10.0, 33.20, -120.0)
        self.assertEqual((lo, hi, regime), (10, 20, "偏空防守"))


class TestStrategyBChipAmountDualCondition(unittest.TestCase):
    def test_high_price_pass_low_price_and_low_ratio_fail(self):
        base = lambda code, px, vol: {
            "code": code,
            "price": px,
            "volumeLots": vol,
            "avgVol5Lots": vol,
            "etfMode": False,
            "score": 75,
            "volSignal": "",
            "reasonText": "",
            "isBreakout": True,
            "breakoutTier": "CANDIDATE",
            "momentumScore": 60,
            "breakoutReasons": "站穩月線轉強候補",
        }
        items = [
            base("3661", 1000.0, 1500),  # 高價股：買超 30 張 = 3,000 萬，佔比 2.0% >= 1.5% -> 過關
            base("2609", 20.0, 2000),    # 低價股：買超 500 張 = 1,000 萬 < 3,000 萬 -> 淘汰
            base("2330", 1000.0, 5000),  # 高價股：買超 30 張 = 3,000 萬，但佔比 0.6% < 1.5% -> 淘汰
        ]
        chips = {
            "3661": {"f": [20], "t": [10]},
            "2609": {"f": [300], "t": [200]},
            "2330": {"f": [20], "t": [10]},
        }
        scan_top100.apply_t86_chip_filter(items, chips)

        self.assertTrue(items[0]["isBreakout"])
        self.assertEqual(items[0]["momentumScore"], 85)  # 60 + 25 (外資投信同步買超)
        self.assertFalse(items[1]["isBreakout"])
        self.assertEqual(items[1]["momentumScore"], 0)
        self.assertFalse(items[2]["isBreakout"])
        self.assertEqual(items[2]["momentumScore"], 0)


class TestStrategyBPressureWarningIsolationAndSort(unittest.TestCase):
    def test_pressure_deducts_8_and_isolates_from_core_warning(self):
        # 建構 70 日多頭突破股，第 10 天故意放爆量且高點設在 curr * 1.03（+3% 落在 0.5% ~ 5.0%）
        closes = [100.0 + i * 0.2 for i in range(69)] + [116.5]
        opens = [c - 0.3 for c in closes]
        highs = [c + 0.4 for c in closes]
        lows = [c - 0.5 for c in closes]
        vols = [2000] * 69 + [4500]  # 最後一天量比 2.25x，收盤創 20 日新高

        # 對照組 A：無前波壓力（爆量日在遠低處）
        highs_clean = list(highs)
        vols_clean = list(vols)
        vols_clean[10] = 9000
        highs_clean[10] = 105.0  # 低於 curr -> volPeakDistPct <= 0

        # 實驗組 B：緊鄰前波壓力（爆量日高點在 116.5 * 1.03 = 120.0）
        highs_press = list(highs)
        vols_press = list(vols)
        vols_press[10] = 9000
        highs_press[10] = 120.0  # +3.0%

        meta = {"2382": {"name": "廣達", "cat": "TECH", "sector": "電腦", "subSector": "電腦"}}
        rows_clean = _make_fake_finmind_rows(closes, highs=highs_clean, lows=lows, opens=opens, vols_lots=vols_clean)
        rows_press = _make_fake_finmind_rows(closes, highs=highs_press, lows=lows, opens=opens, vols_lots=vols_press)

        with patch("scan_top100.requests.get", return_value=_mock_requests_response(rows_clean)):
            res_clean = scan_top100.analyze_stock("2382", "廣達", meta, "2026-01-01")
        with patch("scan_top100.requests.get", return_value=_mock_requests_response(rows_press)):
            res_press = scan_top100.analyze_stock("2382", "廣達", meta, "2026-01-01")

        self.assertTrue(res_clean["isBreakout"])
        self.assertTrue(res_press["isBreakout"])
        self.assertEqual(res_clean["momentumScore"] - res_press["momentumScore"], 8)
        self.assertIn("⚠️ 緊鄰前波壓力", res_press["breakoutReasons"])

        # 驗證 pack_pick 歸類於 pressureWarning 且不混入 coreWarning
        packed = pick_tracker.pack_pick(res_press, for_breakout=True)
        self.assertTrue(packed["pressureWarning"])
        self.assertFalse(packed["coreWarning"])

        # 驗證排序：緊鄰前波壓力者排在無警示股之後
        snap = pick_tracker.build_snapshot_from_top100(
            {
                "strategyVersion": "v6.1",
                "macro": {"latestMarketDate": "2026-12-15", "usdTwd": 32.5, "txSpread": 10},
                "breadth": {"total": 2, "aboveMa20Count": 2},
                "items": [
                    dict(res_press, code="1111", momentumScore=95),
                    dict(res_clean, code="2222", momentumScore=70),
                ],
            }
        )
        self.assertEqual([x["code"] for x in snap["strategyB"]], ["2222", "1111"])


class TestProtoVsLeveragedEtfStopLoss(unittest.TestCase):
    def test_proto_etf_exempt_but_leveraged_and_inverse_not_exempt(self):
        self.assertTrue(trade_assistant._is_proto_etf("0050", "元大台灣50"))
        self.assertTrue(trade_assistant._is_proto_etf("00878", "國泰永續高股息"))
        self.assertFalse(trade_assistant._is_proto_etf("00631L", "元大台灣50正2"))
        self.assertFalse(trade_assistant._is_proto_etf("00632R", "元大台灣50反1"))
        self.assertFalse(trade_assistant._is_proto_etf("00675L", "富邦臺灣加權正2"))

        # 原型 ETF 0050 即使跌破成本 15% 仍永不停損
        lvl_proto, st_proto, _ = trade_assistant.evaluate_position_health(
            "0050",
            {"name": "元大台灣50", "avgCost": 200.0, "strategy": "穩健", "stopLoss": 185.0},
            {"safeBuyLow": 175.0, "safeBuyHigh": 185.0, "stopLoss": 185.0},
            170.0,
        )
        self.assertEqual(lvl_proto, "OK")
        self.assertIn("ETF", st_proto)

        # 槓桿 ETF 00631L 跌破防守價不得豁免，必須觸發 ALERT
        lvl_lev, st_lev, _ = trade_assistant.evaluate_position_health(
            "00631L",
            {"name": "元大台灣50正2", "avgCost": 200.0, "strategy": "穩健", "stopLoss": 185.0},
            {"stopLoss": 185.0, "ma20": 195.0},
            175.0,
        )
        self.assertEqual(lvl_lev, "ALERT")

        # 反向 ETF 00632R 跌破防守價同樣必須觸發 ALERT
        lvl_inv, st_inv, _ = trade_assistant.evaluate_position_health(
            "00632R",
            {"name": "元大台灣50反1", "avgCost": 25.0, "strategy": "穩健", "stopLoss": 23.5},
            {"stopLoss": 23.5, "ma20": 24.2},
            22.0,
        )
        self.assertEqual(lvl_inv, "ALERT")


if __name__ == "__main__":
    unittest.main()
