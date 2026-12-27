#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tests/test_batch2_risk_guards.py - Batch 2 實盤風控與記帳回歸測試（#04/#05/#08/#11/#12/#14/#26/#27）"""

from __future__ import annotations

import math
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import intraday_sentinel as sent
import trade_assistant as ta

TZ_TW = timezone(timedelta(hours=8))


class TestBatch2RiskGuards(unittest.TestCase):
    def test_01_breakeven_lock_persists_across_pullback_and_resets_on_reentry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "sentinel_state.json"
            store = sent.SentinelStateStore(path=str(state_file))
            self.assertFalse(store.is_breakeven_locked("2330", "2026-12-10"))

            # 曾達 +8% 鎖定保本並存檔
            self.assertTrue(store.mark_breakeven_locked("2330", "2026-12-10", 100.0))
            store.save()

            # 模擬重啟哨兵＋跨日：保本鎖定仍保留（#04 只升不降）
            store2 = sent.SentinelStateStore(path=str(state_file))
            store2._ensure_date("2026-12-28")
            self.assertTrue(store2.is_breakeven_locked("2330", "2026-12-10"))

            # 價格回落至 +6%（106），有 breakeven_locked=True 仍守成本 100 而非退回 93
            pos = {"avgCost": 100.0, "stopLoss": 93.0, "halfSold": False, "entryDate": "2026-12-10"}
            eff_stop, is_be = sent.calc_effective_stop(pos, {}, 106.0, is_breakout=False, is_etf=False, breakeven_locked=True)
            self.assertEqual(eff_stop, 100.0)
            self.assertTrue(is_be)

            # #26 只升不降：若原防守價 110 已高於成本 100，絕不降回 100
            pos_hi = {"avgCost": 100.0, "stopLoss": 110.0, "halfSold": True, "entryDate": "2026-12-10"}
            eff_hi, _ = sent.calc_effective_stop(pos_hi, {}, 115.0, is_breakout=False, is_etf=False, breakeven_locked=True)
            self.assertEqual(eff_hi, 110.0)

            # 清倉後以新日期重新建倉不得沿用舊部位鎖定
            self.assertFalse(store2.is_breakeven_locked("2330", "2026-12-28"))
            self.assertTrue(store2.prune_closed_positions(set()))

    def test_02_exdiv_exemption_requires_entry_before_exdiv_date(self) -> None:
        rec_ex = {"date": "2026-12-20", "gap": 5.0}
        pos_before = {"avgCost": 100.0, "stopLoss": 95.0, "shares": 100, "entryDate": "2026-12-15"}
        pos_after = {"avgCost": 100.0, "stopLoss": 95.0, "shares": 100, "entryDate": "2026-12-22"}
        item = {"code": "2317", "name": "鴻海", "stopLoss": 95.0, "recentExDiv": rec_ex}
        quote = {"price": 92.0, "chgPct": -3.0}

        # 除息前買進：含息價 92+5=97 > 95 → 豁免破線警報
        self.assertTrue(sent._is_eligible_for_exdiv_exempt(pos_before, rec_ex))
        al_before = sent.evaluate_position_alerts("2317", pos_before, item, quote)
        self.assertFalse(any(a["alertType"] == "STOP_CRASH" for a in al_before))

        # 除息後才買進：不享豁免 → 觸發破防逾 2% 急殺警報
        self.assertFalse(sent._is_eligible_for_exdiv_exempt(pos_after, rec_ex))
        al_after = sent.evaluate_position_alerts("2317", pos_after, item, quote)
        self.assertTrue(any(a["alertType"] == "STOP_CRASH" for a in al_after))

        # trade_assistant.evaluate_position_health 同步一致
        lvl_b, st_b, _ = ta.evaluate_position_health("2317", pos_before, item, 92.0)
        lvl_a, st_a, _ = ta.evaluate_position_health("2317", pos_after, item, 92.0)
        self.assertIn("除息", st_b)
        self.assertEqual(lvl_a, "ALERT")
        self.assertNotIn("除息", st_a)

    def test_03_missing_live_quote_and_target_price_alignment(self) -> None:
        journal = {
            "feeDiscount": 0.6,
            "minFee": 1,
            "positions": {
                "2330": {
                    "code": "2330",
                    "name": "台積電",
                    "strategy": "穩健",
                    "shares": 10,
                    "avgCost": 1000.0,
                    "stopLoss": 950.0,
                    "targetSell": 1100.0,
                    "entryDate": "2026-12-10",
                }
            },
        }
        top100 = {
            "items": [
                {
                    "code": "2330",
                    "name": "台積電",
                    "price": 1020.0,
                    "stopLoss": 950.0,
                    "targetSell": 1200.0,
                }
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            store = sent.SentinelStateStore(path=str(Path(tmp) / "st.json"))
            with mock.patch.object(sent, "load_journal", return_value=journal), \
                 mock.patch.object(sent, "load_top100", return_value=(top100, {"2330": top100["items"][0]}, {}, {})), \
                 mock.patch.object(sent, "fetch_live_quotes_batch", return_value={}), \
                 mock.patch.object(sent, "get_fugle_api_key", return_value=""):
                snap = sent.build_dashboard_snapshot(
                    now_tw=datetime(2026, 12, 24, 10, 30, tzinfo=TZ_TW),
                    trigger_alerts=False,
                    state_store=store,
                    include_candidates=False,
                )
        row = snap["holdings"][0]
        # #08 缺即時價不可顯示「守穩續抱」
        self.assertTrue(row["quoteMissing"])
        self.assertIn("缺即時價", row["statusLabel"])
        self.assertEqual(row["statusTone"], "warn")
        # #27 目標價與警報一致（取帳本設定之 1100.0，而非 max(1100, 1200)）
        self.assertEqual(row["targetSell"], 1100.0)

    def test_04_half_sold_35pct_threshold_and_sell_price_validation(self) -> None:
        # #12 賣出 10% 不標 halfSold；累計賣出 40% (>= 35%) 才標 halfSold，且 _replay_trades 一致
        trades = [
            {"action": "BUY", "code": "2330", "name": "台積電", "strategy": "穩健", "shares": 100, "price": 100.0, "fee": 10, "time": "2026-12-10 10:00"},
            {"action": "SELL", "code": "2330", "name": "台積電", "strategy": "穩健", "shares": 10, "price": 105.0, "fee": 1, "tax": 3, "time": "2026-12-11 10:00"},
        ]
        j1 = ta.rebuild_journal_from_trades({"initialCapital": 200000.0, "trades": list(trades)})
        self.assertFalse(j1["positions"]["2330"].get("halfSold", False))

        trades.append(
            {"action": "SELL", "code": "2330", "name": "台積電", "strategy": "穩健", "shares": 30, "price": 108.0, "fee": 3, "tax": 9, "time": "2026-12-12 10:00"}
        )
        j2 = ta.rebuild_journal_from_trades({"initialCapital": 200000.0, "trades": list(trades)})
        self.assertTrue(j2["positions"]["2330"].get("halfSold", False))

        # #11 賣出價 0 / 負數 / NaN / Inf 必須被攔截
        fake_journal = {
            "initialCapital": 200000.0,
            "cashBalance": 190000.0,
            "feeDiscount": 0.6,
            "minFee": 1,
            "positions": {"2330": {"code": "2330", "name": "台積電", "shares": 10, "avgCost": 100.0, "totalFee": 1}},
            "trades": [],
        }
        for bad_px in (0.0, -50.0, float("nan"), float("inf")):
            with mock.patch.object(ta, "load_journal", return_value=fake_journal), \
                 mock.patch.object(ta, "save_journal") as mock_save:
                ta.cmd_sell(types.SimpleNamespace(code="2330", shares=5, price=bad_px, note=""))
                mock_save.assert_not_called()

        # #14 槓桿／反向 ETF 不得視為原型 ETF
        self.assertTrue(ta._is_proto_etf("0050", "元大台灣50"))
        self.assertFalse(ta._is_proto_etf("00631L", "元大台灣50正2"))
        self.assertFalse(ta._is_proto_etf("00632R", "元大台灣50反1"))


if __name__ == "__main__":
    unittest.main()
