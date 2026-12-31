#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
台股 20 萬實測「盤中投資助理」工具（100% Python 標準庫、0 付費 API）
提供四大核心功能：
1. 今日帶我走：python trade_assistant.py guide（自動抓雲端最新選股＋財經快訊＋批量即時報價＋20 萬水位）
2. 下單前檢查哨：python trade_assistant.py check <代號> <預算金額> [--strategy AUTO|穩健|強勢|ETF]
3. 20 萬實測記帳：python trade_assistant.py init / buy / sell
4. 盤中摘要與週五實測週報：python trade_assistant.py summary / weekly
"""

import argparse
import json
import math
import os
import ssl
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

try:
    from fugle_quote import fetch_fugle_quotes_batch as _fetch_fugle_quotes_batch
except Exception:
    _fetch_fugle_quotes_batch = None

TZ_TW = timezone(timedelta(hours=8))
TOP100_URL = "https://qw181112.github.io/tw-stock/top100.json"
GLOBAL_BRIEF_URL = "https://qw181112.github.io/tw-stock/global_brief.json"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "application/json, */*",
}
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
JOURNAL_PATH = os.path.join(SCRIPT_DIR, "trade_journal.json")
TOP100_PATH = os.path.join(SCRIPT_DIR, "top100.json")
GLOBAL_BRIEF_PATH = os.path.join(SCRIPT_DIR, "global_brief.json")


def safe_float(val, default=None):
    try:
        if val is None or val == "" or val == "-":
            return default
        return float(str(val).replace(",", "").strip())
    except Exception:
        return default


def _build_ssl_context():
    """建立相容台灣證交所憑證（Python 3.13 / OpenSSL 3.4 VERIFY_X509_STRICT）的標準 SSL Context"""
    ctx = ssl.create_default_context()
    if hasattr(ssl, "VERIFY_X509_STRICT"):
        ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return ctx


SSL_CONTEXT = _build_ssl_context()


def http_get_json(url, timeout=10, extra_headers=None):
    hdrs = dict(HEADERS)
    if extra_headers:
        hdrs.update(extra_headers)
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CONTEXT) as resp:
        if getattr(resp, "status", 200) != 200:
            return None
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def load_json_cloud_or_local(cloud_url, local_path, required_key):
    """優先從 GitHub Pages 抓最新雲端 JSON（若比本機新），離線或失敗自動退回本機快取"""
    local_data = None
    if os.path.exists(local_path):
        try:
            with open(local_path, "r", encoding="utf-8") as f:
                local_data = json.load(f)
        except Exception:
            local_data = None
    try:
        ts = int(datetime.now().timestamp())
        cloud_data = http_get_json(f"{cloud_url}?t={ts}", timeout=12)
        if isinstance(cloud_data, dict) and cloud_data.get(required_key) is not None:
            cloud_ts = str(cloud_data.get("updatedAt") or "")
            local_ts = str((local_data or {}).get("updatedAt") or "")
            if not local_data or cloud_ts >= local_ts:
                return cloud_data, "雲端最新"
    except Exception:
        pass
    return (local_data or {}), "本機快取"


def load_top100():
    data, src = load_json_cloud_or_local(TOP100_URL, TOP100_PATH, "items")
    by_code = {str(it.get("code", "")).upper(): it for it in (data.get("items") or []) if it.get("code")}
    return data, by_code, (data.get("macro") or {}), src


def load_global_brief():
    data, src = load_json_cloud_or_local(GLOBAL_BRIEF_URL, GLOBAL_BRIEF_PATH, "globalQuotes")
    return data, src


def load_journal():
    if not os.path.exists(JOURNAL_PATH):
        return None
    try:
        with open(JOURNAL_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def get_sync_url():
    p = os.path.join(SCRIPT_DIR, ".sync_url")
    if not os.path.exists(p):
        return ""
    try:
        with open(p, "r", encoding="utf-8") as f:
            u = f.read().strip()
        return u if u.startswith("http") else ""
    except Exception:
        return ""


def _append_query(url, key, val):
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}{urllib.parse.quote(str(key))}={urllib.parse.quote(str(val))}"


def backup_journal_to_cloud(journal, quiet=True):
    """安全備份 20 萬實測帳本至 Google Sheets 獨立 TradeJournal 分頁（先 ping 確認支援，絕不覆蓋 SyncData）"""
    url = get_sync_url()
    if not url:
        if not quiet:
            print("⚠️ 尚未設定本機 .sync_url（請將 GAS Web App 網址存入專案根目錄 .sync_url）。")
        return False
    try:
        ping = http_get_json(_append_query(url, "target", "journal_ping"), timeout=10)
        if not isinstance(ping, dict) or not ping.get("supportsJournal"):
            msg = "⚠️ 雲端 GAS 尚未部署含 TradeJournal 分頁的新版本，已略過雲端備份（避免影響 SyncData）。請至 GAS 編輯器按「部署 → 管理部署作業 → 編輯 → 新版本 → 部署」。"
            print(msg)
            return False
        body = json.dumps(journal, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            _append_query(url, "target", "journal"),
            data=body,
            headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": "Mozilla/5.0"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15, context=SSL_CONTEXT) as resp:
            res = json.loads(resp.read().decode("utf-8"))
        if isinstance(res, dict) and res.get("ok") and res.get("sheet") == "TradeJournal":
            if not quiet:
                print("✅ 已成功將 20 萬實測帳本備份至 Google Sheets（TradeJournal 分頁）。")
            else:
                print("☁️ 已自動同步備份帳本至雲端 Google Sheets（TradeJournal 分頁）。")
            return True
        if not quiet:
            print(f"⚠️ 雲端備份回傳異常：{res}")
        return False
    except Exception as e:
        if not quiet:
            print(f"⚠️ 雲端備份失敗（不影響本機帳本）：{e}")
        return False


def cmd_backup(args):
    journal = load_journal()
    if not journal:
        print("❌ 本機尚未建立 trade_journal.json，無法備份。")
        return
    backup_journal_to_cloud(journal, quiet=False)


def cmd_restore(args):
    url = get_sync_url()
    if not url:
        print("❌ 尚未設定本機 .sync_url（請先將 Google Apps Script Web App 網址存入專案根目錄 .sync_url）。")
        return
    if os.path.exists(JOURNAL_PATH) and not args.force:
        print("⚠️ 本機已存在 trade_journal.json。為避免誤蓋現有紀錄，若確定要從雲端還原，請加 --force：")
        print("   python trade_assistant.py restore --force")
        return
    try:
        ping = http_get_json(_append_query(url, "target", "journal_ping"), timeout=10)
        if not isinstance(ping, dict) or not ping.get("supportsJournal"):
            print("❌ 雲端 GAS 尚未部署支援 TradeJournal 分頁的新版本，無法還原。")
            return
        data = http_get_json(_append_query(url, "target", "journal"), timeout=15)
        if not isinstance(data, dict) or "initialCapital" not in data:
            print("❌ 雲端 TradeJournal 分頁尚無有效的帳本備份資料。")
            return
        if os.path.exists(JOURNAL_PATH):
            bak_path = os.path.join(SCRIPT_DIR, "trade_journal.before_restore.json")
            with open(JOURNAL_PATH, "r", encoding="utf-8") as src, open(bak_path, "w", encoding="utf-8") as dst:
                dst.write(src.read())
            print(f"📦 已先將原本機帳本另存為 {os.path.basename(bak_path)}")
        save_journal(data, auto_backup=False)
        tx_cnt = len(data.get("trades") or [])
        pos_cnt = len(data.get("positions") or {})
        print(f"✅ 還原成功！已從 Google Sheets（TradeJournal）救回帳本（持股 {pos_cnt} 檔、歷史成交 {tx_cnt} 筆）。")
    except Exception as e:
        print(f"❌ 從雲端還原失敗：{e}")


def save_journal(journal, auto_backup=True):
    with open(JOURNAL_PATH, "w", encoding="utf-8") as f:
        json.dump(journal, f, ensure_ascii=False, indent=2)
    if auto_backup:
        backup_journal_to_cloud(journal, quiet=True)


def calc_fee(amount, fee_discount=0.6, min_fee=1):
    raw = int(amount * 0.001425 * fee_discount)
    return max(int(min_fee), raw)


def calc_tax(amount, code):
    rate = 0.001 if str(code).startswith("00") else 0.003
    return int(amount * rate)


def get_circuit_breaker_status(total_equity, initial_capital):
    """20 萬本金保護熔斷機制：-5% 黃燈降速、-10% 紅燈熔斷暫停開新倉"""
    if not initial_capital or initial_capital <= 0:
        return "OK", "✅ 正常運作"
    warn_line = initial_capital * 0.95
    halt_line = initial_capital * 0.90
    if total_equity <= halt_line:
        return (
            "HALT",
            f"🚨【紅燈熔斷已啟動】總資產 {total_equity:,.0f} 元已觸及 -10% 本金保護底線（≤ {halt_line:,.0f} 元），強制暫停開新倉，死守本金！",
        )
    if total_equity <= warn_line:
        return (
            "WARN",
            f"⚠️【黃燈降速中】總資產 {total_equity:,.0f} 元回撤達 -5%（≤ {warn_line:,.0f} 元），暫停新開強勢突破單，其餘試單預算建議減半。",
        )
    return (
        "OK",
        f"✅ 正常運作（警戒線 {warn_line:,.0f} 元 [-5%] ／ 熔斷線 {halt_line:,.0f} 元 [-10%]）",
    )


def rebuild_journal_from_trades(journal):
    """由初始資金重播所有 trades，確保 undo 回溯後帳目與均價 100% 精準"""
    cash = float(journal.get("initialCapital", 200000.0))
    positions = {}
    for tr in journal.get("trades") or []:
        act = tr.get("action")
        code = str(tr.get("code") or "").upper()
        if act == "BUY":
            sh = int(tr.get("shares") or 0)
            px = float(tr.get("price") or 0.0)
            fee = float(tr.get("fee") or 0.0)
            gross = sh * px
            cash -= (gross + fee)
            pos = positions.get(code)
            if pos:
                old_sh = pos["shares"]
                new_sh = old_sh + sh
                pos["avgCost"] = round((old_sh * pos["avgCost"] + gross) / new_sh, 2)
                pos["shares"] = new_sh
                pos["maxShares"] = max(int(pos.get("maxShares") or old_sh), new_sh)
                pos["totalFee"] = round(pos.get("totalFee", 0.0) + fee, 2)
                if tr.get("stopLoss") is not None:
                    pos["stopLoss"] = tr.get("stopLoss")
                if tr.get("targetSell") is not None:
                    pos["targetSell"] = tr.get("targetSell")
            else:
                positions[code] = {
                    "code": code,
                    "name": tr.get("name") or code,
                    "strategy": tr.get("strategy") or "穩健",
                    "shares": sh,
                    "maxShares": sh,
                    "soldShares": 0,
                    "avgCost": round(px, 2),
                    "totalFee": fee,
                    "stopLoss": tr.get("stopLoss"),
                    "targetSell": tr.get("targetSell"),
                    "entryDate": str(tr.get("time") or "")[:10],
                }
        elif act == "SELL":
            sh = int(tr.get("shares") or 0)
            px = float(tr.get("price") or 0.0)
            fee = float(tr.get("fee") or 0.0)
            tax = float(tr.get("tax") or 0.0)
            cash += (sh * px - fee - tax)
            pos = positions.get(code)
            if pos:
                ratio = min(1.0, sh / max(1, pos["shares"]))
                pos["shares"] -= sh
                pos["totalFee"] = round(max(0.0, pos.get("totalFee", 0.0) * (1.0 - ratio)), 2)
                if pos["shares"] <= 0:
                    del positions[code]
                else:
                    sold_total = int(pos.get("soldShares") or 0) + sh
                    pos["soldShares"] = sold_total
                    peak_sh = max(int(pos.get("maxShares") or (pos["shares"] + sold_total)), pos["shares"] + sold_total)
                    pos["maxShares"] = peak_sh
                    if peak_sh > 0 and (sold_total / peak_sh) >= 0.35:
                        pos["halfSold"] = True
        elif act == "DIVIDEND":
            cash += float(tr.get("amount") or 0.0)
    journal["cashBalance"] = round(cash, 2)
    journal["positions"] = positions
    return journal


def get_market_session_info(now_tw):
    """判讀目前台北時間所處的台股交易時段，提醒試撮或開盤高波動風險"""
    if now_tw.weekday() >= 5:
        return "休市（週末）", "目前為週末休市，價格為最近交易日收盤參考價。"
    hm = now_tw.hour * 100 + now_tw.minute
    if 830 <= hm < 900:
        return "盤前試撮（08:30–09:00）", "⚠️ 目前為盤前集合競價試撮，價格易受假單干擾，切勿依試撮價追單。"
    if 900 <= hm < 915:
        return "開盤高波動區（09:00–09:15）", "⚠️ 開盤前 15 分鐘隔日沖與假突破最多，建議先觀察不市價追高。"
    if 915 <= hm < 1325:
        return "盤中即時交易（09:15–13:25）", "盤中零股每 5 秒撮合一次，下單請對照券商 App「盤中零股五檔」掛限價單，勿市價追高。"
    if 1325 <= hm <= 1330:
        return "尾盤試撮（13:25–13:30）", "⚠️ 最後 5 分鐘集合競價試撮，僅供收盤參考。"
    return "盤後時段", "目前非盤中交易時段，報價為最近收盤價（若遇個股除權息日請以券商除息參考價為準）。"


def get_thermometer_info(top100_data, macro):
    breadth = (top100_data or {}).get("breadth") or {}
    total = breadth.get("total") or 0
    above = breadth.get("aboveMa20Count") or 0
    ratio = (above / total) if total > 0 else None
    usd_twd = safe_float((macro or {}).get("usdTwd"), 0.0) or 0.0
    tx_spread = safe_float((macro or {}).get("txSpread"), 0.0) or 0.0
    tx_synced = bool((macro or {}).get("txDayDate") and (macro or {}).get("txDayDate") == (macro or {}).get("latestMarketDate"))

    r = ratio if ratio is not None else 0.5
    if r < 0.20:
        low, high, regime = 15, 30, "偏空防守"
    elif r < 0.40:
        low, high, regime = 35, 50, "弱勢整理"
    elif r < 0.60:
        low, high, regime = 55, 70, "中性震盪"
    else:
        low, high, regime = 70, 85, "偏多順勢"
    if usd_twd >= 32.9:
        low = max(10, low - 10)
        high = max(20, high - 10)
    elif tx_synced and tx_spread > 30:
        low = min(75, low + 5)
        high = min(85, high + 5)
    return f"{low}%–{high}%（{regime}）", high / 100.0, ratio


def fetch_yahoo_quote(code, market_hint=None):
    c = str(code).strip().upper()
    suffixes = [".TWO", ".TW"] if market_hint == "TPEX" else [".TW", ".TWO"]
    for suf in suffixes:
        try:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(c + suf)}?interval=1d&range=5d"
            j = http_get_json(url, timeout=8)
            res0 = ((j or {}).get("chart") or {}).get("result") or []
            if not res0:
                continue
            r0 = res0[0]
            meta = r0.get("meta") or {}
            q0 = (((r0.get("indicators") or {}).get("quote") or [{}])[0])
            closes = [safe_float(x) for x in (q0.get("close") or []) if safe_float(x) is not None]
            highs = [safe_float(x) for x in (q0.get("high") or []) if safe_float(x) is not None]
            lows = [safe_float(x) for x in (q0.get("low") or []) if safe_float(x) is not None]
            opens = [safe_float(x) for x in (q0.get("open") or []) if safe_float(x) is not None]
            price = safe_float(meta.get("regularMarketPrice")) or (closes[-1] if closes else None)
            if not price or price <= 0:
                continue
            if len(closes) >= 2:
                prev = closes[-2] if abs(closes[-1] - price) < 0.02 else closes[-1]
            else:
                prev = safe_float(meta.get("previousClose") or meta.get("chartPreviousClose"))
            diff = (price - prev) if prev else 0.0
            chg_pct = (diff / prev * 100.0) if (prev and prev > 0) else 0.0
            mkt_ts = meta.get("regularMarketTime")
            q_time = datetime.fromtimestamp(mkt_ts, TZ_TW).strftime("%m/%d %H:%M") if mkt_ts else ""
            return {
                "code": c,
                "name": str(meta.get("shortName") or c),
                "price": round(price, 2),
                "prevClose": round(prev, 2) if prev else None,
                "open": round(opens[-1], 2) if opens else None,
                "high": round(highs[-1], 2) if highs else None,
                "low": round(lows[-1], 2) if lows else None,
                "diff": round(diff, 2),
                "chgPct": round(chg_pct, 2),
                "quoteTime": q_time,
                "isTrial": False,
                "source": f"Yahoo 備援({suf}, 可能延遲5–15分)",
            }
        except Exception:
            continue
    return None


def _is_trial_session_now(now_tw=None):
    t = now_tw or datetime.now(TZ_TW)
    if t.weekday() >= 5:
        return False
    hm = t.hour * 100 + t.minute
    return (830 <= hm < 900) or (1325 <= hm <= 1330)


def fetch_live_quotes_batch(codes, market_map=None):
    """三層即時報價引擎：① 富果 Fugle 免費即時 API（有設 .fugle_key 優先）→ ② TWSE/TPEx MIS → ③ Yahoo Finance 備援"""
    market_map = market_map or {}
    uniq_codes = list(dict.fromkeys(str(c).strip().upper() for c in codes if c))
    results = {}
    if not uniq_codes:
        return results

    # 第一順位：富果 Fugle MarketData 免費即時行情（60 次/分，真即時＋五檔）
    if _fetch_fugle_quotes_batch is not None:
        try:
            fugle_res = _fetch_fugle_quotes_batch(uniq_codes)
            if isinstance(fugle_res, dict):
                results.update(fugle_res)
        except Exception:
            pass

    remaining_for_mis = [c for c in uniq_codes if c not in results]
    if not remaining_for_mis:
        return results

    mis_headers = {
        "Referer": "https://mis.twse.com.tw/stock/fibest.jsp",
        "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7",
    }
    in_trial_window = _is_trial_session_now()

    def _query_mis_chunk(chunk_codes):
        ch_list = []
        for c in chunk_codes:
            mkt = market_map.get(c)
            if mkt == "TPEX":
                ch_list.append(f"otc_{c}.tw")
            elif mkt == "TWSE":
                ch_list.append(f"tse_{c}.tw")
            else:
                ch_list.append(f"tse_{c}.tw")
                ch_list.append(f"otc_{c}.tw")
        ts_ms = int(time.time() * 1000)
        url = f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch={urllib.parse.quote('|'.join(ch_list))}&json=1&delay=0&_={ts_ms}"
        j = http_get_json(url, timeout=9, extra_headers=mis_headers)
        for row in (j or {}).get("msgArray") or []:
            c = str(row.get("c", "")).strip().upper()
            if not c or c in results:
                continue
            raw_z = str(row.get("z") or "").strip()
            z_price = safe_float(raw_z) if raw_z not in ("", "-", "--") else None
            if z_price is not None and z_price <= 0:
                z_price = None
            prev = safe_float(row.get("y"))
            o = safe_float(row.get("o"))
            h = safe_float(row.get("h"))
            l = safe_float(row.get("l"))
            bids = [v for v in (safe_float(x) for x in str(row.get("b", "")).split("_")) if v and v > 0]
            asks = [v for v in (safe_float(x) for x in str(row.get("a", "")).split("_")) if v and v > 0]
            best_bid = round(bids[0], 2) if bids else None
            best_ask = round(asks[0], 2) if asks else None
            is_trial = False
            used_book = False
            price = z_price
            if price is None:
                if bids and asks:
                    price = bids[0]
                    used_book = True
                elif bids:
                    price = bids[0]
                    used_book = True
                elif asks:
                    price = asks[0]
                    used_book = True
                else:
                    price = prev
                if used_book and in_trial_window:
                    is_trial = True
            if price and price > 0:
                diff = (price - prev) if prev else 0.0
                chg_pct = (diff / prev * 100.0) if (prev and prev > 0) else 0.0
                d_str = str(row.get("d") or "")
                t_str = str(row.get("t") or "")
                q_time = f"{d_str[4:6]}/{d_str[6:8]} {t_str}" if len(d_str) == 8 and t_str else t_str
                if is_trial:
                    src_label = "TWSE MIS 試撮"
                elif used_book:
                    src_label = "TWSE MIS 五檔即時"
                else:
                    src_label = "TWSE MIS 即時"
                results[c] = {
                    "code": c,
                    "name": str(row.get("n") or c).strip(),
                    "price": round(price, 2),
                    "prevClose": round(prev, 2) if prev else None,
                    "open": round(o, 2) if o else None,
                    "high": round(h, 2) if h else None,
                    "low": round(l, 2) if l else None,
                    "diff": round(diff, 2),
                    "chgPct": round(chg_pct, 2),
                    "bestBid": best_bid,
                    "bestAsk": best_ask,
                    "quoteTime": q_time,
                    "isTrial": is_trial,
                    "source": src_label,
                }

    # 每批最多 15 檔，批次間加短暫間隔防限流；若有缺漏間隔 0.45 秒重試一次
    batch_size = 15
    for idx_start in range(0, len(remaining_for_mis), batch_size):
        chunk = remaining_for_mis[idx_start:idx_start + batch_size]
        if idx_start > 0:
            time.sleep(0.35)
        try:
            _query_mis_chunk(chunk)
        except Exception:
            pass
        missing_in_chunk = [c for c in chunk if c not in results]
        if missing_in_chunk:
            time.sleep(0.45)
            try:
                _query_mis_chunk(missing_in_chunk)
            except Exception:
                pass

    # Fallback: Yahoo Finance for missing codes
    for c in uniq_codes:
        if c not in results:
            yq = fetch_yahoo_quote(c, market_map.get(c))
            if yq:
                results[c] = yq
    return results


def calc_bid_ask_spread(best_bid, best_ask):
    """計算整股即時五檔買一／賣一價差百分比 (賣一 - 買一) / 買一 * 100；缺值回傳 None"""
    b = safe_float(best_bid)
    a = safe_float(best_ask)
    if not b or not a or b <= 0 or a < b:
        return None
    return round(((a - b) / b) * 100.0, 2)


def fetch_live_quote(code, market_hint=None):
    c = str(code).strip().upper()
    res = fetch_live_quotes_batch([c], {c: market_hint} if market_hint else None)
    return res.get(c)


def cmd_init(args):
    if os.path.exists(JOURNAL_PATH) and not args.force:
        print(f"已存在實測帳本：{JOURNAL_PATH}（若要重設請加 --force）")
        return
    _, by_code, _, _ = load_top100()
    now_tw = datetime.now(TZ_TW).strftime("%Y-%m-%d")
    bm_price = None
    if "0050" in by_code:
        bm_price = safe_float(by_code["0050"].get("price"))
    if not bm_price:
        q = fetch_live_quote("0050", "TWSE")
        bm_price = q["price"] if q else None
    journal = {
        "initialCapital": round(args.capital, 2),
        "cashBalance": round(args.capital, 2),
        "feeDiscount": args.fee_discount,
        "minFee": args.min_fee,
        "startDate": now_tw,
        "benchmarkCode": "0050",
        "benchmarkStartPrice": bm_price,
        "positions": {},
        "trades": [],
    }
    save_journal(journal)
    print(f"✅ 已建立 20 萬實測帳本：{JOURNAL_PATH}")
    print(f"- 初始資金：{journal['initialCapital']:,.0f} 元｜手續費折數：{args.fee_discount} 折（低消 {args.min_fee} 元）")
    print(f"- 起始日：{now_tw}｜同期大盤對照 0050 基準價：{bm_price or '待補'} 元")


def cmd_guide(args):
    """今日帶我走：自動整合雲端最新選股名單、國際財經快訊、20 萬帳本與批量即時報價"""
    now_tw = datetime.now(TZ_TW)
    sess_name, sess_tip = get_market_session_info(now_tw)
    top100_data, by_code, macro, top_src = load_top100()
    gb_data, gb_src = load_global_brief()
    journal = load_journal()
    items = top100_data.get("items") or []

    # 選出三大族群最乾淨的候選股
    etf_top = sorted(
        [x for x in items if x.get("etfMode") and "⚠️" not in str(x.get("volSignal") or "")],
        key=lambda x: -float(x.get("score") or 0),
    )[:3]
    steady_top = sorted(
        [x for x in items if not x.get("etfMode") and "⚠️" not in str(x.get("volSignal") or "")],
        key=lambda x: (-float(x.get("score") or 0), -float(x.get("chipNet5") or 0)),
    )[:4]
    breakout_top = sorted(
        [x for x in items if x.get("isBreakout") and "⚠️" not in str(x.get("breakoutReasons") or "")],
        key=lambda x: (1 if x.get("breakoutTier") == "CANDIDATE" else 0, -float(x.get("momentumScore") or 0)),
    )[:4]

    heavyweight_defs = [("2330", "台積電"), ("2454", "聯發科")]
    positions = (journal or {}).get("positions") or {}
    all_codes = [c for c, _ in heavyweight_defs] + list(positions.keys()) + [x["code"] for x in (etf_top + steady_top + breakout_top)]
    mkt_map = {c: (by_code.get(c) or {}).get("market") or ("TWSE" if c in ("2330", "2454") else None) for c in all_codes}
    quotes = fetch_live_quotes_batch(all_codes, mkt_map)

    thermo_label, thermo_max, ma20_ratio = get_thermometer_info(top100_data, macro)
    breadth = top100_data.get("breadth") or {}

    print(f"# 🧭 今日盤中帶我走總覽（{now_tw.strftime('%Y-%m-%d %H:%M')} 台北時間）\n")
    print(f"- **目前時段**：{sess_name}")
    print(f"- **報價與操作提醒**：{sess_tip}")
    print(f"- **資料同步狀態**：選股名單 {top100_data.get('updatedAt') or '--'}（{top_src}）｜國際快訊 {gb_data.get('updatedAt') or '--'}（{gb_src}）\n")

    print("## 1. 大盤溫度計與國際風向")
    pct20 = f"{ma20_ratio * 100:.1f}%" if ma20_ratio is not None else "--"
    print(f"- **大盤溫度計建議持股比例**：**{thermo_label}**（Top 120 站上 20MA：{breadth.get('aboveMa20Count', '--')}/{breadth.get('total', '--')} 檔 / {pct20}｜USD/TWD：{macro.get('usdTwd', '--')}）")
    mvol = macro.get("marketVol") or {}
    if mvol.get("highVolatility"):
        print(f"- **⚠️ 高波動震盪警戒**：大盤近 5 日平均振幅 **{mvol.get('avgRange5Pct', 0):.2f}%**（最新 {mvol.get('lastRangePct', 0):.2f}% · 大波動 {mvol.get('bigSwingDays5', 0)}/5 日）→ 雙巴洗盤風險高，建議 11:10 優先觀望、**13:05 尾盤確認止穩**後再出手。")
    top_subs = top100_data.get("topSubSectors") or []
    if top_subs:
        sub_str = " ｜ ".join(
            f"**{s.get('name')}** {float(s.get('avgChgPct') or 0):+.2f}%"
            + (f"（領漲 {s.get('leaderCode')} {s.get('leaderName', '')}）" if s.get("leaderCode") else "")
            for s in top_subs
        )
        print(f"- **🧭 今日強勢次族群風向**：{sub_str}")
    g_map = {q.get("sym"): q for q in (gb_data.get("globalQuotes") or [])}
    g_parts = []
    for sym, label in [("^SOX", "費半"), ("TSM", "台積電ADR"), ("NVDA", "輝達"), ("NQ=F", "那指期"), ("^TNX", "美10年債")]:
        if sym in g_map:
            q = g_map[sym]
            g_parts.append(f"{label} {float(q.get('chgPct') or 0):+.2f}%")
    if g_parts:
        print(f"- **美股關鍵風向**：{' ｜ '.join(g_parts)}")
    red_news = [n for n in (gb_data.get("news") or []) if n.get("isRed")][:3]
    if red_news:
        print("- **最新紅燈財經快訊**：")
        for n in red_news:
            print(f"  - 🔴 [{n.get('source', '')}] {n.get('title', '')}")

    print("\n## 2. 你的 20 萬實測帳戶水位")
    if journal:
        init_cap = journal.get("initialCapital", 200000.0)
        cash_bal = journal.get("cashBalance", init_cap)
        mv_total = 0.0
        pos_alerts = []
        for c, pos in positions.items():
            it_pos = by_code.get(c) or {}
            q = quotes.get(c)
            curr = (q["price"] if q else None) or safe_float(it_pos.get("price")) or pos["avgCost"]
            mv_total += pos["shares"] * curr
            ev_lvl, ev_status, ev_hint = evaluate_position_health(c, pos, it_pos, curr)
            if ev_lvl in ("ALERT", "ACTION"):
                pos_alerts.append(f"{ev_status}｜{c} {pos.get('name', c)}（現價 {curr} / 均價 {pos['avgCost']}）：{ev_hint}")
        eq = cash_bal + mv_total
        hr = (mv_total / eq * 100.0) if eq > 0 else 0.0
        target_invest_max = eq * thermo_max
        room = max(0.0, target_invest_max - mv_total)
        cb_lvl, cb_msg = get_circuit_breaker_status(eq, init_cap)
        print(f"- **總資產**：{eq:,.0f} 元｜**目前持股比例**：**{hr:.1f}%**（持股 {mv_total:,.0f} 元／可動用資金 {cash_bal:,.0f} 元）")
        print(f"- **本金保護狀態**：{cb_msg}")
        if cb_lvl != "HALT":
            print(f"- **依溫度計尚可投入空間**：約 **{min(cash_bal, room):,.0f} 元**（單檔上限建議 40,000–50,000 元）")
        for al in pos_alerts:
            print(f"- {al}")
    else:
        print("- 尚未建立帳本（預設基準 200,000 元）。")

    def get_px_info(it):
        c = it["code"]
        q = quotes.get(c)
        if q:
            return q["price"], q["chgPct"], q.get("high"), q.get("low"), f"{q['source']}{' ' + q['quoteTime'] if q.get('quoteTime') else ''}"
        return safe_float(it.get("price"), 0.0), safe_float(it.get("chgPct"), 0.0) or 0.0, None, None, "top100 盤後價"

    def format_extra_note(it, curr_px=None, is_momentum=False):
        """v4.8/v4.9.1 選項 B 純客觀事實附註（絕不影響既有排序、分數與紅綠燈判定）"""
        parts = []
        ma10 = safe_float(it.get("ma10"))
        if curr_px and curr_px > 0 and ma10 and ma10 > 0:
            bias10 = ((curr_px - ma10) / ma10) * 100.0
            overheat_th = 15.0 if is_momentum else 8.0
            oh_txt = " ⚠️短線過熱，留意分批停利" if bias10 >= overheat_th else ""
            parts.append(f"10MA乖離 {bias10:+.1f}%{oh_txt}")
        bull_low = safe_float(it.get("keyBullLow20"))
        if bull_low and bull_low > 0 and curr_px and curr_px > 0:
            b_dist = ((curr_px - bull_low) / bull_low) * 100.0
            parts.append(f"關鍵紅K低 {bull_low} ({b_dist:+.1f}%)")
        else:
            parts.append("關鍵紅K低 無")
        if isinstance(it.get("rs20"), (int, float)):
            rs5_v = it.get("rs5")
            rs_s = f"RS20 {it['rs20']:+.1f}%" + (f" (5日{rs5_v:+.1f}%)" if isinstance(rs5_v, (int, float)) else "")
            parts.append(rs_s)
        if not it.get("etfMode") and isinstance(it.get("atrStop"), (int, float)):
            hs_txt = " ⚠️高洗盤" if it.get("highSwing") else ""
            atr_p_txt = f" ({it['atrPct']:.1f}%)" if isinstance(it.get("atrPct"), (int, float)) else ""
            parts.append(f"ATR防守 {it['atrStop']}{atr_p_txt}{hs_txt}")
        if not it.get("etfMode") and isinstance(it.get("pe"), (int, float)):
            parts.append(f"PE {it['pe']:.1f}")
        if isinstance(it.get("dy"), (int, float)):
            parts.append(f"殖利率 {it['dy']:.1f}%")
        peak60 = safe_float(it.get("volPeak60"))
        if peak60:
            near_txt = "（近壓力！）" if (curr_px and curr_px > 0 and peak60 > curr_px and ((peak60 - curr_px) / curr_px) <= 0.03) else ""
            parts.append(f"60日大量壓力 {peak60}{near_txt}")
        if it.get("isDisposition"):
            parts.append("⚠️處置股")
        if it.get("isExDivToday"):
            parts.append("📅今日除息")
        elif isinstance(it.get("recentExDiv"), dict) and it["recentExDiv"].get("date"):
            parts.append(f"📅除息{str(it['recentExDiv']['date'])[5:]}(息{it['recentExDiv'].get('gap', '--')})")
        if it.get("isNoPe"):
            parts.append("⚠️無PE/虧損")
        if it.get("isMarginKnife"):
            m5 = it.get("marginNet5")
            parts.append(f"⚠️融資接刀({f'+{m5}張' if isinstance(m5, int) else ''})".replace("()", ""))
        return ("｜附註：" + " / ".join(parts)) if parts else ""

    print("\n## 3. 今日精選候選即時追蹤（來自 index.html Top 120）")
    print("### 🏛️ 權值雙大哥（2330 台積電、2454 聯發科｜大盤風向指標）")
    for hw_code, hw_fallback_name in heavyweight_defs:
        hw_it = by_code.get(hw_code) or {"code": hw_code, "name": hw_fallback_name}
        px, pct, h, l, src_lbl = get_px_info(hw_it)
        hl_txt = f"｜高/低 {h}/{l}" if (h and l) else ""
        bl, bh = safe_float(hw_it.get("safeBuyLow")), safe_float(hw_it.get("safeBuyHigh"))
        buy_txt = f"｜買點 {bl}–{bh}" if (bl and bh) else ""
        chip_txt = f"｜法人5日 {int(hw_it.get('chipNet5') or 0):+,}張" if hw_code in by_code else ""
        score_txt = f"（{hw_it['score']}分）" if hw_it.get("score") is not None else ""
        print(f"- **{hw_code} {hw_it.get('name', hw_fallback_name)}**{score_txt}｜現價 **{px}**（{pct:+.2f}%）{hl_txt}{buy_txt}{chip_txt}{format_extra_note(hw_it, px)}｜*{src_lbl}*")

    print("\n### 🏛️ 核心 ETF（長抱不設短線停損）")
    for it in etf_top:
        px, pct, _, _, src_lbl = get_px_info(it)
        bl, bh = safe_float(it.get("safeBuyLow")), safe_float(it.get("safeBuyHigh"))
        tag = "✅ 落入加碼區" if (bl and bh and px <= bh) else (f"高於加碼上緣 +{((px / bh) - 1) * 100:.1f}%" if bh else "--")
        print(f"- **{it['code']} {it['name']}**（{it['score']}分）｜現價 **{px}**（{pct:+.2f}%）｜加碼區 {bl}–{bh}｜{tag}{format_extra_note(it, px)}｜*{src_lbl}*")

    print("\n### 🛡️ 穩健低接前 4 名（買黑不買紅，掛限價等回測）")
    for it in steady_top:
        px, pct, _, _, src_lbl = get_px_info(it)
        bl, bh = safe_float(it.get("safeBuyLow")), safe_float(it.get("safeBuyHigh"))
        if bl and bh:
            if bl <= px <= bh:
                tag = "✅ 剛好進入買點區"
            elif px < bl:
                tag = "🟡 低於下緣留意轉弱"
            elif px <= bh * 1.02:
                tag = "🟡 接近買點可掛限價"
            else:
                tag = f"⏳ 高於買點 +{((px / bh) - 1) * 100:.1f}%"
        else:
            tag = "--"
        rev = f"營收{it['revYoY']:+.1f}%" if isinstance(it.get("revYoY"), (int, float)) else ""
        print(f"- **{it['code']} {it['name']}**（{it['score']}分）｜現價 **{px}**（{pct:+.2f}%）｜買點 {bl}–{bh}｜防守 {it.get('stopLoss')}｜{rev}｜法人5日 {int(it.get('chipNet5') or 0):+,}張｜{tag}{format_extra_note(it, px)}")

    print("\n### 🔥 強勢突破前 4 名（嚴守 10 日線防守，12:30 後確認站穩更佳）")
    if breakout_top:
        for it in breakout_top:
            px, pct, h, l, src_lbl = get_px_info(it)
            stop10 = safe_float(it.get("breakoutStop"))
            tier = "正統突破" if it.get("breakoutTier") != "CANDIDATE" else "轉強候補"
            pos_note = ""
            if h and l and h > l:
                cpos = (px - l) / (h - l)
                pos_note = "｜🟡 留長上影線" if (cpos < 0.35 and pct > 0) else "｜✅ 收盤位強勢" if cpos >= 0.65 else ""
            if stop10 and px < stop10:
                pos_note = "｜🔴 跌破10日線防守"
            rev = f"營收{it['revYoY']:+.1f}%" if isinstance(it.get("revYoY"), (int, float)) else ""
            print(f"- **{it['code']} {it['name']}**（{tier} {it.get('momentumScore')}分 · 量比{it.get('volRatio')}x）｜現價 **{px}**（{pct:+.2f}%）｜10日防守 **{stop10}**｜{rev}｜法人5日 {int(it.get('chipNet5') or 0):+,}張{pos_note}{format_extra_note(it, px, is_momentum=True)}")
    else:
        print("- 今日無符合條件且未過熱的強勢突破標的，建議專注穩健低接或 ETF。")

    print("\n> 下一步：對上面任何一檔有興趣，直接輸入 `python trade_assistant.py check <代號> <預算>` 即可試算精確零股股數與最大停損金額。")
    print("> 僅供盤中觀察與投資學習參考，非投資建議。")


def cmd_check(args):
    raw_query = str(args.code).strip().upper()
    budget = float(args.budget)
    top100_data, by_code, macro, _ = load_top100()
    code = raw_query
    item = by_code.get(code)
    if not item:
        for c_key, it_val in by_code.items():
            if raw_query in str(it_val.get("name") or "").upper():
                code = c_key
                item = it_val
                break
    journal = load_journal()
    now_tw = datetime.now(TZ_TW)
    sess_name, sess_tip = get_market_session_info(now_tw)

    manual_price = safe_float(getattr(args, "price", None))
    if manual_price is not None and manual_price > 0:
        prev_ref = safe_float((item or {}).get("price"))
        diff_m = (manual_price - prev_ref) if (prev_ref and prev_ref > 0) else 0.0
        chg_m = (diff_m / prev_ref * 100.0) if (prev_ref and prev_ref > 0) else 0.0
        quote = {
            "code": code,
            "name": (item.get("name") if item else None) or code,
            "price": round(manual_price, 2),
            "prevClose": round(prev_ref, 2) if prev_ref else None,
            "open": None,
            "high": None,
            "low": None,
            "diff": round(diff_m, 2),
            "chgPct": round(chg_m, 2),
            "quoteTime": now_tw.strftime("%m/%d %H:%M"),
            "isTrial": False,
            "source": "手動指定即時價（0 延遲）",
        }
    else:
        quote = fetch_live_quote(code, item.get("market") if item else None)
        if not quote and item:
            quote = {
                "code": code,
                "name": item.get("name", code),
                "price": safe_float(item.get("price"), 0.0),
                "prevClose": None,
                "open": None,
                "high": None,
                "low": None,
                "diff": 0.0,
                "chgPct": safe_float(item.get("chgPct"), 0.0) or 0.0,
                "quoteTime": item.get("lastDate") or "",
                "isTrial": False,
                "source": "top100 盤後備援",
            }
    if not quote or not quote.get("price"):
        print(f"❌ 無法取得 {code} 即時報價，請確認代號是否正確或網路連線。")
        return

    name = (item.get("name") if item else None) or quote.get("name") or code
    price = quote["price"]
    is_etf = code.startswith("00")
    strat = args.strategy
    if strat == "AUTO":
        if is_etf:
            strat = "ETF"
        elif item and item.get("isBreakout"):
            strat = "強勢"
        else:
            strat = "穩健"

    fee_disc = (journal or {}).get("feeDiscount", 0.6)
    min_fee = (journal or {}).get("minFee", 1)
    init_cap = (journal or {}).get("initialCapital", 200000.0)
    cash_bal = (journal or {}).get("cashBalance", init_cap)
    positions = (journal or {}).get("positions") or {}

    existing_mv = 0.0
    existing_this = 0.0
    cat_mv = {}
    for pc, p in positions.items():
        p_item = by_code.get(pc) or {}
        ref_p = price if pc == code else (safe_float(p_item.get("price")) or safe_float(p.get("avgCost"), 0.0))
        mv = (p.get("shares") or 0) * ref_p
        existing_mv += mv
        p_cat = "ETF" if pc.startswith("00") else (p_item.get("cat") or "OTHER")
        cat_mv[p_cat] = cat_mv.get(p_cat, 0.0) + mv
        if pc == code:
            existing_this = mv
    total_equity = cash_bal + existing_mv

    shares = int(budget // price)
    est_cost = shares * price
    est_fee = calc_fee(est_cost, fee_disc, min_fee) if shares > 0 else 0
    new_holding_ratio = ((existing_mv + est_cost) / total_equity) if total_equity > 0 else 0.0
    new_single_ratio = ((existing_this + est_cost) / total_equity) if total_equity > 0 else 0.0
    target_cat = "ETF" if is_etf else ((item or {}).get("cat") or "OTHER")
    target_sector = "ETF" if is_etf else ((item or {}).get("sector") or target_cat)
    new_cat_ratio = ((cat_mv.get(target_cat, 0.0) + est_cost) / total_equity) if total_equity > 0 else 0.0

    thermo_label, thermo_max, _ = get_thermometer_info(top100_data, macro)
    cb_lvl, cb_msg = get_circuit_breaker_status(total_equity, init_cap)

    red_flags = []
    yellow_flags = []
    green_notes = []

    if cb_lvl == "HALT":
        red_flags.append(cb_msg)
    elif cb_lvl == "WARN":
        if strat == "強勢":
            red_flags.append("總帳戶回撤達 -5% 黃燈降速期，暫停新開「強勢突破」追單，先專注檢討與防守")
        else:
            yellow_flags.append("總帳戶回撤達 -5% 黃燈降速期，建議將本次試單預算減半控管風險")

    if quote.get("isTrial"):
        yellow_flags.append("目前報價為證交所試撮價（尚未真實成交），請待 09:15 後依真實成交價與零股五檔確認")
    spread_pct = calc_bid_ask_spread(quote.get("bestBid"), quote.get("bestAsk"))
    if spread_pct is not None and spread_pct > 0.5:
        yellow_flags.append(
            f"整股五檔價差偏大（買一 {quote['bestBid']} / 賣一 {quote['bestAsk']}，價差 {spread_pct:.2f}% > 0.5%），"
            "建議掛買一耐心等限價，勿急著吃賣一（盤中零股請對照元大投資先生零股五檔）"
        )
    if 900 <= (now_tw.hour * 100 + now_tw.minute) < 915 and now_tw.weekday() < 5:
        yellow_flags.append("目前為開盤前 15 分鐘高波動時段，建議先觀察不急著市價下單")
    if shares <= 0:
        red_flags.append(f"預算 {budget:,.0f} 元不足以買進 1 股（現價 {price:,.2f} 元）")
    if est_cost + est_fee > cash_bal and journal is not None:
        red_flags.append(f"實測帳本剩餘可動用資金僅 {cash_bal:,.0f} 元，不足本次預計投入 {est_cost + est_fee:,.0f} 元")
    if new_single_ratio > 0.40:
        red_flags.append(f"買進後單檔佔比將達 {new_single_ratio * 100:.1f}%，超過系統 40% 集中度上限")
    elif new_single_ratio > 0.25:
        yellow_flags.append(f"買進後單檔佔比 {new_single_ratio * 100:.1f}%（20 萬新手實測建議單檔控在 20%–25% 內）")
    if not is_etf and target_cat != "OTHER" and new_cat_ratio > 0.50:
        yellow_flags.append(f"買進後「{target_sector}」單一族群佔總資金將達 {new_cat_ratio * 100:.1f}%（> 50%），留意同族群齊漲齊跌風險")
    if new_holding_ratio > thermo_max:
        yellow_flags.append(f"買進後總持股比例將達 {new_holding_ratio * 100:.1f}%，高於大盤溫度計建議區間「{thermo_label}」")
    if est_cost > 0 and (est_fee / est_cost) > 0.003:
        yellow_flags.append(f"預估手續費 {est_fee} 元佔成交額 {(est_fee / est_cost) * 100:.2f}%，偏高（留意券商低消）")

    chg_pct = quote.get("chgPct") or 0.0
    if chg_pct >= 8.0 and not is_etf:
        red_flags.append(f"當日已急漲 {chg_pct:+.2f}%，接近漲停區切勿市價追高")
    elif chg_pct >= 5.0 and strat == "穩健":
        yellow_flags.append(f"當日已大漲 {chg_pct:+.2f}%，不符合穩健低接「買黑不買紅」原則")

    h, l = quote.get("high"), quote.get("low")
    if h and l and h > l:
        close_pos = (price - l) / (h - l)
        if close_pos < 0.35 and chg_pct > 0:
            yellow_flags.append(f"盤中位置偏弱（位於當日高低點 {close_pos * 100:.0f}%，留長上影線，提防開高走低）")

    stop_price = None
    target_price = None
    if item:
        chg5 = safe_float(item.get("chg5Pct"))
        rev_yoy = safe_float(item.get("revYoY"))
        chip5 = safe_float(item.get("chipNet5"), 0.0) or 0.0
        buy_low = safe_float(item.get("safeBuyLow"))
        buy_high = safe_float(item.get("safeBuyHigh"))
        target_price = safe_float(item.get("targetSell"))
        stop_price = None if is_etf else (safe_float(item.get("breakoutStop")) if strat == "強勢" else safe_float(item.get("stopLoss")))

        if chg5 is not None and chg5 > 15.0 and not is_etf:
            red_flags.append(f"近 5 日累計已大漲 +{chg5:.1f}%（超過 15% 防追高門檻，容易短線震盪洗盤）")
        if rev_yoy is not None and not is_etf:
            if rev_yoy >= 10:
                green_notes.append(f"最新月營收年增 +{rev_yoy:.1f}% ✅（基本面有撐）")
            elif rev_yoy <= -20:
                yellow_flags.append(f"最新月營收年減 {rev_yoy:.1f}%（基本面偏弱）")
        if chip5 > 0:
            green_notes.append(f"近 5 日三大法人淨買超 +{chip5:,.0f} 張")
        elif chip5 < -1000:
            yellow_flags.append(f"近 5 日三大法人賣超 {chip5:,.0f} 張")

        if strat in ("穩健", "ETF") and buy_low and buy_high:
            if buy_low <= price <= buy_high:
                green_notes.append(f"現價 {price} 元正好落在建議{'加碼' if is_etf else '買點'}區間 {buy_low}–{buy_high} 元內")
            elif price > buy_high * 1.03:
                yellow_flags.append(f"現價 {price} 元高於建議買點上緣 {buy_high} 元達 {((price / buy_high) - 1) * 100:.1f}%，建議掛限價等回測")
            elif price < buy_low:
                yellow_flags.append(f"現價 {price} 元已跌破建議買點下緣 {buy_low} 元，留意是否轉弱，切勿一次滿倉接刀")

        if strat == "強勢":
            if item.get("isBreakout"):
                tier_txt = "正統突破" if item.get("breakoutTier") != "CANDIDATE" else "轉強候補"
                green_notes.append(f"符合系統強勢清單（{tier_txt} · 突破強度 {item.get('momentumScore')} 分 · 量比 {item.get('volRatio')}x）")
            else:
                yellow_flags.append("目前不在系統強勢突破名單內，若採追強策略須特別謹慎")
            if stop_price and price < stop_price:
                red_flags.append(f"現價 {price} 元已跌破 10 日線短線防守價 {stop_price} 元（屬假突破風險）")
        if not is_etf and item.get("highSwing"):
            atr_p = safe_float(item.get("atrPct"), 0.0) or 0.0
            yellow_flags.append(f"近期日振幅偏大（ATR {atr_p:.1f}% >= 5.5%），盤中易甩尾掃損，建議參考 ATR 防守價或分批降倉")
    else:
        yellow_flags.append("此標的目前不在 Top 120 熱門池內，請自行確認日均量是否達 1,000 張以上")

    if red_flags:
        verdict = "🔴 不建議現在進場（觸發高風險紅燈）"
    elif len(yellow_flags) >= 2:
        verdict = "🟡 建議先觀望或掛限價等回測／尾盤確認"
    elif yellow_flags:
        verdict = "🟡 可小額試單，但須留意下方黃燈提醒"
    else:
        verdict = "🟢 符合系統紀律，可依試算股數分批進場"

    qt_str = f" · 時間 {quote['quoteTime']}" if quote.get("quoteTime") else ""
    print(f"# 🚦 盤中下單前檢查哨｜{code} {name}（{now_tw.strftime('%Y-%m-%d %H:%M')} · {sess_name}）\n")
    print(f"**綜合判定：{verdict}**\n")
    print(f"## 1. 即時報價與零股試算（策略：{strat}）")
    print(f"- **整股參考價**：{price:,.2f} 元（{quote['diff']:+.2f} / {chg_pct:+.2f}% · {quote['source']}{qt_str}）")
    if h and l:
        print(f"- **今日區間**：開 {quote.get('open') or '--'} ／ 高 {h} ／ 低 {l}")
    if spread_pct is not None:
        sp_warn = " ⚠️ 價差偏大（> 0.5%），建議掛買一耐心等限價" if spread_pct > 0.5 else ""
        print(
            f"- **整股五檔價差參考**：買一 {quote['bestBid']} ／ 賣一 {quote['bestAsk']}（價差 {spread_pct:.2f}%{sp_warn}；"
            "實際盤中零股仍對照元大投資先生零股五檔）"
        )
    print(f"- **零股試算**：預算 {budget:,.0f} 元 → 可買 **{shares:,} 股**（成交額約 {est_cost:,.0f} 元 ＋ 預估手續費 {est_fee} 元；下單請看券商 App「盤中零股五檔」掛限價單）")
    print(f"- **20 萬實測水位檢核**：買進後單檔佔比 **{new_single_ratio * 100:.1f}%**｜總持股比例 **{new_holding_ratio * 100:.1f}%**（大盤溫度計建議：{thermo_label}）")
    print(f"- **本金保護狀態**：{cb_msg}")

    if is_etf:
        print("- **防守規則**：`00` 開頭 ETF 採長期配置，**不設短線停損**，依逢低加碼區分批布局。")
    elif stop_price:
        risk_pct = ((stop_price - price) / price) * 100.0
        max_loss = abs(price - stop_price) * shares + est_fee * 2 + calc_tax(stop_price * shares, code)
        print(f"- **防守與風險試算**：防守價 **{stop_price} 元**（距離現價 {risk_pct:+.1f}%）→ 若觸發停損，預估最大虧損約 **{max_loss:,.0f} 元**（佔總資金 {(max_loss / total_equity) * 100:.2f}%）")
        if item and isinstance(item.get("atrStop"), (int, float)):
            atr_s = float(item["atrStop"])
            atr_p = safe_float(item.get("atrPct"), 0.0) or 0.0
            atr_dist = ((atr_s - price) / price) * 100.0 if price > 0 else 0.0
            hs_note = "｜⚠️高洗盤股" if item.get("highSwing") else ""
            print(f"- **ATR(14) 防洗盤參考防守價**：**{atr_s} 元**（距現價 {atr_dist:+.1f}% · 14日均幅 {atr_p:.1f}%{hs_note}；與原防守價並列對照）")
        if target_price:
            up_pct = ((target_price - price) / price) * 100.0
            print(f"- **參考停利目標**：**{target_price} 元**（潛在空間 {up_pct:+.1f}%）")

    print("\n## 2. 紀律檢核明細")
    for r in red_flags:
        print(f"- 🔴 {r}")
    for y in yellow_flags:
        print(f"- 🟡 {y}")
    for g in green_notes:
        print(f"- 🟢 {g}")
    if item:
        extra_parts = []
        ma10 = safe_float(item.get("ma10"))
        if price > 0 and ma10 and ma10 > 0:
            bias10 = ((price - ma10) / ma10) * 100.0
            overheat_th = 15.0 if strat == "強勢" else 8.0
            oh_txt = " ⚠️短線過熱，留意分批停利" if bias10 >= overheat_th else ""
            extra_parts.append(f"10MA乖離 {bias10:+.1f}%{oh_txt}")
        bull_low = safe_float(item.get("keyBullLow20"))
        if bull_low and bull_low > 0 and price > 0:
            b_dist = ((price - bull_low) / bull_low) * 100.0
            extra_parts.append(f"關鍵長紅K低點 {bull_low} 元（距現價 {b_dist:+.1f}%）")
        else:
            extra_parts.append("關鍵長紅K低點 無")
        if isinstance(item.get("rs20"), (int, float)):
            rs5_v = item.get("rs5")
            rs_txt = f"相對大盤 RS20 {item['rs20']:+.1f}%" + (f" / RS5 {rs5_v:+.1f}%" if isinstance(rs5_v, (int, float)) else "")
            extra_parts.append(rs_txt)
        if not is_etf and isinstance(item.get("pe"), (int, float)):
            extra_parts.append(f"本益比 {item['pe']:.1f} 倍")
        if isinstance(item.get("dy"), (int, float)):
            extra_parts.append(f"殖利率 {item['dy']:.2f}%")
        if not is_etf and isinstance(item.get("pb"), (int, float)):
            extra_parts.append(f"股淨比 {item['pb']:.2f}")
        peak60 = safe_float(item.get("volPeak60"))
        if peak60:
            near_hint = f"（距現價僅 +{((peak60 - price) / price) * 100:.1f}%，留意上方解套賣壓）" if (price > 0 and peak60 > price and ((peak60 - price) / price) <= 0.03) else ""
            extra_parts.append(f"近60日大量壓力 {peak60} 元{near_hint}")
        if item.get("isDisposition"):
            extra_parts.append("⚠️ 處置股（5/20分盤流動性偏低）")
        if item.get("isExDivToday"):
            extra_parts.append("📅 今日除息（以券商除息參考價為準）")
        elif isinstance(item.get("recentExDiv"), dict) and item["recentExDiv"].get("date"):
            extra_parts.append(f"📅 近15日剛除息（{item['recentExDiv']['date']} · 缺口 {item['recentExDiv'].get('gap', '--')} 元）")
        if item.get("isNoPe"):
            extra_parts.append("⚠️ 無PE/虧損股（純標記防雷）")
        if item.get("isMarginKnife"):
            m5 = item.get("marginNet5")
            extra_parts.append(f"⚠️ 融資接刀警示（近5日法人賣、融資+{m5}張）" if isinstance(m5, int) else "⚠️ 融資接刀警示")
        if extra_parts:
            print(f"- 📌 客觀補充附註（不影響上述紅綠燈判定）：{' ｜ '.join(extra_parts)}")
    print(f"- ℹ️ {sess_tip}")

    print("\n> 若確認成交，可直接記帳：`python trade_assistant.py buy " + f"{code} {shares} {price} --strategy {strat}`")
    print("> 僅供盤中紀律檢核與學習參考，非投資建議。")


def cmd_buy(args):
    journal = load_journal()
    if not journal:
        print("尚未建立實測帳本，請先執行：python trade_assistant.py init --capital 200000")
        return
    code = str(args.code).strip().upper()
    shares = int(args.shares)
    price = float(args.price)
    if shares <= 0 or price <= 0:
        print("❌ 股數與價格必須大於 0")
        return

    _, by_code, _, _ = load_top100()
    item = by_code.get(code) or {}
    name = item.get("name") or code
    is_etf = _is_proto_etf(code, name)
    strat = args.strategy or ("ETF" if is_etf else "穩健")

    gross = shares * price
    fee = calc_fee(gross, journal.get("feeDiscount", 0.6), journal.get("minFee", 1))
    total_out = gross + fee
    journal["cashBalance"] = round(journal.get("cashBalance", 0.0) - total_out, 2)

    stop_p = None if is_etf else (args.stop if args.stop > 0 else (safe_float(item.get("breakoutStop")) if strat == "強勢" else safe_float(item.get("stopLoss"))))
    target_p = args.target if args.target > 0 else safe_float(item.get("targetSell"))

    pos = journal["positions"].get(code)
    if pos:
        old_sh = pos["shares"]
        old_cost_total = old_sh * pos["avgCost"]
        new_sh = old_sh + shares
        new_avg = (old_cost_total + gross) / new_sh
        pos["shares"] = new_sh
        pos["maxShares"] = max(int(pos.get("maxShares") or old_sh), new_sh)
        pos["avgCost"] = round(new_avg, 2)
        pos["totalFee"] = round(pos.get("totalFee", 0) + fee, 2)
        if stop_p is not None:
            pos["stopLoss"] = stop_p
        if target_p is not None:
            pos["targetSell"] = target_p
    else:
        journal["positions"][code] = {
            "code": code,
            "name": name,
            "strategy": strat,
            "shares": shares,
            "maxShares": shares,
            "soldShares": 0,
            "avgCost": round(price, 2),
            "totalFee": fee,
            "stopLoss": stop_p,
            "targetSell": target_p,
            "entryDate": datetime.now(TZ_TW).strftime("%Y-%m-%d"),
        }

    journal["trades"].append({
        "time": datetime.now(TZ_TW).strftime("%Y-%m-%d %H:%M"),
        "action": "BUY",
        "code": code,
        "name": name,
        "strategy": strat,
        "shares": shares,
        "price": round(price, 2),
        "fee": fee,
        "tax": 0,
        "stopLoss": stop_p,
        "targetSell": target_p,
        "realizedPnl": None,
        "note": args.note or "",
    })
    save_journal(journal)
    print(f"✅ 已記帳買進：{code} {name}｜{shares:,} 股 @ {price:,.2f} 元（手續費 {fee} 元，策略：{strat}）")
    print(f"- 防守價：{stop_p if stop_p else 'ETF 長期配置不設停損'}｜參考目標價：{target_p or '--'}")
    print(f"- 實測帳本剩餘可動用資金：{journal['cashBalance']:,.0f} 元（提醒：台股為 T+2 交割）")


def cmd_sell(args):
    journal = load_journal()
    if not journal:
        print("尚未建立實測帳本，請先執行：python trade_assistant.py init --capital 200000")
        return
    code = str(args.code).strip().upper()
    shares = int(args.shares)
    price = float(args.price)
    if not math.isfinite(price) or price <= 0:
        print("❌ 賣出價格必須為有限正數")
        return
    pos = journal["positions"].get(code)
    if not pos or pos["shares"] < shares or shares <= 0:
        print(f"❌ 帳本中 {code} 持股不足（目前僅 {pos['shares'] if pos else 0} 股）")
        return

    gross = shares * price
    fee = calc_fee(gross, journal.get("feeDiscount", 0.6), journal.get("minFee", 1))
    tax = calc_tax(gross, code)
    net_in = gross - fee - tax

    cost_basis = shares * pos["avgCost"]
    buy_fee_share = pos.get("totalFee", 0) * (shares / pos["shares"])
    realized_pnl = round(net_in - cost_basis - buy_fee_share, 2)
    roi_pct = round((realized_pnl / (cost_basis + buy_fee_share)) * 100.0, 2) if cost_basis > 0 else 0.0

    journal["cashBalance"] = round(journal.get("cashBalance", 0.0) + net_in, 2)
    pos["shares"] -= shares
    pos["totalFee"] = round(max(0.0, pos.get("totalFee", 0.0) - buy_fee_share), 2)
    if pos["shares"] <= 0:
        del journal["positions"][code]
    else:
        sold_total = int(pos.get("soldShares") or 0) + shares
        pos["soldShares"] = sold_total
        peak_sh = max(int(pos.get("maxShares") or (pos["shares"] + sold_total)), pos["shares"] + sold_total)
        pos["maxShares"] = peak_sh
        if peak_sh > 0 and (sold_total / peak_sh) >= 0.35:
            pos["halfSold"] = True

    journal["trades"].append({
        "time": datetime.now(TZ_TW).strftime("%Y-%m-%d %H:%M"),
        "action": "SELL",
        "code": code,
        "name": pos.get("name", code),
        "strategy": pos.get("strategy", "穩健"),
        "shares": shares,
        "price": round(price, 2),
        "fee": fee,
        "tax": tax,
        "realizedPnl": realized_pnl,
        "roiPct": roi_pct,
        "note": args.note or "",
    })
    save_journal(journal)
    print(f"✅ 已記帳賣出：{code} {pos.get('name', code)}｜{shares:,} 股 @ {price:,.2f} 元（手續費 {fee} 元 ＋ 證交稅 {tax} 元）")
    print(f"- 本筆已實現淨損益：{realized_pnl:+,.0f} 元（{roi_pct:+.2f}%）")
    print(f"- 實測帳本剩餘可動用資金：{journal['cashBalance']:,.0f} 元")


def cmd_dividend(args):
    journal = load_journal()
    if not journal:
        print("尚未建立實測帳本，請先執行：python trade_assistant.py init --capital 200000")
        return
    code = str(args.code).strip().upper()
    amt = round(float(args.amount), 2)
    if amt <= 0:
        print("❌ 股息入帳金額必須大於 0")
        return
    _, by_code, _, _ = load_top100()
    name = (by_code.get(code) or {}).get("name") or (journal.get("positions", {}).get(code) or {}).get("name") or code
    journal["cashBalance"] = round(journal.get("cashBalance", 0.0) + amt, 2)
    journal["trades"].append({
        "time": datetime.now(TZ_TW).strftime("%Y-%m-%d %H:%M"),
        "action": "DIVIDEND",
        "code": code,
        "name": name,
        "amount": amt,
        "note": args.note or "",
    })
    save_journal(journal)
    print(f"✅ 已記帳現金股息：{code} {name}｜實領 +{amt:,.0f} 元")
    print(f"- 實測帳本剩餘可動用資金：{journal['cashBalance']:,.0f} 元")


def cmd_undo(args):
    journal = load_journal()
    if not journal:
        print("尚未建立實測帳本。")
        return
    trades = journal.get("trades") or []
    if not trades:
        print("目前尚無任何交易紀錄可回溯。")
        return
    removed = trades.pop()
    rebuild_journal_from_trades(journal)
    save_journal(journal)
    print(f"↩️ 已撤銷最後一筆紀錄：{removed.get('time', '')} {removed.get('action')} {removed.get('code')} {removed.get('name', '')}")
    print(f"- 回溯後剩餘可動用資金：{journal['cashBalance']:,.0f} 元｜目前持有檔數：{len(journal['positions'])} 檔")


def cmd_config(args):
    journal = load_journal()
    if not journal:
        print("尚未建立實測帳本，請先執行：python trade_assistant.py init --capital 200000")
        return
    if args.fee_discount is not None:
        journal["feeDiscount"] = float(args.fee_discount)
    if args.min_fee is not None:
        journal["minFee"] = int(args.min_fee)
    save_journal(journal)
    print(f"✅ 已更新帳本券商設定：手續費折數 {journal.get('feeDiscount')} 折｜低消 {journal.get('minFee')} 元")


def _is_proto_etf(code, name=""):
    c = str(code or "").strip().upper()
    n = str(name or "").upper()
    if not c.startswith("00"):
        return False
    if c.endswith(("L", "R")) or any(k in n for k in ("正2", "反1", "槓桿", "反向")):
        return False
    return True


def evaluate_position_health(code, pos, item, curr):
    """v6.2 持股健檢分流與移動停利保本階梯（與 index.html / .gs 100% 對齊）
    回傳：(level: 'OK'|'ACTION'|'ALERT', status_text, detail_hint)
    """
    c = str(code or "").strip().upper()
    name = (pos or {}).get("name") or (item or {}).get("name") or c
    avg_cost = safe_float((pos or {}).get("avgCost"), 0.0) or 0.0
    half_sold = bool((pos or {}).get("halfSold"))
    raw_strat = str((pos or {}).get("strategy") or "").strip().upper()
    is_breakout = raw_strat in ("強勢", "BREAKOUT")
    price_roi = ((curr - avg_cost) / avg_cost * 100.0) if (avg_cost > 0 and curr > 0) else 0.0

    if _is_proto_etf(c, name):
        s_high = safe_float((item or {}).get("safeBuyHigh"))
        s_low = safe_float((item or {}).get("safeBuyLow"))
        if s_high and curr <= s_high:
            return "OK", "🟢 ETF進入加碼區", f"原型ETF永不停損（加碼區 {s_low}–{s_high}）"
        return "OK", "ETF 長期續抱", "原型ETF長期配置不設短線停損"

    hc = (item or {}).get("historyCloses") or []
    ma5 = safe_float((item or {}).get("ma5"))
    if ma5 is None and len(hc) >= 5:
        ma5 = round(sum(float(x) for x in hc[-5:]) / 5.0, 2)
    ma10 = safe_float((item or {}).get("ma10"))
    ma20 = safe_float((item or {}).get("ma20"))
    bias10 = (((curr - ma10) / ma10) * 100.0) if (ma10 and ma10 > 0 and curr > 0) else None
    atr_stop = safe_float((item or {}).get("atrStop"))
    peak60 = safe_float((item or {}).get("volPeak60"))
    bull_low = safe_float((item or {}).get("keyBullLow20"))
    target_p = safe_float((pos or {}).get("targetSell")) or safe_float((item or {}).get("targetSell"))
    rec_ex = (item or {}).get("recentExDiv") if isinstance((item or {}).get("recentExDiv"), dict) else None
    ex_date = str((rec_ex or {}).get("date") or "").strip()[:10]
    entry_date = str((pos or {}).get("entryDate") or "").strip()[:10]
    ex_eligible = bool(rec_ex and (not entry_date or (len(ex_date) == 10 and entry_date < ex_date)))
    ex_gap = (safe_float((rec_ex or {}).get("gap"), 0.0) or 0.0) if ex_eligible else 0.0
    ex_adj_curr = round(curr + ex_gap, 2) if ex_gap > 0 else curr

    if is_breakout:
        b_stop = safe_float((pos or {}).get("stopLoss")) or safe_float((item or {}).get("breakoutStop"))
        broke10 = bool((ma10 and curr < ma10) or (b_stop and curr <= b_stop) or (bull_low and curr < bull_low))
        broke10_ex = bool((ma10 and ex_adj_curr < ma10) or (b_stop and ex_adj_curr <= b_stop) or (bull_low and ex_adj_curr < bull_low))
        if broke10 and ex_gap > 0 and not broke10_ex:
            return "OK", "📅 除息貼息觀察中", f"近15日除息 {str(rec_ex.get('date', ''))[5:]}（息值 {ex_gap} 元）：含息價 {ex_adj_curr} 仍守防線，豁免假破線"
        if broke10:
            return "ALERT", "🔴 跌破10MA/紅K（全出）", f"跌破突破核心防線（10MA {ma10 or '--'} / 守 {b_stop or '--'} / 紅K低 {bull_low or '--'}），建議全出"
        if half_sold and avg_cost > 0 and curr <= avg_cost:
            return "ALERT", "🔴 觸及成本保本線", f"剩餘部位回落至成本保本價 {avg_cost}，建議保本出場"
        if bias10 is not None and bias10 >= 15.0:
            return "ACTION", "🔥 乖離≥15%（過熱停利）", f"10MA正乖離 {bias10:+.1f}% 過熱，建議分批停利"
        if ma5 and curr < ma5:
            return "ACTION", "🟡 跌破5MA（減碼50%+保本）", f"跌破 5MA ({ma5}) 未破 10MA：先減碼 50%，剩餘拉成本 {avg_cost} 保本"
        if half_sold or price_roi >= 8.0:
            return "OK", "🛡️ 強勢續抱（守成本保本）", f"防守上移至成本 {avg_cost} 與 10MA {ma10 or '--'}"
        return "OK", "守穩5MA/10MA續抱", f"突破防守 {b_stop or ma10 or '--'}"

    # 預設：策略 A（穩健單）
    base_stop = safe_float((pos or {}).get("stopLoss")) or safe_float((item or {}).get("stopLoss")) or (round(avg_cost * 0.93, 1) if avg_cost > 0 else None)
    atr_txt = f"（ATR參考 {atr_stop}）" if atr_stop else ""
    if base_stop and curr <= base_stop * 0.98:
        if ex_gap > 0 and ex_adj_curr > base_stop:
            return "OK", "📅 除息貼息觀察中", f"近15日除息 {str(rec_ex.get('date', ''))[5:]}（息值 {ex_gap} 元）：含息價 {ex_adj_curr} 未破防守 {base_stop}，豁免假破防"
        return "ALERT", "🚨 急殺安全閥（破防逾2%）", f"跌破防守價 {base_stop} 逾 2%{atr_txt}，嚴禁攤平、優先控管本金"
    if base_stop and curr <= base_stop:
        if ex_gap > 0 and ex_adj_curr > base_stop:
            return "OK", "📅 除息貼息觀察中", f"近15日除息 {str(rec_ex.get('date', ''))[5:]}（息值 {ex_gap} 元）：含息價 {ex_adj_curr} 未破防守 {base_stop}，豁免假破防"
        return "ALERT", "🔴 已跌破防守價", f"跌破防守價 {base_stop}{atr_txt}"
    if half_sold and avg_cost > 0 and curr <= avg_cost * 1.002:
        return "ALERT", "🟡 回測成本保本線", f"已減碼部位回測成本保本價 {avg_cost}，嚴守不讓獲利變虧損"
    hit_target = bool(target_p and curr >= target_p * 0.985)
    hit_peak60 = bool(peak60 and price_roi > 0 and avg_cost < peak60 and curr >= peak60 * 0.99)
    hit_bias8 = bool(bias10 is not None and bias10 >= 8.0 and price_roi > 0)
    if not half_sold and (hit_target or hit_peak60 or hit_bias8):
        trig = f"觸及目標 {target_p}" if hit_target else (f"觸及60日大量壓力 {peak60}" if hit_peak60 else f"10MA乖離 {bias10:+.1f}%")
        return "ACTION", "🎯 減碼50%落袋（拉保本）", f"{trig}：先減碼 50% 獲利落袋，剩餘防守上移至成本 {avg_cost} 保本"
    if half_sold or price_roi >= 8.0:
        return "OK", "🛡️ 防守上移成本保本", f"獲利≥8%/已減碼：防守上移至成本 {avg_cost} 保本"
    if ma20 and curr < ma20:
        if ex_gap > 0 and ex_adj_curr >= ma20:
            return "OK", "📅 除息貼息觀察中", f"近15日除息 {str(rec_ex.get('date', ''))[5:]}（息值 {ex_gap} 元）：含息價 {ex_adj_curr} 仍守月線 ({ma20})，豁免破線警戒"
        return "OK", "🟡 跌破月線警戒", f"月線 ({ma20}) 下整理 · 防守 {base_stop or '--'}{atr_txt}"
    return "OK", "站穩月線續抱", f"防守 {base_stop or '--'}{atr_txt}"


DEFAULT_RISK_R_TWD = 3000.0
ACTIVE_HWM_YELLOW_TWD = -8000.0
ACTIVE_HWM_RED_TWD = -15000.0


def calc_reconciliation_metrics(
    init_cap,
    cash_bal,
    total_mv,
    est_sell_friction,
    total_realized,
    total_unrealized,
    total_div=0.0,
):
    """計算市價總資產 vs 清算淨值（扣除預計賣出費稅）對帳指標。"""
    init_c = float(init_cap or 0.0)
    market_equity = float(cash_bal or 0.0) + float(total_mv or 0.0)
    market_pnl = market_equity - init_c
    market_roi = (market_pnl / init_c * 100.0) if init_c > 0 else 0.0

    friction = max(0.0, float(est_sell_friction or 0.0))
    liq_equity = market_equity - friction
    liq_pnl = liq_equity - init_c
    liq_roi = (liq_pnl / init_c * 100.0) if init_c > 0 else 0.0

    comp_sum = float(total_realized or 0.0) + float(total_unrealized or 0.0) + float(total_div or 0.0)
    return {
        "marketEquity": round(market_equity, 2),
        "marketPnl": round(market_pnl, 2),
        "marketRoiPct": round(market_roi, 2),
        "estSellFriction": round(friction, 2),
        "liquidationEquity": round(liq_equity, 2),
        "liquidationPnl": round(liq_pnl, 2),
        "liquidationRoiPct": round(liq_roi, 2),
        "componentsSum": round(comp_sum, 2),
        "reconcileDiff": round(liq_pnl - comp_sum, 2),
    }


def _parse_iso_date(val):
    s = str(val or "").strip()[:10]
    if len(s) != 10:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except Exception:
        return None


def calc_time_weighted_avg_exposure(journal, end_date=None):
    """依帳本起始日與逐日 BUY/SELL 交易紀錄，計算時間加權平均持股曝險比例（投入成本 / 初始資金）。"""
    init_cap = safe_float((journal or {}).get("initialCapital"), 0.0) or 0.0
    if init_cap <= 0:
        return 0.0, 0

    if isinstance(end_date, datetime):
        end_d = end_date.date()
    elif hasattr(end_date, "year") and hasattr(end_date, "month"):
        end_d = end_date
    else:
        end_d = _parse_iso_date(end_date) or datetime.now(TZ_TW).date()

    trades = sorted(
        (journal or {}).get("trades") or [],
        key=lambda x: str(x.get("time") or ""),
    )
    start_d = _parse_iso_date((journal or {}).get("startDate"))
    if start_d is None:
        for t in trades:
            td = _parse_iso_date(t.get("time"))
            if td is not None:
                start_d = td
                break
    if start_d is None or end_d < start_d:
        start_d = end_d

    by_day = {}
    for t in trades:
        act = str(t.get("action") or "").upper()
        if act not in ("BUY", "SELL"):
            continue
        td = _parse_iso_date(t.get("time"))
        if td is None or td > end_d:
            continue
        by_day.setdefault(td, []).append(t)

    # 追蹤各標的投入成本（以成交本金計算，部分賣出按剩餘股數比例遞減）
    pos_shares = {}
    pos_cost = {}

    def _apply_trade(t):
        act = str(t.get("action") or "").upper()
        code = str(t.get("code") or "").strip().upper()
        sh = int(t.get("shares") or 0)
        px = safe_float(t.get("price"), 0.0) or 0.0
        if not code or sh <= 0:
            return
        if act == "BUY":
            pos_shares[code] = pos_shares.get(code, 0) + sh
            pos_cost[code] = pos_cost.get(code, 0.0) + sh * px
        elif act == "SELL":
            prev_sh = pos_shares.get(code, 0)
            if prev_sh <= 0:
                return
            rem_sh = max(0, prev_sh - sh)
            if rem_sh == 0:
                pos_shares[code] = 0
                pos_cost[code] = 0.0
            else:
                pos_cost[code] = pos_cost.get(code, 0.0) * (rem_sh / prev_sh)
                pos_shares[code] = rem_sh

    # 若有早於 start_d 的交易先套用
    for td in sorted(d for d in by_day if d < start_d):
        for t in by_day[td]:
            _apply_trade(t)

    total_days = (end_d - start_d).days + 1
    exp_sum = 0.0
    cur_d = start_d
    for _ in range(total_days):
        for t in by_day.get(cur_d, ()):
            _apply_trade(t)
        day_cost = sum(pos_cost.values())
        exp_sum += max(0.0, day_cost / init_cap)
        cur_d += timedelta(days=1)

    return round(exp_sum / total_days, 4), total_days


def calc_two_factor_attribution(total_roi_pct, bm_roi_pct, avg_exposure):
    """雙因子歸因與等曝險基準拆解：
    - 等曝險基準報酬 = avg_exposure * bm_roi_pct
    - 低持股避險貢獻（Beta）= 等曝險基準報酬 - bm_roi_pct = -(1 - avg_exposure) * bm_roi_pct
    - 持股部位選股超額（Alpha）= total_roi_pct - 等曝險基準報酬
    恆等式：Beta + Alpha == total_roi_pct - bm_roi_pct（總超額報酬）
    """
    w = max(0.0, float(avg_exposure or 0.0))
    r_tot = float(total_roi_pct or 0.0)
    r_bm = float(bm_roi_pct or 0.0)
    eq_bm = w * r_bm
    excess = r_tot - r_bm
    beta_c = eq_bm - r_bm
    alpha_c = r_tot - eq_bm
    invested_roi = (r_tot / w) if w >= 0.01 else None
    return {
        "avgExposurePct": round(w * 100.0, 1),
        "equalExposureBmPct": round(eq_bm, 2),
        "excessPct": round(excess, 2),
        "betaContribPct": round(beta_c, 2),
        "alphaContribPct": round(alpha_c, 2),
        "investedRoiPct": round(invested_roi, 2) if invested_roi is not None else None,
    }


def calc_active_r_and_hwm(trades, positions, pos_unrealized_map, default_risk_r=DEFAULT_RISK_R_TWD):
    """計算主動個股（排除原型 ETF）已平倉真實 R 倍數與獨立 HWM 高點回落。"""
    base_r = float(default_risk_r or DEFAULT_RISK_R_TWD)
    r_list = []
    cum_realized = 0.0
    hwm = 0.0

    for t in sorted(trades or [], key=lambda x: str(x.get("time") or "")):
        act = str(t.get("action") or "").upper()
        code = str(t.get("code") or "").strip().upper()
        name = str(t.get("name") or "")
        if _is_proto_etf(code, name):
            continue
        if act == "SELL":
            pnl = safe_float(t.get("realizedPnl"), 0.0) or 0.0
            custom_r = safe_float(t.get("riskBudget"))
            denom = custom_r if (custom_r and custom_r > 0) else base_r
            if denom > 0:
                r_list.append(pnl / denom)
            cum_realized += pnl
            if cum_realized > hwm:
                hwm = cum_realized
        elif act == "DIVIDEND":
            amt = safe_float(t.get("amount"), 0.0) or 0.0
            cum_realized += amt
            if cum_realized > hwm:
                hwm = cum_realized

    active_unrealized = 0.0
    for code, pos in (positions or {}).items():
        if _is_proto_etf(code, (pos or {}).get("name", "")):
            continue
        active_unrealized += float((pos_unrealized_map or {}).get(code, 0.0) or 0.0)

    active_cum_pnl = cum_realized + active_unrealized
    if active_cum_pnl > hwm:
        hwm = active_cum_pnl
    drawdown = active_cum_pnl - hwm

    if drawdown <= ACTIVE_HWM_RED_TWD:
        dd_level = "RED"
        dd_label = f"🔴 主動紅燈（已達 {ACTIVE_HWM_RED_TWD:,.0f} 元，強制停權 10 交易日復盤）"
    elif drawdown <= ACTIVE_HWM_YELLOW_TWD:
        dd_level = "YELLOW"
        dd_label = f"🟡 主動黃燈（已達 {ACTIVE_HWM_YELLOW_TWD:,.0f} 元，單筆風險減半至 1,500 元）"
    else:
        buf = abs(ACTIVE_HWM_YELLOW_TWD) + drawdown
        dd_level = "OK"
        dd_label = f"🟢 正常（距 -8,000 黃燈緩衝 {buf:,.0f} 元）"

    return {
        "defaultRiskR": base_r,
        "closedCount": len(r_list),
        "totalR": round(sum(r_list), 2) if r_list else 0.0,
        "avgR": round(sum(r_list) / len(r_list), 2) if r_list else 0.0,
        "bestR": round(max(r_list), 2) if r_list else None,
        "worstR": round(min(r_list), 2) if r_list else None,
        "activeRealizedPnl": round(cum_realized, 2),
        "activeUnrealizedPnl": round(active_unrealized, 2),
        "activeCumPnl": round(active_cum_pnl, 2),
        "hwm": round(hwm, 2),
        "drawdown": round(drawdown, 2),
        "statusLevel": dd_level,
        "statusLabel": dd_label,
    }


def print_report(weekly_mode=False):
    journal = load_journal()
    now_tw = datetime.now(TZ_TW)
    if not journal:
        print("尚無 20 萬實測帳本（執行 `python trade_assistant.py init --capital 200000` 即可開始追蹤）。")
        return
    top100_data, by_code, macro, _ = load_top100()
    thermo_label, _, _ = get_thermometer_info(top100_data, macro)

    init_cap = journal.get("initialCapital", 200000.0)
    cash_bal = journal.get("cashBalance", 0.0)
    fee_disc = journal.get("feeDiscount", 0.6)
    min_fee = journal.get("minFee", 1)
    positions = journal.get("positions") or {}

    all_codes = list(positions.keys()) + (["0050"] if weekly_mode else [])
    mkt_map = {c: (by_code.get(c) or {}).get("market") for c in all_codes}
    quotes = fetch_live_quotes_batch(all_codes, mkt_map)

    pos_rows = []
    pos_unrealized_map = {}
    total_mv = 0.0
    total_unrealized = 0.0
    est_sell_friction = 0.0
    for code, pos in positions.items():
        item = by_code.get(code) or {}
        q = quotes.get(code)
        curr = (q["price"] if q else None) or safe_float(item.get("price")) or pos["avgCost"]
        sh = pos["shares"]
        mv = sh * curr
        cost = sh * pos["avgCost"]
        sell_fee = calc_fee(mv, fee_disc, min_fee)
        sell_tax = calc_tax(mv, code)
        net_pnl = mv - sell_fee - sell_tax - cost - pos.get("totalFee", 0.0)
        roi = (net_pnl / cost * 100.0) if cost > 0 else 0.0
        total_mv += mv
        total_unrealized += net_pnl
        est_sell_friction += sell_fee + sell_tax
        pos_unrealized_map[code] = net_pnl

        stop_p = pos.get("stopLoss") or (safe_float(item.get("breakoutStop")) if str(pos.get("strategy") or "") in ("強勢", "BREAKOUT") else safe_float(item.get("stopLoss")))
        target_p = pos.get("targetSell") or safe_float(item.get("targetSell"))
        _, status, _ = evaluate_position_health(code, pos, item, curr)
        be_active = (
            not _is_proto_etf(code, pos.get("name", ""))
            and (
                bool(pos.get("halfSold"))
                or bool(pos.get("breakevenLocked"))
                or (((curr - pos["avgCost"]) / pos["avgCost"] * 100.0) if pos["avgCost"] > 0 else 0.0) >= 8.0
            )
        )
        # #26 只升不降：若原防守價已高於成本，絕不降回成本
        eff_stop = (max(stop_p, pos["avgCost"]) if stop_p else pos["avgCost"]) if be_active else stop_p
        atr_s = safe_float(item.get("atrStop"))
        stop_disp = f"{eff_stop}{' (保本)' if eff_stop == pos['avgCost'] and stop_p != pos['avgCost'] else ''}{f'/ATR {atr_s}' if atr_s and str(pos.get('strategy') or '') not in ('強勢', 'BREAKOUT') else ''}" if eff_stop else "--"

        pos_rows.append({
            "code": code,
            "name": pos.get("name", code),
            "strategy": f"{pos.get('strategy', '穩健')}{'·減半' if pos.get('halfSold') else ''}",
            "shares": sh,
            "avgCost": pos["avgCost"],
            "curr": curr,
            "mv": mv,
            "netPnl": net_pnl,
            "roi": roi,
            "stop": stop_disp,
            "target": target_p,
            "status": status,
        })

    trades = journal.get("trades") or []
    sells = [t for t in trades if t.get("action") == "SELL"]
    divs = [t for t in trades if t.get("action") == "DIVIDEND"]
    total_realized = sum(safe_float(t.get("realizedPnl"), 0.0) or 0.0 for t in sells)
    total_div = sum(safe_float(t.get("amount"), 0.0) or 0.0 for t in divs)

    rec = calc_reconciliation_metrics(
        init_cap=init_cap,
        cash_bal=cash_bal,
        total_mv=total_mv,
        est_sell_friction=est_sell_friction,
        total_realized=total_realized,
        total_unrealized=total_unrealized,
        total_div=total_div,
    )
    total_equity = rec["marketEquity"]
    total_pnl = rec["marketPnl"]
    total_roi = rec["marketRoiPct"]
    holding_ratio = (total_mv / total_equity * 100.0) if total_equity > 0 else 0.0
    _, cb_msg = get_circuit_breaker_status(total_equity, init_cap)
    active_stats = calc_active_r_and_hwm(trades, positions, pos_unrealized_map)

    title = "📊 20 萬系統實測週報" if weekly_mode else "💼 20 萬實測帳戶即時狀態"
    print(f"# {title}（{now_tw.strftime('%Y-%m-%d %H:%M')}）\n")
    print(f"- **初始資金**：{init_cap:,.0f} 元（起始日：{journal.get('startDate')}）")
    print(
        f"- **市價總資產**：**{total_equity:,.0f} 元**（市價損益 **{total_pnl:+,.0f} 元 / {total_roi:+.2f}%**，未扣預計賣出費稅）"
    )
    print(
        f"- **清算淨值（對平口徑）**：**{rec['liquidationEquity']:,.0f} 元**（清算損益 **{rec['liquidationPnl']:+,.0f} 元 / {rec['liquidationRoiPct']:+.2f}%**｜預計賣出費稅 {rec['estSellFriction']:,.0f} 元）"
    )
    print(f"- **本金保護狀態**：{cb_msg}")
    print(f"- **目前持股比例**：**{holding_ratio:.1f}%**（持股總市值約 {total_mv:,.0f} 元｜剩餘可動用資金 {cash_bal:,.0f} 元｜大盤溫度計建議：{thermo_label}）")
    div_str = f"｜累計現金股息 +{total_div:,.0f} 元" if total_div > 0 else ""
    print(
        f"- **損益拆分（對平清算損益）**：未實現淨損益 {total_unrealized:+,.0f} 元 ＋ 已實現淨損益 {total_realized:+,.0f} 元{div_str} ＝ **{rec['componentsSum']:+,.0f} 元**"
    )
    dd_disp = "0 元" if abs(active_stats["drawdown"]) < 0.5 else f"{active_stats['drawdown']:,.0f} 元"
    print(
        f"- **主動單獨立回撤（不含原型 ETF）**：累計交易損益 {active_stats['activeCumPnl']:+,.0f} 元｜歷史高點 {active_stats['hwm']:+,.0f} 元｜HWM 回落 **{dd_disp}**（{active_stats['statusLabel']}）"
    )

    if weekly_mode:
        bm_start = safe_float(journal.get("benchmarkStartPrice"))
        bm_q = quotes.get("0050")
        bm_curr = (bm_q["price"] if bm_q else None) or safe_float((by_code.get("0050") or {}).get("price"))
        if bm_start and bm_curr:
            bm_roi = ((bm_curr - bm_start) / bm_start) * 100.0
            avg_exp, exp_days = calc_time_weighted_avg_exposure(journal, end_date=now_tw.date())
            attr = calc_two_factor_attribution(total_roi, bm_roi, avg_exp)
            print(f"- **同期 0050 大盤對照**：0050 自 {bm_start} → {bm_curr}（{bm_roi:+.2f}%）｜實測超額報酬 **{attr['excessPct']:+.2f}%**")
            inv_txt = f"｜投入資金換算報酬 {attr['investedRoiPct']:+.2f}%" if attr["investedRoiPct"] is not None else ""
            print(
                f"- **雙因子歸因（{exp_days} 日時間加權平均持股 {attr['avgExposurePct']:.1f}%，期末 {holding_ratio:.1f}%）**："
                f"等曝險 0050 基準 {attr['equalExposureBmPct']:+.2f}% → "
                f"低持股避險貢獻（Beta）**{attr['betaContribPct']:+.2f}%** ＋ 選股超額（Alpha）**{attr['alphaContribPct']:+.2f}%**{inv_txt}"
            )

    print("\n## 目前持倉明細")
    if pos_rows:
        print("| 標的 | 策略 | 股數 | 均價 | 現價 | 預估淨損益 | 防守／目標 | 狀態 |")
        print("| --- | :---: | ---: | ---: | ---: | ---: | --- | --- |")
        for r in pos_rows:
            st_txt = f"防 {r['stop'] or '--'} / 標 {r['target'] or '--'}"
            print(f"| {r['code']} {r['name']} | {r['strategy']} | {r['shares']:,} | {r['avgCost']:.2f} | {r['curr']:.2f} | {r['netPnl']:+,.0f} ({r['roi']:+.1f}%) | {st_txt} | {r['status']} |")
    else:
        print("- 目前尚無持倉（100% 空手觀察中）。")

    if weekly_mode:
        print("\n## 已平倉策略統計")
        if sells:
            wins = [t for t in sells if (t.get("realizedPnl") or 0) > 0]
            print(f"- 累計平倉 **{len(sells)} 筆**｜勝率 **{len(wins) / len(sells) * 100:.1f}%**（{len(wins)} 勝 {len(sells) - len(wins)} 敗）")
            if active_stats["closedCount"] > 0:
                print(
                    f"- **主動單真實 R 倍數**（1R = {active_stats['defaultRiskR']:,.0f} 元，不含原型 ETF）："
                    f"共 {active_stats['closedCount']} 筆｜累計 **{active_stats['totalR']:+.2f} R**｜"
                    f"平均 **{active_stats['avgR']:+.2f} R**（最佳 {active_stats['bestR']:+.2f} R / 最差 {active_stats['worstR']:+.2f} R）"
                )
            by_strat = {}
            for t in sells:
                s_key = t.get("strategy") or "其他"
                by_strat.setdefault(s_key, []).append(t)
            for s_key, arr in by_strat.items():
                w = sum(1 for x in arr if (x.get("realizedPnl") or 0) > 0)
                pnl_s = sum(safe_float(x.get("realizedPnl"), 0.0) or 0.0 for x in arr)
                print(f"  - **{s_key}**：{len(arr)} 筆｜勝率 {w / len(arr) * 100:.0f}%｜累計淨損益 {pnl_s:+,.0f} 元")
        else:
            print("- 尚無已平倉紀錄。")
    print("\n> 僅供系統實測紀錄與復盤學習參考，非投資建議。")


def main():
    parser = argparse.ArgumentParser(description="台股 20 萬實測盤中投資助理工具")
    sub = parser.add_subparsers(dest="cmd")

    p_init = sub.add_parser("init", help="初始化 20 萬實測帳本")
    p_init.add_argument("--capital", type=float, default=200000.0)
    p_init.add_argument("--fee-discount", type=float, default=0.6)
    p_init.add_argument("--min-fee", type=int, default=1)
    p_init.add_argument("--force", action="store_true")

    sub.add_parser("guide", help="今日盤中帶我走（整合雲端選股＋財經快訊＋即時報價＋20萬水位）")

    p_chk = sub.add_parser("check", help="盤中下單前檢查哨")
    p_chk.add_argument("code", help="股票或 ETF 代號")
    p_chk.add_argument("budget", type=float, help="預計投入預算（新台幣）")
    p_chk.add_argument("--strategy", default="AUTO", choices=["AUTO", "穩健", "強勢", "ETF"])
    p_chk.add_argument("--price", type=float, default=None, help="手動指定券商即時價（0 延遲，免連網也準）")

    p_buy = sub.add_parser("buy", help="記錄買進成交")
    p_buy.add_argument("code")
    p_buy.add_argument("shares", type=int)
    p_buy.add_argument("price", type=float)
    p_buy.add_argument("--strategy", default="", choices=["", "穩健", "強勢", "ETF"])
    p_buy.add_argument("--stop", type=float, default=0.0)
    p_buy.add_argument("--target", type=float, default=0.0)
    p_buy.add_argument("--note", default="")

    p_sell = sub.add_parser("sell", help="記錄賣出成交")
    p_sell.add_argument("code")
    p_sell.add_argument("shares", type=int)
    p_sell.add_argument("price", type=float)
    p_sell.add_argument("--note", default="")

    p_div = sub.add_parser("dividend", help="記錄現金股息入帳")
    p_div.add_argument("code")
    p_div.add_argument("amount", type=float)
    p_div.add_argument("--note", default="")

    sub.add_parser("undo", help="撤銷最後一筆誤記交易並重算帳本")

    p_cfg = sub.add_parser("config", help="調整券商手續費折數與最低手續費")
    p_cfg.add_argument("--fee-discount", type=float, default=None)
    p_cfg.add_argument("--min-fee", type=int, default=None)

    sub.add_parser("summary", help="顯示目前 20 萬實測帳戶即時狀態")
    sub.add_parser("weekly", help="產生每週 20 萬實測週報")
    sub.add_parser("backup", help="立即將 20 萬實測帳本備份至 Google Sheets（TradeJournal 分頁）")
    p_rst = sub.add_parser("restore", help="從 Google Sheets（TradeJournal 分頁）還原 20 萬實測帳本")
    p_rst.add_argument("--force", action="store_true", help="覆蓋現有本機帳本（會先自動另存備份）")

    args = parser.parse_args()
    if args.cmd == "init":
        cmd_init(args)
    elif args.cmd == "guide":
        cmd_guide(args)
    elif args.cmd == "check":
        cmd_check(args)
    elif args.cmd == "buy":
        cmd_buy(args)
    elif args.cmd == "sell":
        cmd_sell(args)
    elif args.cmd == "dividend":
        cmd_dividend(args)
    elif args.cmd == "undo":
        cmd_undo(args)
    elif args.cmd == "config":
        cmd_config(args)
    elif args.cmd == "summary":
        print_report(weekly_mode=False)
    elif args.cmd == "weekly":
        print_report(weekly_mode=True)
    elif args.cmd == "backup":
        cmd_backup(args)
    elif args.cmd == "restore":
        cmd_restore(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
