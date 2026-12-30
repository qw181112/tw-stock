#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Meridian 子午線｜純 Python 零 AI 額度盤中哨兵（intraday_sentinel.py）
100% 遵循分析師 4 項紀律裁決，0 AI 額度消耗、0 付費依賴：
- 報價源：Fugle 富果免費即時 API（60 次/分）→ TWSE MIS → Yahoo Finance
- 執行時窗：硬鎖台北時間平日 09:15–13:25，預設每 2 分鐘輪詢一次（13:26 自動收工）
- 原型 ETF（00 開頭非槓反）：一律不設停損／破防警報
- 持股風控兩級分流：
    * 🔴 急殺安全閥（即時響）：破防逾 2% 或帳面虧損 <= -2,800 元（逼近 3,000 元上限）
    * 🟡 一般破線（0%–2%）：盤中靜音，留待 13:05 尾盤確認防洗盤
- 停利／減碼（即時響）：穩健股觸及目標價／volPeak60／10MA 乖離 >= +8%（正報酬），或強勢股 10MA 乖離 >= +15%
- 第一版不做候選股買點通知（防誘發過度交易）
- 大盤急變／洗盤日警報：2330 / 2454 / 加權指數(IX0001) / 0050 觸發即亮燈啟動 13:05 尾盤濾網
- 防洗版冷卻：同檔＋同類型警報，每日最多 1 次（寫入 sentinel_state.json）
"""

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

from fugle_quote import fetch_fugle_quote, get_fugle_api_key
from trade_assistant import (
    TZ_TW,
    _is_proto_etf,
    calc_bid_ask_spread,
    calc_fee,
    calc_tax,
    fetch_live_quotes_batch,
    load_journal,
    load_top100,
    safe_float,
)

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(SCRIPT_DIR, "sentinel_state.json")
ALERT_LOG_PATH = os.path.join(SCRIPT_DIR, "latest_sentinel_alerts.md")

# 帳面虧損逼近 3,000 元單筆風險上限的即時警戒線
LOSS_LIMIT_WARN_TWD = -2800.0


def is_within_sentinel_window(now_tw=None):
    """硬鎖平日 09:15–13:25 盤中安全監控窗（避開開盤亂跳與 13:25–13:30 試撮假單）"""
    t = now_tw or datetime.now(TZ_TW)
    if t.weekday() >= 5:
        return False
    hm = t.hour * 100 + t.minute
    return 915 <= hm <= 1325


def align_tw_tick(price, is_etf=False):
    """對齊台股合法升降單位（Tick Size），回傳 (aligned_float, formatted_str)"""
    p = safe_float(price)
    if p is None or p <= 0:
        return None, "--"
    if is_etf:
        tick = 0.01 if p < 50.0 else 0.05
    else:
        if p < 10.0:
            tick = 0.01
        elif p < 50.0:
            tick = 0.05
        elif p < 100.0:
            tick = 0.1
        elif p < 500.0:
            tick = 0.5
        elif p < 1000.0:
            tick = 1.0
        else:
            tick = 5.0
    aligned = round(round(p / tick) * tick, 2)
    if tick >= 1.0:
        fmt = f"{int(round(aligned)):,}"
    elif tick >= 0.1:
        fmt = f"{aligned:,.1f}"
    else:
        fmt = f"{aligned:,.2f}"
    return aligned, fmt


# 台股現貨盤中 U 型分時累計量能曲線（09:00–13:30，共 270 分鐘）
_TAIEX_INTRADAY_VOL_CURVE = (
    (0.0, 0.0),
    (15.0, 0.13),
    (30.0, 0.22),
    (60.0, 0.36),
    (90.0, 0.48),
    (120.0, 0.58),
    (150.0, 0.66),
    (180.0, 0.74),
    (210.0, 0.81),
    (240.0, 0.89),
    (270.0, 1.0),
)


def estimate_taiex_full_day_billion(curr_billion, now_tw=None):
    """依台股 U 型分時量曲線換算大盤盤中預估全日成交金額（億元）。
    - 09:00–09:04 開盤前 5 分鐘波動大，回傳 None 避免失真
    - 13:30 收盤後或假日直接回傳實際總量
    """
    val = safe_float(curr_billion)
    if val is None or val <= 0:
        return None
    t = now_tw or datetime.now(TZ_TW)
    if t.weekday() >= 5:
        return round(val, 2)
    hm = t.hour * 100 + t.minute
    if hm < 900 or hm >= 1330:
        return round(val, 2)
    elapsed = (t.hour - 9) * 60 + t.minute + (t.second / 60.0)
    if elapsed < 5.0:
        return None
    if elapsed >= 270.0:
        return round(val, 2)
    ratio = 1.0
    for idx in range(1, len(_TAIEX_INTRADAY_VOL_CURVE)):
        x0, y0 = _TAIEX_INTRADAY_VOL_CURVE[idx - 1]
        x1, y1 = _TAIEX_INTRADAY_VOL_CURVE[idx]
        if elapsed <= x1:
            ratio = y0 + (elapsed - x0) / (x1 - x0) * (y1 - y0)
            break
    if ratio <= 0:
        return None
    return round(val / ratio, 2)


def _format_lots_short(vol_lots):
    v = safe_float(vol_lots)
    if v is None or v <= 0:
        return ""
    if v >= 10000:
        return f"量 {v / 10000.0:.2f}萬張"
    return f"量 {int(round(v)):,}張"


def build_market_depth(index_quote, macro=None, now_tw=None):
    """由富果加權指數（IX0001）組裝大盤量能與委買賣明細（0 額外 API 請求）。"""
    if not isinstance(index_quote, dict):
        return None
    t = now_tw or datetime.now(TZ_TW)
    today_iso = t.strftime("%Y-%m-%d")
    quote_date = str(index_quote.get("date") or "").strip()[:10]
    hm = t.hour * 100 + t.minute
    is_intraday = (
        t.weekday() < 5
        and 900 <= hm < 1330
        and (not quote_date or quote_date == today_iso)
    )

    trade_b = safe_float(index_quote.get("tradeBillion"))
    if trade_b is None:
        raw_val = safe_float(index_quote.get("tradeValue"))
        if raw_val and raw_val > 0:
            trade_b = round(raw_val / 1e8, 2)
    est_b = estimate_taiex_full_day_billion(trade_b, t) if is_intraday else (round(trade_b, 2) if trade_b else None)

    latest_mkt_date = str((macro or {}).get("latestMarketDate") or "").strip()[:10]
    prev_b = safe_float((macro or {}).get("taiexMoneyBillion"))
    vs_prev_pct = None
    vol_label = ""
    vol_tone = "neutral"
    compare_b = est_b if (is_intraday and est_b) else trade_b
    if compare_b and prev_b and prev_b > 0 and (not quote_date or quote_date != latest_mkt_date):
        vs_prev_pct = round((compare_b - prev_b) / prev_b * 100.0, 1)
        if vs_prev_pct >= 15.0:
            vol_label, vol_tone = f"出量 {vs_prev_pct:+.0f}%", "danger"
        elif vs_prev_pct <= -15.0:
            vol_label, vol_tone = f"縮量 {vs_prev_pct:+.0f}%", "mid"
        else:
            vol_label, vol_tone = f"平量 {vs_prev_pct:+.0f}%", "neutral"

    vol_lots = safe_float(index_quote.get("volLots"))
    tx_cnt = safe_float(index_quote.get("transaction"))
    bid_vol = safe_float(index_quote.get("bidVolume"))
    ask_vol = safe_float(index_quote.get("askVolume"))
    bid_ord = safe_float(index_quote.get("bidOrders"))
    ask_ord = safe_float(index_quote.get("askOrders"))

    avg_trade = round(vol_lots / tx_cnt, 2) if (vol_lots and tx_cnt and tx_cnt > 0) else None
    avg_bid = round(bid_vol / bid_ord, 2) if (bid_vol and bid_ord and bid_ord > 0) else None
    avg_ask = round(ask_vol / ask_ord, 2) if (ask_vol and ask_ord and ask_ord > 0) else None
    avg_diff = round(avg_bid - avg_ask, 2) if (avg_bid is not None and avg_ask is not None) else None
    if avg_diff is None:
        force_label, force_tone = "", "neutral"
    elif avg_diff >= 0.15:
        force_label, force_tone = "買盤偏強", "danger"
    elif avg_diff <= -0.15:
        force_label, force_tone = "賣壓偏重", "good"
    else:
        force_label, force_tone = "多空拉鋸", "neutral"

    # 若完全沒有量能或委買賣資料則不顯示明細條
    if trade_b is None and vol_lots is None and bid_vol is None:
        return None

    return {
        "isIntraday": is_intraday,
        "tradeBillion": round(trade_b, 2) if trade_b is not None else None,
        "estBillion": round(est_b, 2) if est_b is not None else None,
        "prevBillion": round(prev_b, 2) if (prev_b and prev_b > 0) else None,
        "vsPrevPct": vs_prev_pct,
        "volLabel": vol_label,
        "volTone": vol_tone,
        "volLots": int(round(vol_lots)) if (vol_lots is not None and vol_lots > 0) else None,
        "transaction": int(round(tx_cnt)) if (tx_cnt is not None and tx_cnt > 0) else None,
        "avgTradeLots": avg_trade,
        "bidVolume": int(round(bid_vol)) if (bid_vol is not None and bid_vol >= 0) else None,
        "bidOrders": int(round(bid_ord)) if (bid_ord is not None and bid_ord >= 0) else None,
        "avgBidLots": avg_bid,
        "askVolume": int(round(ask_vol)) if (ask_vol is not None and ask_vol >= 0) else None,
        "askOrders": int(round(ask_ord)) if (ask_ord is not None and ask_ord >= 0) else None,
        "avgAskLots": avg_ask,
        "avgDiff": avg_diff,
        "forceLabel": force_label,
        "forceTone": force_tone,
        "open": safe_float(index_quote.get("open")),
        "high": safe_float(index_quote.get("high")),
        "low": safe_float(index_quote.get("low")),
        "prevClose": safe_float(index_quote.get("prevClose")),
        "quoteTime": index_quote.get("quoteTime", ""),
    }


def _is_eligible_for_exdiv_exempt(pos, rec_ex):
    """#05 除息豁免資格檢核：若持股有買進日期，僅限買進日早於除息日（真正參與除息）時才適用。"""
    if not isinstance(rec_ex, dict):
        return False
    ex_gap = safe_float(rec_ex.get("gap"), 0.0) or 0.0
    if ex_gap <= 0:
        return False
    ex_date = str(rec_ex.get("date") or "").strip()[:10]
    entry_date = str((pos or {}).get("entryDate") or "").strip()[:10]
    if not entry_date:
        return True
    if len(ex_date) != 10:
        return False
    return entry_date < ex_date


