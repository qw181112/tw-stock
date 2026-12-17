"""Meridian 子午線 · 回測核心引擎單元與一致性測試（純標準庫、零網路）。

驗證項目（階段一）：
1. 核心一致性：30 組合成日線（涵蓋正統突破、轉強候補、低量、前波壓力、急漲、長上影線、原型/槓反 ETF），
   mock scan_top100.requests.get 後逐欄位比對 analyze_stock() 與 build_daily_signals() 最後一日 100% 一致。
2. 增量 KD 與線上 calc_kd 逐日結果完全一致。
3. 無未來函數（Zero Lookahead）：竄改 T+1 後資料不影響 T 日訊號。
4. 成交規則：暴漲 > +5% 不追、一字漲停買不到、一字跌停順延出場。
5. 稅費算式：整股低消 20 元、零股低消 1 元、個股 0.3% / ETF 0.1% 證交稅與滑價。
6. 事件 10 交易日去重。
7. 分割與配股跳空偵測（含 0050 於 2025 年 6 月 1 拆 4 固定回歸案例）。
8. 下載分批、退避與斷點續傳工具函式。
9. A+B 混合帳戶輪流取（A1 → B1 → A2 → B2）與去重。
"""

import os
import random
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

import scan_top100  # noqa: E402
from research import backtest_engine as be  # noqa: E402


def _gen_dates(n):
    out = []
    y, m, d = 2024, 1, 1
    for _ in range(n):
        out.append(f"{y:04d}-{m:02d}-{d:02d}")
        d += 1
        if d > 28:
            d = 1
            m += 1
            if m > 12:
                m = 1
                y += 1
    return out


def _make_scenario_series(seed, mode="random", n=260):
    rng = random.Random(seed)
    dates = _gen_dates(n)
    opens, highs, lows, closes, vols = [], [], [], [], []
    px = rng.uniform(35.0, 220.0)
    base_vol = rng.uniform(1_500_000, 8_000_000)

    for i in range(n):
        drift = rng.uniform(-0.025, 0.027)
        if mode == "main_breakout" and i >= n - 80:
            drift = 0.004 + rng.uniform(-0.005, 0.008)
        elif mode == "candidate" and n - 30 <= i < n - 1:
            drift = 0.002 + rng.uniform(-0.006, 0.006)
        o = round(max(5.0, px * (1 + rng.uniform(-0.01, 0.01))), 2)
        c = round(max(5.0, px * (1 + drift)), 2)
        h = round(max(o, c) * (1 + rng.uniform(0.002, 0.02)), 2)
        lo = round(min(o, c) * (1 - rng.uniform(0.002, 0.02)), 2)
        v = round(base_vol * rng.uniform(0.6, 1.5))
        opens.append(o)
        highs.append(h)
        lows.append(lo)
        closes.append(c)
        vols.append(v)
        px = c

    # 最後一日依特定情境覆寫
    if mode == "main_breakout":
        closes[-1] = round(max(closes[-20:]) * 1.03, 2)
        opens[-1] = round(closes[-2] * 1.005, 2)
        highs[-1] = round(closes[-1] * 1.005, 2)
        lows[-1] = round(opens[-1] * 0.995, 2)
        vols[-1] = round((sum(vols[-6:-1]) / 5.0) * 2.2)
    elif mode == "low_liq":
        vols[-1] = 450_000  # 450 張 (< 1000 張)
    elif mode == "pressure":
        # 第 n-15 日設成最大量且高點剛好在最後收盤上方 +2%
        peak_i = n - 15
        vols[peak_i] = max(vols) * 3
        closes[-1] = round(closes[-2] * 1.03, 2)
        opens[-1] = round(closes[-2] * 1.005, 2)
        highs[-1] = round(closes[-1] * 1.005, 2)
        lows[-1] = round(opens[-1] * 0.995, 2)
        highs[peak_i] = round(closes[-1] * 1.022, 2)
        vols[-1] = round((sum(vols[-6:-1]) / 5.0) * 1.8)
    elif mode == "surge":
        closes[-1] = round(closes[-2] * 1.092, 2)
        opens[-1] = round(closes[-2] * 1.02, 2)
        highs[-1] = closes[-1]
        lows[-1] = opens[-1]
    elif mode == "upper_shadow":
        opens[-1] = round(closes[-2] * 1.005, 2)
        closes[-1] = round(closes[-2] * 1.015, 2)
        lows[-1] = round(opens[-1] * 0.995, 2)
        highs[-1] = round(closes[-1] * 1.08, 2)
        vols[-1] = round((sum(vols[-6:-1]) / 5.0) * 1.8)

    return dates, opens, highs, lows, closes, vols


