"""Meridian 子午線 · 台股雙策略「量價版」量化回測核心引擎（純 Python 標準庫）。

設計原則：
1. 單一來源：直接 import 重用 scan_top100.py 與 pick_tracker.py 的技術指標與溫度計函式，
   絕不修改任何線上系統檔案或 v6.1 選股評分門檻。
2. 零外部套件依賴：本模組僅使用 Python 標準庫，方便本機與 CI 離線秒級驗證。
3. 無未來函數（Zero Lookahead）：build_daily_signals() 計算第 i 日訊號時，嚴格僅使用 <= i 日資料。
"""

from __future__ import annotations

import math
import os
import random
import statistics
import sys
import types
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

# 若在無 requests 套件的純標準庫環境執行離線測試，先掛載最小 stub 再匯入 scan_top100
if "requests" not in sys.modules:
    try:
        import requests  # noqa: F401
    except ImportError:
        _req_stub = types.ModuleType("requests")

        def _blocked_get(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("離線回測引擎不應發起網路請求")

        _req_stub.get = _blocked_get  # type: ignore[attr-defined]
        sys.modules["requests"] = _req_stub

from pick_tracker import calc_thermo_range, extract_warnings  # noqa: E402
from scan_top100 import (  # noqa: E402
    calc_atr,
    calc_key_bull_low,
    calc_ma,
    calc_rs_bonus,
    calc_rsi,
    calc_vol_peak_high,
    is_leveraged_or_inverse_etf,
    map_industry,
)

__all__ = [
    "calc_thermo_range",
    "extract_warnings",
    "calc_kd_series",
    "build_bench_by_date",
    "build_daily_signals",
    "classify_warning_group",
    "calc_entry_fill",
    "calc_exit_fill",
    "calc_trade_cost_detail",
    "calc_trade_cost",
    "dedupe_signals",
    "detect_unrecorded_gaps",
    "round_robin_candidates",
    "chunk_tickers",
    "backoff_seconds",
    "pending_batches",
    "bootstrap_ci",
    "summarize_event_returns",
    "Position",
    "calc_position_size",
    "calc_portfolio_metrics",
    "simulate_portfolio",
]


def calc_kd_series(
    closes: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    period: int = 9,
) -> List[Tuple[float, float]]:
    """增量遞迴版 KD(9,3,3)，O(n) 產出每日 (K, D)，與 scan_top100.calc_kd 數學等價。"""
    n = min(len(closes), len(highs), len(lows))
    out: List[Tuple[float, float]] = []
    k, d = 50.0, 50.0
    for i in range(n):
        start = max(0, i - period + 1)
        low = min(lows[start : i + 1])
        high = max(highs[start : i + 1])
        rsv = 50.0 if high == low else ((closes[i] - low) / (high - low)) * 100.0
        k = (2.0 / 3.0) * k + (1.0 / 3.0) * rsv
        d = (2.0 / 3.0) * d + (1.0 / 3.0) * k
        out.append((round(k, 1), round(d, 1)))
    return out


def build_bench_by_date(
    dates: Sequence[str],
    closes: Sequence[float],
) -> Dict[str, Dict[str, Optional[float]]]:
    """從大盤指數日線預先計算每日 1/5/20 日漲跌幅（僅使用 <= 該日資料）。"""
    out: Dict[str, Dict[str, Optional[float]]] = {}
    n = min(len(dates), len(closes))
    for i in range(n):
        c = float(closes[i])
        if c <= 0:
            continue
        last_chg = None
        if i >= 1 and closes[i - 1] > 0:
            last_chg = round(((c - closes[i - 1]) / closes[i - 1]) * 100.0, 2)
        chg5 = None
        if i >= 5 and closes[i - 5] > 0:
            chg5 = round(((c - closes[i - 5]) / closes[i - 5]) * 100.0, 2)
        chg20 = None
        if i >= 20 and closes[i - 20] > 0:
            chg20 = round(((c - closes[i - 20]) / closes[i - 20]) * 100.0, 2)
        out[str(dates[i])] = {
            "taiexLastChgPct": last_chg,
            "taiexChg5Pct": chg5,
            "taiexChg20Pct": chg20,
        }
    return out


def classify_warning_group(item: Dict[str, Any], for_breakout: bool = False) -> str:
    """將標的歸類為乾淨組（clean）、僅前波壓力組（pressure_only）或核心警示組（core_warning）。"""
    warnings = extract_warnings(item, for_breakout=for_breakout)
    if not warnings:
        return "clean"
    has_core = any(w != "前波壓力" for w in warnings)
    if has_core:
        return "core_warning"
    return "pressure_only"


def build_daily_signals(
    code: str,
    name: str,
    dates: Sequence[str],
    opens: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    vols: Sequence[float],
    bench_by_date: Optional[Dict[str, Dict[str, Optional[float]]]] = None,
    universe_dates: Optional[Set[str]] = None,
    market: str = "TWSE",
    cat: Optional[str] = None,
    sector: Optional[str] = None,
    sub_sector: Optional[str] = None,
) -> Dict[str, Dict[str, Any]]:
    """逐日計算量價版雙策略訊號（與 scan_top100.analyze_stock 量價欄位同名同口徑）。

    嚴格無未來函數：第 i 日只讀取 [:i+1] 切片。
    注意：vols 單位為「股」（與 FinMind Trading_Volume / yfinance Volume 一致）。
    """
    n = min(len(dates), len(opens), len(highs), len(lows), len(closes), len(vols))
    if n < 10:
        return {}

    o_arr = [float(x) for x in opens[:n]]
    h_arr = [float(x) for x in highs[:n]]
    l_arr = [float(x) for x in lows[:n]]
    c_arr = [float(x) for x in closes[:n]]
    v_arr = [float(x) for x in vols[:n]]
    d_arr = [str(x) for x in dates[:n]]

    if cat is None or sector is None:
        mapped_cat, mapped_sec = map_industry("", code)
        cat_val = cat or mapped_cat
        sector_val = sector or mapped_sec
    else:
        cat_val, sector_val = cat, sector
    sub_sector_val = sub_sector if sub_sector is not None else ("ETF" if cat_val == "ETF" else "")
    etf_mode = code.startswith("00") or sector_val == "ETF"
    lev_inv = is_leveraged_or_inverse_etf(code, name)

    # KD 增量遞迴：第 i 日只依賴 <= i 日資料，與對 [:i+1] 呼叫 scan_top100.calc_kd 完全等價
    kd_series = calc_kd_series(c_arr, h_arr, l_arr, period=9)
    bench_map = bench_by_date or {}

    results: Dict[str, Dict[str, Any]] = {}
    for i in range(9, n):
        day = d_arr[i]
        if universe_dates is not None and day not in universe_dates:
            continue

        c_slice = c_arr[: i + 1]
        h_slice = h_arr[: i + 1]
        l_slice = l_arr[: i + 1]
        o_slice = o_arr[: i + 1]
        v_slice = v_arr[: i + 1]

        curr = c_arr[i]
        prev = c_arr[i - 1]
        if curr <= 0 or prev <= 0:
            continue

        chg = round(curr - prev, 2)
        chg_pct = round((chg / prev) * 100.0, 2) if prev else 0.0
        chg5_base = c_arr[i - 5] if i >= 5 else c_arr[0]
        chg5_pct = round(((curr - chg5_base) / chg5_base) * 100.0, 2) if chg5_base else chg_pct
        chg20_base = c_arr[i - 20] if i >= 20 else c_arr[0]
        chg20_pct = round(((curr - chg20_base) / chg20_base) * 100.0, 2) if chg20_base else chg5_pct

        vol_lots = round(v_arr[i] / 1000.0)
        avg5_cnt = min(5, i + 1)
        avg_vol5_lots = round((sum(v_arr[i + 1 - avg5_cnt : i + 1]) / avg5_cnt) / 1000.0, 1)

        # 量價與流動性訊號（與 scan_top100.analyze_stock 完全一致）
        vol_signal = ""
        low_liquidity = vol_lots < 1000
        vol_drought = False
        vol_ratio = 1.0
        if i >= 5:
            avg5_vol = sum(v_arr[i - 5 : i]) / 5.0
            if avg5_vol > 0:
                ratio = v_arr[i] / avg5_vol
                vol_ratio = round(ratio, 2)
                if ratio <= 0.3:
                    vol_drought = True
                    vol_signal = f"⚠️ 量縮窒息 ({ratio:.1f}x)"
                elif low_liquidity:
                    vol_signal = f"⚠️ 低量 ({vol_lots}張)"
                elif ratio >= 1.5 and chg_pct <= 0.5:
                    vol_signal = f"⚠️ 放量滯漲 ({ratio:.1f}x)"
                elif ratio >= 1.5 and chg_pct > 0.5:
                    vol_signal = f"放量上攻 ({ratio:.1f}x)"
                elif ratio <= 0.7:
                    vol_signal = f"縮量整理 ({ratio:.1f}x)"
        elif low_liquidity:
            vol_signal = f"⚠️ 低量 ({vol_lots}張)"

        if lev_inv:
            vol_signal = "⚠️ 槓桿/反向ETF"
        elif chg_pct >= 8.5 and "⚠️" not in vol_signal:
            vol_signal = f"⚠️ 短線急漲 (+{chg_pct:.1f}%)"
        elif chg5_pct > 15.0 and "⚠️" not in vol_signal:
            vol_signal = f"⚠️ 5日已大漲 (+{chg5_pct:.1f}%)"

        ma5 = calc_ma(c_slice, 5)
        ma10 = calc_ma(c_slice, 10)
        ma20 = calc_ma(c_slice, 20)
        ma60 = calc_ma(c_slice, 60)
        ma240 = calc_ma(c_slice, 240)
        rsi = calc_rsi(c_slice, 6)
        k_val, d_val = kd_series[i]

        recent_slice = c_slice[-20:]
        short_slice = c_slice[-10:]
        recent_low, short_low = min(recent_slice), min(short_slice)
        recent_high, short_high = max(recent_slice), max(short_slice)
        vol_pct = (
            min(0.08, max(0.015, ((recent_high - recent_low) / recent_low) * 0.25))
            if recent_low > 0
            else 0.025
        )

        if ma20 and curr > ma20:
            buy_high = round(ma20 * (1 + vol_pct * 0.4), 1)
            buy_low = round(ma20 * (1 - vol_pct * 0.8), 1)
            if buy_high >= curr:
                buy_high = round(curr * 0.985, 1)
        else:
            buy_high = round(curr * (1 - vol_pct * 0.5), 1)
            buy_low = round(max(short_low * 0.98, curr * (1 - vol_pct * 1.5)), 1)

        safe_low, safe_high = min(buy_low, buy_high), max(buy_low, buy_high)
        target_sell = round(max(recent_high * 1.02, curr * 1.07), 1)
        stop_loss = round(safe_low * 0.95, 1)

        vol_peak_60 = calc_vol_peak_high(h_slice, v_slice, lookback=60)
        vol_peak_dist_pct = (
            round(((vol_peak_60 - curr) / curr) * 100.0, 2)
            if (vol_peak_60 and curr > 0)
            else None
        )
        key_bull_low_20 = calc_key_bull_low(o_slice, c_slice, l_slice, v_slice, lookback=20)
        atr14 = calc_atr(h_slice, l_slice, c_slice, period=14)
        atr_pct = round((atr14 / curr) * 100.0, 2) if (atr14 and curr > 0) else None
        atr_stop = None if (etf_mode or not atr14) else round(max(0.1, curr - 1.5 * atr14), 1)
        high_swing = (not etf_mode) and (atr_pct is not None and atr_pct >= 5.5)

        bench = bench_map.get(day) or {}
        taiex_chg5 = bench.get("taiexChg5Pct")
        taiex_chg20 = bench.get("taiexChg20Pct")
        taiex_last_chg = bench.get("taiexLastChgPct")
        rs5 = round(chg5_pct - taiex_chg5, 2) if taiex_chg5 is not None else None
        rs20 = round(chg20_pct - taiex_chg20, 2) if taiex_chg20 is not None else None
        rs_bonus, rs_tag = calc_rs_bonus(rs5, rs20, chg_pct, taiex_last_chg, etf_mode)

        # 策略 A（穩健低接）量價評分（與 scan_top100.analyze_stock 同步，無 rev_yoy / T86）
        score = 20
        if ma240 and curr >= ma240:
            score += 25
        elif ma240 and curr >= ma240 * 0.95:
            score += 10
        dist_pct = (curr - safe_high) / curr if curr > 0 else 0.1
        if dist_pct <= 0.03:
            score += 25
        elif dist_pct <= 0.06:
            score += 15
        if k_val > d_val:
            score += 15
        if rsi is not None and rsi <= 60:
            score += 15

        if ma60 and curr < ma60:
            score -= 15
        if low_liquidity or vol_drought:
            score -= 20
        if lev_inv:
            score -= 15

        curr_open = o_arr[i]
        curr_high = h_arr[i]
        curr_low = l_arr[i]
        lower_shadow_ratio = (
            ((min(curr_open, curr) - curr_low) / (curr_high - curr_low))
            if curr_high > curr_low
            else 0.0
        )
        has_support_candle = (curr > curr_open) or (lower_shadow_ratio >= 0.4)
        if has_support_candle:
            score += 5

        score += rs_bonus
        score = min(100, max(10, round(score)))
        if low_liquidity or vol_drought:
            score = min(score, 59)

        reasons: List[str] = []
        if ma240:
            reasons.append(f"站穩年線 ({ma240}) 之上" if curr >= ma240 else f"位於年線 ({ma240}) 下方築底")
        if ma60:
            reasons.append(f"守住季線 ({ma60}) 支撐" if curr >= ma60 else f"回測季線 ({ma60}) 下方")
        reasons.append(f"KD 黃金交叉 ({k_val}/{d_val})" if k_val > d_val else f"KD 偏弱整理 ({k_val}/{d_val})")
        if rs_tag:
            reasons.append(rs_tag)
        if has_support_candle:
            reasons.append("K棒止跌承接")
        if vol_signal:
            reasons.append(vol_signal)
        elif rsi is not None:
            reasons.append(f"RSI {rsi}")

        trend_label = "區間整理"
        if ma20 and ma60 and curr > ma20 and ma20 > ma60:
            trend_label = "強勢多頭"
        elif ma240 and curr < ma240:
            trend_label = "年線下築底"
        elif curr <= safe_high * 1.02:
            trend_label = "接近支撐區"

        # 策略 B（強勢突破）量價評分（與 scan_top100.analyze_stock 同步，無 T86 法人濾網）
        day_range = curr_high - curr_low
        close_pos = ((curr - curr_low) / day_range) if day_range > 0 else 1.0
        breakout_stop = min(
            round(curr * 0.96, 1),
            round(max(ma10 or (curr * 0.94), curr * 0.94), 1),
        )
        is_main_breakout = (
            (not etf_mode)
            and (not lev_inv)
            and (not low_liquidity)
            and bool(ma20 and ma60 and curr > ma20 and ma20 > ma60)
            and (chg_pct > 0)
            and (vol_ratio >= 1.3)
            and (recent_high > 0 and curr >= recent_high * 0.96)
        )
        is_candidate_breakout = (
            (not is_main_breakout)
            and (not etf_mode)
            and (not lev_inv)
            and (not low_liquidity)
            and bool(ma20 and curr >= ma20 * 0.99)
            and (chg_pct > 0)
            and (
                (recent_high > 0 and curr >= recent_high * 0.94 and vol_ratio >= 1.2)
                or (short_high > 0 and curr >= short_high * 0.995 and curr >= ma20 and vol_ratio >= 1.3)
            )
        )
        is_breakout = is_main_breakout or is_candidate_breakout
        breakout_tier = "MAIN" if is_main_breakout else ("CANDIDATE" if is_candidate_breakout else "")
        mom_score = 0
        mom_reasons: List[str] = []
        if is_breakout:
            if is_main_breakout:
                if ma240 and curr >= ma240:
                    mom_score += 25
                    mom_reasons.append("站穩月/季/年線多頭排列")
                else:
                    mom_score += 15
                    mom_reasons.append("月季線多頭排列")
            else:
                if ma60 and curr >= ma60:
                    mom_score += 14
                    mom_reasons.append("站上月/季線轉強候補（尚未多頭排列）")
                else:
                    mom_score += 10
                    mom_reasons.append("站穩月線轉強候補（尚未多頭排列）")

            if vol_ratio >= 2.0:
                mom_score += 25
            elif vol_ratio >= 1.5:
                mom_score += 20
            else:
                mom_score += 12

            if chg_pct >= 8.5:
                mom_score += 10
                mom_reasons.append(f"⚠️ 接近漲停 (+{chg_pct:.1f}%)")
            elif chg5_pct > 15.0:
                mom_score += 8
                mom_reasons.append(f"⚠️ 5日已大漲 (+{chg5_pct:.1f}%)")
            elif curr >= recent_high * 0.995 and 2.0 <= chg_pct <= 7.5:
                mom_score += 25
                mom_reasons.append("帶量創 20 日新高")
            else:
                mom_score += 18
                mom_reasons.append("接近 20 日高點強勢區")

            if close_pos < 0.4:
                mom_score -= 15
                mom_reasons.append("⚠️ 留長上影線")

            mom_score += rs_bonus
            if rs_tag:
                mom_reasons.append(rs_tag)
            if vol_peak_dist_pct is not None and 0.5 <= vol_peak_dist_pct <= 5.0:
                mom_score -= 8
                mom_reasons.append(f"⚠️ 緊鄰前波壓力 (+{vol_peak_dist_pct:.1f}%)")
            elif vol_peak_dist_pct is not None and vol_peak_dist_pct <= 0:
                mom_reasons.append("已過前波套牢")

        warn_mom = [x for x in mom_reasons if "⚠️" in x]
        normal_mom = [x for x in mom_reasons if "⚠️" not in x]
        kept_mom = (normal_mom[: max(1, 4 - len(warn_mom))] + warn_mom)[:4]

        item: Dict[str, Any] = {
            "code": code,
            "name": name,
            "market": market,
            "cat": cat_val,
            "sector": sector_val,
            "subSector": sub_sector_val or sector_val,
            "etfMode": etf_mode,
            "isPrototypeEtf": bool(etf_mode and not lev_inv),
            "price": curr,
            "chg": chg,
            "chgPct": chg_pct,
            "chg5Pct": chg5_pct,
            "chg20Pct": chg20_pct,
            "rs5": rs5,
            "rs20": rs20,
            "volPeak60": vol_peak_60,
            "volPeakDistPct": vol_peak_dist_pct,
            "keyBullLow20": key_bull_low_20,
            "atr14": atr14,
            "atrPct": atr_pct,
            "atrStop": atr_stop,
            "highSwing": high_swing,
            "avgVol5Lots": avg_vol5_lots,
            "volumeLots": vol_lots,
            "volRatio": vol_ratio,
            "volSignal": vol_signal,
            "aboveMa20": bool(ma20 and curr >= ma20),
            "lastDate": day,
            "ma5": ma5,
            "ma10": ma10,
            "ma20": ma20,
            "ma60": ma60,
            "ma240": ma240,
            "rsi": rsi,
            "k": k_val,
            "d": d_val,
            "safeBuyLow": safe_low,
            "safeBuyHigh": safe_high,
            "targetSell": target_sell,
            "stopLoss": stop_loss,
            "breakoutStop": breakout_stop,
            "isBreakout": is_breakout,
            "breakoutTier": breakout_tier,
            "momentumScore": mom_score,
            "breakoutReasons": " · ".join(kept_mom),
            "score": score,
            "trendLabel": trend_label,
            "reasonText": " · ".join(reasons[:4]),
        }
        results[day] = item

    return results


def calc_entry_fill(
    sig_close: float,
    next_bar: Optional[Dict[str, float]],
    mode: str = "close",
    chase_limit_pct: float = 5.0,
) -> Optional[float]:
    """計算 T+1 進場成交價（策略 A 與 B 統一套用 > chase_limit_pct 不追高與漲停鎖死買不到）。

    Parameters
    ----------
    sig_close : float
        T 日（訊號日）收盤價。
    next_bar : dict | None
        T+1 日線 dict，含 open / high / low / close / volume。
    mode : str
        "close"（預設，模擬 13:05 尾盤確認）或 "open"（隔日開盤對照）。
    chase_limit_pct : float
        T+1 進場價相較 T 日收盤價漲幅上限（%），超過則放棄進場回傳 None。
    """
    if not next_bar or sig_close <= 0:
        return None
    vol = float(next_bar.get("volume", 0) or 0)
    if vol <= 0:
        return None
    o = float(next_bar.get("open", 0) or 0)
    h = float(next_bar.get("high", 0) or 0)
    lo = float(next_bar.get("low", 0) or 0)
    c = float(next_bar.get("close", 0) or 0)
    if o <= 0 or c <= 0 or h <= 0 or lo <= 0:
        return None

    # 一字漲停鎖死（高=低=收且漲幅 >= +9.5%）視為買不到
    if h == lo == c and ((c - sig_close) / sig_close) >= 0.095:
        return None

    fill = c if mode == "close" else o
    gap_pct = ((fill - sig_close) / sig_close) * 100.0
    if gap_pct > chase_limit_pct:
        return None
    return fill


def calc_exit_fill(
    next_bar: Optional[Dict[str, float]],
    prev_close: float,
) -> Optional[float]:
    """T 日收盤觸發出場 → T+1 開盤價成交；一字跌停鎖死（高=低=收且跌幅 <= -9.5%）回傳 None 順延。"""
    if not next_bar or prev_close <= 0:
        return None
    vol = float(next_bar.get("volume", 0) or 0)
    if vol <= 0:
        return None
    o = float(next_bar.get("open", 0) or 0)
    h = float(next_bar.get("high", 0) or 0)
    lo = float(next_bar.get("low", 0) or 0)
    c = float(next_bar.get("close", 0) or 0)
    if o <= 0 or c <= 0 or h <= 0 or lo <= 0:
        return None

    # 一字跌停鎖死視為賣不掉，順延下一個交易日
    if h == lo == c and ((c - prev_close) / prev_close) <= -0.095:
        return None
    return o


def calc_trade_cost_detail(
    price: float,
    shares: int,
    side: str,
    is_etf: bool = False,
    fee_discount: float = 0.6,
    slippage_pct: float = 0.1,
) -> Dict[str, float]:
    """計算單筆買／賣交易成本明細（手續費＋證交稅＋滑價）。

    - 手續費：成交金額 × 0.1425% × 折數；整股（>= 1,000 股）低消 20 元、零股（< 1,000 股）低消 1 元。
    - 證交稅：僅賣出收取；個股 0.3%、ETF 0.1%。
    - 滑價：單邊預設 0.1%。
    """
    if price <= 0 or shares <= 0:
        return {"fee": 0.0, "tax": 0.0, "slippage": 0.0, "total": 0.0}
    side_norm = str(side).lower().strip()
    if side_norm not in ("buy", "sell"):
        raise ValueError(f"無效交易方向: {side}")

    notional = float(price) * int(shares)
    min_fee = 20.0 if int(shares) >= 1000 else 1.0
    raw_fee = math.floor(notional * 0.001425 * float(fee_discount))
    fee = float(max(min_fee, raw_fee))

    tax = 0.0
    if side_norm == "sell":
        tax_rate = 0.001 if is_etf else 0.003
        tax = float(math.floor(notional * tax_rate))

    slippage = round(notional * (float(slippage_pct) / 100.0), 2)
    total = round(fee + tax + slippage, 2)
    return {"fee": fee, "tax": tax, "slippage": slippage, "total": total}


def calc_trade_cost(
    price: float,
    shares: int,
    side: str,
    is_etf: bool = False,
    fee_discount: float = 0.6,
    slippage_pct: float = 0.1,
) -> float:
    """回傳單筆交易總成本（手續費＋證交稅＋滑價）。"""
    return calc_trade_cost_detail(
        price=price,
        shares=shares,
        side=side,
        is_etf=is_etf,
        fee_discount=fee_discount,
        slippage_pct=slippage_pct,
    )["total"]


def dedupe_signals(
    events: Sequence[Dict[str, Any]],
    cooldown_days: int = 10,
    trading_dates: Optional[Sequence[str]] = None,
    key_fields: Tuple[str, ...] = ("code", "strategy"),
) -> List[Dict[str, Any]]:
    """同檔同策略在 cooldown_days 個交易日內只計第一次訊號，避免連續多日重複灌水。"""
    if not events:
        return []

    if trading_dates is not None:
        date_to_idx = {str(d): idx for idx, d in enumerate(trading_dates)}
    else:
        uniq = sorted({str(ev["date"]) for ev in events})
        date_to_idx = {d: idx for idx, d in enumerate(uniq)}

    sorted_events = sorted(events, key=lambda ev: (str(ev["date"]), str(ev.get("code", ""))))
    last_seen: Dict[Tuple[Any, ...], int] = {}
    kept: List[Dict[str, Any]] = []

    for ev in sorted_events:
        day = str(ev["date"])
        idx = date_to_idx.get(day)
        if idx is None:
            continue
        key = tuple(ev.get(f) for f in key_fields)
        prev_idx = last_seen.get(key)
        if prev_idx is not None and (idx - prev_idx) < cooldown_days:
            continue
        last_seen[key] = idx
        kept.append(ev)
    return kept


def detect_unrecorded_gaps(
    dates: Sequence[str],
    opens: Sequence[float],
    closes: Sequence[float],
    splits_by_date: Optional[Dict[str, float]] = None,
    dividends_by_date: Optional[Dict[str, float]] = None,
    drop_threshold_pct: float = -11.5,
    jump_threshold_pct: float = 11.5,
) -> List[Dict[str, Any]]:
    """偵測單日開盤異常跳空超過台股漲跌停幅度、且無分割／配股紀錄之日期（供排除異常區間）。"""
    n = min(len(dates), len(opens), len(closes))
    splits = splits_by_date or {}
    divs = dividends_by_date or {}
    anomalies: List[Dict[str, Any]] = []

    for i in range(1, n):
        prev_c = float(closes[i - 1])
        curr_o = float(opens[i])
        day = str(dates[i])
        if prev_c <= 0 or curr_o <= 0:
            continue
        # 若當日已有明確分割紀錄（例如 0050 2025-06 1 拆 4），屬正常調整不列異常
        split_ratio = float(splits.get(day, 0) or 0)
        if split_ratio > 0 and abs(split_ratio - 1.0) > 1e-6:
            continue
        # 扣除現金股利再檢驗隔日開盤跳空
        cash_div = float(divs.get(day, 0) or 0)
        adj_prev = prev_c - cash_div
        if adj_prev <= 0:
            continue
        gap_pct = ((curr_o - adj_prev) / adj_prev) * 100.0
        if gap_pct <= drop_threshold_pct or gap_pct >= jump_threshold_pct:
            anomalies.append(
                {
                    "date": day,
                    "prev_close": round(prev_c, 2),
                    "open": round(curr_o, 2),
                    "cash_div": round(cash_div, 2),
                    "gap_pct": round(gap_pct, 2),
                }
            )
    return anomalies


def round_robin_candidates(
    a_list: Sequence[Dict[str, Any]],
    b_list: Sequence[Dict[str, Any]],
    max_total: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """A+B 混合帳戶依策略內排名輪流取（A1 → B1 → A2 → B2），不混比兩種分數，並自動去重。"""
    picked: List[Dict[str, Any]] = []
    seen_codes: Set[str] = set()
    ia, ib = 0, 0
    turn = "A"

    while ia < len(a_list) or ib < len(b_list):
        if max_total is not None and len(picked) >= max_total:
            break
        if turn == "A":
            if ia < len(a_list):
                cand = dict(a_list[ia])
                ia += 1
                code = str(cand.get("code", ""))
                if code and code not in seen_codes:
                    seen_codes.add(code)
                    cand.setdefault("pickedStrategy", "A")
                    picked.append(cand)
            turn = "B"
        else:
            if ib < len(b_list):
                cand = dict(b_list[ib])
                ib += 1
                code = str(cand.get("code", ""))
                if code and code not in seen_codes:
                    seen_codes.add(code)
                    cand.setdefault("pickedStrategy", "B")
                    picked.append(cand)
            turn = "A"
    return picked


def chunk_tickers(tickers: Sequence[str], batch_size: int = 50) -> List[List[str]]:
    """將標的清單切為固定大小批次，避免 Yahoo Finance 單次請求過大觸發 429。"""
    if batch_size <= 0:
        raise ValueError("batch_size 必須大於 0")
    cleaned = [str(t).strip() for t in tickers if str(t).strip()]
    return [cleaned[i : i + batch_size] for i in range(0, len(cleaned), batch_size)]


def backoff_seconds(attempt: int, base: float = 2.0, cap: float = 60.0) -> float:
    """計算遇 429 或連線錯誤時的指數退避等待秒數（attempt 從 0 起算）。"""
    if attempt < 0:
        attempt = 0
    wait = float(base) * (2 ** int(attempt))
    return float(min(cap, wait))


def pending_batches(
    all_batch_ids: Iterable[str],
    completed_batch_ids: Iterable[str],
) -> List[str]:
    """斷點續傳：回傳尚未完成快取的批次編號（維持原順序）。"""
    done = set(completed_batch_ids)
    return [bid for bid in all_batch_ids if bid not in done]


def bootstrap_ci(
    values: Sequence[float],
    n_resamples: int = 1000,
    ci: float = 0.95,
    seed: int = 42,
) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    """以自助抽樣（Bootstrap）估計樣本平均值與信賴區間 (mean, ci_low, ci_high)。"""
    nums = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    n = len(nums)
    if n == 0:
        return None, None, None
    mean_val = sum(nums) / n
    if n == 1:
        m = round(mean_val, 3)
        return m, m, m

    rng = random.Random(seed)
    means: List[float] = []
    for _ in range(n_resamples):
        sample_sum = 0.0
        for _ in range(n):
            sample_sum += nums[rng.randrange(n)]
        means.append(sample_sum / n)
    means.sort()

    alpha = (1.0 - ci) / 2.0
    lo_idx = max(0, min(n_resamples - 1, int(math.floor(alpha * n_resamples))))
    hi_idx = max(0, min(n_resamples - 1, int(math.ceil((1.0 - alpha) * n_resamples)) - 1))
    return round(mean_val, 3), round(means[lo_idx], 3), round(means[hi_idx], 3)


def summarize_event_returns(
    returns: Sequence[float],
    excess_0050: Optional[Sequence[float]] = None,
    excess_pool: Optional[Sequence[float]] = None,
    min_sample: int = 30,
    seed: int = 42,
) -> Dict[str, Any]:
    """彙整事件研究報酬統計：樣本數 n（<30 標記低樣本）、平均、中位數、勝率、CI 與雙超額。"""
    nums = [float(v) for v in returns if v is not None and math.isfinite(float(v))]
    n = len(nums)
    if n == 0:
        return {
            "n": 0,
            "low_sample": True,
            "mean": None,
            "median": None,
            "win_rate": None,
            "ci_low": None,
            "ci_high": None,
            "excess_0050_mean": None,
            "excess_pool_mean": None,
        }

    mean_val, ci_low, ci_high = bootstrap_ci(nums, n_resamples=600, ci=0.95, seed=seed)
    med_val = round(statistics.median(nums), 3)
    win_rate = round((sum(1 for x in nums if x > 0) / n) * 100.0, 1)

    ex0050 = None
    if excess_0050 is not None:
        e1 = [float(v) for v in excess_0050 if v is not None and math.isfinite(float(v))]
        if e1:
            ex0050 = round(sum(e1) / len(e1), 3)

    expool = None
    if excess_pool is not None:
        e2 = [float(v) for v in excess_pool if v is not None and math.isfinite(float(v))]
        if e2:
            expool = round(sum(e2) / len(e2), 3)

    return {
        "n": n,
        "low_sample": n < min_sample,
        "mean": mean_val,
        "median": med_val,
        "win_rate": win_rate,
        "ci_low": ci_low,
        "ci_high": ci_high,
        "excess_0050_mean": ex0050,
        "excess_pool_mean": expool,
    }


class Position:
    """Meridian v6.2 出場與移動停利保本狀態機（T 日收盤判斷 → T+1 開盤執行）。

    - 原型 ETF：永不設短線停損。
    - 策略 A（穩健低接）：
      * 跌破防守價全出（啟用保本或已減碼後，防守價上移至成本保本價）。
      * 獲利 > 0 且觸及 targetSell / volPeak60 / 10MA 正乖離 >= +8% → 減碼 50% 並拉成本保本。
      * 獲利曾達 >= +8% → 防守上移至成本保本價（不在 +5% 提早拉保本）。
    - 策略 B（強勢突破）：
      * 嚴守 max(breakoutStop, ma10, keyBullLow20)（啟用保本後再取 max(breakeven)），跌破全出。
      * 10MA 正乖離 >= +15%，或曾獲利 > +3% 後跌破 5MA → 減碼 50% 並拉成本保本。
    - 除息假破線豁免：近 15 個交易日內有除息缺口時，防守價比較一律使用含息價（curr + gap）。
    """

    def __init__(
        self,
        code: str,
        name: str,
        strategy: str,
        entry_date: str,
        entry_price: float,
        shares: int,
        stop_loss: float,
        target_sell: float = 0.0,
        vol_peak_60: Optional[float] = None,
        breakout_stop: Optional[float] = None,
        key_bull_low_20: Optional[float] = None,
        is_etf: bool = False,
        is_prototype_etf: bool = False,
        initial_risk: float = 0.0,
        entry_cost: float = 0.0,
    ) -> None:
        self.code = str(code)
        self.name = str(name)
        self.strategy = str(strategy).upper()
        self.entry_date = str(entry_date)
        self.entry_price = float(entry_price)
        self.shares = int(shares)
        self.initial_shares = int(shares)
        self.stop_loss = float(stop_loss)
        self.target_sell = float(target_sell or 0.0)
        self.vol_peak_60 = float(vol_peak_60) if vol_peak_60 else None
        self.breakout_stop = float(breakout_stop) if breakout_stop else None
        self.key_bull_low_20 = float(key_bull_low_20) if key_bull_low_20 else None
        self.is_etf = bool(is_etf)
        self.is_prototype_etf = bool(is_prototype_etf)
        self.initial_risk = float(initial_risk)
        self.entry_cost = float(entry_cost)

        self.half_sold = False
        self.breakeven_active = False
        self.max_gain_pct = 0.0
        self.ever_reached_8pct = False
        self.holding_days = 0
        self.realized_pnl = 0.0
        self.total_cost = float(entry_cost)
        self.dividends_received = 0.0
        self.pending_action: Optional[str] = None  # "HALF" | "FULL" | None
        self.pending_reason: str = ""

    def breakeven_price(self, fee_discount: float = 0.6, slippage_pct: float = 0.1) -> float:
        """含雙邊手續費、證交稅與滑價之成本保本價。"""
        tax_rate = 0.001 if self.is_etf else 0.003
        round_trip_rate = (2.0 * 0.001425 * fee_discount) + tax_rate + (2.0 * slippage_pct / 100.0)
        return round(self.entry_price * (1.0 + round_trip_rate), 2)

    def current_risk_twd(self, fee_discount: float = 0.6, slippage_pct: float = 0.1) -> float:
        """估算目前部位若觸及有效防守價之潛在最大停損金額（用於總風險 <= 10,000 控管）。"""
        if self.is_prototype_etf or self.shares <= 0:
            return 0.0
        if self.breakeven_active or self.half_sold:
            return 0.0
        stop_ref = self.stop_loss
        if self.strategy == "B":
            cands = [x for x in (self.breakout_stop, self.key_bull_low_20, self.stop_loss) if x and x > 0]
            stop_ref = max(cands) if cands else self.stop_loss
        per_share_risk = max(0.0, self.entry_price - stop_ref)
        return round(per_share_risk * self.shares, 2)

    def evaluate_close(
        self,
        curr_price: float,
        ma5: Optional[float] = None,
        ma10: Optional[float] = None,
        recent_ex_div_gap: float = 0.0,
        fee_discount: float = 0.6,
        slippage_pct: float = 0.1,
        exit_mode: str = "v6.2",
        fixed_hold_days: int = 15,
    ) -> Tuple[Optional[str], str]:
        """於 T 日收盤評估隔日（T+1 開盤）出場動作，回傳 (action, reason)。"""
        self.holding_days += 1
        if curr_price <= 0 or self.entry_price <= 0:
            return None, ""

        # 含息價（供近 15 日除息假破線豁免）
        eff_price = float(curr_price) + max(0.0, float(recent_ex_div_gap or 0.0))
        gain_pct = ((eff_price - self.entry_price) / self.entry_price) * 100.0
        if gain_pct > self.max_gain_pct:
            self.max_gain_pct = gain_pct
        if gain_pct >= 8.0:
            self.ever_reached_8pct = True

        # 原型 ETF 永不設短線停損
        if self.is_prototype_etf:
            return None, ""

        # 固定持有對照組（不套用 v6.2 移動停利，用於對比防坐電梯效果）
        if exit_mode == "fixed":
            base_stop = self.breakout_stop if (self.strategy == "B" and self.breakout_stop) else self.stop_loss
            if base_stop > 0 and eff_price < base_stop:
                return "FULL", "固定對照組跌破初始防守"
            if self.holding_days >= fixed_hold_days:
                return "FULL", f"固定持有滿{fixed_hold_days}日出場"
            return None, ""

        be_px = self.breakeven_price(fee_discount=fee_discount, slippage_pct=slippage_pct)

        if self.strategy == "A":
            if self.ever_reached_8pct:
                self.breakeven_active = True
            active_stop = max(self.stop_loss, be_px) if (self.breakeven_active or self.half_sold) else self.stop_loss
            if active_stop > 0 and eff_price < active_stop:
                reason = "跌破成本保本價全出" if (self.breakeven_active or self.half_sold) else "跌破策略A防守價停損"
                return "FULL", reason

            if not self.half_sold and gain_pct > 0:
                bias10 = ((curr_price - ma10) / ma10 * 100.0) if (ma10 and ma10 > 0) else 0.0
                hit_target = self.target_sell > 0 and curr_price >= self.target_sell
                hit_peak = self.vol_peak_60 is not None and self.vol_peak_60 > 0 and curr_price >= self.vol_peak_60
                hit_bias = bias10 >= 8.0
                if hit_target or hit_peak or hit_bias:
                    return "HALF", "策略A達停利階梯減碼50%並拉保本"
            return None, ""

        # 策略 B（強勢突破）
        stop_cands = [x for x in (self.breakout_stop, ma10, self.key_bull_low_20) if x is not None and x > 0]
        hard_stop = max(stop_cands) if stop_cands else self.stop_loss
        if self.breakeven_active or self.half_sold:
            hard_stop = max(hard_stop, be_px)
        if hard_stop > 0 and eff_price < hard_stop:
            return "FULL", "策略B跌破10MA/關鍵紅K/保本全出"

        if not self.half_sold:
            bias10 = ((curr_price - ma10) / ma10 * 100.0) if (ma10 and ma10 > 0) else 0.0
            if bias10 >= 15.0:
                return "HALF", "策略B 10MA正乖離>=15%過熱減碼50%拉保本"
            if self.max_gain_pct > 3.0 and ma5 is not None and ma5 > 0 and eff_price < ma5:
                return "HALF", "策略B跌破5MA減碼50%並拉保本"
        return None, ""


def calc_position_size(
    entry_price: float,
    stop_price: float,
    cash_available: float,
    total_equity: float,
    current_invested: float,
    thermo_hi_pct: float,
    current_total_risk: float,
    max_risk_per_trade: float = 3000.0,
    max_total_risk: float = 10000.0,
    max_positions: int = 3,
    is_etf: bool = False,
    fee_discount: float = 0.6,
    slippage_pct: float = 0.1,
) -> Tuple[int, float]:
    """依分析師核定實戰以損定倉紅線計算可買股數（零股制）與初始停損風險金額。

    紅線：
    1. 單筆最大停損 <= 3,000 元（20 萬之 1.5%）
    2. 同時持有主動個股總停損風險 <= 10,000 元
    3. 總持股比例不超過當日大盤溫度計上限（thermo_hi_pct%）
    """
    if entry_price <= 0 or cash_available <= 0 or total_equity <= 0:
        return 0, 0.0

    remaining_risk_budget = max_total_risk - current_total_risk
    if remaining_risk_budget <= 100.0:
        return 0, 0.0

    # 溫度計持股比例上限可新增額度
    max_invested = total_equity * (float(thermo_hi_pct) / 100.0)
    thermo_room = max_invested - current_invested
    if thermo_room <= entry_price:
        return 0, 0.0

    # 以損定倉估算股數上限
    per_share_risk = entry_price - stop_price
    if per_share_risk <= 0:
        per_share_risk = entry_price * 0.06  # 保底 6% 防守距離避免除以零

    allowed_trade_risk = min(float(max_risk_per_trade), remaining_risk_budget)
    risk_capped_shares = int(math.floor(allowed_trade_risk / per_share_risk))

    # 單檔資金上限與可動用現金限制（預留買進交易成本）
    per_slot_cap = total_equity / max(1, int(max_positions))
    budget_cap = min(cash_available, thermo_room, per_slot_cap)
    est_cost_rate = 0.001425 * fee_discount + (slippage_pct / 100.0) + 0.001
    cash_capped_shares = int(math.floor(budget_cap / (entry_price * (1.0 + est_cost_rate))))

    shares = min(risk_capped_shares, cash_capped_shares)
    if shares <= 0:
        return 0, 0.0

    # 確認含實際手續費與滑價後不超出可動用現金
    while shares > 0:
        buy_cost = calc_trade_cost(
            entry_price, shares, "buy", is_etf=is_etf, fee_discount=fee_discount, slippage_pct=slippage_pct
        )
        if (entry_price * shares + buy_cost) <= cash_available:
            break
        shares -= 1

    if shares <= 0:
        return 0, 0.0
    init_risk = round(per_share_risk * shares, 2)
    return shares, init_risk


def calc_portfolio_metrics(
    equity_curve: Sequence[Dict[str, Any]],
    closed_trades: Sequence[Dict[str, Any]],
    initial_capital: float,
    bench_0050_tr: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """計算分析師核定之 5 項實戰核心指標與標準績效統計。"""
    if not equity_curve:
        return {"error": "無有效淨值曲線"}

    dates = [str(r["date"]) for r in equity_curve]
    equities = [float(r["equity"]) for r in equity_curve]
    exposures = [float(r.get("exposure_pct", 0.0)) for r in equity_curve]
    n_days = len(equities)
    years = max(n_days / 252.0, 1.0 / 252.0)

    end_eq = equities[-1]
    total_ret_pct = ((end_eq - initial_capital) / initial_capital) * 100.0
    cagr_pct = (((end_eq / initial_capital) ** (1.0 / years)) - 1.0) * 100.0 if end_eq > 0 else -100.0

    # 1) MDD 與最長水下天數（創高前最長套牢天數）
    peak = equities[0]
    mdd_pct = 0.0
    cur_uw = 0
    max_uw_days = 0
    drawdowns: List[float] = []
    for eq in equities:
        if eq >= peak:
            peak = eq
            cur_uw = 0
            drawdowns.append(0.0)
        else:
            cur_uw += 1
            if cur_uw > max_uw_days:
                max_uw_days = cur_uw
            dd = ((eq - peak) / peak) * 100.0
            drawdowns.append(round(dd, 3))
            if dd < mdd_pct:
                mdd_pct = dd

    # 日報酬率、Sharpe、Sortino
    daily_rets: List[float] = []
    for i in range(1, n_days):
        if equities[i - 1] > 0:
            daily_rets.append((equities[i] - equities[i - 1]) / equities[i - 1])
    mean_d = (sum(daily_rets) / len(daily_rets)) if daily_rets else 0.0
    std_d = (
        math.sqrt(sum((r - mean_d) ** 2 for r in daily_rets) / max(1, len(daily_rets) - 1))
        if len(daily_rets) > 1
        else 0.0
    )
    neg_rets = [r for r in daily_rets if r < 0]
    down_std = (
        math.sqrt(sum(r * r for r in neg_rets) / max(1, len(neg_rets)))
        if neg_rets
        else 0.0
    )
    sharpe = round((mean_d / std_d) * math.sqrt(252.0), 2) if std_d > 0 else 0.0
    sortino = round((mean_d / down_std) * math.sqrt(252.0), 2) if down_std > 0 else 0.0

    # 2) 勝率、賺賠比與單筆平均期望值（R 倍數）
    n_trades = len(closed_trades)
    wins = [float(t["net_pnl"]) for t in closed_trades if float(t["net_pnl"]) > 0]
    losses = [float(t["net_pnl"]) for t in closed_trades if float(t["net_pnl"]) <= 0]
    win_rate_pct = round((len(wins) / n_trades) * 100.0, 1) if n_trades > 0 else 0.0
    avg_win = (sum(wins) / len(wins)) if wins else 0.0
    avg_loss = (abs(sum(losses)) / len(losses)) if losses else 0.0
    profit_loss_ratio = round(avg_win / avg_loss, 2) if avg_loss > 0 else (99.0 if avg_win > 0 else 0.0)

    r_vals = [float(t["r_multiple"]) for t in closed_trades if t.get("r_multiple") is not None]
    avg_r = round(sum(r_vals) / len(r_vals), 3) if r_vals else 0.0

    # 3) 分年度（2022-2023 / 2024-2025 / 近 1 年 252 日）平均持股比例 vs 0050 含息超額
    recent_start = dates[-252] if n_days >= 252 else dates[0]
    buckets = {
        "2022-2023(乾淨樣本外)": [i for i, d in enumerate(dates) if d < recent_start and int(d[:4]) <= 2023],
        "2024-2025": [i for i, d in enumerate(dates) if d < recent_start and int(d[:4]) >= 2024],
        "近1年(最近252日)": [i for i, d in enumerate(dates) if d >= recent_start],
    }
    yearly_breakdown: List[Dict[str, Any]] = []
    b0050 = bench_0050_tr or {}
    for label, idxs in buckets.items():
        if len(idxs) < 2:
            continue
        i0, i1 = idxs[0], idxs[-1]
        strat_ret = ((equities[i1] - equities[i0]) / equities[i0]) * 100.0 if equities[i0] > 0 else 0.0
        avg_exp = sum(exposures[k] for k in idxs) / len(idxs)
        b_ret = None
        if dates[i0] in b0050 and dates[i1] in b0050 and b0050[dates[i0]] > 0:
            b_ret = ((b0050[dates[i1]] - b0050[dates[i0]]) / b0050[dates[i0]]) * 100.0
        sub_peak = equities[i0]
        sub_mdd = 0.0
        for k in idxs:
            eq_k = equities[k]
            if eq_k >= sub_peak:
                sub_peak = eq_k
            elif sub_peak > 0:
                dd_k = ((eq_k - sub_peak) / sub_peak) * 100.0
                if dd_k < sub_mdd:
                    sub_mdd = dd_k
        yearly_breakdown.append(
            {
                "period": label,
                "days": len(idxs),
                "avg_exposure_pct": round(avg_exp, 1),
                "strategy_ret_pct": round(strat_ret, 2),
                "mdd_pct": round(sub_mdd, 2),
                "bench_0050_ret_pct": round(b_ret, 2) if b_ret is not None else None,
                "excess_vs_0050_pct": round(strat_ret - b_ret, 2) if b_ret is not None else None,
            }
        )

    # 4) 年化交易次數與總交易成本佔比
    annualized_trades = round(n_trades / years, 1)
    total_cost_twd = round(sum(float(t.get("total_cost", 0.0)) for t in closed_trades), 2)
    cost_pct_of_capital = round((total_cost_twd / initial_capital) * 100.0, 2)

    # 5) v6.2 防坐電梯指標：曾浮盈 >= +8% 最後卻虧損出場的比例
    reached_8 = [t for t in closed_trades if t.get("ever_reached_8pct")]
    reached_8_loss = [t for t in reached_8 if float(t["net_pnl"]) < 0]
    elevator_loss_pct = (
        round((len(reached_8_loss) / len(reached_8)) * 100.0, 1) if reached_8 else 0.0
    )

    calmar_ratio = (
        round(cagr_pct / abs(mdd_pct), 2)
        if mdd_pct < 0
        else (99.0 if cagr_pct > 0 else 0.0)
    )

    return {
        "total_ret_pct": round(total_ret_pct, 2),
        "cagr_pct": round(cagr_pct, 2),
        "mdd_pct": round(mdd_pct, 2),
        "calmar_ratio": calmar_ratio,
        "max_underwater_days": max_uw_days,
        "sharpe": sharpe,
        "sortino": sortino,
        "n_trades": n_trades,
        "win_rate_pct": win_rate_pct,
        "profit_loss_ratio": profit_loss_ratio,
        "avg_r_multiple": avg_r,
        "avg_exposure_pct": round(sum(exposures) / n_days, 1),
        "annualized_trades": annualized_trades,
        "total_cost_twd": total_cost_twd,
        "cost_pct_of_capital": cost_pct_of_capital,
        "reached_8pct_count": len(reached_8),
        "reached_8pct_loss_count": len(reached_8_loss),
        "elevator_loss_pct": elevator_loss_pct,
        "yearly_breakdown": yearly_breakdown,
        "drawdowns": drawdowns,
    }


def simulate_portfolio(
    trading_dates: Sequence[str],
    signals_by_date: Dict[str, List[Dict[str, Any]]],
    bar_lookup: Dict[str, Dict[str, Dict[str, float]]],
    dividends_by_tk: Dict[str, Dict[str, float]],
    thermo_by_date: Dict[str, Dict[str, Any]],
    account_type: str = "AB",
    exit_mode: str = "v6.2",
    initial_capital: float = 200000.0,
    max_positions: int = 3,
    max_risk_per_trade: float = 3000.0,
    max_total_risk: float = 10000.0,
    entry_mode: str = "close",
    chase_limit_pct: float = 5.0,
    fee_discount: float = 0.6,
    slippage_pct: float = 0.1,
    score_threshold_a: int = 80,
    fixed_hold_days: int = 15,
    bench_0050_tr: Optional[Dict[str, float]] = None,
    excluded_dates_by_tk: Optional[Dict[str, Set[str]]] = None,
) -> Dict[str, Any]:
    """20 萬實戰帳戶模擬引擎（純 A / 純 B / A+B 輪流取，套用分析師核定以損定倉紅線）。"""
    acc = str(account_type).upper()
    if acc not in ("A", "B", "AB"):
        raise ValueError(f"不支援的帳戶類型：{account_type}")

    cash = float(initial_capital)
    positions: Dict[str, Position] = {}  # key = yf_ticker or code
    pending_entries: List[Dict[str, Any]] = []
    closed_trades: List[Dict[str, Any]] = []
    equity_curve: List[Dict[str, Any]] = []
    excl_map = excluded_dates_by_tk or {}

    # 追蹤各標的近 15 個交易日除息缺口：{tk: [(day_idx, div_amt), ...]}
    recent_divs: Dict[str, List[Tuple[int, float]]] = {}
    last_close_by_tk: Dict[str, float] = {}

    for day_idx, day in enumerate(trading_dates):
        # 1) 更新當日現金股利入帳與除息缺口紀錄
        for tk, pos in list(positions.items()):
            div_amt = float(dividends_by_tk.get(tk, {}).get(day, 0.0) or 0.0)
            if div_amt > 0 and pos.shares > 0:
                payout = round(div_amt * pos.shares, 2)
                cash += payout
                pos.dividends_received += payout
                recent_divs.setdefault(tk, []).append((day_idx, div_amt))

        # 2) 執行昨日收盤排程之出場單（T+1 開盤價成交，跌停鎖死順延）
        for tk, pos in list(positions.items()):
            if not pos.pending_action:
                continue
            bar = bar_lookup.get(tk, {}).get(day)
            prev_c = last_close_by_tk.get(tk, pos.entry_price)
            fill = calc_exit_fill(bar, prev_c)
            if fill is None:
                continue  # 跌停鎖死或停牌，順延至下一個交易日

            if pos.pending_action == "HALF" and pos.shares >= 2:
                sell_shares = pos.shares // 2
                cost = calc_trade_cost(
                    fill, sell_shares, "sell", is_etf=pos.is_etf,
                    fee_discount=fee_discount, slippage_pct=slippage_pct,
                )
                proceeds = fill * sell_shares - cost
                cash += proceeds
                part_pnl = (fill - pos.entry_price) * sell_shares - cost
                pos.realized_pnl += part_pnl
                pos.total_cost += cost
                pos.shares -= sell_shares
                pos.half_sold = True
                pos.breakeven_active = True
                pos.pending_action = None
                pos.pending_reason = ""
            else:
                sell_shares = pos.shares
                cost = calc_trade_cost(
                    fill, sell_shares, "sell", is_etf=pos.is_etf,
                    fee_discount=fee_discount, slippage_pct=slippage_pct,
                )
                proceeds = fill * sell_shares - cost
                cash += proceeds
                final_part_pnl = (fill - pos.entry_price) * sell_shares - cost
                # 整筆交易淨損益 = 兩段賣出損益 - 買進成本 + 實收現金股利
                total_net_pnl = round(pos.realized_pnl + final_part_pnl - pos.entry_cost + pos.dividends_received, 2)
                total_cost = round(pos.total_cost + cost, 2)
                r_mult = round(total_net_pnl / pos.initial_risk, 3) if pos.initial_risk > 0 else None
                closed_trades.append(
                    {
                        "code": pos.code,
                        "name": pos.name,
                        "strategy": pos.strategy,
                        "entry_date": pos.entry_date,
                        "exit_date": day,
                        "entry_price": pos.entry_price,
                        "exit_price": fill,
                        "initial_shares": pos.initial_shares,
                        "holding_days": pos.holding_days,
                        "net_pnl": total_net_pnl,
                        "ret_pct": round((total_net_pnl / (pos.entry_price * pos.initial_shares)) * 100.0, 2)
                        if pos.entry_price * pos.initial_shares > 0
                        else 0.0,
                        "r_multiple": r_mult,
                        "total_cost": total_cost,
                        "ever_reached_8pct": pos.ever_reached_8pct,
                        "half_sold": pos.half_sold,
                        "exit_reason": pos.pending_reason,
                    }
                )
                del positions[tk]

        # 3) 執行昨日收盤排程之新進場單（檢查名額、總風險 <= 10,000、溫度計上限）
        thermo_hi = float(thermo_by_date.get(day, {}).get("hi", 70))
        if pending_entries:
            for cand in pending_entries:
                if len(positions) >= max_positions:
                    break
                tk = cand["tk"]
                if tk in positions:
                    continue
                if day in excl_map.get(tk, set()):
                    continue
                bar = bar_lookup.get(tk, {}).get(day)
                fill = calc_entry_fill(cand["sig_close"], bar, mode=entry_mode, chase_limit_pct=chase_limit_pct)
                if fill is None:
                    continue

                # 計算當下總市值與總停損風險
                invested_now = sum(
                    (bar_lookup.get(ptk, {}).get(day, {}).get("close") or last_close_by_tk.get(ptk, p.entry_price))
                    * p.shares
                    for ptk, p in positions.items()
                )
                equity_now = cash + invested_now
                cur_risk = sum(p.current_risk_twd(fee_discount, slippage_pct) for p in positions.values())

                stop_ref = cand["breakout_stop"] if cand["pickedStrategy"] == "B" else cand["stop_loss"]
                shares, init_risk = calc_position_size(
                    entry_price=fill,
                    stop_price=stop_ref,
                    cash_available=cash,
                    total_equity=equity_now,
                    current_invested=invested_now,
                    thermo_hi_pct=thermo_hi,
                    current_total_risk=cur_risk,
                    max_risk_per_trade=max_risk_per_trade,
                    max_total_risk=max_total_risk,
                    max_positions=max_positions,
                    is_etf=False,
                    fee_discount=fee_discount,
                    slippage_pct=slippage_pct,
                )
                if shares <= 0:
                    continue

                buy_cost = calc_trade_cost(
                    fill, shares, "buy", is_etf=False,
                    fee_discount=fee_discount, slippage_pct=slippage_pct,
                )
                cash -= (fill * shares + buy_cost)
                positions[tk] = Position(
                    code=cand["code"],
                    name=cand["name"],
                    strategy=cand["pickedStrategy"],
                    entry_date=day,
                    entry_price=fill,
                    shares=shares,
                    stop_loss=cand["stop_loss"],
                    target_sell=cand["target_sell"],
                    vol_peak_60=cand["vol_peak_60"],
                    breakout_stop=cand["breakout_stop"],
                    key_bull_low_20=cand["key_bull_low_20"],
                    is_etf=False,
                    is_prototype_etf=False,
                    initial_risk=init_risk,
                    entry_cost=buy_cost,
                )
        pending_entries = []

        # 4) T 日收盤：更新收盤價、評估既有持股出場條件、記錄淨值與明日候選
        day_sig_by_tk = {str(it.get("yf_ticker") or it["code"]): it for it in signals_by_date.get(day, [])}
        invested_eod = 0.0
        for tk, pos in positions.items():
            bar = bar_lookup.get(tk, {}).get(day)
            curr_px = float(bar["close"]) if (bar and bar.get("close", 0) > 0) else last_close_by_tk.get(tk, pos.entry_price)
            last_close_by_tk[tk] = curr_px
            invested_eod += curr_px * pos.shares

            if not pos.pending_action:
                sig_it = day_sig_by_tk.get(tk) or {}
                gap15 = sum(amt for d_i, amt in recent_divs.get(tk, []) if 0 <= (day_idx - d_i) <= 15)
                act, reason = pos.evaluate_close(
                    curr_price=curr_px,
                    ma5=sig_it.get("ma5"),
                    ma10=sig_it.get("ma10"),
                    recent_ex_div_gap=gap15,
                    fee_discount=fee_discount,
                    slippage_pct=slippage_pct,
                    exit_mode=exit_mode,
                    fixed_hold_days=fixed_hold_days,
                )
                if act:
                    pos.pending_action = act
                    pos.pending_reason = reason

        # 更新當日所有有報價標的之最新收盤
        for tk, it in day_sig_by_tk.items():
            if it.get("price", 0) > 0:
                last_close_by_tk[tk] = float(it["price"])

        total_eq = cash + invested_eod
        exposure_pct = (invested_eod / total_eq * 100.0) if total_eq > 0 else 0.0
        equity_curve.append(
            {
                "date": day,
                "equity": round(total_eq, 2),
                "cash": round(cash, 2),
                "invested": round(invested_eod, 2),
                "exposure_pct": round(exposure_pct, 2),
                "n_positions": len(positions),
                "regime": thermo_by_date.get(day, {}).get("regime", "未知"),
            }
        )

        # 收集明日候選（原型 ETF 獨立統計不佔波段名額；只取乾淨訊號）
        a_cands: List[Dict[str, Any]] = []
        b_cands: List[Dict[str, Any]] = []
        for it in signals_by_date.get(day, []):
            if it.get("etfMode"):
                continue
            tk = str(it.get("yf_ticker") or it["code"])
            if acc in ("A", "AB") and it.get("score", 0) >= score_threshold_a:
                if classify_warning_group(it, for_breakout=False) == "clean":
                    a_cands.append(
                        {
                            "tk": tk,
                            "code": it["code"],
                            "name": it["name"],
                            "score": it["score"],
                            "sig_close": it["price"],
                            "stop_loss": it["stopLoss"],
                            "target_sell": it["targetSell"],
                            "vol_peak_60": it.get("volPeak60"),
                            "breakout_stop": it["breakoutStop"],
                            "key_bull_low_20": it.get("keyBullLow20"),
                            "pickedStrategy": "A",
                        }
                    )
            if acc in ("B", "AB") and it.get("isBreakout") and it.get("breakoutTier") == "MAIN":
                if classify_warning_group(it, for_breakout=True) == "clean":
                    b_cands.append(
                        {
                            "tk": tk,
                            "code": it["code"],
                            "name": it["name"],
                            "momentumScore": it["momentumScore"],
                            "sig_close": it["price"],
                            "stop_loss": it["stopLoss"],
                            "target_sell": it["targetSell"],
                            "vol_peak_60": it.get("volPeak60"),
                            "breakout_stop": it["breakoutStop"],
                            "key_bull_low_20": it.get("keyBullLow20"),
                            "pickedStrategy": "B",
                        }
                    )

        a_cands.sort(key=lambda x: (-x["score"], x["code"]))
        b_cands.sort(key=lambda x: (-x["momentumScore"], x["code"]))

        if acc == "A":
            pending_entries = a_cands[: max_positions * 2]
        elif acc == "B":
            pending_entries = b_cands[: max_positions * 2]
        else:
            pending_entries = round_robin_candidates(a_cands, b_cands, max_total=max_positions * 2)

    metrics = calc_portfolio_metrics(
        equity_curve=equity_curve,
        closed_trades=closed_trades,
        initial_capital=initial_capital,
        bench_0050_tr=bench_0050_tr,
    )
    return {
        "account_type": acc,
        "exit_mode": exit_mode,
        "metrics": metrics,
        "equity_curve": equity_curve,
        "closed_trades": closed_trades,
        "open_positions": len(positions),
    }