def calc_effective_stop(pos, item, curr, is_breakout=False, is_etf=False, breakeven_locked=False):
    """計算有效防守價（對齊 trade_assistant v6.2 保本階梯，#04/#26 只升不降）：
    非原型 ETF 若已減半 (halfSold)、曾達 +8% 鎖定保本 (breakeven_locked) 或當下獲利 >= +8%，
    防守價自動上移至 max(原防守價, 成本均價)。
    回傳：(effective_stop, is_breakeven)
    """
    if is_etf:
        return None, False
    avg_cost = safe_float((pos or {}).get("avgCost"), 0.0) or 0.0
    half_sold = bool((pos or {}).get("halfSold"))
    locked = bool(breakeven_locked or (pos or {}).get("breakevenLocked"))
    price_roi = ((curr - avg_cost) / avg_cost * 100.0) if (avg_cost > 0 and curr > 0) else 0.0

    if is_breakout:
        b_stop = safe_float((pos or {}).get("stopLoss")) or safe_float((item or {}).get("breakoutStop"))
        ma10 = safe_float((item or {}).get("ma10"))
        bull_low = safe_float((item or {}).get("keyBullLow20"))
        ref_stops = [v for v in (b_stop, ma10, bull_low) if v and v > 0]
        base_stop = max(ref_stops) if ref_stops else None
    else:
        base_stop = (
            safe_float((pos or {}).get("stopLoss"))
            or safe_float((item or {}).get("stopLoss"))
            or (round(avg_cost * 0.93, 1) if avg_cost > 0 else None)
        )

    if avg_cost > 0 and (half_sold or locked or price_roi >= 8.0):
        if base_stop is None or avg_cost > base_stop:
            return round(avg_cost, 2), True
        return round(base_stop, 2), True
    return (round(base_stop, 2) if base_stop else None), False