class TestConsistencyWithOnlineScan(unittest.TestCase):
    """核心一致性把關：30 組合成情境與線上 scan_top100.analyze_stock 逐欄位完全一致。"""

    def test_30_scenarios_exact_match_with_analyze_stock(self):
        scenarios = [
            ("2330", "台積電", "main_breakout"),
            ("2454", "聯發科", "candidate"),
            ("3008", "大立光", "low_liq"),
            ("2317", "鴻海", "pressure"),
            ("2603", "長榮", "surge"),
            ("2382", "廣達", "upper_shadow"),
            ("0050", "元大台灣50", "random"),
            ("00631L", "元大台灣50正2", "random"),
        ]
        # 補滿至 30 組
        for idx in range(22):
            scenarios.append((f"{2000 + idx}", f"合成股{idx}", "random"))

        bench_dates = _gen_dates(260)
        rng_b = random.Random(999)
        bench_closes = []
        bpx = 20000.0
        for _ in range(260):
            bpx = round(bpx * (1 + rng_b.uniform(-0.015, 0.016)), 2)
            bench_closes.append(bpx)
        bench_by_date = be.build_bench_by_date(bench_dates, bench_closes)
        last_day = bench_dates[-1]
        last_bench = bench_by_date[last_day]

        check_fields = [
            "score",
            "momentumScore",
            "isBreakout",
            "breakoutTier",
            "safeBuyLow",
            "safeBuyHigh",
            "stopLoss",
            "targetSell",
            "breakoutStop",
            "volPeak60",
            "volPeakDistPct",
            "keyBullLow20",
            "atr14",
            "atrPct",
            "atrStop",
            "rsi",
            "k",
            "d",
            "volSignal",
            "breakoutReasons",
            "rs5",
            "rs20",
        ]

        for idx, (code, name, mode) in enumerate(scenarios):
            dates, opens, highs, lows, closes, vols = _make_scenario_series(seed=100 + idx, mode=mode)
            finmind_rows = [
                {
                    "date": dates[i],
                    "open": opens[i],
                    "max": highs[i],
                    "min": lows[i],
                    "close": closes[i],
                    "Trading_Volume": vols[i],
                }
                for i in range(len(dates))
            ]

            mock_resp = MagicMock()
            mock_resp.json.return_value = {"data": finmind_rows}

            with patch.object(scan_top100.requests, "get", return_value=mock_resp):
                online_item = scan_top100.analyze_stock(
                    code=code,
                    fallback_name=name,
                    meta={},
                    start_date=dates[0],
                    market="TWSE",
                    market_bench=last_bench,
                )

            bt_map = be.build_daily_signals(
                code=code,
                name=name,
                dates=dates,
                opens=opens,
                highs=highs,
                lows=lows,
                closes=closes,
                vols=vols,
                bench_by_date=bench_by_date,
                universe_dates={last_day},
                market="TWSE",
            )
            self.assertIn(last_day, bt_map, f"{code} 最後一日未產出訊號")
            bt_item = bt_map[last_day]

            for field in check_fields:
                self.assertEqual(
                    bt_item[field],
                    online_item[field],
                    f"情境 {code}({mode}) 欄位 {field} 不一致：回測={bt_item[field]} vs 線上={online_item[field]}",
                )


