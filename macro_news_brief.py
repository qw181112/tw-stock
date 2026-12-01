#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
台股盤前 08:30 財經快訊與總經籌碼抓取腳本（100% Python 標準庫、0 付費 API）
整合：
1. 國際財經快訊 RSS（FinancialJuice / CNBC / 台美股財經新聞）並自動標註高衝擊紅燈關鍵字
2. 美股期指與半導體關鍵報價（NQ=F、ES=F、^SOX、TSM ADR、NVDA、^TNX 美債、美元指數、USD/TWD）
3. 證交所 TWT93U 借券賣出餘額（追蹤 2330、0050、00981A 等主動式 ETF 與個人持股／投資組合 1）
"""

import argparse
import email.utils
import json
import os
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

TZ_TW = timezone(timedelta(hours=8))
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "application/json, application/xml, text/xml, */*",
}

RSS_SOURCES = [
    ("Yahoo 國際財經", "https://tw.stock.yahoo.com/rss?category=intl-markets"),
    ("Yahoo 台股新聞", "https://tw.stock.yahoo.com/rss?category=tw-market"),
    (
        "美股與總經快訊",
        "https://news.google.com/rss/search?q="
        + urllib.parse.quote("美股 OR 費半 OR 聯準會 OR 關稅 OR 美債 OR 輝達 when:1d")
        + "&hl=zh-TW&gl=TW&ceid=TW:zh-Hant",
    ),
    (
        "台股與權值焦點",
        "https://news.google.com/rss/search?q="
        + urllib.parse.quote("台股 OR 台積電 OR 外資 OR ETF OR 半導體 when:1d")
        + "&hl=zh-TW&gl=TW&ceid=TW:zh-Hant",
    ),
]

RED_ALERT_KEYWORDS = [
    "關稅", "聯準會", "fed", "fomc", "降息", "升息", "通膨", "非農", "cpi", "pce",
    "美債", "殖利率", "制裁", "禁令", "重挫", "暴跌", "急殺", "跳水", "崩",
    "暴漲", "飆漲", "創新高", "爆量", "賣單", "原油", "油價", "戰爭", "央行",
]

GLOBAL_TICKERS = [
    ("NQ=F", "那斯達克期指 (NQ=F)"),
    ("ES=F", "標普500期指 (ES=F)"),
    ("^SOX", "費城半導體 (^SOX)"),
    ("TSM", "台積電 ADR (TSM)"),
    ("NVDA", "輝達 (NVDA)"),
    ("AAPL", "蘋果 (AAPL)"),
    ("^TNX", "美10年債殖利率 (^TNX)"),
    ("DX-Y.NYB", "美元指數 (DXY)"),
    ("TWD=X", "美元兌台幣 (USD/TWD)"),
]

DEFAULT_SBL_CODES = [
    "2330", "2454", "2317", "2382", "2308", "2327", "2881",
    "0050", "0056", "00878", "00919", "00981A", "00991A", "00403A",
]


def http_get_text(url, timeout=12):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if getattr(resp, "status", 200) != 200:
            return ""
        return resp.read().decode("utf-8", errors="replace")


def safe_float(val, default=None):
    try:
        if val is None or val == "" or val == "-":
            return default
        return float(str(val).replace(",", "").strip())
    except Exception:
        return default


def load_user_codes(script_dir):
    url_file = os.path.join(script_dir, ".sync_url")
    if not os.path.exists(url_file):
        return []
    try:
        with open(url_file, "r", encoding="utf-8") as f:
            gs_url = f.read().strip()
        if not gs_url:
            return []
        data = json.loads(http_get_text(gs_url, timeout=12))
        codes = []
        for h in data.get("portfolio") or []:
            c = str(h.get("code") or "").strip().upper()
            if c and c not in codes:
                codes.append(c)
        groups = data.get("watchlistGroups") or []
        if groups:
            for c in groups[0].get("codes") or []:
                c = str(c).strip().upper()
                if c and c not in codes:
                    codes.append(c)
        return codes
    except Exception:
        return []


def parse_pub_timestamp(pub_str):
    if not pub_str:
        return 0.0
    try:
        dt = email.utils.parsedate_to_datetime(pub_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return 0.0


def fetch_rss_news(limit_per_source=10, max_age_hours=48):
    all_items = []
    seen_norm = set()
    now_ts = datetime.now(timezone.utc).timestamp()
    cutoff_ts = now_ts - max_age_hours * 3600

    for src_name, url in RSS_SOURCES:
        try:
            xml_text = http_get_text(url, timeout=12)
            if not xml_text:
                continue
            root = ET.fromstring(xml_text)
            count = 0
            for item in root.findall(".//item"):
                raw_title = (item.findtext("title") or "").strip()
                raw_title = re.sub(r"\s+", " ", raw_title)
                if not raw_title or not re.search(r"[\u4e00-\u9fff]", raw_title):
                    continue
                pub = (item.findtext("pubDate") or "").strip()
                ts = parse_pub_timestamp(pub)
                if ts > 0 and ts < cutoff_ts:
                    continue
                link = (item.findtext("link") or "").strip()
                if link and not (link.startswith("https://") or link.startswith("http://")):
                    link = ""
                if not link:
                    continue

                display_source = src_name
                title = raw_title
                # Google News 標題常附帶「 - 媒體名稱」，抽出來顯示更清爽
                if " - " in title and src_name in ("美股與總經快訊", "台股與權值焦點"):
                    parts = title.rsplit(" - ", 1)
                    if len(parts[0]) >= 8 and 2 <= len(parts[1]) <= 18:
                        title = parts[0].strip()
                        display_source = parts[1].strip()

                norm_key = re.sub(r"[\s\W_]+", "", title)[:24]
                if not norm_key or norm_key in seen_norm:
                    continue
                seen_norm.add(norm_key)

                low = title.lower()
                is_red = any(kw in low for kw in RED_ALERT_KEYWORDS)
                all_items.append({
                    "source": display_source,
                    "title": title,
                    "pubDate": pub,
                    "link": link,
                    "isRed": is_red,
                    "_ts": ts,
                })
                count += 1
                if count >= limit_per_source:
                    break
        except Exception:
            continue

    # 依時間由新到舊排序，最多讓前 6 則紅燈置頂，保持版面層次清晰
    all_items.sort(key=lambda x: -x["_ts"])
    reds = [x for x in all_items if x["isRed"]]
    normals = [x for x in all_items if not x["isRed"]]
    ordered = reds[:6] + normals[:12] + reds[6:]
    for x in ordered:
        x.pop("_ts", None)
    return ordered


def fetch_global_quotes():
    rows = []
    for sym, label in GLOBAL_TICKERS:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?interval=1d&range=5d"
        try:
            raw = http_get_text(url, timeout=10)
            if not raw:
                continue
            j = json.loads(raw)
            res0 = ((j.get("chart") or {}).get("result") or [{}])[0]
            meta = res0.get("meta") or {}
            closes = [safe_float(x) for x in ((((res0.get("indicators") or {}).get("quote") or [{}])[0]).get("close") or [])]
            closes = [x for x in closes if x is not None]
            price = safe_float(meta.get("regularMarketPrice"))
            if price is None and closes:
                price = closes[-1]
            if len(closes) >= 2:
                prev = closes[-2] if abs(closes[-1] - price) < 0.02 else closes[-1]
            else:
                prev = safe_float(meta.get("previousClose") or meta.get("chartPreviousClose"))
            if price is None:
                continue
            diff = (price - prev) if prev is not None else 0.0
            chg_pct = (diff / prev * 100.0) if (prev and prev > 0) else 0.0
            rows.append({
                "sym": sym,
                "label": label,
                "price": price,
                "diff": diff,
                "chgPct": chg_pct,
            })
        except Exception:
            continue
    return rows


def fetch_twse_twt93u(target_codes):
    """抓證交所 TWT93U 信用額度總量管制餘額表（含借券賣出／還券／餘額），自動往回找最近交易日"""
    now_tw = datetime.now(TZ_TW)
    target_set = set(target_codes)
    for delta in range(0, 7):
        d = now_tw - timedelta(days=delta)
        if d.weekday() >= 5:
            continue
        ymd = d.strftime("%Y%m%d")
        url = f"https://www.twse.com.tw/rwd/zh/marginTrading/TWT93U?date={ymd}&response=json"
        try:
            req = urllib.request.Request(
                url,
                headers={**HEADERS, "Referer": "https://www.twse.com.tw/zh/trading/margin/twt93u.html"},
            )
            with urllib.request.urlopen(req, timeout=12) as resp:
                if getattr(resp, "status", 200) != 200:
                    continue
                j = json.loads(resp.read().decode("utf-8", errors="replace"))
            if j.get("stat") != "OK" or not j.get("data"):
                continue
            date_str = str(j.get("date") or ymd)
            if len(date_str) == 8:
                date_str = f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]}"
            results = []
            # TWT93U 欄位：[0]代號, [1]名稱, [8]前日借券餘額(股), [9]當日借券賣出(股), [10]當日還券(股), [11]當日調整(股), [12]當日借券餘額(股)
            for row in j.get("data") or []:
                if len(row) < 13:
                    continue
                c = str(row[0]).strip().upper()
                if c not in target_set:
                    continue
                name = str(row[1]).strip()
                prev_bal = (safe_float(row[8], 0.0) or 0.0) / 1000.0
                sell_lots = (safe_float(row[9], 0.0) or 0.0) / 1000.0
                ret_lots = (safe_float(row[10], 0.0) or 0.0) / 1000.0
                curr_bal = (safe_float(row[12], 0.0) or 0.0) / 1000.0
                net_chg = curr_bal - prev_bal
                results.append({
                    "code": c,
                    "name": name,
                    "sellLots": round(sell_lots, 1),
                    "retLots": round(ret_lots, 1),
                    "currBal": round(curr_bal, 1),
                    "netChg": round(net_chg, 1),
                })
            results.sort(key=lambda x: -abs(x["netChg"]))
            return date_str, results
        except Exception:
            continue
    return "", []


def main():
    parser = argparse.ArgumentParser(description="台股財經快訊與總經籌碼抓取工具")
    parser.add_argument("--write-json", action="store_true", help="同步輸出輕量 global_brief.json 供網頁顯示")
    parser.add_argument("--json-out", default="global_brief.json", help="輸出 JSON 檔名（預設 global_brief.json）")
    args = parser.parse_args()

    script_dir = os.path.dirname(os.path.abspath(__file__))
    now_tw = datetime.now(TZ_TW)
    user_codes = load_user_codes(script_dir)
    sbl_codes = list(dict.fromkeys(DEFAULT_SBL_CODES + user_codes))

    news_items = fetch_rss_news(limit_per_source=10)
    global_quotes = fetch_global_quotes()
    sbl_date, sbl_rows = fetch_twse_twt93u(sbl_codes)

    lines = []
    lines.append(f"# 每日財經快訊與總經籌碼原始數據（{now_tw.strftime('%Y-%m-%d %H:%M')} 台北時間）\n")

    lines.append("## 1. 美股、期指、半導體、美債與匯率")
    if global_quotes:
        lines.append("| 指標 | 最新價 | 漲跌 | 漲跌幅 |")
        lines.append("| --- | ---: | ---: | ---: |")
        for r in global_quotes:
            fmt_p = f"{r['price']:.3f}" if r["sym"] in ("TWD=X", "^TNX") else f"{r['price']:,.2f}"
            lines.append(f"| {r['label']} | {fmt_p} | {r['diff']:+.2f} | {r['chgPct']:+.2f}% |")
    else:
        lines.append("- 暫無法取得美股即時報價。")
    lines.append("")

    lines.append("## 2. 國際與台股重大財經快訊（🔴 表示高衝擊總經／關稅／科技關鍵字）")
    if news_items:
        for idx, it in enumerate(news_items[:18], 1):
            flag = "🔴" if it["isRed"] else "⚪"
            lines.append(f"{idx}. {flag} [{it['source']}] {it['title']} ({it['pubDate']})")
    else:
        lines.append("- 暫無法取得財經快訊 RSS。")
    lines.append("")

    lines.append(f"## 3. 證交所 TWT93U 外資借券賣出餘額追蹤（基準日：{sbl_date or '未取得'}）")
    if sbl_rows:
        lines.append("| 代號/名稱 | 當日借券賣出(張) | 當日還券(張) | 單日淨增減(張) | 借券賣出餘額(張) |")
        lines.append("| --- | ---: | ---: | ---: | ---: |")
        for r in sbl_rows[:15]:
            lines.append(f"| {r['code']} {r['name']} | {r['sellLots']:,.1f} | {r['retLots']:,.1f} | {r['netChg']:+,.1f} | {r['currBal']:,.1f} |")
    else:
        lines.append("- 暫無法取得 TWT93U 借券資料。")
    lines.append("")

    report = "\n".join(lines)
    print(report)
    try:
        out_path = os.path.join(script_dir, "latest_macro_brief.md")
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(report)
    except Exception:
        pass

    if args.write_json:
        json_path = args.json_out if os.path.isabs(args.json_out) else os.path.join(script_dir, args.json_out)
        prev_data = {}
        if os.path.exists(json_path):
            try:
                with open(json_path, "r", encoding="utf-8") as prev_f:
                    prev_data = json.load(prev_f) or {}
            except Exception:
                prev_data = {}
        final_quotes = [
            {
                "sym": r["sym"],
                "label": r["label"],
                "price": round(r["price"], 3 if r["sym"] in ("TWD=X", "^TNX") else 2),
                "diff": round(r["diff"], 3 if r["sym"] in ("TWD=X", "^TNX") else 2),
                "chgPct": round(r["chgPct"], 2),
            }
            for r in global_quotes
        ]
        if not final_quotes and isinstance(prev_data.get("globalQuotes"), list):
            final_quotes = prev_data["globalQuotes"]
        final_news = news_items[:15]
        if not final_news and isinstance(prev_data.get("news"), list):
            final_news = prev_data["news"]
        final_sbl_date = sbl_date
        final_sbl_rows = sbl_rows[:12]
        if not final_sbl_rows and isinstance(prev_data.get("sblRows"), list) and prev_data.get("sblRows"):
            final_sbl_date = prev_data.get("sblDate", "")
            final_sbl_rows = prev_data["sblRows"]
        json_payload = {
            "updatedAt": now_tw.strftime("%Y-%m-%d %H:%M"),
            "globalQuotes": final_quotes,
            "news": final_news,
            "sblDate": final_sbl_date,
            "sblRows": final_sbl_rows,
        }
        with open(json_path, "w", encoding="utf-8") as jf:
            json.dump(json_payload, jf, ensure_ascii=False, indent=2)
        print(f"Wrote {json_path} ({len(json_payload['globalQuotes'])} quotes, {len(json_payload['news'])} news, {len(json_payload['sblRows'])} SBL rows)")


if __name__ == "__main__":
    main()