def evaluate_position_alerts(code, pos, item, quote, fee_discount=0.6, min_fee=1, breakeven_locked=False):
    """依分析師裁決規則 1 檢查單一持股是否觸發盤中即時警報。
    回傳 list[dict]，每筆含：code, alertType, severity, title, message
    """
    alerts = []
    c = str(code or "").strip().upper()
    if not c or not isinstance(pos, dict) or not isinstance(quote, dict):
        return alerts

    curr = safe_float(quote.get("price"))
    if not curr or curr <= 0:
        return alerts

    name = str(pos.get("name") or (item or {}).get("name") or quote.get("name") or c).strip()
    # 硬性排除：原型 ETF（00 開頭非槓反）一律不設停損／破防警報
    if _is_proto_etf(c, name):
        return alerts

    avg_cost = safe_float(pos.get("avgCost"), 0.0) or 0.0
    shares = int(pos.get("shares") or 0)
    half_sold = bool(pos.get("halfSold"))
    raw_strat = str(pos.get("strategy") or "").strip().upper()
    is_breakout = raw_strat in ("強勢", "BREAKOUT")
    price_roi = ((curr - avg_cost) / avg_cost * 100.0) if (avg_cost > 0 and curr > 0) else 0.0

    # 計算預估帳面淨損益（含手續費與證交稅）
    net_pnl = 0.0
    if shares > 0 and avg_cost > 0:
        mv = shares * curr
        cost_val = shares * avg_cost
        sell_fee = calc_fee(mv, fee_discount, min_fee)
        sell_tax = calc_tax(mv, c)
        net_pnl = mv - sell_fee - sell_tax - cost_val - (safe_float(pos.get("totalFee"), 0.0) or 0.0)

    ma10 = safe_float((item or {}).get("ma10"))
    bias10 = (((curr - ma10) / ma10) * 100.0) if (ma10 and ma10 > 0) else None
    peak60 = safe_float((item or {}).get("volPeak60"))
    bull_low = safe_float((item or {}).get("keyBullLow20"))
    target_p = safe_float(pos.get("targetSell")) or safe_float((item or {}).get("targetSell"))

    # 近 15 日除息假破線豁免（#05 僅限買進日期早於除息日之真正參與除息部位）
    rec_ex = (item or {}).get("recentExDiv") if isinstance((item or {}).get("recentExDiv"), dict) else None
    ex_eligible = _is_eligible_for_exdiv_exempt(pos, rec_ex)
    ex_gap = (safe_float((rec_ex or {}).get("gap"), 0.0) or 0.0) if ex_eligible else 0.0
    ex_adj_curr = round(curr + ex_gap, 2) if ex_gap > 0 else curr

    # 1) 持股防守：兩級分流（同步採用上移後的保本防守價；僅破防逾 2% 或單筆虧損逼近 -3,000 元才盤中即響；0%–2% 靜音留 13:05）
    eff_stop, is_breakeven = calc_effective_stop(
        pos, item, curr, is_breakout=is_breakout, is_etf=False, breakeven_locked=breakeven_locked
    )
    if eff_stop and curr <= eff_stop * 0.98:
        exempt = bool(ex_gap > 0 and ex_adj_curr > eff_stop)
        if not exempt:
            be_note = "（已上移成本保本）" if is_breakeven else ""
            if is_breakout:
                alerts.append({
                    "code": c,
                    "alertType": "STOP_CRASH",
                    "severity": "CRITICAL",
                    "title": f"🔴 {c} {name} 突破單急殺安全閥",
                    "message": (
                        f"現價 {curr:.2f}（{quote.get('chgPct', 0):+.2f}%）已跌破核心防線 {eff_stop:.2f}{be_note} 逾 2%，"
                        f"預估淨損益 {net_pnl:+,.0f} 元，請立即檢視是否紀律出場。"
                    ),
                })
            else:
                alerts.append({
                    "code": c,
                    "alertType": "STOP_CRASH",
                    "severity": "CRITICAL",
                    "title": f"🔴 {c} {name} 急殺安全閥（破防逾 2%）",
                    "message": (
                        f"現價 {curr:.2f}（{quote.get('chgPct', 0):+.2f}%）已跌破防守價 {eff_stop:.2f}{be_note} 逾 2%，"
                        f"預估淨損益 {net_pnl:+,.0f} 元，嚴禁攤平、請立即評估控管本金。"
                    ),
                })

    # 單筆帳面虧損逼近 3,000 元紅線（獨立類型，就算尚未破技術防守 2% 也立刻警示）
    if shares > 0 and avg_cost > 0 and net_pnl <= LOSS_LIMIT_WARN_TWD:
        alerts.append({
            "code": c,
            "alertType": "LOSS_LIMIT",
            "severity": "CRITICAL",
            "title": f"🔴 {c} {name} 虧損逼近 3,000 元上限",
            "message": (
                f"現價 {curr:.2f}，單筆預估帳面淨損益 {net_pnl:+,.0f} 元（已達 {LOSS_LIMIT_WARN_TWD:,.0f} 元警戒線），"
                "請立即回盤面確認是否減碼或停損。"
            ),
        })

    # 2) 停利／減碼（盤中衝高常為短暫脈衝，即時通知落袋一半）
    if is_breakout:
        if bias10 is not None and bias10 >= 15.0 and price_roi > 0:
            alerts.append({
                "code": c,
                "alertType": "TAKE_PROFIT",
                "severity": "ACTION",
                "title": f"🔥 {c} {name} 強勢過熱停利（乖離≥15%）",
                "message": (
                    f"現價 {curr:.2f}（報酬 {price_roi:+.1f}%），10MA 正乖離達 {bias10:+.1f}% 過熱，"
                    "適合盤中分批停利落袋。"
                ),
            })
    else:
        hit_target = bool(target_p and curr >= target_p * 0.985)
        hit_peak60 = bool(peak60 and price_roi > 0 and avg_cost < peak60 and curr >= peak60 * 0.99)
        hit_bias8 = bool(bias10 is not None and bias10 >= 8.0 and price_roi > 0)
        if not half_sold and (hit_target or hit_peak60 or hit_bias8):
            reasons = []
            if hit_target:
                reasons.append(f"觸及目標價 {target_p:.2f}")
            if hit_peak60:
                reasons.append(f"逼近前波大量壓力 {peak60:.2f}")
            if hit_bias8:
                reasons.append(f"10MA 正乖離 {bias10:+.1f}%")
            alerts.append({
                "code": c,
                "alertType": "TAKE_PROFIT",
                "severity": "ACTION",
                "title": f"🎯 {c} {name} 觸及減碼 50% 停利區",
                "message": (
                    f"現價 {curr:.2f}（報酬 {price_roi:+.1f}%），{' / '.join(reasons)}；"
                    f"建議盤中逢高減碼 50% 落袋，剩餘部位防守上移至成本 {avg_cost:.2f} 保本。"
                ),
            })

    return alerts


def evaluate_market_washout_alerts(quotes, index_quote=None):
    """依分析師裁決規則 3 檢查權值雙大哥（2330/2454）與大盤/0050 是否觸發洗盤日警報。
    任一條件觸發 → 提前提醒「今日 11:10 只看不買，延至 13:05 尾盤確認」。
    """
    alerts = []
    q_map = quotes or {}

    # 1) 權值雙大哥 2330 / 2454
    for code, label in (("2330", "台積電"), ("2454", "聯發科")):
        q = q_map.get(code)
        if not isinstance(q, dict):
            continue
        price = safe_float(q.get("price"))
        prev = safe_float(q.get("prevClose"))
        open_p = safe_float(q.get("open"))
        high_p = safe_float(q.get("high"))
        chg_pct = safe_float(q.get("chgPct"))
        if not price or not prev or prev <= 0:
            continue
        if chg_pct is None:
            chg_pct = (price - prev) / prev * 100.0
        drop_from_high = ((high_p - price) / high_p * 100.0) if (high_p and high_p > 0) else 0.0
        opened_high_turned_red = bool(open_p and open_p > prev and price < prev)

        hit_reversal = opened_high_turned_red and drop_from_high >= 2.5
        hit_plunge = chg_pct <= -3.0
        if hit_reversal or hit_plunge:
            reason = (
                f"開高翻黑且自日高回落 {drop_from_high:.2f}%"
                if hit_reversal
                else f"單日重挫 {chg_pct:.2f}%"
            )
            alerts.append({
                "code": code,
                "alertType": "LEADER_WASHOUT",
                "severity": "WARN",
                "title": f"🌊 洗盤日警報：{code} {label}轉弱（改 13:05 再看）",
                "message": (
                    f"{code} {label} 現價 {price:.2f}（{chg_pct:+.2f}%），觸發「{reason}」→ "
                    "今日 11:10 只看不買，延後至 13:05 尾盤確認止穩再決定是否開新倉。"
                ),
            })

    # 2) 加權指數 IX0001（若有 Fugle 報價）
    idx_triggered = False
    if isinstance(index_quote, dict):
        ip = safe_float(index_quote.get("price"))
        iprev = safe_float(index_quote.get("prevClose"))
        iopen = safe_float(index_quote.get("open"))
        ihigh = safe_float(index_quote.get("high"))
        ilow = safe_float(index_quote.get("low"))
        ichg = safe_float(index_quote.get("chgPct"))
        if ip and iprev and iprev > 0:
            if ichg is None:
                ichg = (ip - iprev) / iprev * 100.0
            pts_range = (ihigh - ilow) if (ihigh and ilow and ihigh >= ilow) else 0.0
            opened_high_drop = bool(iopen and iopen > iprev and ichg <= -0.5)
            if pts_range >= 400.0 or opened_high_drop:
                idx_triggered = True
                reason = (
                    f"盤中高低振幅達 {pts_range:.0f} 點（≥400 點）"
                    if pts_range >= 400.0
                    else f"開高翻黑跌破昨收 {ichg:.2f}%（≤-0.5%）"
                )
                alerts.append({
                    "code": "IX0001",
                    "alertType": "MARKET_WASHOUT",
                    "severity": "WARN",
                    "title": "🌊 大盤洗盤日警報（啟動 13:05 尾盤濾網）",
                    "message": (
                        f"加權指數現報 {ip:,.1f}（{ichg:+.2f}%），觸發「{reason}」→ "
                        "今日 11:10 只看不買，統一延至 13:05 尾盤確認止穩。"
                    ),
                })

    # 3) 0050 大盤代理（當無加權指數觸發時檢查）
    q0050 = q_map.get("0050")
    if not idx_triggered and isinstance(q0050, dict):
        p50 = safe_float(q0050.get("price"))
        prev50 = safe_float(q0050.get("prevClose"))
        open50 = safe_float(q0050.get("open"))
        high50 = safe_float(q0050.get("high"))
        low50 = safe_float(q0050.get("low"))
        chg50 = safe_float(q0050.get("chgPct"))
        if p50 and prev50 and prev50 > 0:
            if chg50 is None:
                chg50 = (p50 - prev50) / prev50 * 100.0
            amp_pct = ((high50 - low50) / prev50 * 100.0) if (high50 and low50 and high50 >= low50) else 0.0
            opened_high_drop = bool(open50 and open50 > prev50 and chg50 <= -0.5)
            if amp_pct >= 1.8 or opened_high_drop:
                reason = (
                    f"0050 盤中振幅達 {amp_pct:.2f}%（≥1.8%）"
                    if amp_pct >= 1.8
                    else f"0050 開高翻黑跌破昨收 {chg50:.2f}%（≤-0.5%）"
                )
                alerts.append({
                    "code": "0050",
                    "alertType": "MARKET_WASHOUT",
                    "severity": "WARN",
                    "title": "🌊 大盤洗盤日警報（0050 代理｜改 13:05 再看）",
                    "message": (
                        f"0050 現價 {p50:.2f}（{chg50:+.2f}%），觸發「{reason}」→ "
                        "今日 11:10 只看不買，統一延至 13:05 尾盤確認止穩。"
                    ),
                })

    return alerts