class TestIncrementalKdAndNoLookahead(unittest.TestCase):
    def test_incremental_kd_matches_online_calc_kd_every_day(self):
        _, _, highs, lows, closes, _ = _make_scenario_series(seed=7, mode="random", n=80)
        series = be.calc_kd_series(closes, highs, lows, period=9)
        self.assertEqual(len(series), len(closes))
        for i in range(len(closes)):
            online_kd = scan_top100.calc_kd(closes[: i + 1], highs[: i + 1], lows[: i + 1], period=9)
            self.assertEqual(series[i], online_kd, f"第 {i} 日 KD 不一致")

    def test_no_lookahead_when_future_bars_mutated(self):
        dates, opens, highs, lows, closes, vols = _make_scenario_series(seed=21, mode="random", n=120)
        t_idx = 90
        t_day = dates[t_idx]

        sig_trunc = be.build_daily_signals(
            "2330", "台積電",
            dates[: t_idx + 1], opens[: t_idx + 1], highs[: t_idx + 1],
            lows[: t_idx + 1], closes[: t_idx + 1], vols[: t_idx + 1],
            universe_dates={t_day},
        )[t_day]

        # 刻意將 T+1 以後價格竄改為 5 倍暴漲
        closes_mut = list(closes)
        highs_mut = list(highs)
        for j in range(t_idx + 1, len(closes_mut)):
            closes_mut[j] = closes_mut[j] * 5.0
            highs_mut[j] = highs_mut[j] * 5.0

        sig_full = be.build_daily_signals(
            "2330", "台積電",
            dates, opens, highs_mut, lows, closes_mut, vols,
            universe_dates={t_day},
        )[t_day]

        self.assertEqual(sig_trunc, sig_full)


class TestExecutionRulesAndCosts(unittest.TestCase):
    def test_entry_fill_chase_limit_and_limit_up_lock(self):
        # 正常隔日收盤 +3% → 可成交
        bar_ok = {"open": 101.0, "high": 104.0, "low": 100.5, "close": 103.0, "volume": 100000}
        self.assertEqual(be.calc_entry_fill(100.0, bar_ok, mode="close", chase_limit_pct=5.0), 103.0)
        self.assertEqual(be.calc_entry_fill(100.0, bar_ok, mode="open", chase_limit_pct=5.0), 101.0)

        # 隔日收盤 +5.5% (> +5%) → 不追高回傳 None
        bar_chase = {"open": 102.0, "high": 106.0, "low": 101.5, "close": 105.5, "volume": 100000}
        self.assertIsNone(be.calc_entry_fill(100.0, bar_chase, mode="close", chase_limit_pct=5.0))
        # 但若採 open 口徑（開盤 +2%）則仍可進場
        self.assertEqual(be.calc_entry_fill(100.0, bar_chase, mode="open", chase_limit_pct=5.0), 102.0)

        # 一字漲停鎖死（高=低=收且 +10%）→ 就算把追高放寬到 15% 也買不到
        bar_lock_up = {"open": 110.0, "high": 110.0, "low": 110.0, "close": 110.0, "volume": 50000}
        self.assertIsNone(be.calc_entry_fill(100.0, bar_lock_up, mode="open", chase_limit_pct=15.0))

    def test_exit_fill_next_open_and_limit_down_defer(self):
        bar_norm = {"open": 96.0, "high": 98.0, "low": 94.0, "close": 95.0, "volume": 50000}
        self.assertEqual(be.calc_exit_fill(bar_norm, prev_close=100.0), 96.0)

        # 一字跌停鎖死（高=低=收且 -10%）→ 回傳 None 順延
        bar_lock_down = {"open": 90.0, "high": 90.0, "low": 90.0, "close": 90.0, "volume": 5000}
        self.assertIsNone(be.calc_exit_fill(bar_lock_down, prev_close=100.0))

    def test_trade_cost_lot_vs_odd_lot_and_tax(self):
        # 零股小額買進（100 股 @ 50 = 5,000）：raw_fee = floor(5000*0.001425*0.6)=4，高於 1 元低消
        d_odd = be.calc_trade_cost_detail(50.0, 100, "buy", is_etf=False, fee_discount=0.6, slippage_pct=0.1)
        self.assertEqual(d_odd["fee"], 4.0)
        self.assertEqual(d_odd["tax"], 0.0)
        self.assertEqual(d_odd["slippage"], 5.0)

        # 極小零股（10 股 @ 50 = 500）：套用零股 1 元低消
        d_tiny = be.calc_trade_cost_detail(50.0, 10, "buy", is_etf=False, fee_discount=0.6, slippage_pct=0.1)
        self.assertEqual(d_tiny["fee"], 1.0)

        # 整股小額買進（1,000 股 @ 15 = 15,000）：raw_fee = floor(12.8)=12 → 套用整股 20 元低消
        d_lot = be.calc_trade_cost_detail(15.0, 1000, "buy", is_etf=False, fee_discount=0.6, slippage_pct=0.1)
        self.assertEqual(d_lot["fee"], 20.0)

        # 賣出證交稅：個股 0.3% vs ETF 0.1%
        d_sell_stk = be.calc_trade_cost_detail(100.0, 1000, "sell", is_etf=False, fee_discount=0.6, slippage_pct=0.1)
        d_sell_etf = be.calc_trade_cost_detail(100.0, 1000, "sell", is_etf=True, fee_discount=0.6, slippage_pct=0.1)
        self.assertEqual(d_sell_stk["tax"], 300.0)
        self.assertEqual(d_sell_etf["tax"], 100.0)


