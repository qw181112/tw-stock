#!/usr/bin/env python3
"""
Meridian 子午線 · 選股成績單（Pick Tracker）
純 Python 標準庫、零額外 API、不含任何個人帳本隱私。

用法：
  python pick_tracker.py record            # 將目前 top100.json 記錄進 pick_history.json
  python pick_tracker.py backfill          # 從 git 歷史回補所有過去的 top100.json 快照
  python pick_tracker.py report            # 印出雙軌（選股日收盤 / 隔日收盤）選股成績單
  python pick_tracker.py report --detail   # 加印個股 5 日表現前 5 強與後 5 弱明細
  python pick_tracker.py summary           # 依現有 pick_history.json 產出前端輕量 pick_summary.json
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TOP100_PATH = os.path.join(BASE_DIR, "top100.json")
HISTORY_PATH = os.path.join(BASE_DIR, "pick_history.json")
SUMMARY_PATH = os.path.join(BASE_DIR, "pick_summary.json")
TZ_TW = timezone(timedelta(hours=8))

# 確保 Windows 終端機正確輸出繁體中文
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass


def calc_thermo_range(above_ma20_pct: float, usd_twd: float, tx_spread: float) -> Tuple[int, int, str]:
    """同步 v5.0 大盤溫度計（廣度為底＋匯率扣分制，最低鎖 10%-20%）。"""
    if above_ma20_pct < 20.0:
        lo, hi, regime = 15, 30, "偏空防守"
    elif above_ma20_pct < 40.0:
        lo, hi, regime = 35, 50, "弱勢整理"
    elif above_ma20_pct < 60.0:
        lo, hi, regime = 55, 70, "中性震盪"
    else:
        lo, hi, regime = 70, 85, "偏多積極"

    if usd_twd >= 32.9:
        lo = max(10, lo - 10)
        hi = max(20, hi - 10)
    elif usd_twd > 0 and usd_twd < 32.8 and tx_spread > 30:
        lo = min(80, lo + 5)
        hi = min(90, hi + 5)

    return lo, hi, regime


def extract_warnings(item: Dict[str, Any], for_breakout: bool = False) -> List[str]:
    """統整該標的之警示標籤（供警示避雷分組驗證）。"""
    warns: List[str] = []
    if item.get("isDisposition"):
        warns.append("處置")
    if item.get("isExDivToday"):
        warns.append("除息")
    chg5 = item.get("chg5Pct")
    if isinstance(chg5, (int, float)) and chg5 > 15:
        warns.append("5日大漲")
    sig_text = str(item.get("breakoutReasons" if for_breakout else "volSignal") or "")
    if "⚠️" in sig_text:
        if "緊鄰前波壓力" in sig_text or "前波壓力" in sig_text:
            warns.append("前波壓力")
        if "急漲" in sig_text or "追高" in sig_text or "漲停" in sig_text:
            warns.append("急漲")
        if ("5日已大漲" in sig_text or "5日大漲" in sig_text or "5日漲" in sig_text) and "5日大漲" not in warns:
            warns.append("5日大漲")
        if "爆量" in sig_text or "放量滯漲" in sig_text:
            warns.append("爆量")
        if "上影線" in sig_text:
            warns.append("上影線")
        if not warns:
            warns.append("警示")
    # 去重保序
    seen = set()
    out: List[str] = []
    for w in warns:
        if w not in seen:
            seen.add(w)
            out.append(w)
    return out


def is_etf_item(item: Dict[str, Any]) -> bool:
    code = str(item.get("code") or "")
    return bool(item.get("etfMode")) or code.startswith("00")


def pack_pick(item: Dict[str, Any], for_breakout: bool = False) -> Dict[str, Any]:
    tier = ""
    if for_breakout:
        raw_tier = str(item.get("breakoutTier") or "").upper()
        tier = "CANDIDATE" if raw_tier == "CANDIDATE" else "MAIN"
    warnings = extract_warnings(item, for_breakout=for_breakout)
    has_pressure = "前波壓力" in warnings
    has_core_warn = any(w != "前波壓力" for w in warnings)
    return {
        "code": str(item.get("code") or ""),
        "name": str(item.get("name") or ""),
        "subSector": str(item.get("subSector") or item.get("sector") or ""),
        "price": round(float(item.get("price") or 0), 2),
        "isEtf": is_etf_item(item),
        "score": int(item.get("score") or 0),
        "momentumScore": int(item.get("momentumScore") or 0),
        "breakoutTier": tier,
        "rs5": item.get("rs5"),
        "rs20": item.get("rs20"),
        "atrPct": item.get("atrPct"),
        "volPeakDistPct": item.get("volPeakDistPct"),
        "noPeWarning": bool(item.get("isNoPe")),
        "marginKnifeWarning": bool(item.get("isMarginKnife")),
        "marginNet5": item.get("marginNet5"),
        "warnings": warnings,
        "hasWarning": len(warnings) > 0,
        "pressureWarning": has_pressure,
        "coreWarning": has_core_warn,
    }


def build_snapshot_from_top100(data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """從單份 top100.json 建立當日快照。"""
    items = data.get("items") or []
    if not items:
        return None

    macro = data.get("macro") or {}
    breadth = data.get("breadth") or {}
    market_date = str(macro.get("latestMarketDate") or "").strip()[:10]
    if not market_date:
        # 退而求其次取 items 中最多出現的 lastDate
        dates = [str(it.get("lastDate") or "")[:10] for it in items if it.get("lastDate")]
        if not dates:
            return None
        market_date = max(set(dates), key=dates.count)

    # 全 Top120 收盤價對照表（供後續算報酬）與當日可選除權息事件表
    price_map: Dict[str, float] = {}
    ex_div_events: Dict[str, Dict[str, Any]] = {}
    for it in items:
        code = str(it.get("code") or "").strip()
        px = it.get("price")
        if code and isinstance(px, (int, float)) and px > 0:
            price_map[code] = round(float(px), 2)
        rec_ex = it.get("recentExDiv")
        if code and isinstance(rec_ex, dict):
            ex_d = str(rec_ex.get("date") or "").strip()[:10]
            ex_gap = rec_ex.get("gap")
            if len(ex_d) == 10 and isinstance(ex_gap, (int, float)) and ex_gap > 0:
                ex_div_events[code] = {"date": ex_d, "gap": round(float(ex_gap), 4)}

    bench_0050 = price_map.get("0050")
    if bench_0050 is None:
        # 若 0050 當日剛好不在前 100，嘗試從其歷史（若無則為 None）
        bench_0050 = None

    total = int(breadth.get("total") or len(items) or 1)
    above20_cnt = int(breadth.get("aboveMa20Count") or sum(1 for it in items if it.get("aboveMa20")))
    above20_pct = round(above20_cnt / max(1, total) * 100.0, 1)
    usd_twd = float(macro.get("usdTwd") or 0)
    tx_spread = float(macro.get("txSpread") or 0)
    t_lo, t_hi, t_regime = calc_thermo_range(above20_pct, usd_twd, tx_spread)

    # 策略 A 排序：無 ⚠️ 排前，再按 score 由高到低，取前 10
    strat_a_sorted = sorted(
        items,
        key=lambda it: (
            1 if "⚠️" in str(it.get("volSignal") or "") else 0,
            -int(it.get("score") or 0),
            int(it.get("volumeRank") or 999),
        ),
    )
    strat_a_top10 = [pack_pick(it, for_breakout=False) for it in strat_a_sorted[:10]]

    # 策略 B 排序：isBreakout=True，無 ⚠️ 排前，MAIN 排前、CANDIDATE 排後，再按 momentumScore 由高到低，取前 10
    breakout_pool = [it for it in items if it.get("isBreakout")]
    strat_b_sorted = sorted(
        breakout_pool,
        key=lambda it: (
            1 if "⚠️" in str(it.get("breakoutReasons") or "") else 0,
            1 if str(it.get("breakoutTier") or "").upper() == "CANDIDATE" else 0,
            -int(it.get("momentumScore") or 0),
            int(it.get("volumeRank") or 999),
        ),
    )
    strat_b_top10 = [pack_pick(it, for_breakout=True) for it in strat_b_sorted[:10]]

    # 高分警示對照組：score >= 70（或 isBreakout）且具備任何警示者（用於獨立驗證警示避雷效果）
    warned_pool: List[Dict[str, Any]] = []
    seen_warn = set()
    for it in sorted(items, key=lambda x: -int(x.get("score") or 0)):
        code = str(it.get("code") or "")
        if not code or code in seen_warn or is_etf_item(it):
            continue
        w_a = extract_warnings(it, for_breakout=False)
        w_b = extract_warnings(it, for_breakout=True) if it.get("isBreakout") else []
        merged_w = list(dict.fromkeys(w_a + w_b))
        if merged_w and (int(it.get("score") or 0) >= 70 or it.get("isBreakout")):
            seen_warn.add(code)
            p = pack_pick(it, for_breakout=bool(it.get("isBreakout")))
            p["warnings"] = merged_w
            p["hasWarning"] = True
            warned_pool.append(p)
            if len(warned_pool) >= 10:
                break

    mvol = macro.get("marketVol") or {}
    snap_out: Dict[str, Any] = {
        "date": market_date,
        "strategyVersion": str(data.get("strategyVersion") or "v5.0-v6.0"),
        "updatedAt": str(data.get("updatedAt") or ""),
        "benchmark0050": bench_0050,
        "taiexClose": macro.get("taiexClose"),
        "usdTwd": round(usd_twd, 3) if usd_twd else None,
        "aboveMa20Pct": above20_pct,
        "highVolatility": bool(mvol.get("highVolatility")) if mvol else None,
        "avgRange5Pct": mvol.get("avgRange5Pct") if mvol else None,
        "thermoLow": t_lo,
        "thermoHigh": t_hi,
        "thermoRegime": t_regime,
        "topSubSectors": data.get("topSubSectors") or [],
        "strategyA": strat_a_top10,
        "strategyB": strat_b_top10,
        "warnedHighScore": warned_pool,
        "priceMap": price_map,
    }
    if ex_div_events:
        snap_out["exDivEvents"] = ex_div_events
    return snap_out


def load_history(history_path: str = HISTORY_PATH) -> Dict[str, Any]:
    """載入選股歷史；檔案不存在時回傳空骨架，檔案損毀或結構異常時拋錯拒寫防洗白。"""
    if not os.path.exists(history_path):
        return {"schemaVersion": 1, "updatedAt": "", "tradingDates": [], "days": {}}
    try:
        with open(history_path, "r", encoding="utf-8") as f:
            h = json.load(f)
    except Exception as exc:
        raise RuntimeError(f"pick_history.json 解析失敗，已中止以避免覆蓋原始歷史：{exc}") from exc
    if not isinstance(h, dict) or not isinstance(h.get("days"), dict):
        raise RuntimeError("pick_history.json 結構無效（缺少 days 物件），已中止以避免覆蓋原始歷史。")
    return h


def save_history(history: Dict[str, Any]) -> None:
    days = history.get("days") or {}
    history["tradingDates"] = sorted(days.keys())
    history["updatedAt"] = datetime.now(TZ_TW).strftime("%Y-%m-%d %H:%M")
    with open(HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)


def _parse_positive_price(raw_val: Any) -> Optional[float]:
    raw_s = str(raw_val or "").replace(",", "").strip()
    if not raw_s or raw_s in ("--", "-", "N/A", "null", "None"):
        return None
    try:
        px = round(float(raw_s), 2)
    except ValueError:
        return None
    return px if px > 0 else None


def _normalize_market_date(raw_val: Any) -> Optional[str]:
    """將證交所／櫃買常見日期格式（民國 YYYMMDD、YYY/MM/DD 或西元 YYYY-MM-DD / YYYYMMDD）正規化為 YYYY-MM-DD。"""
    s = str(raw_val or "").strip()
    if not s:
        return None
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) == 7:
        # 民國年 YYYMMDD，例如 1151224 -> 2026-12-24
        y = int(digits[:3]) + 1911
        m, d = int(digits[3:5]), int(digits[5:7])
    elif len(digits) == 8:
        y, m, d = int(digits[:4]), int(digits[4:6]), int(digits[6:8])
    else:
        return None
    if not (2000 <= y <= 2100 and 1 <= m <= 12 and 1 <= d <= 31):
        return None
    return f"{y:04d}-{m:02d}-{d:02d}"


def _is_endpoint_stale_for_date(
    rows: List[Dict[str, Any]],
    target_date: str,
    c_key: str,
    p_key: str,
    ref_price_map: Dict[str, float],
) -> bool:
    """雙重防呆檢查補價來源是否屬於 target_date（避免盤後介面尚未更新而混入前一日報價）：
    1. 若回傳資料具 Date 欄位，最新有效日期必須與 target_date 相符。
    2. 與當日 top100 priceMap 重疊標的收盤價交叉核對，若顯著不符比例 > 20% 則整批拒收。
    """
    if not rows or not target_date:
        return True
    parsed_dates = set()
    for row in rows[:50]:
        d_norm = _normalize_market_date(row.get("Date") or row.get("date"))
        if d_norm:
            parsed_dates.add(d_norm)
    if parsed_dates and target_date not in parsed_dates:
        return True

    overlap = 0
    mismatched = 0
    for row in rows:
        c = str(row.get(c_key) or "").strip().upper()
        if not c or c not in ref_price_map:
            continue
        px = _parse_positive_price(row.get(p_key))
        ref_px = _parse_positive_price(ref_price_map.get(c))
        if px is None or ref_px is None:
            continue
        overlap += 1
        if abs(px - ref_px) > max(0.05, ref_px * 0.002):
            mismatched += 1
        if overlap >= 20:
            break
    if overlap >= 3 and (mismatched / overlap) > 0.2:
        return True
    return False


def supplement_missing_pick_prices(history: Dict[str, Any], snap: Dict[str, Any]) -> int:
    """針對過去 15 個交易日曾入選過、但當日量縮滑出 Top 120 的標的，
    透過證交所 STOCK_DAY_ALL 與櫃買 mainboard_quotes（0 FinMind 額度）補齊當日收盤價至 priceMap，
    並同步擷取當日盤中 High / Low / Close 寫入可選欄位 ohlcMap（供背景 T+10 MFE / MAE 計算）。
    嚴格核對回傳日期與既有收盤價，避免介面尚未更新時混入前一日髒價。
    """
    price_map = snap.setdefault("priceMap", {})
    ohlc_map = snap.setdefault("ohlcMap", {})
    target_date = str(snap.get("date") or "").strip()[:10]
    days_dict = history.get("days") or {}
    recent_dates = sorted(d for d in days_dict.keys() if d < target_date)[-15:]
    needed = set()
    for d in recent_dates:
        old_snap = days_dict.get(d) or {}
        for grp in ("strategyA", "strategyB", "warnedHighScore"):
            for p in old_snap.get(grp) or []:
                c = str(p.get("code") or "").strip().upper()
                if c and c not in price_map:
                    needed.add(c)

    # 需要補齊 OHLC 的標的：當日 priceMap 既有標的 ＋ 滑出榜外標的 ＋ 0050
    ohlc_targets = {str(c).strip().upper() for c in price_map.keys()} | needed | {"0050"}
    ohlc_needed = {c for c in ohlc_targets if c and c not in ohlc_map}
    if not needed and not ohlc_needed:
        return 0

    added = 0
    headers = {"User-Agent": "Mozilla/5.0"}
    endpoints = [
        ("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL", "Code", "ClosingPrice", "HighestPrice", "LowestPrice"),
        ("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes", "SecuritiesCompanyCode", "Close", "High", "Low"),
    ]
    for url, c_key, p_key, h_key, l_key in endpoints:
        if not needed and not ohlc_needed:
            break
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=15) as resp:
                if getattr(resp, "status", 200) != 200:
                    continue
                rows = json.loads(resp.read().decode("utf-8", errors="replace"))
            if not isinstance(rows, list) or _is_endpoint_stale_for_date(rows, target_date, c_key, p_key, price_map):
                continue
            for row in rows:
                row_date = _normalize_market_date(row.get("Date") or row.get("date"))
                if row_date and target_date and row_date != target_date:
                    continue
                c = str(row.get(c_key) or "").strip().upper()
                if not c or (c not in needed and c not in ohlc_needed):
                    continue
                px = _parse_positive_price(row.get(p_key))
                if px is None:
                    continue
                if c in needed:
                    price_map[c] = px
                    needed.discard(c)
                    added += 1
                if c in ohlc_needed:
                    ref_px = _parse_positive_price(price_map.get(c))
                    if ref_px is not None and abs(px - ref_px) > max(0.05, ref_px * 0.002):
                        continue
                    hi_raw = _parse_positive_price(row.get(h_key))
                    lo_raw = _parse_positive_price(row.get(l_key))
                    hi = hi_raw if hi_raw is not None else px
                    lo = lo_raw if lo_raw is not None else px
                    if hi < lo or not (lo - 0.05 <= px <= hi + 0.05):
                        continue
                    ohlc_map[c] = {"h": round(max(hi, px), 2), "l": round(min(lo, px), 2), "c": round(px, 2)}
                    ohlc_needed.discard(c)
        except Exception:
            continue
    if not ohlc_map:
        snap.pop("ohlcMap", None)
    return added


def build_ohlc_and_exdiv_lookup(
    history: Dict[str, Any],
) -> Tuple[Dict[str, Dict[str, Dict[str, float]]], Dict[str, Dict[str, float]]]:
    """建立全歷史每日盤中 OHLC 查詢表與除權息事件查詢表（向下相容無 ohlcMap / exDivEvents 舊快照）。"""
    ohlc_by_code: Dict[str, Dict[str, Dict[str, float]]] = {}
    exdiv_by_code: Dict[str, Dict[str, float]] = {}

    for d_str, snap in (history.get("days") or {}).items():
        for code, bar in (snap.get("ohlcMap") or {}).items():
            if not isinstance(bar, dict):
                continue
            hi = _parse_positive_price(bar.get("h"))
            lo = _parse_positive_price(bar.get("l"))
            cl = _parse_positive_price(bar.get("c"))
            if cl is None:
                continue
            hi = max(hi or cl, cl)
            lo = min(lo or cl, cl)
            ohlc_by_code.setdefault(str(code).strip().upper(), {})[d_str] = {
                "h": hi,
                "l": lo,
                "c": cl,
            }
        for code, ev in (snap.get("exDivEvents") or {}).items():
            if not isinstance(ev, dict):
                continue
            ex_d = str(ev.get("date") or "").strip()[:10]
            ex_gap = ev.get("gap")
            if len(ex_d) == 10 and isinstance(ex_gap, (int, float)) and ex_gap > 0:
                exdiv_by_code.setdefault(str(code).strip().upper(), {})[ex_d] = round(float(ex_gap), 4)

    # 順手從現行 top100.json 的 recentExDiv 補強近期除權息事件
    if os.path.exists(TOP100_PATH):
        try:
            with open(TOP100_PATH, "r", encoding="utf-8") as f:
                top_now = json.load(f)
            for it in top_now.get("items") or []:
                code = str(it.get("code") or "").strip().upper()
                rec_ex = it.get("recentExDiv")
                if code and isinstance(rec_ex, dict):
                    ex_d = str(rec_ex.get("date") or "").strip()[:10]
                    ex_gap = rec_ex.get("gap")
                    if len(ex_d) == 10 and isinstance(ex_gap, (int, float)) and ex_gap > 0:
                        exdiv_by_code.setdefault(code, {}).setdefault(ex_d, round(float(ex_gap), 4))
        except Exception:
            pass

    return ohlc_by_code, exdiv_by_code


def _cum_exdiv_gap(exdiv_map: Dict[str, float], entry_date: str, target_date: str) -> float:
    """回傳區間 (entry_date, target_date] 內累計之除權息缺口金額（用於價格還原防呆）。"""
    if not exdiv_map:
        return 0.0
    total = 0.0
    for ex_d, gap in exdiv_map.items():
        if entry_date < ex_d <= target_date and isinstance(gap, (int, float)) and gap > 0:
            total += float(gap)
    return round(total, 4)


def calc_pick_t10_metrics(
    pick_date: str,
    code: str,
    trading_dates: List[str],
    date_to_idx: Dict[str, int],
    prices_by_code: Dict[str, Dict[str, float]],
    ohlc_by_code: Dict[str, Dict[str, Dict[str, float]]],
    exdiv_by_code: Dict[str, Dict[str, float]],
) -> Optional[Dict[str, Any]]:
    """計算單筆選股之背景 T+10 與 MFE / MAE 指標（分析師定案口徑）：
    1. 進場基準（0%）：T+1 收盤價。
    2. 觀察區間：T+2 ～ T+11（共 10 個交易日），以盤中 High 計 MFE、盤中 Low 計 MAE，T+11 收盤計 T+10 報酬。
    3. 除權息防呆：若 (T+1, d] 期間發生除權息，該日 High / Low / Close 同步加回累計除權息缺口還原。
    """
    c = str(code or "").strip().upper()
    if not c or pick_date not in date_to_idx:
        return None

    i0 = date_to_idx[pick_date]
    i_entry = i0 + 1
    i_start = i0 + 2
    i_exit = i0 + 11  # T+1 進場後滿 10 個交易日（T+2 ~ T+11）
    if i_exit >= len(trading_dates):
        return None

    d_entry = trading_dates[i_entry]
    d_exit = trading_dates[i_exit]

    code_closes = prices_by_code.get(c) or {}
    code_ohlc = ohlc_by_code.get(c) or {}
    code_exdiv = exdiv_by_code.get(c) or {}

    px_entry = code_closes.get(d_entry) or (code_ohlc.get(d_entry) or {}).get("c")
    px_exit_raw = code_closes.get(d_exit) or (code_ohlc.get(d_exit) or {}).get("c")
    if not px_entry or not px_exit_raw or px_entry <= 0 or px_exit_raw <= 0:
        return None

    exit_gap = _cum_exdiv_gap(code_exdiv, d_entry, d_exit)
    px_exit_adj = round(px_exit_raw + exit_gap, 4)
    t10_ret = (px_exit_adj / px_entry - 1.0) * 100.0

    # 同期 0050 對照報酬與超額（亦同步套用 0050 除權息還原防呆）
    b_closes = prices_by_code.get("0050") or {}
    b_exdiv = exdiv_by_code.get("0050") or {}
    b_entry = b_closes.get(d_entry)
    b_exit_raw = b_closes.get(d_exit)
    bench_ret: Optional[float] = None
    t10_excess: Optional[float] = None
    if b_entry and b_exit_raw and b_entry > 0 and b_exit_raw > 0:
        b_gap = _cum_exdiv_gap(b_exdiv, d_entry, d_exit)
        bench_ret = ((b_exit_raw + b_gap) / b_entry - 1.0) * 100.0
        t10_excess = t10_ret - bench_ret

    # 掃描 T+2 ～ T+11 計算盤中 High 對應 MFE 與盤中 Low 對應 MAE
    max_hi_adj: Optional[float] = None
    min_lo_adj: Optional[float] = None
    intraday_ohlc_days = 0
    for idx in range(i_start, i_exit + 1):
        d_cur = trading_dates[idx]
        bar = code_ohlc.get(d_cur)
        if bar is not None:
            hi_raw = bar["h"]
            lo_raw = bar["l"]
            intraday_ohlc_days += 1
        else:
            cl_raw = code_closes.get(d_cur)
            if not cl_raw or cl_raw <= 0:
                continue
            hi_raw = cl_raw
            lo_raw = cl_raw
        gap_cur = _cum_exdiv_gap(code_exdiv, d_entry, d_cur)
        hi_adj = hi_raw + gap_cur
        lo_adj = lo_raw + gap_cur
        if max_hi_adj is None or hi_adj > max_hi_adj:
            max_hi_adj = hi_adj
        if min_lo_adj is None or lo_adj < min_lo_adj:
            min_lo_adj = lo_adj

    mfe_pct = ((max_hi_adj / px_entry - 1.0) * 100.0) if max_hi_adj is not None else None
    mae_pct = ((min_lo_adj / px_entry - 1.0) * 100.0) if min_lo_adj is not None else None

    return {
        "entryDate": d_entry,
        "exitDate": d_exit,
        "entryPrice": round(float(px_entry), 2),
        "exitPriceAdj": round(float(px_exit_adj), 2),
        "t10RetPct": round(t10_ret, 2),
        "bench0050RetPct": round(bench_ret, 2) if bench_ret is not None else None,
        "t10ExcessPct": round(t10_excess, 2) if t10_excess is not None else None,
        "mfePct": round(mfe_pct, 2) if mfe_pct is not None else None,
        "maePct": round(mae_pct, 2) if mae_pct is not None else None,
        "exDivGapTotal": round(exit_gap, 4),
        "intradayOhlcDays": intraday_ohlc_days,
    }


def enrich_history_t10_metrics(history: Dict[str, Any]) -> int:
    """背景靜默回填 pick_history.json 中已滿 T+11 交易日選股之可選欄位 evalT10（含 T+10 報酬與 MFE/MAE）。"""
    all_dates, prices_by_code = build_price_lookup(history)
    if not all_dates:
        return 0
    date_to_idx = {d: idx for idx, d in enumerate(all_dates)}
    ohlc_by_code, exdiv_by_code = build_ohlc_and_exdiv_lookup(history)

    updated = 0
    for d_str, snap in (history.get("days") or {}).items():
        for grp in ("strategyA", "strategyB", "warnedHighScore"):
            for pick in snap.get(grp) or []:
                code = str(pick.get("code") or "").strip().upper()
                if not code:
                    continue
                metrics = calc_pick_t10_metrics(
                    pick_date=d_str,
                    code=code,
                    trading_dates=all_dates,
                    date_to_idx=date_to_idx,
                    prices_by_code=prices_by_code,
                    ohlc_by_code=ohlc_by_code,
                    exdiv_by_code=exdiv_by_code,
                )
                if metrics is not None and pick.get("evalT10") != metrics:
                    pick["evalT10"] = metrics
                    updated += 1
    return updated


def cmd_record() -> int:
    if not os.path.exists(TOP100_PATH):
        print("❌ 找不到 top100.json，無法記錄今日選股快照。")
        return 1
    with open(TOP100_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    snap = build_snapshot_from_top100(data)
    if not snap:
        print("⚠️ top100.json 無有效選股資料，略過記錄。")
        return 0
    history = load_history()
    extra_cnt = supplement_missing_pick_prices(history, snap)
    history["days"][snap["date"]] = snap
    t10_updated = enrich_history_t10_metrics(history)
    save_history(history)
    write_web_summary(history)
    extra_note = f"、補齊滑出榜外收盤價：{extra_cnt} 檔" if extra_cnt else ""
    t10_note = f"、背景回填 T+10/MFE/MAE：{t10_updated} 筆" if t10_updated else ""
    print(
        f"✅ 已記錄 {snap['date']} 選股快照｜策略 A：{len(snap['strategyA'])} 檔、"
        f"策略 B：{len(snap['strategyB'])} 檔、警示對照：{len(snap['warnedHighScore'])} 檔"
        f"{extra_note}{t10_note}、累計交易日：{len(history['tradingDates'])} 天"
    )
    return 0


def cmd_backfill() -> int:
    """從 git 歷史讀取過去所有 top100.json commit，依最新交易日去重回補。"""
    proc = subprocess.run(
        ["git", "log", "--reverse", "--format=%H", "--", "top100.json"],
        cwd=BASE_DIR,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if proc.returncode != 0:
        print(f"❌ 讀取 git 歷史失敗：{proc.stderr.strip()}")
        return 1

    commits = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    history = load_history()
    added_dates = set()
    ok_commits = 0

    for sha in commits:
        show = subprocess.run(
            ["git", "show", f"{sha}:top100.json"],
            cwd=BASE_DIR,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        if show.returncode != 0 or not show.stdout.strip():
            continue
        try:
            data = json.loads(show.stdout)
        except Exception:
            continue
        snap = build_snapshot_from_top100(data)
        if not snap:
            continue
        history["days"][snap["date"]] = snap
        added_dates.add(snap["date"])
        ok_commits += 1

    # 最後也把工作區目前的 top100.json 補上（避免未 commit 的最新一天漏掉）
    if os.path.exists(TOP100_PATH):
        try:
            with open(TOP100_PATH, "r", encoding="utf-8") as f:
                snap = build_snapshot_from_top100(json.load(f))
            if snap:
                history["days"][snap["date"]] = snap
                added_dates.add(snap["date"])
        except Exception:
            pass

    enrich_history_t10_metrics(history)
    save_history(history)
    write_web_summary(history)
    dates = history["tradingDates"]
    span = f"{dates[0]} ~ {dates[-1]}" if dates else "無"
    print(
        f"✅ 歷史回補完成！解析 {ok_commits}/{len(commits)} 筆 commit，"
        f"共收錄 {len(dates)} 個交易日（{span}），已存至 pick_history.json。"
    )
    return 0


def build_price_lookup(history: Dict[str, Any]) -> Tuple[List[str], Dict[str, Dict[str, float]]]:
    """
    建立「全交易日收盤價查詢表」：
    1. 來自 pick_history.json 每日 priceMap
    2. 補強來自目前 top100.json 內每檔股票近 90 日的 historyDates / historyCloses（零額外 API）
    """
    prices_by_code: Dict[str, Dict[str, float]] = {}
    all_dates = set(history.get("tradingDates") or [])

    for d_str, snap in (history.get("days") or {}).items():
        all_dates.add(d_str)
        for code, px in (snap.get("priceMap") or {}).items():
            if isinstance(px, (int, float)) and px > 0:
                prices_by_code.setdefault(code, {})[d_str] = float(px)

    # 讀取現行 top100.json 的 historyDates / historyCloses 補齊掉出前 120 檔或中途缺價
    if os.path.exists(TOP100_PATH):
        try:
            with open(TOP100_PATH, "r", encoding="utf-8") as f:
                top_now = json.load(f)
            for it in top_now.get("items") or []:
                code = str(it.get("code") or "").strip()
                h_dates = it.get("historyDates") or []
                h_closes = it.get("historyCloses") or []
                if not code or len(h_dates) != len(h_closes):
                    continue
                bucket = prices_by_code.setdefault(code, {})
                for dt, cl in zip(h_dates, h_closes):
                    ds = str(dt or "").strip()
                    if len(ds) == 8 and ds[2] == "-":
                        ds = "20" + ds
                    if len(ds) == 10 and isinstance(cl, (int, float)) and cl > 0:
                        bucket.setdefault(ds, float(cl))
                        all_dates.add(ds)
        except Exception:
            pass

    sorted_dates = sorted(all_dates)
    return sorted_dates, prices_by_code


def eval_records(
    records: List[Dict[str, Any]],
    trading_dates: List[str],
    date_to_idx: Dict[str, int],
    prices_by_code: Dict[str, Dict[str, float]],
    horizons: List[int],
    entry_offset: int,
) -> Dict[int, Dict[str, Any]]:
    """
    計算一組選股紀錄在各持有天數（5/10/20 交易日）的報酬統計。
    entry_offset = 0：選股日收盤（主基準）
    entry_offset = 1：隔一交易日收盤（保守參考，貼近 13:05 尾盤進場）
    """
    out: Dict[int, Dict[str, Any]] = {}
    for h in horizons:
        rets: List[float] = []
        excess_list: List[float] = []
        bench_rets: List[float] = []
        details: List[Dict[str, Any]] = []
        for rec in records:
            d0 = rec["date"]
            code = rec["code"]
            if d0 not in date_to_idx:
                continue
            i0 = date_to_idx[d0]
            i_entry = i0 + entry_offset
            i_exit = i_entry + h
            if i_entry >= len(trading_dates) or i_exit >= len(trading_dates):
                continue
            d_entry = trading_dates[i_entry]
            d_exit = trading_dates[i_exit]

            px_entry = rec["price"] if entry_offset == 0 else prices_by_code.get(code, {}).get(d_entry)
            px_exit = prices_by_code.get(code, {}).get(d_exit)
            if not px_entry or not px_exit or px_entry <= 0:
                continue

            ret = (px_exit / px_entry - 1.0) * 100.0
            rets.append(ret)

            b_entry = prices_by_code.get("0050", {}).get(d_entry)
            b_exit = prices_by_code.get("0050", {}).get(d_exit)
            excess = None
            if b_entry and b_exit and b_entry > 0:
                b_ret = (b_exit / b_entry - 1.0) * 100.0
                bench_rets.append(b_ret)
                excess = ret - b_ret
                excess_list.append(excess)

            details.append(
                {
                    "date": d0,
                    "entryDate": d_entry,
                    "exitDate": d_exit,
                    "code": code,
                    "name": rec["name"],
                    "ret": ret,
                    "excess": excess,
                    "warnings": rec.get("warnings") or [],
                }
            )

        n = len(rets)
        if n == 0:
            out[h] = {"n": 0}
        else:
            avg_ret = sum(rets) / n
            win_pos = sum(1 for r in rets if r > 0) / n * 100.0
            avg_ex = (sum(excess_list) / len(excess_list)) if excess_list else None
            win_ex = (sum(1 for e in excess_list if e > 0) / len(excess_list) * 100.0) if excess_list else None
            avg_bench = (sum(bench_rets) / len(bench_rets)) if bench_rets else None
            out[h] = {
                "n": n,
                "avgRet": avg_ret,
                "winPos": win_pos,
                "avgBench": avg_bench,
                "avgExcess": avg_ex,
                "winExcess": win_ex,
                "details": details,
            }
    return out


def fmt_stat_cell(stat: Dict[str, Any]) -> str:
    n = stat.get("n", 0)
    if n == 0:
        return "樣本不足"
    avg_r = stat["avgRet"]
    ex = stat.get("avgExcess")
    w_ex = stat.get("winExcess")
    if ex is not None and w_ex is not None:
        return f"n={n:<3d} 均{avg_r:+5.2f}% 超額{ex:+5.2f}% 勝率{w_ex:4.0f}%"
    return f"n={n:<3d} 均{avg_r:+5.2f}% 正報酬{stat['winPos']:4.0f}%"


def cmd_report(horizons: List[int], show_detail: bool = False) -> int:
    history = load_history()
    snap_dates = history.get("tradingDates") or []
    if not snap_dates:
        print("❌ pick_history.json 尚無資料，請先執行：python pick_tracker.py backfill")
        return 1

    all_dates, prices_by_code = build_price_lookup(history)
    date_to_idx = {d: idx for idx, d in enumerate(all_dates)}
    days = history["days"]

    # 收集各分組樣本
    groups: Dict[str, List[Dict[str, Any]]] = {
        "策略 A｜個股全體前 10": [],
        "策略 A｜個股 BUY(>=80無警示)": [],
        "策略 A｜ETF (00開頭獨立)": [],
        "策略 B｜全體前 10": [],
        "策略 B｜正統突破 (MAIN)": [],
        "策略 B｜轉強候補 (CANDIDATE)": [],
        "策略 B｜高動能 (>=80分)": [],
        "警示避雷驗證｜有警示高分股": [],
        "大盤環境｜偏多/中性 (建議>50%)": [],
        "大盤環境｜弱勢/偏空 (建議<=50%)": [],
    }

    for d_str in snap_dates:
        snap = days[d_str]
        is_weak_mkt = int(snap.get("thermoHigh") or 50) <= 50

        for p in snap.get("strategyA") or []:
            rec = {**p, "date": d_str}
            if p.get("isEtf"):
                groups["策略 A｜ETF (00開頭獨立)"].append(rec)
            else:
                groups["策略 A｜個股全體前 10"].append(rec)
                if int(p.get("score") or 0) >= 80 and not p.get("hasWarning"):
                    groups["策略 A｜個股 BUY(>=80無警示)"].append(rec)
                if is_weak_mkt:
                    groups["大盤環境｜弱勢/偏空 (建議<=50%)"].append(rec)
                else:
                    groups["大盤環境｜偏多/中性 (建議>50%)"].append(rec)

        for p in snap.get("strategyB") or []:
            rec = {**p, "date": d_str}
            groups["策略 B｜全體前 10"].append(rec)
            if p.get("breakoutTier") == "CANDIDATE":
                groups["策略 B｜轉強候補 (CANDIDATE)"].append(rec)
            else:
                groups["策略 B｜正統突破 (MAIN)"].append(rec)
            if int(p.get("momentumScore") or 0) >= 80:
                groups["策略 B｜高動能 (>=80分)"].append(rec)

        for p in snap.get("warnedHighScore") or []:
            groups["警示避雷驗證｜有警示高分股"].append({**p, "date": d_str})

    print("=" * 92)
    print(f"📊 Meridian 子午線 · 選股成績單（Pick Tracker）")
    print(f"   收錄期間：{snap_dates[0]} ～ {snap_dates[-1]}（共 {len(snap_dates)} 個交易日快照）")
    print(f"   進場基準：雙軌並排【主：選股日收盤 T+0】vs【保守參考：隔日收盤 T+1，貼近 13:05 尾盤】")
    print(f"   比較基準：0050 元大台灣50 同期間報酬（超額 = 個股報酬 - 0050 報酬；勝率 = 超額 > 0 比例）")
    if len(snap_dates) < 20:
        print(f"   ⚠️ 早期樣本提醒：目前僅累積 {len(snap_dates)} 個交易日，數字僅供觀察，切勿據此微調策略門檻！")
    print("=" * 92)

    for h in horizons:
        print(f"\n▶ 持有 {h} 個交易日表現（不含手續費與滑價）")
        print(f"  {'分組名稱':<26} | {'主基準（選股日收盤）':<34} | {'保守參考（隔日收盤）'}")
        print("  " + "-" * 88)
        for g_name, recs in groups.items():
            s0 = eval_records(recs, all_dates, date_to_idx, prices_by_code, [h], entry_offset=0)[h]
            s1 = eval_records(recs, all_dates, date_to_idx, prices_by_code, [h], entry_offset=1)[h]
            print(f"  {g_name:<26} | {fmt_stat_cell(s0):<34} | {fmt_stat_cell(s1)}")

    if show_detail:
        print("\n" + "=" * 92)
        print("🔎 5 個交易日代表性個股明細（依「隔日收盤進場」統計，未滿 5 日者自動略過）")
        for g_key in ("策略 A｜個股 BUY(>=80無警示)", "策略 B｜正統突破 (MAIN)", "警示避雷驗證｜有警示高分股"):
            res = eval_records(groups[g_key], all_dates, date_to_idx, prices_by_code, [5], entry_offset=1)[5]
            det = res.get("details") or []
            if not det:
                continue
            det_sorted = sorted(det, key=lambda x: x["ret"], reverse=True)
            print(f"\n  【{g_key}】（有效樣本 {len(det)} 筆）")
            top3 = det_sorted[:3]
            bot3 = det_sorted[-3:] if len(det_sorted) > 3 else []
            for tag, subset in (("前 3 強", top3), ("後 3 弱", bot3)):
                if not subset:
                    continue
                parts = []
                for x in subset:
                    ex_s = f"超額{x['excess']:+.1f}%" if x["excess"] is not None else ""
                    w_s = f"[{'/'.join(x['warnings'])}]" if x["warnings"] else ""
                    parts.append(f"{x['date'][5:]} {x['code']}{x['name']}{w_s} {x['ret']:+.1f}%({ex_s})")
                print(f"    {tag}：{' ｜ '.join(parts)}")
    print()
    return 0


def _compact_metric(stat: Dict[str, Any]) -> Dict[str, Any]:
    n = int(stat.get("n") or 0)
    if n <= 0:
        return {"n": 0, "avgRet": None, "avgBench": None, "avgExcess": None, "winExcess": None, "winPos": None}
    return {
        "n": n,
        "avgRet": round(float(stat["avgRet"]), 2) if stat.get("avgRet") is not None else None,
        "avgBench": round(float(stat["avgBench"]), 2) if stat.get("avgBench") is not None else None,
        "avgExcess": round(float(stat["avgExcess"]), 2) if stat.get("avgExcess") is not None else None,
        "winExcess": round(float(stat["winExcess"]), 1) if stat.get("winExcess") is not None else None,
        "winPos": round(float(stat["winPos"]), 1) if stat.get("winPos") is not None else None,
    }


def _build_scope_summary(
    scope_dates: List[str],
    days: Dict[str, Any],
    all_dates: List[str],
    date_to_idx: Dict[str, int],
    prices_by_code: Dict[str, Dict[str, float]],
    target_days: int = 20,
) -> Dict[str, Any]:
    strat_a_buy: List[Dict[str, Any]] = []
    strat_a_etf: List[Dict[str, Any]] = []
    strat_b_all: List[Dict[str, Any]] = []
    strat_b_main: List[Dict[str, Any]] = []
    warned_grp: List[Dict[str, Any]] = []

    for d_str in scope_dates:
        snap = days.get(d_str) or {}
        for p in snap.get("strategyA") or []:
            rec = {**p, "date": d_str}
            if p.get("isEtf"):
                strat_a_etf.append(rec)
            elif int(p.get("score") or 0) >= 80 and not p.get("hasWarning"):
                strat_a_buy.append(rec)
        for p in snap.get("strategyB") or []:
            rec = {**p, "date": d_str}
            strat_b_all.append(rec)
            if p.get("breakoutTier") != "CANDIDATE":
                strat_b_main.append(rec)
        for p in snap.get("warnedHighScore") or []:
            warned_grp.append({**p, "date": d_str})

    horizons_out: Dict[str, Any] = {}
    for h in (5, 10):
        a_t0 = _compact_metric(eval_records(strat_a_buy, all_dates, date_to_idx, prices_by_code, [h], 0)[h])
        a_t1 = _compact_metric(eval_records(strat_a_buy, all_dates, date_to_idx, prices_by_code, [h], 1)[h])
        b_t0 = _compact_metric(eval_records(strat_b_all, all_dates, date_to_idx, prices_by_code, [h], 0)[h])
        b_t1 = _compact_metric(eval_records(strat_b_all, all_dates, date_to_idx, prices_by_code, [h], 1)[h])
        bm_t1 = _compact_metric(eval_records(strat_b_main, all_dates, date_to_idx, prices_by_code, [h], 1)[h])
        w_t0 = _compact_metric(eval_records(warned_grp, all_dates, date_to_idx, prices_by_code, [h], 0)[h])
        w_t1 = _compact_metric(eval_records(warned_grp, all_dates, date_to_idx, prices_by_code, [h], 1)[h])
        etf_t0 = _compact_metric(eval_records(strat_a_etf, all_dates, date_to_idx, prices_by_code, [h], 0)[h])

        edge_t0 = (
            round(a_t0["avgRet"] - w_t0["avgRet"], 2)
            if a_t0["avgRet"] is not None and w_t0["avgRet"] is not None
            else None
        )
        edge_t1 = (
            round(a_t1["avgRet"] - w_t1["avgRet"], 2)
            if a_t1["avgRet"] is not None and w_t1["avgRet"] is not None
            else None
        )

        horizons_out[f"h{h}"] = {
            "stratABuy": {"t0": a_t0, "t1": a_t1},
            "stratB": {"t0": b_t0, "t1": b_t1, "mainT1": bm_t1},
            "warned": {"t0": w_t0, "t1": w_t1, "avoidedEdgeT0": edge_t0, "avoidedEdgeT1": edge_t1},
            "stratAEtf": {"t0": etf_t0},
        }

    cnt = len(scope_dates)
    return {
        "daysCount": cnt,
        "targetDays": target_days,
        "isMature": cnt >= target_days,
        "startDate": scope_dates[0] if scope_dates else None,
        "endDate": scope_dates[-1] if scope_dates else None,
        "pickedCounts": {
            "stratABuy": len(strat_a_buy),
            "stratB": len(strat_b_all),
            "warned": len(warned_grp),
        },
        "horizons": horizons_out,
    }


def build_web_summary(history: Dict[str, Any]) -> Dict[str, Any]:
    """產出供前端 index.html 秒開讀取的超輕量 pick_summary.json（約 2 KB，不含任何個人帳本隱私）。"""
    snap_dates = sorted((history.get("days") or {}).keys())
    days = history.get("days") or {}
    all_dates, prices_by_code = build_price_lookup(history)
    date_to_idx = {d: idx for idx, d in enumerate(all_dates)}

    v61_dates = [
        d for d in snap_dates
        if str((days.get(d) or {}).get("strategyVersion") or "").startswith("v6.")
    ]

    return {
        "schemaVersion": 1,
        "updatedAt": datetime.now(TZ_TW).strftime("%Y-%m-%d %H:%M"),
        "latestMarketDate": snap_dates[-1] if snap_dates else None,
        "targetDays": 20,
        "scopes": {
            "v61": _build_scope_summary(v61_dates, days, all_dates, date_to_idx, prices_by_code, 20),
            "all": _build_scope_summary(snap_dates, days, all_dates, date_to_idx, prices_by_code, 20),
        },
    }


def write_web_summary(history: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if history is None:
        history = load_history()
    summary = build_web_summary(history)
    with open(SUMMARY_PATH, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, separators=(",", ":"))
    return summary


def cmd_summary() -> int:
    history = load_history()
    summary = write_web_summary(history)
    s_all = summary["scopes"]["all"]
    s_v61 = summary["scopes"]["v61"]
    print(
        f"✅ 已產出 pick_summary.json｜全歷史：{s_all['daysCount']} 日、"
        f"v6.1 新制：{s_v61['daysCount']}/{summary['targetDays']} 日"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Meridian 選股成績單（Pick Tracker）")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("record", help="記錄目前 top100.json 為當日快照並同步更新 pick_summary.json")
    sub.add_parser("backfill", help="從 git 歷史回補所有過去的 top100.json")
    sub.add_parser("summary", help="依現有 pick_history.json 重新產出輕量 pick_summary.json")
    p_rep = sub.add_parser("report", help="輸出雙軌選股成績單")
    p_rep.add_argument("--horizons", default="5,10,20", help="持有交易日數（逗號分隔，預設 5,10,20）")
    p_rep.add_argument("--detail", action="store_true", help="顯示 5 日代表性個股明細")

    args = parser.parse_args()
    if args.cmd == "record":
        return cmd_record()
    if args.cmd == "backfill":
        return cmd_backfill()
    if args.cmd == "summary":
        return cmd_summary()
    if args.cmd == "report":
        horizons = [int(x.strip()) for x in args.horizons.split(",") if x.strip().isdigit()]
        return cmd_report(horizons or [5, 10, 20], show_detail=args.detail)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