class SentinelStateStore:
    """每日一次防洗版冷卻狀態儲存（同檔＋同類型警報每日最多 1 次，並留存今日警報歷史供儀表板顯示）"""

    def __init__(self, path=STATE_PATH):
        self.path = path
        self.data = self._load()

    def _load(self):
        if not os.path.exists(self.path):
            return {"date": "", "sentKeys": [], "history": [], "breakevenLocks": {}}
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                obj = json.load(f)
            if isinstance(obj, dict):
                locks = obj.get("breakevenLocks")
                return {
                    "date": str(obj.get("date") or ""),
                    "sentKeys": list(obj.get("sentKeys") or []),
                    "history": list(obj.get("history") or []),
                    "breakevenLocks": dict(locks) if isinstance(locks, dict) else {},
                }
        except Exception:
            pass
        return {"date": "", "sentKeys": [], "history": [], "breakevenLocks": {}}

    def _ensure_date(self, today_iso):
        if self.data.get("date") != today_iso:
            # 跨日僅重置當日警報冷卻與歷史，保留持倉保本鎖定狀態（#04 只升不降）
            locks = self.data.get("breakevenLocks")
            self.data = {
                "date": today_iso,
                "sentKeys": [],
                "history": [],
                "breakevenLocks": dict(locks) if isinstance(locks, dict) else {},
            }

    def is_breakeven_locked(self, code, entry_date=""):
        locks = self.data.get("breakevenLocks") or {}
        rec = locks.get(str(code or "").strip().upper())
        if not isinstance(rec, dict):
            return False
        rec_entry = str(rec.get("entryDate") or "").strip()[:10]
        cur_entry = str(entry_date or "").strip()[:10]
        # 清倉後重新建倉（entryDate 變更）不得沿用舊部位保本鎖定
        if rec_entry and cur_entry and rec_entry != cur_entry:
            return False
        return True

    def mark_breakeven_locked(self, code, entry_date="", avg_cost=0.0):
        c = str(code or "").strip().upper()
        if not c:
            return False
        locks = self.data.setdefault("breakevenLocks", {})
        cur_entry = str(entry_date or "").strip()[:10]
        prev = locks.get(c)
        if isinstance(prev, dict) and str(prev.get("entryDate") or "").strip()[:10] == cur_entry:
            return False
        locks[c] = {
            "entryDate": cur_entry,
            "avgCost": round(float(avg_cost or 0.0), 2),
            "lockedAt": datetime.now(TZ_TW).strftime("%Y-%m-%d %H:%M"),
        }
        return True

    def prune_closed_positions(self, open_codes):
        locks = self.data.get("breakevenLocks")
        if not isinstance(locks, dict) or not locks:
            return False
        open_set = {str(c).strip().upper() for c in open_codes}
        removed = [k for k in list(locks.keys()) if k not in open_set]
        for k in removed:
            del locks[k]
        return bool(removed)

    def get_today_history(self, today_iso):
        self._ensure_date(today_iso)
        return list(self.data.get("history") or [])

    def filter_new_alerts(self, alerts, today_iso, time_hms=""):
        self._ensure_date(today_iso)
        sent = set(self.data.get("sentKeys") or [])
        hist = list(self.data.get("history") or [])
        fresh = []
        for a in alerts:
            key = f"{a.get('code')}:{a.get('alertType')}"
            if key not in sent:
                sent.add(key)
                rec = dict(a)
                if time_hms:
                    rec["time"] = time_hms
                fresh.append(rec)
                hist.append(rec)
        self.data["sentKeys"] = sorted(sent)
        self.data["history"] = hist[-50:]
        return fresh

    def save(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)


def _find_pythonw_executable():
    """優先尋找同目錄 pythonw.exe，確保彈出 GUI 提醒卡時徹底零黑窗。"""
    exe = sys.executable or "python"
    cand = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.exists(cand):
        return cand
    return exe


def _strip_emoji_for_tk(text):
    """濾除 tkinter 無法彩繪的非 BMP Emoji，避免出現黑白糊點陣。"""
    cleaned = "".join(ch for ch in str(text or "") if ord(ch) <= 0xFFFF)
    return cleaned.strip()


def _build_meridian_tk_icon(tk_mod, size=32):
    """以純標準庫繪製與 index.html 同款的 Meridian 子午線 32x32 圓角 M 字圖示。"""
    img = tk_mod.PhotoImage(width=size, height=size)
    scale = 64.0 / float(size)

    def _dist_seg(px, py, x1, y1, x2, y2):
        dx, dy = x2 - x1, y2 - y1
        l2 = dx * dx + dy * dy
        if l2 <= 1e-9:
            return ((px - x1) ** 2 + (py - y1) ** 2) ** 0.5
        t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
        proj_x, proj_y = x1 + t * dx, y1 + t * dy
        return ((px - proj_x) ** 2 + (py - proj_y) ** 2) ** 0.5

    m_segs = [
        (16.0, 48.0, 16.0, 18.0),
        (16.0, 18.0, 32.0, 34.0),
        (32.0, 34.0, 48.0, 18.0),
        (48.0, 18.0, 48.0, 48.0),
    ]
    rows = []
    for y in range(size):
        cy = (y + 0.5) * scale
        row_cols = []
        for x in range(size):
            cx = (x + 0.5) * scale
            # 圓角矩形遮罩 (rx=14)
            dx = max(14.0 - cx, 0.0, cx - 50.0)
            dy = max(14.0 - cy, 0.0, cy - 50.0)
            if (dx * dx + dy * dy) ** 0.5 > 14.2:
                row_cols.append("")
                continue
            # M 折線（純白）
            d_m = min(_dist_seg(cx, cy, *seg) for seg in m_segs)
            if d_m <= 2.6:
                row_cols.append("#ffffff")
            elif _dist_seg(cx, cy, 32.0, 10.0, 32.0, 54.0) <= 2.3:
                # 中央半透明子午線（45% 白色混在 #111318 上 ≈ #7c7d80）
                row_cols.append("#7c7d80")
            else:
                row_cols.append("#111318")
        rows.append("{" + " ".join(c if c else "#ffffff" for c in row_cols) + "}")
    img.put(" ".join(rows))
    # 讓圓角外四個角落透明
    for y in range(size):
        cy = (y + 0.5) * scale
        for x in range(size):
            cx = (x + 0.5) * scale
            dx = max(14.0 - cx, 0.0, cx - 50.0)
            dy = max(14.0 - cy, 0.0, cy - 50.0)
            if (dx * dx + dy * dy) ** 0.5 > 14.2:
                img.transparency_set(x, y, True)
    return img


