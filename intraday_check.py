#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
台股盤中 11:00 戰情速報腳本（與網站 v4.2 / Apps Script 三端一致）
- 讀取最新 top100.json（穩健低接前 10、強勢飆股前 10、近 5 日三大法人與關鍵價位）
- 若專案根目錄有 .sync_url（或設定環境變數 TW_STOCK_GS_URL），自動同步「我的持股」與「我的投資組合 1」
- 抓取台股免費盤中即時報價（TWSE MIS 主抓 + Yahoo Finance 備援），比對現價與關鍵價位輸出結構化速報
"""

import argparse
import json
import os
import ssl
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

try:
    from fugle_quote import fetch_fugle_quotes_batch as _fetch_fugle_quotes_batch
except Exception:
    _fetch_fugle_quotes_batch = None

TZ_TW = timezone(timedelta(hours=8))
TOP100_URL = "https://qw181112.github.io/tw-stock/top100.json"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
}


def _build_ssl_context():
    ctx = ssl.create_default_context()
    if hasattr(ssl, "VERIFY_X509_STRICT"):
        ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return ctx


SSL_CONTEXT = _build_ssl_context()


def http_get_json(url, timeout=12, extra_headers=None):
    hdrs = dict(HEADERS)
    if extra_headers:
        hdrs.update(extra_headers)
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CONTEXT) as resp:
        if getattr(resp, "status", 200) != 200:
            return None
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw)


def safe_float(val, default=None):
    try:
        if val is None or val == "" or val == "-":
            return default
        return float(str(val).replace(",", "").strip())
    except Exception:
        return default


def load_top100(script_dir):
    try:
        data = http_get_json(f"{TOP100_URL}?t={int(datetime.now().timestamp())}", timeout=15)
        if isinstance(data, dict) and data.get("items"):
            return data
    except Exception:
        pass
    local_path = os.path.join(script_dir, "top100.json")
    if os.path.exists(local_path):
        with open(local_path, "r", encoding="utf-8") as f:
            return json.load(f)
    return None


def load_sync_data(script_dir, cli_gs_url=None):
    gs_url = (cli_gs_url or os.environ.get("TW_STOCK_GS_URL") or "").strip()
    if not gs_url:
        url_file = os.path.join(script_dir, ".sync_url")
        if os.path.exists(url_file):
            with open(url_file, "r", encoding="utf-8") as f:
                gs_url = f.read().strip()
    if not gs_url:
        return None
    try:
        return http_get_json(gs_url, timeout=15)
    except Exception:
        return None


def get_thermometer_label(top100):
    breadth = (top100 or {}).get("breadth") or {}
    macro = (top100 or {}).get("macro") or {}
    total = float(breadth.get("total") or 100)
    above20 = float(breadth.get("aboveMa20Count") or 0)
    pct_above20 = (above20 / total * 100.0) if total > 0 else 50.0
    usd_twd = safe_float(macro.get("usdTwd"), 32.0) or 32.0
    tx_spread = safe_float(macro.get("txSpread"), 0.0) or 0.0
    tx_day = str(macro.get("txDayDate") or "")[:10]
    mkt_day = str(macro.get("latestMarketDate") or "")[:10]
    tx_synced = bool(tx_day and mkt_day and tx_day == mkt_day)

    if pct_above20 < 20:
        low, high, regime = 15, 30, "偏空防守"
    elif pct_above20 < 40:
        low, high, regime = 35, 50, "弱勢整理"
    elif pct_above20 < 60:
        low, high, regime = 55, 70, "中性震盪"
    else:
        low, high, regime = 70, 85, "偏多順勢"
    if usd_twd >= 32.9:
        low = max(10, low - 10)
        high = max(20, high - 10)
    elif tx_synced and tx_spread > 30:
        low = min(75, low + 5)
        high = min(85, high + 5)
    rec = f"{low}%–{high}%（{regime}）"
    return rec, pct_above20, usd_twd, tx_spread


def get_strategy_lists(top100):
    items = (top100 or {}).get("items") or []
    steady = sorted(
        items,
        key=lambda a: (
            1 if "⚠️" in str(a.get("volSignal") or "") else 0,
            -float(a.get("score") or 0),
        ),
    )[:10]
    breakout = sorted(
        [it for it in items if it.get("isBreakout")],
        key=lambda a: (
            1 if "⚠️" in str(a.get("breakoutReasons") or "") else 0,
            1 if a.get("breakoutTier") == "CANDIDATE" else 0,
            -float(a.get("momentumScore") or 0),
        ),
    )[:10]
    return steady, breakout


def fetch_twse_mis_quotes(codes):
    """批次從證交所 MIS 抓取即時成交價（含上市 tse 與上櫃 otc 雙查）"""
    quotes = {}
    if not codes:
        return quotes
    # 每批最多 20 檔避免 URL 過長
    chunk_size = 20
    for i in range(0, len(codes), chunk_size):
        chunk = codes[i : i + chunk_size]
        ex_ch = urllib.parse.quote("|".join([f"tse_{c}.tw|otc_{c}.tw" for c in chunk]), safe="|")
        url = f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch={ex_ch}&json=1&delay=0"
        try:
            data = http_get_json(
                url,
                timeout=12,
                extra_headers={"Referer": "https://mis.twse.com.tw/stock/fibest.jsp"},
            )
            if not isinstance(data, dict):
                continue
            for row in data.get("msgArray") or []:
                c = str(row.get("c") or "").strip().upper()
                if not c:
                    continue
                prev = safe_float(row.get("y"))
                # z 為最近成交價；若盤中瞬間撮合為 "-" 則取最佳買賣價均值或試撮價
                z = safe_float(row.get("z"))
                if z is None:
                    b_list = [safe_float(x) for x in str(row.get("b") or "").split("_") if safe_float(x)]
                    a_list = [safe_float(x) for x in str(row.get("a") or "").split("_") if safe_float(x)]
                    if b_list and a_list:
                        z = round((b_list[0] + a_list[0]) / 2, 2)
                    elif b_list:
                        z = b_list[0]
                    elif a_list:
                        z = a_list[0]
                    elif prev is not None:
                        z = prev
                if z is None:
                    continue
                high = safe_float(row.get("h"), z)
                low = safe_float(row.get("l"), z)
                vol = safe_float(row.get("v"), 0.0) or 0.0
                d_str = str(row.get("d") or "")
                t_str = str(row.get("t") or "")
                chg_pct = ((z - prev) / prev * 100.0) if (prev and prev > 0) else 0.0
                # 若同代號 tse/otc 都有回傳，保留有成交量或有 z 的那筆
                if c not in quotes or (vol > quotes[c].get("volLots", 0)):
                    quotes[c] = {
                        "code": c,
                        "name": str(row.get("n") or c),
                        "price": z,
                        "prevClose": prev,
                        "chgPct": round(chg_pct, 2),
                        "high": high,
                        "low": low,
                        "volLots": int(round(vol)),
                        "date": f"{d_str[:4]}-{d_str[4:6]}-{d_str[6:8]}" if len(d_str) == 8 else "",
                        "time": t_str,
                        "source": "TWSE_MIS",
                    }
        except Exception:
            continue
    return quotes


def fetch_yahoo_quote(code):
    for suffix in (".TW", ".TWO"):
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{code}{suffix}?interval=5m&range=1d"
        try:
            j = http_get_json(url, timeout=10)
            if not isinstance(j, dict):
                continue
            meta = (((j.get("chart") or {}).get("result") or [{}])[0]).get("meta") or {}
            price = safe_float(meta.get("regularMarketPrice"))
            prev = safe_float(meta.get("chartPreviousClose") or meta.get("previousClose"))
            if price is None:
                continue
            chg_pct = ((price - prev) / prev * 100.0) if (prev and prev > 0) else 0.0
            ts = meta.get("regularMarketTime")
            dt_tw = datetime.fromtimestamp(ts, TZ_TW) if ts else None
            return {
                "code": code,
                "name": code,
                "price": round(price, 2),
                "prevClose": prev,
                "chgPct": round(chg_pct, 2),
                "high": safe_float(meta.get("regularMarketDayHigh"), price),
                "low": safe_float(meta.get("regularMarketDayLow"), price),
                "volLots": int(round((safe_float(meta.get("regularMarketVolume"), 0) or 0) / 1000.0)),
                "date": dt_tw.strftime("%Y-%m-%d") if dt_tw else "",
                "time": dt_tw.strftime("%H:%M:%S") if dt_tw else "",
                "source": "Yahoo",
            }
        except Exception:
            continue
    return None


def classify_steady(price, chg_pct, item):
    low = safe_float(item.get("safeBuyLow"))
    high = safe_float(item.get("safeBuyHigh"))
    stop = safe_float(item.get("stopLoss"))
    is_etf = bool(item.get("etfMode")) or str(item.get("code", "")).startswith("00")
    if not is_etf and stop and price < stop:
        return "⚠️ 跌破防守價（先觀望不接刀）"
    if chg_pct >= 7.0:
        return "⚠️ 盤中急拉勿追高"
    if low and high:
        if low <= price <= high:
            return "🟢 落入低接區（可分批觀察）"
        if price < low:
            return "🟢 低於買點下緣（ETF可分批／個股看支撐）" if is_etf else "🟡 偏弱測試支撐（留意是否破防守）"
        dist_pct = (price - high) / high * 100.0
        if dist_pct <= 1.5:
            return "🟡 接近買點上緣（等小回測）"
    return "⚪ 高於低接區（不追高，續等回測）"


def classify_breakout(price, chg_pct, item):
    stop = safe_float(item.get("breakoutStop"))
    chg5 = safe_float(item.get("chg5Pct"), 0.0) or 0.0
    if stop and price < stop:
        return "⚠️ 跌破10日線防守（提防假突破）"
    if chg_pct >= 7.5:
        return "⚠️ 盤中過熱急拉（勿盲目市價追高）"
    if chg5 > 15.0:
        return f"⚠️ 5日累計已漲+{chg5:.1f}%（乖離大勿追）"
    if chg_pct >= 0:
        return "🔴 守穩防守價・多頭續強"
    return "🟡 盤中回測未破防守（觀察量縮守穩）"


def fmt_rev(item):
    if item.get("etfMode") or item.get("revYoY") is None:
        return ""
    val = float(item["revYoY"])
    return f"｜營收{val:+.1f}%{'✅' if val > 0 else ''}"


def fmt_chips(item):
    n5 = item.get("chipNet5")
    if n5 is None:
        return "--"
    n5_int = int(round(float(n5)))
    sign = "+" if n5_int > 0 else ""
    return f"{sign}{n5_int:,}張"


def fmt_aux_indicators(price, item, is_momentum=False):
    """輔助指標：10MA 正乖離率(%) + 近20日參考關鍵長紅K低點與距離(%)（純參考，不影響原判定）"""
    if not item or not price or price <= 0:
        return "--"
    parts = []
    ma10 = safe_float(item.get("ma10"))
    if ma10 and ma10 > 0:
        bias = ((price - ma10) / ma10) * 100.0
        th = 15.0 if is_momentum else 8.0
        oh = " ⚠️短線過熱，留意分批停利" if bias >= th else ""
        parts.append(f"乖離{bias:+.1f}%{oh}")
    bull_low = safe_float(item.get("keyBullLow20"))
    if bull_low and bull_low > 0:
        dist = ((price - bull_low) / bull_low) * 100.0
        parts.append(f"紅K低 {bull_low}({dist:+.1f}%)")
    else:
        parts.append("紅K低 無")
    if isinstance(item.get("rs20"), (int, float)):
        parts.append(f"RS20 {item['rs20']:+.1f}%")
    if not item.get("etfMode") and isinstance(item.get("atrStop"), (int, float)):
        hs = "⚠️高洗盤" if item.get("highSwing") else ""
        parts.append(f"ATR守 {item['atrStop']}{hs}")
    if item.get("isNoPe"):
        parts.append("⚠️無PE/虧損")
    if item.get("isMarginKnife"):
        parts.append("⚠️融資接刀")
    return " / ".join(parts) if parts else "--"


def main():
    parser = argparse.ArgumentParser(description="台股盤中 11:00 戰情速報比對工具")
    parser.add_argument("--gs-url", help="Google Sheets Web App 同步網址（可選）")
    parser.add_argument("--force", action="store_true", help="即使非交易時段仍輸出比對報告")
    args = parser.parse_args()

    script_dir = os.path.dirname(os.path.abspath(__file__))
    now_tw = datetime.now(TZ_TW)
    today_str = now_tw.strftime("%Y-%m-%d")

    top100 = load_top100(script_dir)
    if not top100 or not top100.get("items"):
        print("錯誤：無法載入 top100.json，請確認網路連線或檔案是否存在。")
        sys.exit(1)

    top_map = {str(it.get("code", "")).strip().upper(): it for it in top100["items"]}
    steady_list, breakout_list = get_strategy_lists(top100)
    sync_data = load_sync_data(script_dir, args.gs_url)

    portfolio = (sync_data or {}).get("portfolio") or []
    groups = (sync_data or {}).get("watchlistGroups") or []
    group1 = groups[0] if groups else None
    group1_codes = [str(c).strip().upper() for c in (group1.get("codes") or [])] if group1 else []

    all_codes = []
    seen = set()
    for c in (
        [str(h.get("code", "")).strip().upper() for h in portfolio]
        + group1_codes
        + [str(x.get("code", "")).strip().upper() for x in steady_list]
        + [str(x.get("code", "")).strip().upper() for x in breakout_list]
    ):
        if c and c not in seen:
            seen.add(c)
            all_codes.append(c)

    # 三層即時報價：① Fugle 富果（有設 .fugle_key 優先）→ ② TWSE MIS → ③ Yahoo Finance 備援
    quotes = {}
    if _fetch_fugle_quotes_batch is not None:
        try:
            fugle_res = _fetch_fugle_quotes_batch(all_codes)
            if isinstance(fugle_res, dict):
                quotes.update(fugle_res)
        except Exception:
            pass
    mis_missing = [c for c in all_codes if c not in quotes]
    if mis_missing:
        quotes.update(fetch_twse_mis_quotes(mis_missing))
    # 補抓 MIS 沒抓到的代號（透過 Yahoo Finance 備援）
    for c in all_codes:
        if c not in quotes:
            yq = fetch_yahoo_quote(c)
            if yq:
                quotes[c] = yq

    # 檢查今日是否開盤（以 2330 或任一標的報價日期為準）
    sample_dates = {q.get("date") for q in quotes.values() if q.get("date")}
    is_today_quote = today_str in sample_dates
    if now_tw.weekday() >= 5 and not args.force:
        print(f"今日為週末休市（{today_str}），略過盤中戰情速報。")
        return
    if not is_today_quote and not args.force:
        print(f"今日（{today_str}）無即時開盤報價（可能為國定假日休市，最近報價日：{sorted(sample_dates)}），略過盤中速報。若要強制檢視請加 --force。")
        return

    thermo_rec, pct_above20, usd_twd, tx_spread = get_thermometer_label(top100)
    breadth = top100.get("breadth") or {}
    macro = top100.get("macro") or {}

    print(f"# 台股盤中戰情速報（{now_tw.strftime('%Y-%m-%d %H:%M')} 台北時間）")
    print(f"- **盤後基準日**：{macro.get('latestMarketDate', '--')}（top100 更新：{top100.get('updatedAt', '--')}）")
    print(f"- **大盤溫度計建議持股比例**：**{thermo_rec}**（站上 20MA：{breadth.get('aboveMa20Count', '--')}/{breadth.get('total', 100)} 檔 = {pct_above20:.0f}% ｜ USD/TWD：{usd_twd:.3f} ｜ 台指價差：{tx_spread:+.1f}）")
    mvol = macro.get("marketVol") or {}
    if mvol.get("highVolatility"):
        print(f"- **⚠️ 高波動震盪警戒**：大盤近 5 日平均振幅 **{mvol.get('avgRange5Pct', 0):.2f}%**（大波動 {mvol.get('bigSwingDays5', 0)}/5 日）→ 震盪洗盤風險高，建議 13:05 尾盤確認止穩再動作。")
    top_subs = top100.get("topSubSectors") or []
    if top_subs:
        sub_txt = " ｜ ".join(f"**{s.get('name')}** {float(s.get('avgChgPct') or 0):+.2f}%" for s in top_subs)
        print(f"- **🧭 強勢次族群風向**：{sub_txt}")
    if not is_today_quote:
        print(f"- **備註**：目前非盤中開盤時段，以下顯示最近交易日收盤報價（{', '.join(sorted(sample_dates)) or '未知'}）。")
    print()

    # 1. 我的持股
    if portfolio:
        print("## 1. 我的持股盤中體檢")
        total_mv = 0.0
        rows = []
        for h in portfolio:
            c = str(h.get("code", "")).strip().upper()
            qty = safe_float(h.get("shares") if h.get("shares") is not None else h.get("qty"), 0.0) or 0.0
            cost = safe_float(h.get("avgCost") if h.get("avgCost") is not None else h.get("cost"), 0.0) or 0.0
            q = quotes.get(c)
            it = top_map.get(c)
            price = q["price"] if q else (safe_float(it.get("price")) if it else cost)
            mv = (price or 0.0) * qty
            total_mv += mv
            rows.append((c, h, q, it, price, qty, cost, mv))
        print("| 代號/名稱 | 盤中現價 (漲跌%) | 持股 / 佔比 | 未實現損益% | 關鍵價位參考 | 10MA乖離 / 關鍵紅K低 | 狀態提醒 |")
        print("| --- | ---: | ---: | ---: | --- | --- | --- |")
        for c, h, q, it, price, qty, cost, mv in rows:
            name = (it or {}).get("name") or (q or {}).get("name") or h.get("name") or c
            chg = q["chgPct"] if q else 0.0
            weight = (mv / total_mv * 100.0) if total_mv > 0 else 0.0
            is_etf = c.startswith("00")
            total_cost = cost * qty
            tax_rate = 0.001 if is_etf else 0.003
            net_pnl = round(mv - total_cost - int(mv * 0.001425) - int(mv * tax_rate)) if (total_cost > 0 and price) else 0
            roi = (net_pnl / total_cost * 100.0) if total_cost > 0 else 0.0
            is_tiny = qty < 100 and weight < 1.0
            tags = []
            if is_tiny:
                tags.append("極小零股（獨立看待）")
            elif weight > 40.0:
                tags.append("⚠️ 單一佔比>40%")
            raw_strat = str(h.get("strategy") or "").strip().upper()
            is_brk_h = raw_strat in ("BREAKOUT", "強勢")
            half_sold = bool(h.get("halfSold"))
            price_roi = ((price - cost) / cost * 100.0) if (cost > 0 and price) else 0.0
            is_proto_etf = is_etf and not c.endswith(("L", "R"))
            if it:
                if is_proto_etf:
                    ref = f"[ETF] 加碼區 {it.get('safeBuyLow')}–{it.get('safeBuyHigh')}"
                    if safe_float(it.get("safeBuyHigh")) and price <= safe_float(it.get("safeBuyHigh")):
                        tags.append("🟢 進入ETF加碼區")
                    else:
                        tags.append("長期續抱")
                elif is_brk_h:
                    hc = it.get("historyCloses") or []
                    ma5 = safe_float(it.get("ma5")) or (round(sum(float(x) for x in hc[-5:]) / 5.0, 2) if len(hc) >= 5 else None)
                    ma10 = safe_float(it.get("ma10"))
                    b_stop = safe_float(it.get("breakoutStop"))
                    bull_low = safe_float(it.get("keyBullLow20"))
                    bias10 = (((price - ma10) / ma10) * 100.0) if (ma10 and ma10 > 0) else None
                    ref = f"[突破] 5MA {ma5 or '--'} / 10MA {ma10 or '--'} / 守 {b_stop or '--'}"
                    rec_ex = it.get("recentExDiv") if isinstance(it.get("recentExDiv"), dict) else None
                    ex_gap = safe_float((rec_ex or {}).get("gap"), 0.0) or 0.0
                    ex_adj_p = round(price + ex_gap, 2) if ex_gap > 0 else price
                    if (ma10 and price < ma10) or (b_stop and price <= b_stop) or (bull_low and price < bull_low):
                        if ex_gap > 0 and not ((ma10 and ex_adj_p < ma10) or (b_stop and ex_adj_p <= b_stop) or (bull_low and ex_adj_p < bull_low)):
                            tags.append("📅 除息貼息觀察中")
                        else:
                            tags.append("🔴 跌破10MA/紅K(全出)")
                    elif half_sold and cost > 0 and price <= cost:
                        tags.append("🔴 觸及成本保本線")
                    elif bias10 is not None and bias10 >= 15.0:
                        tags.append("🔥 乖離≥15%(過熱停利)")
                    elif ma5 and price < ma5:
                        tags.append("🟡 跌破5MA(減碼50%+拉保本)")
                    elif half_sold or price_roi >= 8.0:
                        tags.append(f"🛡️ 守成本保本({cost})")
                else:
                    base_stop = safe_float(it.get("stopLoss"))
                    atr_s = safe_float(it.get("atrStop"))
                    tgt = safe_float(it.get("targetSell"))
                    peak60 = safe_float(it.get("volPeak60"))
                    ma10 = safe_float(it.get("ma10"))
                    bias10 = (((price - ma10) / ma10) * 100.0) if (ma10 and ma10 > 0) else None
                    rec_ex = it.get("recentExDiv") if isinstance(it.get("recentExDiv"), dict) else None
                    ex_gap = safe_float((rec_ex or {}).get("gap"), 0.0) or 0.0
                    ex_adj_p = round(price + ex_gap, 2) if ex_gap > 0 else price
                    eff_s = cost if (half_sold or price_roi >= 8.0) else base_stop
                    ref = f"[穩健] 停利 {tgt} / 防守 {eff_s}{' (保本)' if eff_s == cost else ''}{f' (ATR {atr_s})' if atr_s else ''}"
                    if base_stop and price <= base_stop * 0.98:
                        tags.append("📅 除息貼息觀察中" if (ex_gap > 0 and ex_adj_p > base_stop) else "🚨 急殺安全閥(破防逾2%)")
                    elif base_stop and price <= base_stop:
                        tags.append("📅 除息貼息觀察中" if (ex_gap > 0 and ex_adj_p > base_stop) else "🔴 跌破防守價")
                    elif half_sold and cost > 0 and price <= cost * 1.002:
                        tags.append("🟡 回測成本保本線")
                    elif not half_sold and ((tgt and price >= tgt * 0.985) or (peak60 and price_roi > 0 and cost < peak60 and price >= peak60 * 0.99) or (bias10 is not None and bias10 >= 8.0 and price_roi > 0)):
                        tags.append("🎯 減碼50%落袋(拉保本)")
                    elif half_sold or price_roi >= 8.0:
                        tags.append(f"🛡️ 防守移至成本保本({cost})")
            else:
                ref = f"[{'ETF' if is_proto_etf else ('突破' if is_brk_h else '穩健')}] 非Top120（僅監控現價）"
            aux_str = fmt_aux_indicators(price, it, is_momentum=bool(is_brk_h or (it and it.get("isBreakout"))))
            print(f"| {c} {name} | {price:.2f} ({chg:+.2f}%) | {int(qty):,}股 ({weight:.1f}%) | {roi:+.1f}% | {ref} | {aux_str} | {'；'.join(tags) or '續抱觀察'} |")
        print()
    else:
        print("## 1. 我的持股盤中體檢")
        print("- 尚未設定本機 `.sync_url`，略過個人持股與投資組合 1（將網頁的 Google Sheets 同步網址存進專案 `.sync_url` 即可自動帶入）。\n")

    # 2. 強勢飆股前 10
    print("## 2. 強勢飆股（前 10 檔盤中比對）")
    if breakout_list:
        print("| 代號/名稱 | 分級 | 盤中現價 (漲跌%) | 盤中量 | 10日線防守價 | 近5日法人 | 10MA乖離 / 關鍵紅K低 | 盤中判讀 |")
        print("| --- | --- | ---: | ---: | ---: | ---: | --- | --- |")
        for it in breakout_list:
            c = str(it.get("code", "")).upper()
            q = quotes.get(c)
            price = q["price"] if q else safe_float(it.get("price"), 0.0)
            chg = q["chgPct"] if q else safe_float(it.get("chgPct"), 0.0)
            vol = q["volLots"] if q else int(it.get("volumeLots") or 0)
            tier = "🟣 轉強候補" if it.get("breakoutTier") == "CANDIDATE" else "🔴 正統突破"
            mkt = "[上櫃]" if it.get("market") == "TPEX" else ""
            status = classify_breakout(price, chg, it)
            aux_str = fmt_aux_indicators(price, it, is_momentum=True)
            print(f"| {c} {it.get('name', c)}{mkt} | {tier} | {price:.2f} ({chg:+.2f}%) | {vol:,}張 | {it.get('breakoutStop', '--')} | {fmt_chips(it)}{fmt_rev(it)} | {aux_str} | {status} |")
    else:
        print("- 今日無符合條件之強勢突破個股。")
    print()

    # 3. 穩健低接前 10
    print("## 3. 穩健低接（前 10 檔盤中比對）")
    print("| 代號/名稱 | 評分 | 盤中現價 (漲跌%) | 買點區間 | 防守價 | 近5日法人 / 營收 | 10MA乖離 / 關鍵紅K低 | 盤中判讀 |")
    print("| --- | ---: | ---: | --- | ---: | ---: | --- | --- |")
    for it in steady_list:
        c = str(it.get("code", "")).upper()
        q = quotes.get(c)
        price = q["price"] if q else safe_float(it.get("price"), 0.0)
        chg = q["chgPct"] if q else safe_float(it.get("chgPct"), 0.0)
        is_etf = bool(it.get("etfMode")) or c.startswith("00")
        mkt = "[上櫃]" if it.get("market") == "TPEX" else ""
        stop_str = "ETF不設停損" if is_etf else str(it.get("stopLoss", "--"))
        status = classify_steady(price, chg, it)
        aux_str = fmt_aux_indicators(price, it, is_momentum=False)
        print(f"| {c} {it.get('name', c)}{mkt} | {it.get('score', '--')} | {price:.2f} ({chg:+.2f}%) | {it.get('safeBuyLow')}–{it.get('safeBuyHigh')} | {stop_str} | {fmt_chips(it)}{fmt_rev(it)} | {aux_str} | {status} |")
    print()

    # 4. 我的投資組合 1
    if group1_codes:
        print(f"## 4. {group1.get('name', '我的投資組合 1')}（{len(group1_codes)} 檔盤中追蹤）")
        print("| 代號/名稱 | 盤中現價 (漲跌%) | 盤中量 | 參考區間 / 防守 | 近5日法人 | 10MA乖離 / 關鍵紅K低 | 盤中判讀 |")
        print("| --- | ---: | ---: | --- | ---: | --- | --- |")
        for c in group1_codes:
            q = quotes.get(c)
            it = top_map.get(c)
            name = (it or {}).get("name") or (q or {}).get("name") or c
            price = q["price"] if q else (safe_float(it.get("price")) if it else 0.0)
            chg = q["chgPct"] if q else (safe_float(it.get("chgPct")) if it else 0.0)
            vol = q["volLots"] if q else 0
            if it:
                ref = f"買 {it.get('safeBuyLow')}–{it.get('safeBuyHigh')} / 守 {'無(ETF)' if c.startswith('00') else it.get('stopLoss')}"
                status = classify_breakout(price, chg, it) if it.get("isBreakout") else classify_steady(price, chg, it)
                chips = fmt_chips(it)
            else:
                ref = "非Top100（僅報價）"
                status = "⚠️ 急漲勿追" if chg >= 7.0 else ("🟢 盤中回檔" if chg <= -2.0 else "⚪ 盤中震盪")
                chips = "--"
            aux_str = fmt_aux_indicators(price, it, is_momentum=bool(it and it.get("isBreakout")))
            print(f"| {c} {name} | {price:.2f} ({chg:+.2f}%) | {vol:,}張 | {ref} | {chips} | {aux_str} | {status} |")
        print()

    print("> 僅供盤中觀察參考，非投資建議。")


if __name__ == "__main__":
    main()
