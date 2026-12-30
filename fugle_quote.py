#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
富果 Fugle MarketData API v1.0 共用免費即時報價模組（100% Python 標準庫）
- 免費基本用戶方案：REST 即時行情 60 次/分鐘，免綁卡、免券商憑證
- 金鑰來源：優先讀取專案根目錄 .fugle_key（已納入 .gitignore），其次讀環境變數 FUGLE_API_KEY
- 未設定金鑰或遇 401/403/429/網路異常時靜默回傳空結果，交由呼叫端自動降級至 TWSE MIS / Yahoo
"""

import json
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

TZ_TW = timezone(timedelta(hours=8))
FUGLE_QUOTE_ENDPOINT = "https://api.fugle.tw/marketdata/v1.0/stock/intraday/quote/{symbol}"
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def _safe_float(val, default=None):
    try:
        if val is None or val == "" or val == "-":
            return default
        return float(str(val).replace(",", "").strip())
    except Exception:
        return default


def _build_ssl_context():
    ctx = ssl.create_default_context()
    if hasattr(ssl, "VERIFY_X509_STRICT"):
        ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return ctx


SSL_CONTEXT = _build_ssl_context()


def get_fugle_api_key(script_dir=None):
    """讀取本機 .fugle_key（忽略空白與 # 註解）或環境變數 FUGLE_API_KEY"""
    base_dir = script_dir or SCRIPT_DIR
    key_path = os.path.join(base_dir, ".fugle_key")
    if os.path.exists(key_path):
        try:
            with open(key_path, "r", encoding="utf-8") as f:
                for line in f:
                    s = line.strip()
                    if s and not s.startswith("#"):
                        return s
        except Exception:
            pass
    return str(os.environ.get("FUGLE_API_KEY") or "").strip()


def _format_fugle_timestamp(raw_ts, date_str=""):
    """將 Fugle 微秒/毫秒/秒級時間戳轉為台北時間 (date_iso, time_hms, quote_time)"""
    ts_val = _safe_float(raw_ts)
    if ts_val and ts_val > 0:
        if ts_val > 1e14:
            sec = ts_val / 1e6
        elif ts_val > 1e11:
            sec = ts_val / 1e3
        else:
            sec = ts_val
        try:
            dt = datetime.fromtimestamp(sec, TZ_TW)
            return (
                dt.strftime("%Y-%m-%d"),
                dt.strftime("%H:%M:%S"),
                dt.strftime("%m/%d %H:%M:%S"),
            )
        except Exception:
            pass
    d = str(date_str or "").strip()
    return d, "", (d[5:].replace("-", "/") if len(d) >= 10 else d)


def _extract_top_book_price(book_list):
    if not isinstance(book_list, list):
        return None
    for entry in book_list:
        if isinstance(entry, dict):
            p = _safe_float(entry.get("price"))
            if p and p > 0:
                return round(p, 2)
    return None