class TestDedupeSplitsDownloadAndRoundRobin(unittest.TestCase):
    def test_dedupe_signals_10_trading_days(self):
        tdates = _gen_dates(30)
        events = [
            {"date": tdates[0], "code": "2330", "strategy": "A"},
            {"date": tdates[3], "code": "2330", "strategy": "A"},  # 3 < 10 → 濾掉
            {"date": tdates[9], "code": "2330", "strategy": "A"},  # 9 < 10 → 濾掉
            {"date": tdates[10], "code": "2330", "strategy": "A"},  # 10 >= 10 → 保留
            {"date": tdates[3], "code": "2330", "strategy": "B"},  # 不同策略 → 保留
        ]
        kept = be.dedupe_signals(events, cooldown_days=10, trading_dates=tdates)
        self.assertEqual(len(kept), 3)
        self.assertEqual([(e["date"], e["strategy"]) for e in kept], [
            (tdates[0], "A"),
            (tdates[3], "B"),
            (tdates[10], "A"),
        ])

    def test_0050_2025_june_1_to_4_split_and_unrecorded_gap(self):
        # 重現 0050 於 2025-06-18 1 拆 4：若已有分割紀錄，不應被誤報為異常跳空
        dates = ["2025-06-16", "2025-06-17", "2025-06-18", "2025-06-19"]
        # 情況 1：未調整價格但有 splits 紀錄 4.0 → 不誤報
        anomalies_with_split = be.detect_unrecorded_gaps(
            dates=dates,
            opens=[188.0, 189.0, 47.25, 47.5],
            closes=[189.0, 189.0, 47.4, 47.8],
            splits_by_date={"2025-06-18": 4.0},
        )
        self.assertEqual(anomalies_with_split, [])

        # 情況 2：已調整價格（0050 還原分割後連續價格）→ 也不會觸發假跳空
        anomalies_adjusted = be.detect_unrecorded_gaps(
            dates=dates,
            opens=[47.0, 47.25, 47.25, 47.5],
            closes=[47.25, 47.25, 47.4, 47.8],
            splits_by_date={"2025-06-18": 4.0},
        )
        self.assertEqual(anomalies_adjusted, [])

        # 情況 3：無分割紀錄卻出現 -20% 開盤跳空（例如未記錄之配股）→ 必被偵測
        anomalies_missing = be.detect_unrecorded_gaps(
            dates=dates,
            opens=[100.0, 100.0, 80.0, 81.0],
            closes=[100.0, 100.0, 80.5, 81.5],
            splits_by_date={},
        )
        self.assertEqual(len(anomalies_missing), 1)
        self.assertEqual(anomalies_missing[0]["date"], "2025-06-18")

        # 情況 4：大額現金除息（100 元除息 15 元，隔日開 85 元）→ 有除息紀錄不誤報
        anomalies_div = be.detect_unrecorded_gaps(
            dates=dates,
            opens=[100.0, 100.0, 85.0, 85.5],
            closes=[100.0, 100.0, 85.2, 86.0],
            dividends_by_date={"2025-06-18": 15.0},
        )
        self.assertEqual(anomalies_div, [])

    def test_download_batch_backoff_and_resume(self):
        chunks = be.chunk_tickers([f"{i}.TW" for i in range(125)], batch_size=50)
        self.assertEqual([len(c) for c in chunks], [50, 50, 25])

        self.assertEqual(be.backoff_seconds(0, base=2.0, cap=60.0), 2.0)
        self.assertEqual(be.backoff_seconds(3, base=2.0, cap=60.0), 16.0)
        self.assertEqual(be.backoff_seconds(10, base=2.0, cap=60.0), 60.0)

        todo = be.pending_batches(["b000", "b001", "b002", "b003"], ["b000", "b002"])
        self.assertEqual(todo, ["b001", "b003"])

    def test_round_robin_candidates_order_and_dedup(self):
        a_list = [{"code": "2330", "score": 90}, {"code": "2317", "score": 85}, {"code": "2454", "score": 82}]
        b_list = [{"code": "2330", "momentumScore": 88}, {"code": "2382", "momentumScore": 84}, {"code": "2603", "momentumScore": 80}]
        picked = be.round_robin_candidates(a_list, b_list, max_total=5)
        self.assertEqual([p["code"] for p in picked], ["2330", "2317", "2382", "2454", "2603"])
        self.assertEqual([p["pickedStrategy"] for p in picked], ["A", "A", "B", "A", "B"])