def show_persistent_popup(title, message, severity="WARN", alert_time="", dashboard_url="http://127.0.0.1:8765/"):
    """顯示白色極簡風、高解析置頂且不自動消失的提醒視窗（未點擊關閉絕不消失）。"""
    sev = str(severity or "WARN").upper()
    accent = {"CRITICAL": "#dc2626", "WARN": "#d97706", "INFO": "#059669"}.get(sev, "#d97706")
    badge_bg = {"CRITICAL": "#fef2f2", "WARN": "#fffbeb", "INFO": "#ecfdf5"}.get(sev, "#fffbeb")
    badge_txt = {"CRITICAL": "急殺安全閥", "WARN": "盤中警戒", "INFO": "停利／減碼"}.get(sev, "盤中提醒")
    t_str = str(alert_time or datetime.now(TZ_TW).strftime("%H:%M:%S"))
    full_title = _strip_emoji_for_tk(title) or "Meridian 盤中哨兵提醒"
    full_msg = _strip_emoji_for_tk(message)

    try:
        # 啟用 Windows High-DPI Awareness，解決 125%/150% 縮放字體模糊問題
        if sys.platform == "win32":
            try:
                import ctypes
                try:
                    ctypes.windll.shcore.SetProcessDpiAwareness(1)
                except Exception:
                    ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass

        import tkinter as tk
        import webbrowser

        root = tk.Tk()
        root.title("Meridian · 盤中即時哨兵")
        root.configure(bg="#ffffff")
        root.attributes("-topmost", True)
        root.resizable(False, False)
        try:
            meridian_icon = _build_meridian_tk_icon(tk, size=32)
            root.iconphoto(True, meridian_icon)
            root._meridian_icon_ref = meridian_icon  # 防止被 GC 回收
        except Exception:
            pass

        # 依系統實際 DPI 計算像素縮放倍率
        try:
            dpi_scale = max(1.0, float(root.winfo_fpixels("1i")) / 96.0)
        except Exception:
            dpi_scale = 1.0
        px = lambda v: int(round(v * dpi_scale))

        # 頂部狀態色條
        tk.Frame(root, bg=accent, height=px(5)).pack(fill="x")

        body = tk.Frame(root, bg="#ffffff", padx=px(22), pady=px(18))
        body.pack(fill="both", expand=True)

        # 頂部標籤與時間
        top_row = tk.Frame(body, bg="#ffffff")
        top_row.pack(fill="x", pady=(0, px(10)))
        tk.Label(
            top_row,
            text=f" {badge_txt} ",
            bg=badge_bg,
            fg=accent,
            font=("Microsoft JhengHei UI", 9, "bold"),
            padx=px(6),
            pady=px(2),
        ).pack(side="left")
        tk.Label(
            top_row,
            text=f"Meridian 盤中哨兵 · {t_str}",
            bg="#ffffff",
            fg="#64748b",
            font=("Microsoft JhengHei UI", 9),
        ).pack(side="right")

        # 警報主標題
        tk.Label(
            body,
            text=full_title,
            bg="#ffffff",
            fg="#0f172a",
            font=("Microsoft JhengHei UI", 12, "bold"),
            wraplength=px(410),
            justify="left",
            anchor="w",
        ).pack(fill="x", pady=(0, px(10)))

        # 完整警報內文（不截斷）
        tk.Label(
            body,
            text=full_msg,
            bg="#f8fafc",
            fg="#1e293b",
            font=("Microsoft JhengHei UI", 10),
            wraplength=px(390),
            justify="left",
            anchor="w",
            padx=px(12),
            pady=px(10),
            highlightbackground="#e2e8f0",
            highlightthickness=1,
        ).pack(fill="x", pady=(0, px(16)))

        # 底部操作按鈕
        btn_row = tk.Frame(body, bg="#ffffff")
        btn_row.pack(fill="x")

        tk.Button(
            btn_row,
            text="開啟即時儀表板",
            command=lambda: webbrowser.open(dashboard_url),
            bg="#ffffff",
            fg="#0f172a",
            activebackground="#f1f5f9",
            relief="solid",
            bd=1,
            font=("Microsoft JhengHei UI", 9, "bold"),
            padx=px(12),
            pady=px(6),
            cursor="hand2",
        ).pack(side="left")

        tk.Button(
            btn_row,
            text="我知道了（關閉）",
            command=root.destroy,
            bg="#0f172a",
            fg="#ffffff",
            activebackground="#334155",
            activeforeground="#ffffff",
            relief="flat",
            font=("Microsoft JhengHei UI", 9, "bold"),
            padx=px(14),
            pady=px(6),
            cursor="hand2",
        ).pack(side="right")

        # 自動計算大小並停在右下角（工作列上方）
        root.update_idletasks()
        w = max(px(460), root.winfo_reqwidth())
        h = root.winfo_reqheight()
        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        x = max(px(20), sw - w - px(24))
        y = max(px(20), sh - h - px(72))
        root.geometry(f"{w}x{h}+{x}+{y}")
        root.bell()
        root.mainloop()
        return True
    except Exception:
        # 備援：Windows 原生置頂對話框（同樣未按確定不消失）
        try:
            import ctypes
            icon_flag = 0x10 if sev == "CRITICAL" else (0x30 if sev == "WARN" else 0x40)
            MB_TOPMOST = 0x00040000
            ctypes.windll.user32.MessageBoxW(
                0,
                f"[{t_str}]\n\n{full_msg}\n\n儀表板：{dashboard_url}",
                f"Meridian 盤中哨兵｜{full_title}",
                icon_flag | MB_TOPMOST,
            )
            return True
        except Exception:
            return False


def send_windows_notification(title, message, severity="WARN", alert_time="", dashboard_url="http://127.0.0.1:8765/"):
    """以獨立零黑窗子程序彈出『未點不消失』白色極簡置頂提醒卡（免裝第三方套件）"""
    if sys.platform != "win32":
        return False
    cmd = [
        _find_pythonw_executable(),
        os.path.abspath(__file__),
        "--show-popup",
        "--popup-title", str(title or ""),
        "--popup-msg", str(message or ""),
        "--popup-severity", str(severity or "WARN"),
        "--popup-time", str(alert_time or datetime.now(TZ_TW).strftime("%H:%M:%S")),
        "--popup-url", str(dashboard_url or "http://127.0.0.1:8765/"),
    ]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        return True
    except Exception:
        return False