def parse_fugle_quote_payload(data, symbol_hint=""):
    """解析 Fugle v1.0 /stock/intraday/quote/{symbol} 回傳 JSON 為專案統一報價結構"""
    if not isinstance(data, dict):
        return None
    code = str(data.get("symbol") or symbol_hint or "").strip().upper()
    if not code:
        return None

    name = str(data.get("name") or code).strip()
    prev = _safe_float(data.get("referencePrice"))
    if prev is None or prev <= 0:
        prev = _safe_float(data.get("previousClose"))

    best_bid = _extract_top_book_price(data.get("bids"))
    best_ask = _extract_top_book_price(data.get("asks"))

    # 價格優先序：lastPrice -> closePrice -> 最佳買賣五檔 -> referencePrice/previousClose
    used_book = False
    price = _safe_float(data.get("lastPrice"))
    if price is None or price <= 0:
        price = _safe_float(data.get("closePrice"))
    if price is None or price <= 0:
        if best_bid and best_ask:
            price = best_bid
            used_book = True
        elif best_bid:
            price = best_bid
            used_book = True
        elif best_ask:
            price = best_ask
            used_book = True
        elif prev and prev > 0:
            price = prev

    if price is None or price <= 0:
        return None

    open_p = _safe_float(data.get("openPrice"))
    high_p = _safe_float(data.get("highPrice"))
    low_p = _safe_float(data.get("lowPrice"))
    if high_p is None or high_p <= 0:
        high_p = price
    if low_p is None or low_p <= 0:
        low_p = price

    diff = _safe_float(data.get("change"))
    if diff is None:
        diff = (price - prev) if (prev and prev > 0) else 0.0
    chg_pct = _safe_float(data.get("changePercent"))
    if chg_pct is None:
        chg_pct = (diff / prev * 100.0) if (prev and prev > 0) else 0.0

    total_obj = data.get("total") if isinstance(data.get("total"), dict) else {}
    vol_lots = _safe_float(total_obj.get("tradeVolume"), 0.0) or 0.0
    trade_val = _safe_float(total_obj.get("tradeValue"))
    tx_cnt = _safe_float(total_obj.get("transaction"))
    bid_vol = _safe_float(total_obj.get("bidVolume"))
    ask_vol = _safe_float(total_obj.get("askVolume"))
    bid_ord = _safe_float(total_obj.get("bidOrders"))
    ask_ord = _safe_float(total_obj.get("askOrders"))

    is_trial = bool(data.get("isTrial"))
    raw_ts = data.get("lastUpdated") or data.get("closeTime") or data.get("lastTime")
    d_iso, t_hms, q_time = _format_fugle_timestamp(raw_ts, data.get("date") or "")

    if is_trial:
        src_label = "Fugle 富果試撮"
    elif used_book:
        src_label = "Fugle 富果五檔即時"
    else:
        src_label = "Fugle 富果即時"

    return {
        "code": code,
        "name": name,
        "price": round(price, 2),
        "prevClose": round(prev, 2) if (prev and prev > 0) else None,
        "open": round(open_p, 2) if (open_p and open_p > 0) else None,
        "high": round(high_p, 2) if (high_p and high_p > 0) else None,
        "low": round(low_p, 2) if (low_p and low_p > 0) else None,
        "diff": round(diff, 2),
        "chgPct": round(chg_pct, 2),
        "volLots": int(round(vol_lots)),
        "tradeValue": round(trade_val, 2) if (trade_val is not None and trade_val > 0) else None,
        "tradeBillion": round(trade_val / 1e8, 2) if (trade_val is not None and trade_val > 0) else None,
        "transaction": int(round(tx_cnt)) if (tx_cnt is not None and tx_cnt >= 0) else None,
        "bidVolume": int(round(bid_vol)) if (bid_vol is not None and bid_vol >= 0) else None,
        "askVolume": int(round(ask_vol)) if (ask_vol is not None and ask_vol >= 0) else None,
        "bidOrders": int(round(bid_ord)) if (bid_ord is not None and bid_ord >= 0) else None,
        "askOrders": int(round(ask_ord)) if (ask_ord is not None and ask_ord >= 0) else None,
        "bestBid": best_bid,
        "bestAsk": best_ask,
        "date": d_iso,
        "time": t_hms,
        "quoteTime": q_time,
        "isTrial": is_trial,
        "source": src_label,
    }


def fetch_fugle_quote(symbol, api_key=None, timeout=8):
    """查詢單一標的 Fugle 即時報價（支援個股、ETF 與大盤指數 IX0001）
    回傳：(quote_dict_or_None, status_code_int)
    """
    key = (api_key if api_key is not None else get_fugle_api_key()).strip()
    sym = str(symbol or "").strip().upper()
    if not key or not sym:
        return None, 0

    url = FUGLE_QUOTE_ENDPOINT.format(symbol=urllib.parse.quote(sym))
    req = urllib.request.Request(
        url,
        headers={
            "X-API-KEY": key,
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (Meridian-TW-Stock)",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=SSL_CONTEXT) as resp:
            status = getattr(resp, "status", 200)
            if status != 200:
                return None, status
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
            return parse_fugle_quote_payload(payload, symbol_hint=sym), 200
    except urllib.error.HTTPError as e:
        return None, int(getattr(e, "code", 0) or 0)
    except Exception:
        return None, -1


def fetch_fugle_quotes_batch(symbols, api_key=None, timeout=8, min_interval_sec=0.05):
    """批次查詢多檔 Fugle 即時報價（遇 401/403/429 立即中止讓呼叫端無縫降級）"""
    key = (api_key if api_key is not None else get_fugle_api_key()).strip()
    if not key or not symbols:
        return {}

    uniq = list(dict.fromkeys(str(s).strip().upper() for s in symbols if s))
    results = {}
    for idx, sym in enumerate(uniq):
        if idx > 0 and min_interval_sec > 0:
            time.sleep(min_interval_sec)
        q, status = fetch_fugle_quote(sym, api_key=key, timeout=timeout)
        if q:
            results[sym] = q
        elif status in (401, 403, 429):
            # 金鑰失效或觸及每分鐘 60 次上限，立刻中止避免浪費時間，交給下一層備援
            break
    return results
