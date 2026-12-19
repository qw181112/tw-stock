"""Meridian 子午線 · Phase 4 五組同台 PK 原型驗證測試（純 Python 標準庫）。

執行指令：
    python -m unittest discover -s desktop_dev -p "verify_*.py" -v
"""

from __future__ import annotations

import datetime
import math
import os
import sys
import unittest
from typing import Any, Dict, List, Tuple

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from research.phase4_lab import (  # noqa: E402
    TrendFilter120MA,
    align_etf_total_return_series,
    build_phase4_pk_table,
    calc_subperiod_metrics,
    format_phase4_pk_markdown,
    get_sub_sector,
    run_phase4_five_way_pk,
    simulate_0050_120ma_phase4,
    simulate_dual_momentum_etf,
    simulate_fixed_60_40,
    simulate_swap_0050_active,
    simulate_tw_style_dual_momentum,
    simulate_tw_us_dual_momentum,
)


def _gen_trading_dates(start_date: str, n_days: int) -> List[str]:
    """產生 n_days 個工作日日期字串（YYYY-MM-DD）。"""
    d = datetime.date.fromisoformat(start_date)
    out: List[str] = []
    while len(out) < n_days:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += datetime.timedelta(days=1)
    return out


def _make_bars_from_closes(
    dates: List[str],
    closes: List[float],
    volume: float = 5_000_000.0,
) -> Dict[str, Dict[str, float]]:
    """將收盤價序列轉為標準 bar dict。"""
    out: Dict[str, Dict[str, float]] = {}
    for i, d in enumerate(dates):
        c = float(closes[i])
        o = float(closes[i - 1]) if i > 0 else c
        hi = max(o, c) * 1.005
        lo = min(o, c) * 0.995
        out[d] = {"open": round(o, 2), "high": round(hi, 2), "low": round(lo, 2), "close": round(c, 2), "volume": volume}
    return out


def _make_signal_item(
    code: str,
    price: float,
    sub_sector: str,
    sector: str = "電子",
    score: int = 88,
    is_breakout: bool = True,
    mom_score: int = 80,
) -> Dict[str, Any]:
    """建立與 build_daily_signals 同鍵名之乾淨訊號項目。"""
    return {
        "code": code,
        "yf_ticker": code,
        "name": f"測試股{code}",
        "etfMode": False,
        "sector": sector,
        "subSector": sub_sector,
        "price": price,
        "ma5": round(price * 0.99, 2),
        "ma10": round(price * 0.98, 2),
        "ma20": round(price * 0.96, 2),
        "stopLoss": round(price * 0.92, 2),
        "breakoutStop": round(price * 0.95, 2),
        "targetSell": round(price * 1.15, 2),
        "volPeak60": None,
        "keyBullLow20": round(price * 0.94, 2),
        "score": score,
        "isBreakout": is_breakout,
        "breakoutTier": "MAIN" if is_breakout else "",
        "momentumScore": mom_score,
        "volSignal": "",
        "breakoutReasons": "站穩月/季/年線多頭排列",
    }