def append_alert_log(alerts, now_tw, log_path=ALERT_LOG_PATH):
    """將觸發警報寫入本機 latest_sentinel_alerts.md（方便使用者與分析師查閱）"""
    if not alerts:
        return
    today_iso = now_tw.strftime("%Y-%m-%d")
    time_hms = now_tw.strftime("%H:%M:%S")
    need_header = True
    if os.path.exists(log_path):
        try:
            with open(log_path, "r", encoding="utf-8") as f:
                first_line = f.readline()
            if today_iso in first_line:
                need_header = False
        except Exception:
            pass

    mode = "w" if need_header else "a"
    with open(log_path, mode, encoding="utf-8") as f:
        if need_header:
            f.write(f"# Meridian 盤中哨兵警報紀錄（{today_iso}）\n\n")
        for a in alerts:
            f.write(f"- **[{time_hms}] {a['title']}**：{a['message']}\n")


def _classify_steady_hint(price, chg_pct, item):
    low = safe_float(item.get("safeBuyLow"))
    high = safe_float(item.get("safeBuyHigh"))
    stop = safe_float(item.get("stopLoss"))
    is_etf = bool(item.get("etfMode")) or str(item.get("code", "")).startswith("00")
    if not is_etf and stop and price < stop:
        return "破防守觀望", "warn"
    if chg_pct >= 7.0:
        return "急拉勿追", "warn"
    if low and high:
        if low <= price <= high:
            return "落入低接區", "good"
        if price < low:
            return ("低於買點下緣", "good") if is_etf else ("測支撐觀察", "mid")
        if ((price - high) / high * 100.0) <= 1.5:
            return "接近低接上緣", "mid"
    return "高於區間續等", "neutral"


def _classify_breakout_hint(price, chg_pct, item):
    stop = safe_float(item.get("breakoutStop"))
    if stop and price < stop:
        return "跌破10日防守", "warn"
    if chg_pct >= 7.5:
        return "過熱勿追高", "warn"
    if chg_pct >= 0:
        return "守穩防守續強", "good"
    return "回測守穩觀察", "mid"


def pick_daily_candidates(top100_data, limit=5):
    """依三端一致口徑挑選每日觀察候選（穩健 Top N + 強勢 Top N），純儀表板參考、絕不觸發買點警報"""
    items = (top100_data or {}).get("items") or []
    steady = sorted(
        items,
        key=lambda a: (
            1 if "⚠️" in str(a.get("volSignal") or "") else 0,
            -float(a.get("score") or 0),
        ),
    )[:limit]
    breakout = sorted(
        [it for it in items if it.get("isBreakout")],
        key=lambda a: (
            1 if "⚠️" in str(a.get("breakoutReasons") or "") else 0,
            1 if a.get("breakoutTier") == "CANDIDATE" else 0,
            -float(a.get("momentumScore") or 0),
        ),
    )[:limit]
    return steady, breakout


