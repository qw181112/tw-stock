#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
富果 Fugle 共用報價模組 ＋ 盤中三層報價降級 ＋ 純 Python 零額度盤中哨兵 單元測試
"""

import json
import os
import tempfile
import threading
import unittest
import urllib.request
from datetime import datetime
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import fugle_quote
import intraday_sentinel as sentinel
import sentinel_dashboard
import trade_assistant


class TestFugleQuote(unittest.TestCase):
    def test_parse_fugle_quote_payload_normal_and_book_fallback(self):
        payload = {
            "date": "2026-12-21",
            "symbol": "2330",
            "name": "台積電",
            "referencePrice": 1000.0,
            "previousClose": 1000.0,
            "openPrice": 1005.0,
            "highPrice": 1020.0,
            "lowPrice": 998.0,
            "lastPrice": 1015.0,
            "change": 15.0,
            "changePercent": 1.5,
            "lastUpdated": 1797822600000000,
            "bids": [{"price": 1010.0, "size": 20}],
            "asks": [{"price": 1015.0, "size": 15}],
            "total": {"tradeVolume": 18200},
        }
        q = fugle_quote.parse_fugle_quote_payload(payload)
        self.assertIsNotNone(q)
        self.assertEqual(q["code"], "2330")
        self.assertEqual(q["price"], 1015.0)
        self.assertEqual(q["prevClose"], 1000.0)
        self.assertEqual(q["chgPct"], 1.5)
        self.assertEqual(q["volLots"], 18200)
        self.assertEqual(q["bestBid"], 1010.0)
        self.assertEqual(q["bestAsk"], 1015.0)
        self.assertEqual(q["source"], "Fugle 富果即時")

        # 盤中尚無成交價時自動退回五檔買價
        book_only = {
            "date": "2026-12-21",
            "symbol": "2454",
            "name": "聯發科",
            "referencePrice": 1200.0,
            "bids": [{"price": 1210.0, "size": 5}],
            "asks": [{"price": 1215.0, "size": 8}],
        }
        q2 = fugle_quote.parse_fugle_quote_payload(book_only)
        self.assertEqual(q2["price"], 1210.0)
        self.assertEqual(q2["source"], "Fugle 富果五檔即時")

    def test_get_fugle_api_key_ignores_comments(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            key_file = os.path.join(tmpdir, ".fugle_key")
            with open(key_file, "w", encoding="utf-8") as f:
                f.write("# 個人富果免費金鑰\n\n  TEST_FUGLE_KEY_123  \n")
            self.assertEqual(fugle_quote.get_fugle_api_key(tmpdir), "TEST_FUGLE_KEY_123")

    def test_trade_assistant_three_tier_fallback(self):
        fake_fugle = {
            "2330": {"code": "2330", "name": "台積電", "price": 1050.0, "source": "Fugle 富果即時"}
        }
        fake_yahoo = {
            "2454": {"code": "2454", "name": "聯發科", "price": 1300.0, "source": "Yahoo 備援(.TW)"}
        }
        with patch.object(trade_assistant, "_fetch_fugle_quotes_batch", return_value=fake_fugle) as m_fugle, \
             patch.object(trade_assistant, "http_get_json", side_effect=RuntimeError("MIS blocked")), \
             patch.object(trade_assistant, "fetch_yahoo_quote", side_effect=lambda c, m=None: fake_yahoo.get(c)):
            res = trade_assistant.fetch_live_quotes_batch(["2330", "2454"])
            m_fugle.assert_called_once()
            self.assertEqual(res["2330"]["source"], "Fugle 富果即時")
            self.assertEqual(res["2454"]["source"], "Yahoo 備援(.TW)")


class TestIntradaySentinel(unittest.TestCase):
    def test_sentinel_time_window_rules(self):
        tz = sentinel.TZ_TW
        # 2026-12-21 為週一
        self.assertFalse(sentinel.is_within_sentinel_window(datetime(2026, 12, 21, 9, 14, tzinfo=tz)))
        self.assertTrue(sentinel.is_within_sentinel_window(datetime(2026, 12, 21, 9, 15, tzinfo=tz)))
        self.assertTrue(sentinel.is_within_sentinel_window(datetime(2026, 12, 21, 13, 25, tzinfo=tz)))
        self.assertFalse(sentinel.is_within_sentinel_window(datetime(2026, 12, 21, 13, 26, tzinfo=tz)))
        # 2026-12-19 為週六
        self.assertFalse(sentinel.is_within_sentinel_window(datetime(2026, 12, 19, 10, 30, tzinfo=tz)))

    def test_proto_etf_never_triggers_stop_alert(self):
        pos = {"name": "元大台灣50", "shares": 500, "avgCost": 180.0, "stopLoss": 170.0, "strategy": "ETF"}
        quote = {"price": 140.0, "chgPct": -5.0}
        alerts = sentinel.evaluate_position_alerts("0050", pos, {}, quote)
        self.assertEqual(alerts, [])

    def test_steady_position_two_tier_stop_and_exdiv_exempt(self):
        pos = {"name": "台積電", "shares": 20, "avgCost": 1000.0, "stopLoss": 950.0, "strategy": "穩健"}
        # 破防 1%（940.5）：0%–2% 盤中靜音，留待 13:05 確認
        alerts_mild = sentinel.evaluate_position_alerts("2330", pos, {}, {"price": 940.5, "chgPct": -2.0})
        self.assertEqual([a["alertType"] for a in alerts_mild], [])

        # 破防逾 2%（930.0 <= 950 * 0.98 = 931.0）：立刻觸發急殺安全閥
        alerts_crash = sentinel.evaluate_position_alerts("2330", pos, {}, {"price": 930.0, "chgPct": -4.0})
        self.assertIn("STOP_CRASH", [a["alertType"] for a in alerts_crash])

        # 近 15 日除息豁免：息值 25 元，含息價 955 > 950，不觸發假破防
        item_ex = {"recentExDiv": {"date": "2026-12-18", "gap": 25.0}}
        alerts_ex = sentinel.evaluate_position_alerts("2330", pos, item_ex, {"price": 930.0, "chgPct": -4.0})
        self.assertNotIn("STOP_CRASH", [a["alertType"] for a in alerts_ex])

    def test_loss_limit_3000_triggers_alert(self):
        # 100 股買在 500（成本 50,000），跌到 471（虧約 2,900+ 含稅費）→ 逼近 3,000 上限即響
        pos = {"name": "測試股", "shares": 100, "avgCost": 500.0, "stopLoss": 450.0, "strategy": "穩健"}
        alerts = sentinel.evaluate_position_alerts("2317", pos, {}, {"price": 471.0, "chgPct": -2.5})
        self.assertIn("LOSS_LIMIT", [a["alertType"] for a in alerts])

    def test_take_profit_steady_and_breakout(self):
        # 穩健股觸及 10MA 乖離 >= +8%（正報酬）觸發減碼 50%
        pos_a = {"name": "穩健股", "shares": 50, "avgCost": 100.0, "targetSell": 120.0, "strategy": "穩健", "halfSold": False}
        item_a = {"ma10": 100.0}
        alerts_a = sentinel.evaluate_position_alerts("2308", pos_a, item_a, {"price": 108.5, "chgPct": 3.0})
        self.assertIn("TAKE_PROFIT", [a["alertType"] for a in alerts_a])

        # 已減半（halfSold=True）不重複觸發穩健減碼通知
        pos_a["halfSold"] = True
        alerts_a2 = sentinel.evaluate_position_alerts("2308", pos_a, item_a, {"price": 108.5, "chgPct": 3.0})
        self.assertNotIn("TAKE_PROFIT", [a["alertType"] for a in alerts_a2])

        # 強勢股 10MA 乖離 >= +15% 觸發過熱停利
        pos_b = {"name": "強勢股", "shares": 30, "avgCost": 100.0, "strategy": "強勢"}
        item_b = {"ma10": 100.0}
        alerts_b = sentinel.evaluate_position_alerts("3017", pos_b, item_b, {"price": 116.0, "chgPct": 5.0})
        self.assertIn("TAKE_PROFIT", [a["alertType"] for a in alerts_b])

    def test_market_washout_leader_and_index_and_0050(self):
        # 2330 開高翻黑且自日高回落 >= 2.5%；2454 單日重挫 >= 3%
        quotes = {
            "2330": {"price": 995.0, "prevClose": 1000.0, "open": 1010.0, "high": 1025.0, "low": 992.0, "chgPct": -0.5},
            "2454": {"price": 1160.0, "prevClose": 1200.0, "open": 1190.0, "high": 1195.0, "low": 1158.0, "chgPct": -3.33},
            "0050": {"price": 195.0, "prevClose": 198.0, "open": 199.0, "high": 199.5, "low": 194.5, "chgPct": -1.52},
        }
        idx_q = {"price": 22500.0, "prevClose": 22700.0, "open": 22800.0, "high": 22920.0, "low": 22480.0, "chgPct": -0.88}
        alerts = sentinel.evaluate_market_washout_alerts(quotes, index_quote=idx_q)
        keys = {(a["code"], a["alertType"]) for a in alerts}
        self.assertIn(("2330", "LEADER_WASHOUT"), keys)
        self.assertIn(("2454", "LEADER_WASHOUT"), keys)
        self.assertIn(("IX0001", "MARKET_WASHOUT"), keys)
        # 已有 IX0001 觸發時不重複發 0050 代理警報
        self.assertNotIn(("0050", "MARKET_WASHOUT"), keys)

        # 無 IX0001 時由 0050 代理觸發
        alerts_no_idx = sentinel.evaluate_market_washout_alerts({"0050": quotes["0050"]}, index_quote=None)
        self.assertEqual([(a["code"], a["alertType"]) for a in alerts_no_idx], [("0050", "MARKET_WASHOUT")])

    def test_daily_once_dedup_and_upgrade_allowed(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = os.path.join(tmpdir, "sentinel_state.json")
            store = sentinel.SentinelStateStore(state_path)
            a1 = [{"code": "2330", "alertType": "TAKE_PROFIT", "title": "t1", "message": "m1"}]
            # 同日首次通過
            self.assertEqual(len(store.filter_new_alerts(a1, "2026-12-21")), 1)
            store.save()
            # 同日重載後重複同類型被擋掉
            store2 = sentinel.SentinelStateStore(state_path)
            self.assertEqual(len(store2.filter_new_alerts(a1, "2026-12-21")), 0)
            # 不同類型升級警報（STOP_CRASH）照常放行
            a2 = [{"code": "2330", "alertType": "STOP_CRASH", "title": "t2", "message": "m2"}]
            self.assertEqual(len(store2.filter_new_alerts(a2, "2026-12-21")), 1)
            # 隔日自動重置
            self.assertEqual(len(store2.filter_new_alerts(a1, "2026-12-22")), 1)

    def test_p0_breakeven_stop_elevation_for_half_sold_and_alert(self):
        # 2412 中華電已減半（均價 158.50、原始防守 149.90）→ 有效防守應上移至 158.50 保本
        pos = {"name": "中華電", "shares": 100, "avgCost": 158.5, "stopLoss": 149.9, "strategy": "穩健", "halfSold": True}
        eff, is_be = sentinel.calc_effective_stop(pos, {}, curr=172.5, is_breakout=False, is_etf=False)
        self.assertEqual(eff, 158.5)
        self.assertTrue(is_be)

        # 跌破保本價 158.50 逾 2%（155.0 <= 158.5 * 0.98 = 155.33）必須觸發急殺安全閥（即使還在 149.90 之上）
        alerts_crash = sentinel.evaluate_position_alerts("2412", pos, {}, {"price": 155.0, "chgPct": -3.0})
        self.assertIn("STOP_CRASH", [a["alertType"] for a in alerts_crash])

        # 破保本 1%（157.0）盤中靜音留尾盤
        alerts_mild = sentinel.evaluate_position_alerts("2412", pos, {}, {"price": 157.0, "chgPct": -1.0})
        self.assertNotIn("STOP_CRASH", [a["alertType"] for a in alerts_mild])

    def test_p1_preview_mode_syncs_banner_and_alert_panel(self):
        # 盤後 17:45 檢視模式：若洗盤條件成立，washoutActive 與 alerts（isPreview=True）必須同步一致
        fake_quotes = {
            "2330": {"code": "2330", "name": "台積電", "price": 2195.0, "prevClose": 2125.0, "open": 2160.0, "high": 2200.0, "low": 2145.0, "chgPct": 3.29, "source": "Fugle 富果即時"},
            "2454": {"code": "2454", "name": "聯發科", "price": 3830.0, "prevClose": 3630.0, "open": 3650.0, "high": 3850.0, "low": 3615.0, "chgPct": 5.51, "source": "Fugle 富果即時"},
            "0050": {"code": "0050", "name": "元大台灣50", "price": 93.15, "prevClose": 90.0, "open": 90.5, "high": 93.3, "low": 91.2, "chgPct": 3.5, "source": "Fugle 富果即時"},
        }
        with tempfile.TemporaryDirectory() as tmpdir, \
             patch.object(sentinel, "load_top100", return_value=({"macro": {"latestMarketDate": "2026-12-21"}, "items": []}, {}, {"latestMarketDate": "2026-12-21"}, "test")), \
             patch.object(sentinel, "load_journal", return_value={"positions": {}}), \
             patch.object(sentinel, "fetch_live_quotes_batch", return_value=fake_quotes), \
             patch.object(sentinel, "get_fugle_api_key", return_value=""):
            store = sentinel.SentinelStateStore(os.path.join(tmpdir, "state.json"))
            snap = sentinel.build_dashboard_snapshot(
                now_tw=datetime(2026, 12, 21, 17, 45, tzinfo=sentinel.TZ_TW),
                state_store=store,
                notify=False,
                trigger_alerts=True,
                include_candidates=False,
                log_path=os.path.join(tmpdir, "alerts.md"),
            )
            self.assertFalse(snap["meta"]["inWindow"])
            self.assertTrue(snap["meta"]["washoutActive"])
            self.assertEqual(len(snap["alerts"]), 1)
            self.assertTrue(snap["alerts"][0]["isPreview"])

    def test_p2_align_tw_tick_sizes(self):
        # 千元股 6446（Tick=5）：1176.4 -> 1,175；1262.4 -> 1,260
        self.assertEqual(sentinel.align_tw_tick(1176.4, is_etf=False), (1175.0, "1,175"))
        self.assertEqual(sentinel.align_tw_tick(1262.4, is_etf=False), (1260.0, "1,260"))
        # 百元股 3715（Tick=0.5）：143.8 -> 144.0；153.2 -> 153.0
        self.assertEqual(sentinel.align_tw_tick(143.8, is_etf=False), (144.0, "144.0"))
        self.assertEqual(sentinel.align_tw_tick(153.2, is_etf=False), (153.0, "153.0"))
        # 50元以下個股（Tick=0.05）與 ETF >=50（Tick=0.05）
        self.assertEqual(sentinel.align_tw_tick(47.63, is_etf=False), (47.65, "47.65"))
        self.assertEqual(sentinel.align_tw_tick(93.14, is_etf=True), (93.15, "93.15"))

    def test_dashboard_snapshot_includes_candidates_without_alerts(self):
        fake_top100 = {
            "macro": {"latestMarketDate": "2026-12-21"},
            "items": [
                {
                    "code": "2308", "name": "台達電", "market": "TWSE", "price": 400.0,
                    "score": 88, "volSignal": "", "safeBuyLow": 395.0, "safeBuyHigh": 405.0,
                    "stopLoss": 380.0, "isBreakout": False,
                },
                {
                    "code": "3017", "name": "奇鋐", "market": "TWSE", "price": 650.0,
                    "score": 72, "volSignal": "", "isBreakout": True, "breakoutTier": "MAIN",
                    "momentumScore": 91, "breakoutReasons": "帶量創 20 日新高", "breakoutStop": 620.0,
                },
            ],
        }
        fake_by_code = {x["code"]: x for x in fake_top100["items"]}
        fake_quotes = {
            "2330": {"code": "2330", "name": "台積電", "price": 1000.0, "prevClose": 1000.0, "open": 1000.0, "high": 1005.0, "low": 998.0, "chgPct": 0.0, "source": "Fugle 富果即時"},
            "2454": {"code": "2454", "name": "聯發科", "price": 1200.0, "prevClose": 1200.0, "open": 1200.0, "high": 1205.0, "low": 1195.0, "chgPct": 0.0, "source": "Fugle 富果即時"},
            "0050": {"code": "0050", "name": "元大台灣50", "price": 190.0, "prevClose": 190.0, "open": 190.0, "high": 191.0, "low": 189.5, "chgPct": 0.0, "source": "Fugle 富果即時"},
            "2308": {"code": "2308", "name": "台達電", "price": 400.0, "prevClose": 402.0, "chgPct": -0.5, "source": "Fugle 富果即時"},
            "3017": {"code": "3017", "name": "奇鋐", "price": 660.0, "prevClose": 650.0, "chgPct": 1.54, "source": "Fugle 富果即時"},
        }
        with tempfile.TemporaryDirectory() as tmpdir, \
             patch.object(sentinel, "load_top100", return_value=(fake_top100, fake_by_code, fake_top100["macro"], "test")), \
             patch.object(sentinel, "load_journal", return_value={"positions": {}}), \
             patch.object(sentinel, "fetch_live_quotes_batch", return_value=fake_quotes), \
             patch.object(sentinel, "get_fugle_api_key", return_value=""):
            store = sentinel.SentinelStateStore(os.path.join(tmpdir, "state.json"))
            snap = sentinel.build_dashboard_snapshot(
                now_tw=datetime(2026, 12, 21, 10, 30, tzinfo=sentinel.TZ_TW),
                state_store=store,
                notify=False,
                trigger_alerts=True,
                include_candidates=True,
                log_path=os.path.join(tmpdir, "alerts.md"),
            )
            self.assertEqual(snap["candidates"]["steady"][0]["code"], "2308")
            self.assertEqual(snap["candidates"]["steady"][0]["hint"], "落入低接區")
            self.assertEqual(snap["candidates"]["breakout"][0]["code"], "3017")
            # 候選股落入低接區也絕不觸發任何警報
            self.assertEqual(snap["alerts"], [])
            self.assertEqual(snap["newAlerts"], [])

    def test_auto_exit_guard_outside_window(self):
        tz = sentinel.TZ_TW
        # 盤後 17:50 排程模式自動退出，手動模式不退出
        self.assertTrue(sentinel_dashboard.should_exit_before_start(True, datetime(2026, 12, 21, 17, 50, tzinfo=tz)))
        self.assertFalse(sentinel_dashboard.should_exit_before_start(False, datetime(2026, 12, 21, 17, 50, tzinfo=tz)))
        # 盤中 10:30 晚開機補跑不退出
        self.assertFalse(sentinel_dashboard.should_exit_before_start(True, datetime(2026, 12, 21, 10, 30, tzinfo=tz)))

    def test_bid_ask_spread_and_candidate_badges_and_holding_bias10(self):
        # 1) 五檔價差公式
        self.assertEqual(trade_assistant.calc_bid_ask_spread(100.0, 100.5), 0.5)
        self.assertEqual(trade_assistant.calc_bid_ask_spread(100.0, 101.0), 1.0)
        self.assertIsNone(trade_assistant.calc_bid_ask_spread(None, 100.5))
        self.assertIsNone(trade_assistant.calc_bid_ask_spread(101.0, 100.0))

        # 2) 候選防雷小徽章 ＋ 持股 10MA 乖離
        fake_top100 = {
            "macro": {"latestMarketDate": "2026-12-21"},
            "items": [
                {
                    "code": "3715", "name": "定穎投控", "market": "TWSE", "price": 155.5,
                    "score": 100, "volSignal": "", "safeBuyLow": 143.8, "safeBuyHigh": 153.2,
                    "stopLoss": 135.0, "isBreakout": False, "isNoPe": True,
                    "isMarginKnife": True, "recentExDiv": {"date": "2026-12-15", "gap": 2.0},
                    "chipNet5": -850,
                },
                {
                    "code": "2412", "name": "中華電", "market": "TWSE", "price": 172.5,
                    "ma10": 158.0, "score": 80, "volSignal": "", "stopLoss": 149.9,
                },
            ],
        }
        fake_by_code = {x["code"]: x for x in fake_top100["items"]}
        fake_journal = {
            "positions": {
                "2412": {"name": "中華電", "shares": 100, "avgCost": 158.5, "stopLoss": 149.9, "strategy": "穩健", "halfSold": True},
                "0050": {"name": "元大台灣50", "shares": 200, "avgCost": 95.0, "strategy": "ETF"},
            }
        }
        fake_quotes = {
            "2330": {"code": "2330", "name": "台積電", "price": 2195.0, "prevClose": 2195.0, "open": 2195.0, "high": 2200.0, "low": 2190.0, "chgPct": 0.0, "source": "Fugle 富果即時"},
            "2454": {"code": "2454", "name": "聯發科", "price": 3830.0, "prevClose": 3830.0, "open": 3830.0, "high": 3840.0, "low": 3820.0, "chgPct": 0.0, "source": "Fugle 富果即時"},
            "0050": {"code": "0050", "name": "元大台灣50", "price": 93.15, "prevClose": 93.15, "open": 93.15, "high": 93.5, "low": 93.0, "chgPct": 0.0, "source": "Fugle 富果即時"},
            "3715": {"code": "3715", "name": "定穎投控", "price": 155.5, "prevClose": 160.5, "chgPct": -3.12, "source": "Fugle 富果即時"},
            "2412": {"code": "2412", "name": "中華電", "price": 172.5, "prevClose": 172.5, "chgPct": 0.0, "source": "Fugle 富果即時"},
        }
        with tempfile.TemporaryDirectory() as tmpdir, \
             patch.object(sentinel, "load_top100", return_value=(fake_top100, fake_by_code, fake_top100["macro"], "test")), \
             patch.object(sentinel, "load_journal", return_value=fake_journal), \
             patch.object(sentinel, "fetch_live_quotes_batch", return_value=fake_quotes), \
             patch.object(sentinel, "get_fugle_api_key", return_value=""):
            store = sentinel.SentinelStateStore(os.path.join(tmpdir, "state.json"))
            snap = sentinel.build_dashboard_snapshot(
                now_tw=datetime(2026, 12, 21, 10, 30, tzinfo=sentinel.TZ_TW),
                state_store=store,
                notify=False,
                trigger_alerts=False,
                include_candidates=True,
                log_path=os.path.join(tmpdir, "alerts.md"),
            )
            c3715 = next(x for x in snap["candidates"]["steady"] if x["code"] == "3715")
            labels = [b["label"] for b in c3715["badges"]]
            self.assertEqual(labels, ["無PE/虧損", "融資接刀", "除息 12-15", "法人賣"])

            h2412 = next(x for x in snap["holdings"] if x["code"] == "2412")
            self.assertAlmostEqual(h2412["bias10"], 9.2, places=1)
            self.assertTrue(h2412["bias10Hot"])
            h0050 = next(x for x in snap["holdings"] if x["code"] == "0050")
            self.assertIsNone(h0050["bias10"])

    def test_dashboard_http_endpoints(self):
        fake_snap = {
            "meta": {"updatedAt": "2026-12-21 10:30:00", "inWindow": True, "primarySource": "Fugle 富果即時", "washoutActive": False, "top100Date": "2026-12-21"},
            "marketCards": [],
            "holdings": [],
            "candidates": {"steady": [], "breakout": []},
            "alerts": [],
            "newAlerts": [],
        }
        ctrl = sentinel_dashboard.DashboardController(interval=120, notify_enabled=True)
        with patch.object(sentinel, "build_dashboard_snapshot", return_value=dict(fake_snap)):
            ctrl.refresh_once(trigger_alerts=False)
            srv = ThreadingHTTPServer(("127.0.0.1", 0), sentinel_dashboard.make_handler(ctrl))
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                with opener.open(f"http://127.0.0.1:{port}/", timeout=5) as r:
                    html = r.read().decode("utf-8")
                    self.assertEqual(r.status, 200)
                    self.assertIn("Meridian · 盤中即時哨兵", html)
                    self.assertIn("純參考・不彈窗通知", html)
                with opener.open(f"http://127.0.0.1:{port}/api/snapshot", timeout=5) as r:
                    data = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(data["meta"]["primarySource"], "Fugle 富果即時")
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/notify",
                    data=json.dumps({"enabled": False}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with opener.open(req, timeout=5) as r:
                    res = json.loads(r.read().decode("utf-8"))
                    self.assertFalse(res["enabled"])
            finally:
                srv.shutdown()
                srv.server_close()

    def test_news_museum_loader_and_fallback(self):
        # 無檔時優雅降級
        empty = sentinel_dashboard.load_news_museum(path="non_existent_museum_xyz.jsonl")
        self.assertFalse(empty["available"])
        self.assertEqual(empty["total"], 0)
        # 正常 jsonl 統計與最新倒序
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "news_tags.jsonl")
            rows = [
                {"date": "2026-12-20", "topic": "半導體", "polarity": 1, "horizon": "波段事件", "tickers": ["2330"], "title": "A"},
                {"date": "2026-12-21", "topic": "總經", "polarity": -1, "horizon": "短線雜訊", "tickers": [], "title": "B"},
                {"date": "2026-12-21", "topic": "金融", "polarity": 0, "horizon": "短線雜訊", "tickers": [], "title": "C"},
            ]
            with open(p, "w", encoding="utf-8") as f:
                for r in rows:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
            res = sentinel_dashboard.load_news_museum(path=p, limit=2)
            self.assertTrue(res["available"])
            self.assertEqual(res["total"], 3)
            self.assertEqual(res["days"], 2)
            self.assertEqual(res["latestDate"], "2026-12-21")
            self.assertEqual((res["posCount"], res["negCount"], res["neuCount"]), (1, 1, 1))
            self.assertEqual([x["title"] for x in res["recent"]], ["C", "B"])

    def test_fugle_index_depth_and_intraday_volume_estimation(self):
        # 1) 富果 IX0001 完整量能與委買賣欄位解析
        idx_payload = {
            "date": "2026-12-30",
            "symbol": "IX0001",
            "name": "發行量加權股價指數",
            "referencePrice": 38600.0,
            "openPrice": 38718.55,
            "highPrice": 38868.53,
            "lowPrice": 38373.31,
            "closePrice": 38550.0,
            "total": {
                "transaction": 1250000,
                "tradeValue": 316644740770,
                "tradeVolume": 5000000,
                "bidOrders": 16000000,
                "askOrders": 18500000,
                "bidVolume": 42560000,
                "askVolume": 26300000,
            },
        }
        iq = fugle_quote.parse_fugle_quote_payload(idx_payload)
        self.assertIsNotNone(iq)
        self.assertAlmostEqual(iq["tradeBillion"], 3166.45, places=2)
        self.assertEqual(iq["volLots"], 5000000)
        self.assertEqual(iq["transaction"], 1250000)
        self.assertEqual(iq["bidVolume"], 42560000)
        self.assertEqual(iq["askVolume"], 26300000)

        # 2) 盤中估量：09:03 不亂估、11:58 合理估量、13:35 等於實際總量
        tz = sentinel.TZ_TW
        self.assertIsNone(sentinel.estimate_taiex_full_day_billion(500.0, datetime(2026, 12, 30, 9, 3, tzinfo=tz)))
        est_noon = sentinel.estimate_taiex_full_day_billion(3161.25, datetime(2026, 12, 30, 11, 58, tzinfo=tz))
        self.assertIsNotNone(est_noon)
        self.assertTrue(4150.0 <= est_noon <= 4450.0, f"unexpected est_noon={est_noon}")
        self.assertEqual(sentinel.estimate_taiex_full_day_billion(4500.5, datetime(2026, 12, 30, 13, 35, tzinfo=tz)), 4500.5)

        # 3) build_market_depth 計算成均／買均／賣均與縮量判定
        macro = {"latestMarketDate": "2026-12-29", "taiexMoneyBillion": 5467.2}
        depth = sentinel.build_market_depth(iq, macro=macro, now_tw=datetime(2026, 12, 30, 11, 58, tzinfo=tz))
        self.assertIsNotNone(depth)
        self.assertTrue(depth["isIntraday"])
        self.assertEqual(depth["avgTradeLots"], 4.0)
        self.assertEqual(depth["avgBidLots"], 2.66)
        self.assertEqual(depth["avgAskLots"], 1.42)
        self.assertEqual(depth["avgDiff"], 1.24)
        self.assertEqual(depth["forceLabel"], "買盤偏強")
        self.assertIn("縮量", depth["volLabel"])


if __name__ == "__main__":
    unittest.main()