class TestPhase4GuardrailsAndAlignment(unittest.TestCase):
    """驗證紅線攔截、含息還原價與休市日對齊、120MA 三組濾網。"""

    def test_reject_00631l_and_invalid_params(self) -> None:
        dates = _gen_trading_dates("2022-01-03", 150)
        bars = {"0050": _make_bars_from_closes(dates, [100.0 + i * 0.1 for i in range(150)])}
        bars["00631L"] = _make_bars_from_closes(dates, [100.0 + i * 0.2 for i in range(150)])

        with self.assertRaises(ValueError):
            align_etf_total_return_series(dates, bars, codes=["0050", "00631L"])

        with self.assertRaises(ValueError):
            simulate_dual_momentum_etf(dates, bars, candidate_codes=("0050", "00631L"), lookback_days=60)

        with self.assertRaises(ValueError):
            simulate_dual_momentum_etf(dates, bars, candidate_codes=("0050",), lookback_days=90)

        with self.assertRaises(ValueError):
            TrendFilter120MA(mode="band30")

    def test_total_return_eliminates_ex_div_false_break_and_fills_holiday(self) -> None:
        dates = _gen_trading_dates("2022-01-03", 130)
        # 前 125 日收盤固定 100.0；第 125 日除息 4.0 元，收盤價降為 96.0（實質平盤無跌破）
        closes = [100.0] * 125 + [96.0] * 5
        bars_0050 = _make_bars_from_closes(dates, closes)
        # 第 127 日模擬休市／暫停交易缺失
        holiday = dates[127]
        del bars_0050[holiday]

        divs = {"0050.TW": {dates[125]: 4.0}}
        aligned = align_etf_total_return_series(
            trading_dates=dates,
            bars_by_code={"0050.TW": bars_0050},
            dividends_by_code=divs,
            codes=["0050"],
            ma_period=120,
        )["0050"]

        # 除息日含息還原價應維持 100.0（不因除息 4 元誤跌至 96.0）
        self.assertAlmostEqual(aligned["tr_close"][dates[125]], 100.0, places=6)
        self.assertAlmostEqual(aligned["ma120_tr"][dates[125]], 100.0, places=6)
        # 休市日應以前值填補且標記 is_tradable=False
        self.assertAlmostEqual(aligned["raw_close"][holiday], 96.0, places=6)
        self.assertAlmostEqual(aligned["tr_close"][holiday], 100.0, places=6)
        self.assertFalse(aligned["is_tradable"][holiday])
        self.assertTrue(aligned["is_tradable"][dates[126]])

    def test_trend_filter_120ma_three_modes(self) -> None:
        # direct：單日收破即出
        f_direct = TrendFilter120MA("direct")
        self.assertTrue(f_direct.update(105.0, 100.0))
        self.assertFalse(f_direct.update(99.5, 100.0))

        # 2day：單日收破不賣，站回重置；連 2 日收破才賣
        f_2day = TrendFilter120MA("2day")
        self.assertTrue(f_2day.update(105.0, 100.0))
        self.assertTrue(f_2day.update(99.5, 100.0))  # 第 1 日破
        self.assertTrue(f_2day.update(100.5, 100.0))  # 站回重置
        self.assertTrue(f_2day.update(99.5, 100.0))  # 再破第 1 日
        self.assertTrue(f_2day.update(99.5, 100.0, is_tradable=False))  # 休市填補日不計
        self.assertFalse(f_2day.update(99.0, 100.0))  # 連 2 個有效日收破 -> 轉現金

        # band15：±1.5% 對稱緩衝帶（> 101.5 進、< 98.5 出）
        f_band = TrendFilter120MA("band15")
        self.assertFalse(f_band.update(101.0, 100.0))  # 未過 +1.5% 不進
        self.assertTrue(f_band.update(102.0, 100.0))   # 過 +1.5% 進場
        self.assertTrue(f_band.update(99.0, 100.0))    # 跌破 MA 但未破 -1.5% -> 續抱
        self.assertFalse(f_band.update(98.0, 100.0))   # 跌破 -1.5% -> 轉現金
        self.assertFalse(f_band.update(101.0, 100.0))  # 站回 MA 但未過 +1.5% -> 續觀望