def build_dashboard_snapshot(now_tw=None, state_store=None, notify=False, trigger_alerts=True, include_candidates=True, log_path=ALERT_LOG_PATH):
    """一次組裝完整儀表板快照（大盤卡片＋持股防線＋今日觀察候選＋今日警報時間軸）。
    候選清單純顯示參考，絕不產生任何買點通知。
    """
    t = now_tw or datetime.now(TZ_TW)
    today_iso = t.strftime("%Y-%m-%d")
    time_hms = t.strftime("%H:%M:%S")
    in_window = is_within_sentinel_window(t)

    top100_data, by_code, macro, _ = load_top100()
    journal = load_journal() or {}
    positions = journal.get("positions") or {}
    fee_disc = safe_float(journal.get("feeDiscount"), 0.6) or 0.6
    min_fee = int(journal.get("minFee") or 1)

    steady_items, breakout_items = pick_daily_candidates(top100_data, limit=5) if include_candidates else ([], [])
    cand_codes = [str(x.get("code", "")).upper() for x in (steady_items + breakout_items) if x.get("code")]
    watch_codes = list(dict.fromkeys(list(positions.keys()) + ["2330", "2454", "0050"] + cand_codes))
    mkt_map = {c: (by_code.get(c) or {}).get("market") for c in watch_codes}
    quotes = fetch_live_quotes_batch(watch_codes, mkt_map)

    index_quote = None
    has_fugle = bool(get_fugle_api_key())
    if has_fugle:
        iq, _ = fetch_fugle_quote("IX0001")
        if iq:
            index_quote = iq

    store = state_store or SentinelStateStore()
    locks_dirty = store.prune_closed_positions(set(positions.keys()))

    # 計算風控／停利／洗盤警報（僅盯持股與大盤，絕不含候選股買點）
    raw_alerts = []
    pos_alert_map = {}
    for code, pos in positions.items():
        q = quotes.get(code)
        if not q:
            continue
        live_px = safe_float(q.get("price"))
        avg_c = safe_float(pos.get("avgCost"), 0.0) or 0.0
        p_name = str(pos.get("name") or (by_code.get(code) or {}).get("name") or code)
        p_entry = str(pos.get("entryDate") or "").strip()[:10]
        if (
            live_px
            and live_px > 0
            and avg_c > 0
            and not _is_proto_etf(code, p_name)
            and ((live_px - avg_c) / avg_c * 100.0) >= 8.0
        ):
            if store.mark_breakeven_locked(code, entry_date=p_entry, avg_cost=avg_c):
                locks_dirty = True
        be_locked = store.is_breakeven_locked(code, entry_date=p_entry)
        al = evaluate_position_alerts(
            code=code,
            pos=pos,
            item=by_code.get(code) or {},
            quote=q,
            fee_discount=fee_disc,
            min_fee=min_fee,
            breakeven_locked=be_locked,
        )
        raw_alerts.extend(al)
        if al:
            pos_alert_map[code] = al

    mkt_alerts = evaluate_market_washout_alerts(quotes, index_quote=index_quote)
    raw_alerts.extend(mkt_alerts)

    new_alerts = []
    if trigger_alerts and in_window:
        new_alerts = store.filter_new_alerts(raw_alerts, today_iso, time_hms=time_hms)
        if new_alerts:
            locks_dirty = True
            append_alert_log(new_alerts, t, log_path=log_path)
            for a in new_alerts:
                print(f"[{time_hms}] {a['title']}｜{a['message']}")
                if notify:
                    send_windows_notification(
                        a["title"],
                        a["message"],
                        severity=a.get("severity", "WARN"),
                        alert_time=a.get("time", ""),
                    )
    if locks_dirty:
        store.save()

    # 1) 大盤與權值雙大哥卡片 ＋ 大盤量能與委買賣明細
    market_depth = build_market_depth(index_quote, macro=macro, now_tw=t)
    market_cards = []
    if index_quote:
        ih = safe_float(index_quote.get("high"))
        il = safe_float(index_quote.get("low"))
        pts_amp = round(ih - il, 1) if (ih and il and ih >= il) else 0.0
        idx_vol_line = ""
        idx_vol_badge = None
        if market_depth and market_depth.get("tradeBillion") is not None:
            tb = market_depth["tradeBillion"]
            eb = market_depth.get("estBillion")
            if market_depth.get("isIntraday") and eb:
                idx_vol_line = f"總量 {tb:,.0f}億 · 估 {eb:,.0f}億"
            else:
                idx_vol_line = f"總量 {tb:,.0f}億"
            if market_depth.get("volLabel"):
                idx_vol_badge = {
                    "label": market_depth["volLabel"],
                    "tone": market_depth.get("volTone", "neutral"),
                }
        market_cards.append({
            "code": "IX0001",
            "name": "加權指數",
            "price": index_quote.get("price"),
            "diff": index_quote.get("diff", 0.0),
            "chgPct": index_quote.get("chgPct", 0.0),
            "subInfo": f"振幅 {pts_amp:.0f} 點",
            "volLine": idx_vol_line,
            "volBadge": idx_vol_badge,
            "source": index_quote.get("source", ""),
            "quoteTime": index_quote.get("quoteTime", ""),
            "warn": any(a.get("code") == "IX0001" for a in mkt_alerts),
        })
    for c, label in (("2330", "台積電"), ("2454", "聯發科"), ("0050", "元大台灣50")):
        q = quotes.get(c)
        if not q:
            continue
        prev = safe_float(q.get("prevClose"))
        h_p = safe_float(q.get("high"))
        l_p = safe_float(q.get("low"))
        amp = round((h_p - l_p) / prev * 100.0, 2) if (prev and prev > 0 and h_p and l_p and h_p >= l_p) else 0.0
        market_cards.append({
            "code": c,
            "name": label,
            "price": q.get("price"),
            "diff": q.get("diff", 0.0),
            "chgPct": q.get("chgPct", 0.0),
            "subInfo": f"振幅 {amp:.2f}%",
            "volLine": _format_lots_short(q.get("volLots")),
            "volBadge": None,
            "source": q.get("source", ""),
            "quoteTime": q.get("quoteTime", ""),
            "warn": any(a.get("code") == c for a in mkt_alerts),
        })

    # 2) 持股即時防線表
    holding_rows = []
    for code, pos in positions.items():
        item = by_code.get(code) or {}
        q = quotes.get(code) or {}
        live_px = safe_float(q.get("price"))
        has_live_quote = bool(live_px and live_px > 0)
        curr = live_px if has_live_quote else (safe_float(item.get("price")) or safe_float(pos.get("avgCost"), 0.0) or 0.0)
        shares = int(pos.get("shares") or 0)
        avg_cost = safe_float(pos.get("avgCost"), 0.0) or 0.0
        name = str(pos.get("name") or item.get("name") or code)
        is_etf = _is_proto_etf(code, name)
        mv = shares * curr
        cost_val = shares * avg_cost
        net_pnl = 0.0
        if shares > 0 and avg_cost > 0:
            net_pnl = mv - calc_fee(mv, fee_disc, min_fee) - calc_tax(mv, code) - cost_val - (safe_float(pos.get("totalFee"), 0.0) or 0.0)
        roi = (net_pnl / cost_val * 100.0) if cost_val > 0 else 0.0
        raw_strat = str(pos.get("strategy") or "穩健")
        is_brk = raw_strat.strip().upper() in ("強勢", "BREAKOUT")
        be_locked = store.is_breakeven_locked(code, entry_date=str(pos.get("entryDate") or "").strip()[:10])
        eff_stop, is_breakeven = calc_effective_stop(
            pos, item, curr, is_breakout=is_brk, is_etf=is_etf, breakeven_locked=be_locked
        )
        atr_stop = None if (is_etf or is_brk) else safe_float(item.get("atrStop"))
        ma10_h = None if is_etf else safe_float(item.get("ma10"))
        bias10_h = round(((curr - ma10_h) / ma10_h) * 100.0, 1) if (ma10_h and ma10_h > 0 and curr > 0) else None
        bias10_hot = bool(bias10_h is not None and bias10_h >= (15.0 if is_brk else 8.0))
        # #27 儀表板顯示實際觸發警報之目標價（與 evaluate_position_alerts 100% 一致）
        pos_target = safe_float(pos.get("targetSell"))
        item_target = safe_float(item.get("targetSell"))
        target_p = pos_target or item_target

        # 狀態燈號（#08 缺即時報價明確亮燈，不以舊價顯示守穩續抱）
        code_alerts = pos_alert_map.get(code) or []
        if not has_live_quote:
            st_label, st_tone = "缺即時價（未監控）", "warn"
        elif is_etf:
            st_label, st_tone = "ETF 長期續抱", "neutral"
        elif any(a.get("severity") == "CRITICAL" for a in code_alerts):
            st_label, st_tone = "急殺警戒", "danger"
        elif any(a.get("alertType") == "TAKE_PROFIT" for a in code_alerts):
            st_label, st_tone = "觸及停利區", "good"
        elif eff_stop and curr <= eff_stop:
            st_label, st_tone = ("回測保本留尾盤" if is_breakeven else "破防0-2%留尾盤"), "warn"
        elif is_breakeven:
            st_label, st_tone = "守成本保本續抱", "good"
        else:
            st_label, st_tone = "守穩續抱", "neutral"

        holding_rows.append({
            "code": code,
            "name": name,
            "strategy": f"{raw_strat}{'·減半' if pos.get('halfSold') else ''}",
            "shares": shares,
            "avgCost": round(avg_cost, 2),
            "price": round(curr, 2),
            "quoteMissing": not has_live_quote,
            "chgPct": round(safe_float(q.get("chgPct"), 0.0) or 0.0, 2),
            "netPnl": round(net_pnl),
            "roiPct": round(roi, 2),
            "stopLoss": eff_stop,
            "isBreakeven": is_breakeven,
            "atrStop": atr_stop,
            "bias10": bias10_h,
            "bias10Hot": bias10_hot,
            "targetSell": target_p,
            "statusLabel": st_label,
            "statusTone": st_tone,
            "source": q.get("source", "基準價"),
        })

    # 3) 每日觀察候選清單（純參考、不彈窗；區間與防守價全面對齊台股合法 Tick Size）
    def _pack_cand(it, mode):
        c = str(it.get("code", "")).upper()
        is_etf_c = bool(it.get("etfMode")) or c.startswith("00")
        q = quotes.get(c) or {}
        px = safe_float(q.get("price")) or safe_float(it.get("price"), 0.0) or 0.0
        chg = safe_float(q.get("chgPct"))
        if chg is None:
            chg = safe_float(it.get("chgPct"), 0.0) or 0.0
        if mode == "steady":
            hint, tone = _classify_steady_hint(px, chg, it)
            _, low_s = align_tw_tick(it.get("safeBuyLow"), is_etf=is_etf_c)
            _, high_s = align_tw_tick(it.get("safeBuyHigh"), is_etf=is_etf_c)
            zone = f"{low_s} ~ {high_s}"
            score_val = it.get("score")
        else:
            hint, tone = _classify_breakout_hint(px, chg, it)
            tier = "正統" if it.get("breakoutTier") == "MAIN" else "候補"
            _, stop_s = align_tw_tick(it.get("breakoutStop") or it.get("ma10"), is_etf=is_etf_c)
            zone = f"{tier} · 守 {stop_s}"
            score_val = it.get("momentumScore")
        badges = []
        if it.get("isNoPe"):
            badges.append({"label": "無PE/虧損", "tone": "warn"})
        if it.get("isMarginKnife"):
            badges.append({"label": "融資接刀", "tone": "danger"})
        rec_ex = it.get("recentExDiv") if isinstance(it.get("recentExDiv"), dict) else None
        if rec_ex and rec_ex.get("date"):
            badges.append({"label": f"除息 {str(rec_ex['date'])[5:]}", "tone": "mid"})
        chip5_c = safe_float(it.get("chipNet5"))
        if (not is_etf_c) and chip5_c is not None and chip5_c < 0:
            badges.append({"label": "法人賣", "tone": "neutral"})
        best_bid_c = safe_float(q.get("bestBid"))
        best_ask_c = safe_float(q.get("bestAsk"))
        spread_c = calc_bid_ask_spread(best_bid_c, best_ask_c)
        return {
            "code": c,
            "name": it.get("name", c),
            "price": round(px, 2),
            "chgPct": round(chg, 2),
            "bestBid": best_bid_c,
            "bestAsk": best_ask_c,
            "spreadPct": spread_c,
            "score": score_val,
            "zone": zone,
            "hint": hint,
            "tone": tone,
            "badges": badges,
            "source": q.get("source", "收盤價"),
        }

    steady_rows = [_pack_cand(it, "steady") for it in steady_items]
    breakout_rows = [_pack_cand(it, "breakout") for it in breakout_items]

    # 主來源判斷
    src_set = {q.get("source", "") for q in quotes.values() if q.get("source")}
    if index_quote and index_quote.get("source"):
        src_set.add(index_quote["source"])
    if any("Fugle" in s for s in src_set):
        primary_source = "Fugle 富果即時"
    elif any("MIS" in s for s in src_set):
        primary_source = "TWSE MIS"
    elif src_set:
        primary_source = next(iter(src_set))
    else:
        primary_source = "尚未連線"

    # 若為非監控時窗（檢視模式），合併今日正式紀錄與即時試算（標記 isPreview=True），避免頂部橫幅與右側紀錄打架
    history_alerts = store.get_today_history(today_iso)
    display_alerts = list(history_alerts)
    if not in_window and raw_alerts:
        exist_keys = {f"{a.get('code')}:{a.get('alertType')}" for a in history_alerts}
        for a in raw_alerts:
            k = f"{a.get('code')}:{a.get('alertType')}"
            if k not in exist_keys:
                preview_rec = dict(a)
                preview_rec["time"] = time_hms
                preview_rec["isPreview"] = True
                display_alerts.append(preview_rec)

    return {
        "meta": {
            "updatedAt": t.strftime("%Y-%m-%d %H:%M:%S"),
            "inWindow": in_window,
            "primarySource": primary_source,
            "hasFugleKey": has_fugle,
            "washoutActive": bool(mkt_alerts),
            "top100Date": str((macro or {}).get("latestMarketDate") or "--"),
        },
        "marketCards": market_cards,
        "marketDepth": market_depth,
        "holdings": holding_rows,
        "candidates": {
            "steady": steady_rows,
            "breakout": breakout_rows,
        },
        "alerts": display_alerts,
        "newAlerts": new_alerts,
    }