class TestPositionStateMachineAndPortfolioSim(unittest.TestCase):
    """階段二核心測試：v6.2 出場狀態機、以損定倉紅線與 20 萬三帳戶模擬。"""

    def test_strategy_a_breakeven_ladder_and_not_early_at_5pct(self):
        pos = be.Position(
            code="2330", name="台積電", strategy="A", entry_date="2025-01-02",
            entry_price=100.0, shares=400, stop_loss=93.0, target_sell=112.0, vol_peak_60=115.0,
        )
        # 漲 +5% 不應提早拉保本（台股正常震盪防洗盤）
        act, _ = pos.evaluate_close(curr_price=105.0, ma10=102.0)
        self.assertIsNone(act)
        self.assertFalse(pos.breakeven_active)

        # 回檔到 98 元（仍高於 93 防守價）應續抱不出場
        act, _ = pos.evaluate_close(curr_price=98.0, ma10=101.0)
        self.assertIsNone(act)

        # 漲到 108.5 元（>= +8%）→ 啟動成本保本，但未觸及 112 目標價與 10MA +8%
        act, _ = pos.evaluate_close(curr_price=108.5, ma10=103.0)
        self.assertTrue(pos.ever_reached_8pct)
        self.assertTrue(pos.breakeven_active)
        self.assertIsNone(act)

        # 回落到 99.5 元（低於成本保本價 ~100.67）→ 觸發保本全出，不再坐電梯虧損
        act, reason = pos.evaluate_close(curr_price=99.5, ma10=104.0)
        self.assertEqual(act, "FULL")
        self.assertIn("保本", reason)

    def test_strategy_b_5ma_half_and_10ma_full_and_ex_div_exemption(self):
        pos = be.Position(
            code="2382", name="廣達", strategy="B", entry_date="2025-01-02",
            entry_price=100.0, shares=400, stop_loss=92.0, breakout_stop=96.0, key_bull_low_20=95.0,
        )
        # 先漲到 106（曾獲利 > 3%）
        act, _ = pos.evaluate_close(curr_price=106.0, ma5=104.0, ma10=100.0)
        self.assertIsNone(act)

        # 跌破 5MA（104）但守住 10MA（100）→ 提醒減碼 50% 並拉保本
        act, reason = pos.evaluate_close(curr_price=103.0, ma5=104.0, ma10=100.0)
        self.assertEqual(act, "HALF")
        self.assertIn("5MA", reason)
        pos.half_sold = True
        pos.breakeven_active = True

        # 除息 5 元導致現價掉到 97（看起來跌破 10MA=100 與保本價），但含息價 97+5=102 → 豁免假破線
        act, _ = pos.evaluate_close(curr_price=97.0, ma5=101.0, ma10=100.0, recent_ex_div_gap=5.0)
        self.assertIsNone(act)

        # 真破線（無除息缺口、現價 97 < 10MA 100）→ 全出
        act, _ = pos.evaluate_close(curr_price=97.0, ma5=101.0, ma10=100.0, recent_ex_div_gap=0.0)
        self.assertEqual(act, "FULL")

    def test_prototype_etf_never_triggers_short_stop_loss(self):
        pos = be.Position(
            code="0050", name="元大台灣50", strategy="A", entry_date="2025-01-02",
            entry_price=50.0, shares=1000, stop_loss=47.0, is_etf=True, is_prototype_etf=True,
        )
        act, _ = pos.evaluate_close(curr_price=40.0, ma10=45.0)
        self.assertIsNone(act)

    def test_position_sizing_respects_risk_and_thermo_caps(self):
        # 單筆最大停損 <= 3,000：進場 100、防守 90（每股風險 10 元）→ 最多 300 股（風險 3,000）
        shares, risk = be.calc_position_size(
            entry_price=100.0, stop_price=90.0, cash_available=200000.0,
            total_equity=200000.0, current_invested=0.0, thermo_hi_pct=85.0,
            current_total_risk=0.0, max_risk_per_trade=3000.0, max_total_risk=10000.0, max_positions=3,
        )
        self.assertEqual(shares, 300)
        self.assertLessEqual(risk, 3000.0)

        # 當溫度計持股上限已被佔滿（current_invested >= total_equity * thermo_hi_pct）→ 停止新倉回傳 0
        shares_blocked, _ = be.calc_position_size(
            entry_price=100.0, stop_price=95.0, cash_available=100000.0,
            total_equity=200000.0, current_invested=70000.0, thermo_hi_pct=30.0,
            current_total_risk=2000.0, max_risk_per_trade=3000.0, max_total_risk=10000.0, max_positions=3,
        )
        self.assertEqual(shares_blocked, 0)

        # 當總停損風險已達 10,000 上限 → 禁止開新倉
        shares_risk_full, _ = be.calc_position_size(
            entry_price=100.0, stop_price=95.0, cash_available=100000.0,
            total_equity=200000.0, current_invested=50000.0, thermo_hi_pct=85.0,
            current_total_risk=10000.0, max_risk_per_trade=3000.0, max_total_risk=10000.0, max_positions=3,
        )
        self.assertEqual(shares_risk_full, 0)

    def test_simulate_portfolio_v62_beats_fixed_on_elevator_drop(self):
        # 構造一檔典型「先漲 +12% 再回跌至 -8%」的坐電梯走勢，驗證 v6.2 移動停利與保本能避免反虧
        dates = _gen_dates(20)
        prices = [
            100.0, 100.0, 102.0, 105.0, 109.0, 112.0, 110.0, 106.0, 101.0, 99.0,
            96.0, 95.0, 94.0, 93.5, 93.0, 92.5, 92.0, 92.0, 92.0, 92.0,
        ]
        bar_lookup = {"2330.TW": {}}
        signals_by_date = {}
        thermo_by_date = {}
        bench_0050 = {}
        for i, d in enumerate(dates):
            px = prices[i]
            bar_lookup["2330.TW"][d] = {
                "open": px, "high": px * 1.01, "low": px * 0.99, "close": px, "volume": 3_000_000.0,
            }
            thermo_by_date[d] = {"lo": 70, "hi": 85, "regime": "偏多積極"}
            bench_0050[d] = 1.0 + i * 0.002
            signals_by_date[d] = [
                {
                    "yf_ticker": "2330.TW", "code": "2330", "name": "台積電", "etfMode": False,
                    "price": px, "score": 85 if i == 0 else 60, "isBreakout": False, "breakoutTier": "",
                    "momentumScore": 0, "stopLoss": 90.0, "targetSell": 111.0, "volPeak60": 120.0,
                    "breakoutStop": 95.0, "keyBullLow20": 94.0, "ma5": px, "ma10": 100.0,
                    "volSignal": "", "breakoutReasons": "",
                }
            ]

        res_v62 = be.simulate_portfolio(
            trading_dates=dates, signals_by_date=signals_by_date, bar_lookup=bar_lookup,
            dividends_by_tk={}, thermo_by_date=thermo_by_date, account_type="A", exit_mode="v6.2",
            initial_capital=200000.0, bench_0050_tr=bench_0050,
        )
        res_fix = be.simulate_portfolio(
            trading_dates=dates, signals_by_date=signals_by_date, bar_lookup=bar_lookup,
            dividends_by_tk={}, thermo_by_date=thermo_by_date, account_type="A", exit_mode="fixed",
            initial_capital=200000.0, bench_0050_tr=bench_0050,
        )
        self.assertEqual(res_v62["metrics"]["n_trades"], 1)
        self.assertEqual(res_fix["metrics"]["n_trades"], 1)
        # v6.2 曾在 112 減碼 50% 並於跌破保本價出場，獲利必顯著優於固定持有滿 15 日在 92.5 出場
        self.assertGreater(res_v62["closed_trades"][0]["net_pnl"], 0)
        self.assertLess(res_fix["closed_trades"][0]["net_pnl"], 0)
        self.assertEqual(res_v62["metrics"]["elevator_loss_pct"], 0.0)
        self.assertEqual(res_fix["metrics"]["elevator_loss_pct"], 100.0)


if __name__ == "__main__":
    unittest.main()