class TestPhase4DualMomentumETF(unittest.TestCase):
    """驗證組 4（台美雙動能）與組 5（純台股風格雙動能）之月底調倉與防失真口徑。"""

    def test_month_end_signal_next_month_open_exec_and_cash_switch(self) -> None:
        # 260 個交易日（約 1 年多）
        dates = _gen_trading_dates("2022-01-03", 260)
        # 0050 緩漲、00662 前半段大漲後半段崩跌、00713 溫和走平後半段小跌
        c_0050, c_00662, c_00713 = [], [], []
        for i in range(260):
            if i < 180:
                c_0050.append(100.0 + i * 0.08)
                c_00662.append(50.0 + i * 0.25)   # 最強
                c_00713.append(40.0 + i * 0.03)
            else:
                # 第 180 日起全市場空頭暴跌，全數破 120MA 且動能轉負 -> 必須轉 CASH
                k = i - 180
                c_0050.append(max(50.0, c_0050[-1] * 0.985))
                c_00662.append(max(25.0, c_00662[-1] * 0.98))
                c_00713.append(max(20.0, c_00713[-1] * 0.985))

        bars = {
            "0050": _make_bars_from_closes(dates, c_0050),
            "00662": _make_bars_from_closes(dates, c_00662),
            "00713": _make_bars_from_closes(dates, c_00713),
        }

        res = simulate_tw_us_dual_momentum(dates, bars, lookback_days=60, initial_capital=200000.0)
        rot = res["rotation_log"]
        self.assertGreater(len(rot), 0)

        # 驗證所有訊號日皆為月底，執行日皆為次月首日（防前視偏差）
        for ev in rot:
            self.assertNotEqual(ev["signal_date"][:7], ev["exec_date"][:7])

        # 多頭期應選中動能最強之 00662
        targets = [ev["target"] for ev in rot]
        self.assertIn("00662", targets)
        # 後段空頭期應全數轉現金 CASH
        self.assertEqual(targets[-1], "CASH")
        self.assertEqual(res["equity_curve"][-1]["held_code"], "CASH")
        self.assertEqual(res["equity_curve"][-1]["exposure_pct"], 0.0)

    def test_tw_style_dual_momentum_picks_0051_and_no_redundant_churn(self) -> None:
        dates = _gen_trading_dates("2022-01-03", 220)
        # 0051 一路穩定最強，連數月皆選 0051，不應每月重複賣出再買進
        bars = {
            "0050": _make_bars_from_closes(dates, [100.0 + i * 0.05 for i in range(220)]),
            "0051": _make_bars_from_closes(dates, [50.0 + i * 0.20 for i in range(220)]),
            "00713": _make_bars_from_closes(dates, [40.0 + i * 0.02 for i in range(220)]),
        }
        res = simulate_tw_style_dual_momentum(dates, bars, lookback_days=120, initial_capital=200000.0)
        # 期間目標皆為 0051，僅應有 1 筆期末結算交易（零不必要換倉摩擦）
        self.assertEqual(len(res["closed_trades"]), 1)
        self.assertEqual(res["closed_trades"][0]["code"], "0051")
        self.assertGreater(res["metrics"]["total_ret_pct"], 0.0)