def run_sentinel_cycle(now_tw=None, state_store=None, notify=True, force=False, log_path=ALERT_LOG_PATH):
    """執行單輪盤中哨兵掃描，回傳本次新觸發的警報清單"""
    t = now_tw or datetime.now(TZ_TW)
    today_iso = t.strftime("%Y-%m-%d")
    time_hms = t.strftime("%H:%M:%S")
    if not force and not is_within_sentinel_window(t):
        return []

    _, by_code, _, _ = load_top100()
    journal = load_journal() or {}
    positions = journal.get("positions") or {}
    fee_disc = safe_float(journal.get("feeDiscount"), 0.6) or 0.6
    min_fee = int(journal.get("minFee") or 1)

    watch_codes = list(dict.fromkeys(list(positions.keys()) + ["2330", "2454", "0050"]))
    mkt_map = {c: (by_code.get(c) or {}).get("market") for c in watch_codes}
    quotes = fetch_live_quotes_batch(watch_codes, mkt_map)

    index_quote = None
    if get_fugle_api_key():
        iq, _ = fetch_fugle_quote("IX0001")
        if iq:
            index_quote = iq

    raw_alerts = []
    for code, pos in positions.items():
        q = quotes.get(code)
        if not q:
            continue
        raw_alerts.extend(
            evaluate_position_alerts(
                code=code,
                pos=pos,
                item=by_code.get(code) or {},
                quote=q,
                fee_discount=fee_disc,
                min_fee=min_fee,
            )
        )
    raw_alerts.extend(evaluate_market_washout_alerts(quotes, index_quote=index_quote))

    store = state_store or SentinelStateStore()
    new_alerts = store.filter_new_alerts(raw_alerts, today_iso, time_hms=time_hms)
    if new_alerts:
        store.save()
        append_alert_log(new_alerts, t, log_path=log_path)
        for a in new_alerts:
            print(f"[{time_hms}] {a['title']}｜{a['message']}")
            if notify:
                send_windows_notification(
                    a["title"],
                    a["message"],
                    severity=a.get("severity", "WARN"),
                    alert_time=a.get("time", ""),
                )
    return new_alerts


def main():
    parser = argparse.ArgumentParser(description="Meridian 純 Python 零額度盤中哨兵（09:15–13:25 每 2 分鐘監控）")
    parser.add_argument("--once", action="store_true", help="僅執行單次掃描後結束")
    parser.add_argument("--watch", action="store_true", help="盤中持續每 2 分鐘輪詢，13:25 後自動收工")
    parser.add_argument("--interval", type=int, default=60, help="輪詢間隔秒數（預設 60 秒）")
    parser.add_argument("--force", action="store_true", help="忽略 09:15–13:25 時窗限制（供盤後測試）")
    parser.add_argument("--no-notify", action="store_true", help="關閉 Windows 桌面彈窗，僅輸出終端與日誌")
    parser.add_argument("--show-popup", action="store_true", help="內部使用：顯示不自動消失的白色極簡提醒卡")
    parser.add_argument("--popup-title", default="", help="提醒卡標題")
    parser.add_argument("--popup-msg", default="", help="提醒卡完整內容")
    parser.add_argument("--popup-severity", default="WARN", help="提醒卡等級（CRITICAL/WARN/INFO）")
    parser.add_argument("--popup-time", default="", help="提醒卡觸發時間")
    parser.add_argument("--popup-url", default="http://127.0.0.1:8765/", help="儀表板網址")
    args = parser.parse_args()

    if args.show_popup:
        show_persistent_popup(
            title=args.popup_title,
            message=args.popup_msg,
            severity=args.popup_severity,
            alert_time=args.popup_time,
            dashboard_url=args.popup_url,
        )
        return

    has_fugle = bool(get_fugle_api_key())
    src_note = "Fugle 富果即時（已偵測 .fugle_key）" if has_fugle else "TWSE MIS / Yahoo 備援（尚未設定 .fugle_key）"
    print(f"🛡️ Meridian 盤中哨兵啟動｜報價源：{src_note}｜時窗：平日 09:15–13:25")

    store = SentinelStateStore()
    if args.watch and not args.once:
        interval = max(30, int(args.interval))
        while True:
            now_tw = datetime.now(TZ_TW)
            hm = now_tw.hour * 100 + now_tw.minute
            if not args.force:
                if now_tw.weekday() >= 5:
                    print("今日週末休市，哨兵自動結束。")
                    break
                if hm > 1325:
                    print("已過 13:25 盤中安全監控窗，哨兵自動收工。")
                    break
                if hm < 915:
                    time.sleep(30)
                    continue
            alerts = run_sentinel_cycle(now_tw=now_tw, state_store=store, notify=not args.no_notify, force=args.force)
            if not alerts:
                print(f"[{now_tw.strftime('%H:%M:%S')}] 巡檢完成，無觸發警報（靜音待命）。")
            time.sleep(interval)
    else:
        now_tw = datetime.now(TZ_TW)
        if not args.force and not is_within_sentinel_window(now_tw):
            print(f"目前（{now_tw.strftime('%Y-%m-%d %H:%M')}）非平日 09:15–13:25 監控時窗；如需盤後強制試跑請加 --force。")
            return
        alerts = run_sentinel_cycle(now_tw=now_tw, state_store=store, notify=not args.no_notify, force=args.force)
        if not alerts:
            print(f"[{now_tw.strftime('%H:%M:%S')}] 單次巡檢完成，無觸發警報。")


if __name__ == "__main__":
    main()