class TestPhase4ActivePoolAndFixed6040(unittest.TestCase):
    """驗證同細分族群上限 1 檔、60/40 再平衡 3 細則與 HWM 雙軌熔斷。"""

    def test_sub_sector_limit_max_one_in_active_pool(self) -> None:
        self.assertEqual(get_sub_sector({"subSector": "IC設計", "sector": "半導體"}), "IC設計")
        self.assertEqual(get_sub_sector({"subSector": "", "sector": "半導體"}), "半導體")
        self.assertEqual(get_sub_sector({}), "")

        dates = _gen_trading_dates("2023-01-03", 140)
        bars_0050 = _make_bars_from_closes(dates, [100.0 + i * 0.1 for i in range(140)])
        # 三檔候選股：2454 與 3034 同屬 "IC設計"；3017 屬 "散熱模組"
        bar_lookup = {
            "2454": _make_bars_from_closes(dates, [100.0 + i * 0.1 for i in range(140)]),
            "3034": _make_bars_from_closes(dates, [100.0 + i * 0.1 for i in range(140)]),
            "3017": _make_bars_from_closes(dates, [100.0 + i * 0.1 for i in range(140)]),
        }
        thermo = {d: {"above_ma20_pct": 70.0, "hi": 85.0, "regime": "偏多順勢"} for d in dates}
        signals: Dict[str, List[Dict[str, Any]]] = {}
        # 在第 125 日同時給出 3 檔高分突破訊號（2454 分數最高、3034 次之同族群、3017 異族群）
        d_sig = dates[125]
        signals[d_sig] = [
            _make_signal_item("2454", bar_lookup["2454"][d_sig]["close"], sub_sector="IC設計", mom_score=95),
            _make_signal_item("3034", bar_lookup["3034"][d_sig]["close"], sub_sector="IC設計", mom_score=90),
            _make_signal_item("3017", bar_lookup["3017"][d_sig]["close"], sub_sector="散熱模組", mom_score=85),
        ]

        res_fixed = simulate_fixed_60_40(
            trading_dates=dates,
            signals_by_date=signals,
            bar_lookup=bar_lookup,
            bars_0050=bars_0050,
            dividends_by_tk={},
            thermo_by_date=thermo,
            ma_filter_mode="direct",
            active_mode="B",
        )
        # 驗證開倉後不會同時持有 2454 與 3034（必為 2454 + 3017）
        # 讓第 130 日起兩檔全部跌破停損平倉以檢查 closed_trades 代號
        for i in range(130, 140):
            d = dates[i]
            for tk in ("2454", "3034", "3017"):
                bar_lookup[tk][d] = {"open": 80.0, "high": 81.0, "low": 79.0, "close": 80.0, "volume": 5_000_000.0}

        res_fixed2 = simulate_fixed_60_40(
            trading_dates=dates,
            signals_by_date=signals,
            bar_lookup=bar_lookup,
            bars_0050=bars_0050,
            dividends_by_tk={},
            thermo_by_date=thermo,
            ma_filter_mode="direct",
            active_mode="B",
        )
        traded_codes = {t["code"] for t in res_fixed2["closed_trades"] if t["code"] != "0050"}
        self.assertIn("2454", traded_codes)
        self.assertIn("3017", traded_codes)
        self.assertNotIn("3034", traded_codes)
        self.assertGreater(len(res_fixed["equity_curve"]), 0)

    def test_fixed_60_40_hedge_cash_isolation_and_breaker(self) -> None:
        # 驗證 0050 破 120MA 轉出的避險現金嚴格隔離（不挪入主動池），以及主動虧損觸發黃／紅燈熔斷
        dates = _gen_trading_dates("2022-01-03", 190)
        # 0050 前 125 日漲至 150，接著 126~190 日跌破 120MA 轉為避險現金
        c_0050 = [100.0 + i * 0.4 for i in range(125)] + [110.0 - (i - 125) * 0.3 for i in range(125, 190)]
        bars_0050 = _make_bars_from_closes(dates, c_0050)

        # 造 4 檔連續崩盤主動股，讓主動池連續觸損以測試黃燈 (-8,000) 與紅燈 (-15,000)
        bar_lookup: Dict[str, Dict[str, Dict[str, float]]] = {}
        signals: Dict[str, List[Dict[str, Any]]] = {}
        thermo = {d: {"above_ma20_pct": 70.0, "hi": 85.0, "regime": "偏多順勢"} for d in dates}

        crash_specs = [
            ("2301", 122, "電源"),
            ("2302", 128, "機殼"),
            ("2303", 134, "晶圓"),
            ("2304", 140, "網通"),
        ]
        for code, sig_idx, sub_sec in crash_specs:
            c_arr = [100.0] * 190
            # 進場日 (sig_idx + 1) 開盤 100，當日收盤跳水至 80，隔日開盤 75 停損（大虧）
            c_arr[sig_idx + 1] = 80.0
            for k in range(sig_idx + 2, 190):
                c_arr[k] = 75.0
            b_map = _make_bars_from_closes(dates, c_arr)
            # 確保進場日開盤仍是 100 才買得到
            b_map[dates[sig_idx + 1]]["open"] = 100.0
            b_map[dates[sig_idx + 1]]["close"] = 80.0
            b_map[dates[sig_idx + 2]]["open"] = 75.0
            b_map[dates[sig_idx + 2]]["close"] = 75.0
            bar_lookup[code] = b_map
            d_s = dates[sig_idx]
            signals.setdefault(d_s, []).append(
                _make_signal_item(code, 100.0, sub_sector=sub_sec, mom_score=90)
            )

        res = simulate_fixed_60_40(
            trading_dates=dates,
            signals_by_date=signals,
            bar_lookup=bar_lookup,
            bars_0050=bars_0050,
            dividends_by_tk={},
            thermo_by_date=thermo,
            ma_filter_mode="direct",
            active_mode="B",
        )
        # 0050 破 120MA 期間（避險現金）絕不觸發 PASSIVE_TO_ACTIVE 再平衡挪用避險現金
        hedge_rebal = [ev for ev in res["rebalance_events"] if ev["direction"] == "PASSIVE_TO_ACTIVE" and ev["date"] >= dates[130]]
        self.assertEqual(len(hedge_rebal), 0)

        # 主動軌道大虧後應觸發黃燈或紅燈事件
        event_types = {ev["event"] for ev in res["risk_events"]}
        self.assertTrue("YELLOW_TRIGGERED" in event_types or "RED_TRIGGERED" in event_types)

    def test_fixed_60_40_red_restart_and_total_equity_floor(self) -> None:
        # 驗證紅燈停權 10 日 -> 重啟重置 HWM 半倉起步，以及總資產 < 170,000 停開新單
        dates = _gen_trading_dates("2022-01-03", 170)
        bars_0050 = _make_bars_from_closes(dates, [100.0 + i * 0.05 for i in range(170)])
        thermo = {d: {"above_ma20_pct": 70.0, "hi": 85.0} for d in dates}

        bar_lookup: Dict[str, Dict[str, Dict[str, float]]] = {}
        signals: Dict[str, List[Dict[str, Any]]] = {}

        # 第 1 檔（121 日訊號 -> 122 日買 100 -> 122 日收 82 -> 123 日開 80 停損，大虧觸發紅燈）
        c1 = [100.0] * 170
        b1 = _make_bars_from_closes(dates, c1)
        b1[dates[122]]["open"] = 100.0
        b1[dates[122]]["close"] = 82.0
        b1[dates[123]]["open"] = 80.0
        b1[dates[123]]["close"] = 80.0
        bar_lookup["2401"] = b1
        signals[dates[121]] = [_make_signal_item("2401", 100.0, sub_sector="光電", mom_score=95)]

        # 停權期間（125 日）給一檔訊號，應被紅燈攔截不得進場
        bar_lookup["2402"] = _make_bars_from_closes(dates, [100.0] * 170)
        signals[dates[125]] = [_make_signal_item("2402", 100.0, sub_sector="網通", mom_score=95)]

        res = simulate_fixed_60_40(
            trading_dates=dates,
            signals_by_date=signals,
            bar_lookup=bar_lookup,
            bars_0050=bars_0050,
            dividends_by_tk={},
            thermo_by_date=thermo,
            ma_filter_mode="direct",
            active_mode="B",
            yellow_dd_twd=-1500.0,
            red_dd_twd=-3000.0,
            red_cooldown_days=10,
            total_equity_floor=150000.0,
        )
        events = [ev["event"] for ev in res["risk_events"]]
        self.assertIn("RED_TRIGGERED", events)
        self.assertIn("RED_RESTART_HALF", events)
        traded = {t["code"] for t in res["closed_trades"]}
        self.assertNotIn("2402", traded)

        # 驗證總資產低於 total_equity_floor 時封鎖開倉
        res_floor = simulate_fixed_60_40(
            trading_dates=dates,
            signals_by_date={dates[121]: [_make_signal_item("2401", 100.0, sub_sector="光電", mom_score=95)]},
            bar_lookup=bar_lookup,
            bars_0050=bars_0050,
            dividends_by_tk={},
            thermo_by_date=thermo,
            ma_filter_mode="direct",
            active_mode="B",
            total_equity_floor=250000.0,
        )
        floor_events = [ev for ev in res_floor["risk_events"] if ev["event"] == "TOTAL_EQUITY_FLOOR_BLOCK"]
        self.assertGreater(len(floor_events), 0)

    def test_swap_0050_active_performs_swap_and_enforces_sub_sector(self) -> None:
        dates = _gen_trading_dates("2023-01-03", 145)
        bars_0050 = _make_bars_from_closes(dates, [100.0 + i * 0.12 for i in range(145)])
        bar_lookup = {
            "2454": _make_bars_from_closes(dates, [100.0 + i * 0.1 for i in range(145)]),
            "3034": _make_bars_from_closes(dates, [100.0 + i * 0.1 for i in range(145)]),
            "3017": _make_bars_from_closes(dates, [100.0 + i * 0.1 for i in range(145)]),
        }
        thermo = {d: {"above_ma20_pct": 72.0, "hi": 85.0} for d in dates}
        signals = {
            dates[125]: [
                _make_signal_item("2454", bar_lookup["2454"][dates[125]]["close"], sub_sector="IC設計", mom_score=95),
                _make_signal_item("3034", bar_lookup["3034"][dates[125]]["close"], sub_sector="IC設計", mom_score=90),
                _make_signal_item("3017", bar_lookup["3017"][dates[125]]["close"], sub_sector="散熱模組", mom_score=85),
            ]
        }
        for i in range(135, 145):
            d = dates[i]
            for tk in ("2454", "3034", "3017"):
                bar_lookup[tk][d] = {"open": 80.0, "high": 81.0, "low": 79.0, "close": 80.0, "volume": 5_000_000.0}

        res = simulate_swap_0050_active(
            trading_dates=dates,
            signals_by_date=signals,
            bar_lookup=bar_lookup,
            bars_0050=bars_0050,
            dividends_by_tk={},
            thermo_by_date=thermo,
            ma_filter_mode="direct",
            active_mode="B",
        )
        self.assertGreater(res["swap_stats"]["swap_count"], 0)
        self.assertGreater(res["swap_stats"]["swap_cost_twd"], 0.0)
        active_codes = {t["code"] for t in res["closed_trades"] if t["code"] != "0050"}
        self.assertIn("2454", active_codes)
        self.assertIn("3017", active_codes)
        self.assertNotIn("3034", active_codes)

    def test_dual_momentum_defers_execution_when_next_month_first_day_halted(self) -> None:
        dates = _gen_trading_dates("2022-01-03", 160)
        bars_0050 = _make_bars_from_closes(dates, [100.0 + i * 0.15 for i in range(160)])
        bars_00662 = _make_bars_from_closes(dates, [50.0 + i * 0.02 for i in range(160)])
        bars_00713 = _make_bars_from_closes(dates, [40.0 + i * 0.01 for i in range(160)])

        first_exec_day = None
        next_day = None
        for idx in range(120, 158):
            if dates[idx][:7] != dates[idx + 1][:7]:
                first_exec_day = dates[idx + 1]
                next_day = dates[idx + 2]
                break
        self.assertIsNotNone(first_exec_day)
        del bars_0050[first_exec_day]

        res = simulate_tw_us_dual_momentum(
            dates,
            {"0050": bars_0050, "00662": bars_00662, "00713": bars_00713},
            lookback_days=60,
        )
        self.assertEqual(len(res["closed_trades"]), 1)
        self.assertEqual(res["closed_trades"][0]["code"], "0050")
        self.assertEqual(res["closed_trades"][0]["entry_date"], next_day)


class TestPhase4FiveWayPKEndToEnd(unittest.TestCase):
    """端到端驗證 5 組同台 PK（13 條策略組別）與 2022–2023 獨立子期間報表。"""

    def test_five_way_pk_and_subperiod_2022_2023_report(self) -> None:
        # 構造跨 2022（空頭）→ 2023（盤整）→ 2024–2025（多頭）→ 2026（近1年），共 1050 個交易日
        dates = _gen_trading_dates("2022-01-03", 1050)
        c_0050, c_0051, c_00662, c_00713 = [], [], [], []
        p0, p1, p2, p3 = 140.0, 60.0, 55.0, 42.0
        for i, d in enumerate(dates):
            yr = int(d[:4])
            if yr == 2022:
                # 2022 空頭下跌，00713 相對抗跌
                p0 *= 0.9990
                p1 *= 0.9988
                p2 *= 0.9985
                p3 *= 0.9997
            elif yr == 2023:
                # 2023 盤整微漲，00662 與 0051 輪動轉強
                wave = math.sin(i / 15.0) * 0.002
                p0 *= (1.0005 + wave)
                p1 *= (1.0008 + wave)
                p2 *= (1.0011 + wave)
                p3 *= (1.0006 + wave * 0.5)
            else:
                # 2024–2026 多頭上行
                p0 *= 1.0009
                p1 *= 1.0007
                p2 *= 1.0010
                p3 *= 1.0005
            c_0050.append(round(p0, 2))
            c_0051.append(round(p1, 2))
            c_00662.append(round(p2, 2))
            c_00713.append(round(p3, 2))

        etf_bars = {
            "0050": _make_bars_from_closes(dates, c_0050),
            "0051": _make_bars_from_closes(dates, c_0051),
            "00662": _make_bars_from_closes(dates, c_00662),
            "00713": _make_bars_from_closes(dates, c_00713),
        }
        # 加入幾筆季配／半年配股利測試含息還原
        divs = {
            "0050": {dates[120]: 1.8, dates[360]: 2.0, dates[600]: 2.2},
            "00713": {dates[60]: 0.8, dates[180]: 0.8, dates[300]: 0.8, dates[420]: 0.9},
        }
        # 兩檔主動個股（不同細分族群）
        s1_closes = [80.0 * (1.0006 ** i) for i in range(1050)]
        s2_closes = [60.0 * (1.0005 ** i) for i in range(1050)]
        bar_lookup = {
            "2330": _make_bars_from_closes(dates, s1_closes),
            "2317": _make_bars_from_closes(dates, s2_closes),
        }
        thermo = {
            d: {"above_ma20_pct": 30.0 if d.startswith("2022") else 68.0, "hi": 50.0 if d.startswith("2022") else 85.0}
            for d in dates
        }
        signals: Dict[str, List[Dict[str, Any]]] = {}
        for idx in range(130, 1000, 45):
            d = dates[idx]
            signals[d] = [
                _make_signal_item("2330", s1_closes[idx], sub_sector="晶圓代工", score=86, mom_score=88),
                _make_signal_item("2317", s2_closes[idx], sub_sector="AI伺服器代工", score=84, mom_score=82),
            ]

        pk = run_phase4_five_way_pk(
            trading_dates=dates,
            signals_by_date=signals,
            bar_lookup=bar_lookup,
            etf_bars_by_code=etf_bars,
            dividends_by_tk=divs,
            thermo_by_date=thermo,
        )

        # 應產出 3 + 3 + 3 + 2 + 2 = 13 組完整策略結果
        self.assertEqual(len(pk["results"]), 13)
        self.assertEqual(len(pk["table"]), 13)

        # 檢查 2022–2023 獨立子期間數據完整性
        for row in pk["table"]:
            self.assertIsNotNone(row["sub_2022_2023"]["cagr_pct"])
            self.assertIsNotNone(row["sub_2022_2023"]["mdd_pct"])
            self.assertIsNotNone(row["sub_2022_2023"]["calmar_ratio"])
            self.assertIsNotNone(row["sub_2022"]["total_ret_pct"])
            self.assertIsNotNone(row["sub_2023"]["total_ret_pct"])

        md = pk["markdown"]
        self.assertIn("Phase 4 五組同台 PK 總表", md)
        self.assertIn("2022 空頭年 ＋ 2023 盤整年", md)
        self.assertIn("組4(組A)｜台美雙動能ETF(120D)", md)
        self.assertIn("組5(組B)｜純台風格雙動能ETF(60D)", md)


if __name__ == "__main__":
    unittest.main()
