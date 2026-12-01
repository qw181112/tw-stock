#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
台股 20 萬實測「盤中投資助理」工具（100% Python 標準庫、0 付費 API）
提供三大核心功能：
1. 下單前檢查哨：python trade_assistant.py check <代號> <預算金額> [--strategy AUTO|穩健|強勢|ETF]
2. 20 萬實測記帳：python trade_assistant.py init / buy / sell
3. 盤中摘要與週五實測週報：python trade_assistant.py summary / weekly
"""

import argparse
import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

TZ_TW = timezone(timedelta(hours=8))
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "application/json, */*",
}
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
JOURNAL_PATH = os.path.join(SCRIPT_DIR, "trade_journal.json")
TOP100_PATH = os.path.join(SCRIPT_DIR, "top100.json")


def safe_float(val, default=None):
    try:
        if val is None or val == "" or val == "-":
            return default
        return float(str(val).replace(",", "").strip())
    except Exception:
        return default


def http_get_json(url, timeout=10):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if getattr(resp, "status", 200) != 200:
            return None
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def load_top100():
    if not os.path.exists(TOP100_PATH):
        return {}, {}, {}
    try:
        with open(TOP100_PATH, "r", encoding="utf-8") as f:
            data = json.load(f) or {}
        by_code = {str(it.get("code", "")).upper(): it for it in (data.get("items") or []) if it.get("code")}
        return data, by_code, (data.get("macro") or {})
    except Exception:
        return {}, {}, {}


def load_journal():
    if not os.path.exists(JOURNAL_PATH):
        return None
    try:
        with open(JOURNAL_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def save_journal(journal):
    with open(JOURNAL_PATH, "w", encoding="utf-8") as f:
        json.dump(journal, f, ensure_ascii=False, indent=2)


def calc_fee(amount, fee_discount=0.6, min_fee=1):
    raw = int(amount * 0.001425 * fee_discount)
    return max(int(min_fee), raw)


def calc_tax(amount, code):
    rate = 0.001 if str(code).startswith("00") else 0.003
    return int(amount * rate)


def get_thermometer_info(top100_data, macro):
    breadth = (top100_data or {}).get("breadth") or {}
    total = breadth.get("total") or 0
    above = breadth.get("aboveMa20Count") or 0
    ratio = (above / total) if total > 0 else None
    usd_twd = safe_float((macro or {}).get("usdTwd"), 0.0) or 0.0
    tx_spread = safe_float((macro or {}).get("txSpread"), 0.0) or 0.0
    tx_synced = bool((macro or {}).get("txDayDate") and (macro or {}).get("txDayDate") == (macro or {}).get("latestMarketDate"))

    if ratio is not None and ratio < 0.20:
        return "20%–30%（低水位觀望）", 0.30, ratio
    if usd_twd >= 32.9:
        return "50%–65%（適中控管）", 0.65, ratio
    if tx_synced and tx_spread > 30:
        return "70%–85%（偏多配置）", 0.85, ratio
    return "60%–70%（區間操作）", 0.70, ratio


def fetch_live_quote(code, market_hint=None):
    """優先抓取證交所 MIS 即時報價，失敗或盤外則改抓 Yahoo Finance（支援 .TW / .TWO）"""
    c = str(code).strip().upper()
    # 1. Try TWSE / TPEx MIS
    ex_order = ["otc", "tse"] if market_hint == "TPEX" else ["tse", "otc"]
    ex_ch = "|".join(f"{ex}_{c}.tw" for ex in ex_order)
    try:
        url = f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch={urllib.parse.quote(ex_ch)}&json=1&delay=0"
        j = http_get_json(url, timeout=8)
        for row in (j or {}).get("msgArray") or []:
            if str(row.get("c", "")).upper() != c:
                continue
            price = safe_float(row.get("z"))
            prev = safe_float(row.get("y"))
            o = safe_float(row.get("o"))
            h = safe_float(row.get("h"))
            l = safe_float(row.get("l"))
            if price is None:
                # 試撮或無成交時用買賣一檔或昨收
                bids = [safe_float(x) for x in str(row.get("b", "")).split("_") if safe_float(x)]
                price = bids[0] if bids else prev
            if price and price > 0:
                diff = (price - prev) if prev else 0.0
                chg_pct = (diff / prev * 100.0) if (prev and prev > 0) else 0.0
                return {
                    "code": c,
                    "name": str(row.get("n") or c).strip(),
                    "price": round(price, 2),
                    "prevClose": round(prev, 2) if prev else None,
                    "open": round(o, 2) if o else None,
                    "high": round(h, 2) if h else None,
                    "low": round(l, 2) if l else None,
                    "diff": round(diff, 2),
                    "chgPct": round(chg_pct, 2),
                    "source": "TWSE MIS",
                }
    except Exception:
        pass

    # 2. Fallback: Yahoo Finance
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
                "source": f"Yahoo ({suf})",
            }
        except Exception:
            continue
    return None


def cmd_init(args):
    if os.path.exists(JOURNAL_PATH) and not args.force:
        print(f"已存在實測帳本：{JOURNAL_PATH}（若要重設請加 --force）")
        return
    _, by_code, _ = load_top100()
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


def cmd_check(args):
    code = str(args.code).strip().upper()
    budget = float(args.budget)
    top100_data, by_code, macro = load_top100()
    item = by_code.get(code)
    journal = load_journal()
    now_tw = datetime.now(TZ_TW)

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

    # 計算目前持股總市值（用帳面成本近似，若查的是該股用即時價）
    existing_mv = 0.0
    existing_this = 0.0
    for pc, p in positions.items():
        ref_p = price if pc == code else (safe_float((by_code.get(pc) or {}).get("price")) or safe_float(p.get("avgCost"), 0.0))
        mv = (p.get("shares") or 0) * ref_p
        existing_mv += mv
        if pc == code:
            existing_this = mv
    total_equity = cash_bal + existing_mv

    shares = int(budget // price)
    est_cost = shares * price
    est_fee = calc_fee(est_cost, fee_disc, min_fee) if shares > 0 else 0
    new_holding_ratio = ((existing_mv + est_cost) / total_equity) if total_equity > 0 else 0.0
    new_single_ratio = ((existing_this + est_cost) / total_equity) if total_equity > 0 else 0.0

    thermo_label, thermo_max, ma20_ratio = get_thermometer_info(top100_data, macro)

    # 風險與紀律檢核
    red_flags = []
    yellow_flags = []
    green_notes = []

    if shares <= 0:
        red_flags.append(f"預算 {budget:,.0f} 元不足以買進 1 股（現價 {price:,.2f} 元）")
    if est_cost + est_fee > cash_bal and journal is not None:
        red_flags.append(f"實測帳本剩餘可動用資金僅 {cash_bal:,.0f} 元，不足本次預計投入 {est_cost + est_fee:,.0f} 元")
    if new_single_ratio > 0.40:
        red_flags.append(f"買進後單檔佔比將達 {new_single_ratio * 100:.1f}%，超過系統 40% 集中度上限")
    elif new_single_ratio > 0.25:
        yellow_flags.append(f"買進後單檔佔比 {new_single_ratio * 100:.1f}%（20 萬新手實測建議單檔控在 20%–25% 內）")
    if new_holding_ratio > thermo_max:
        yellow_flags.append(f"買進後總持股比例將達 {new_holding_ratio * 100:.1f}%，高於大盤溫度計建議區間「{thermo_label}」")
    if est_cost > 0 and (est_fee / est_cost) > 0.003:
        yellow_flags.append(f"預估手續費 {est_fee} 元佔成交額 {(est_fee / est_cost) * 100:.2f}%，偏高（留意券商低消）")

    # 盤中位置與防追高檢核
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
    else:
        yellow_flags.append("此標的目前不在 Top 120 熱門池內，請自行確認日均量是否達 1,000 張以上")

    # 綜合燈號
    if red_flags:
        verdict = "🔴 不建議現在進場（觸發高風險紅燈）"
    elif len(yellow_flags) >= 2:
        verdict = "🟡 建議先觀望或掛限價等回測／尾盤確認"
    elif yellow_flags:
        verdict = "🟡 可小額試單，但須留意下方黃燈提醒"
    else:
        verdict = "🟢 符合系統紀律，可依試算股數分批進場"

    print(f"# 🚦 盤中下單前檢查哨｜{code} {name}（{now_tw.strftime('%Y-%m-%d %H:%M')}）\n")
    print(f"**綜合判定：{verdict}**\n")
    print(f"## 1. 即時報價與零股試算（策略：{strat}）")
    print(f"- **即時現價**：{price:,.2f} 元（{quote['diff']:+.2f} / {chg_pct:+.2f}% · 來源：{quote['source']}）")
    if h and l:
        print(f"- **今日區間**：開 {quote.get('open') or '--'} ／ 高 {h} ／ 低 {l}")
    print(f"- **預計買進**：預算 {budget:,.0f} 元 → 可買 **{shares:,} 股**（成交額約 {est_cost:,.0f} 元 ＋ 預估手續費 {est_fee} 元）")
    print(f"- **20 萬實測水位檢核**：買進後單檔佔比 **{new_single_ratio * 100:.1f}%**｜總持股比例 **{new_holding_ratio * 100:.1f}%**（大盤溫度計建議：{thermo_label}）")

    if is_etf:
        print("- **防守規則**：`00` 開頭 ETF 採長期配置，**不設短線停損**，依逢低加碼區分批布局。")
    elif stop_price:
        risk_pct = ((stop_price - price) / price) * 100.0
        max_loss = abs(price - stop_price) * shares + est_fee * 2 + calc_tax(stop_price * shares, code)
        print(f"- **防守與風險試算**：防守價 **{stop_price} 元**（距離現價 {risk_pct:+.1f}%）→ 若觸發停損，預估最大虧損約 **{max_loss:,.0f} 元**（佔總資金 {(max_loss / total_equity) * 100:.2f}%）")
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

    _, by_code, _ = load_top100()
    item = by_code.get(code) or {}
    name = item.get("name") or code
    is_etf = code.startswith("00")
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
        "realizedPnl": None,
        "note": args.note or "",
    })
    save_journal(journal)
    print(f"✅ 已記帳買進：{code} {name}｜{shares:,} 股 @ {price:,.2f} 元（手續費 {fee} 元，策略：{strat}）")
    print(f"- 防守價：{stop_p if stop_p else 'ETF 長期配置不設停損'}｜參考目標價：{target_p or '--'}")
    print(f"- 實測帳本剩餘可動用資金：{journal['cashBalance']:,.0f} 元")


def cmd_sell(args):
    journal = load_journal()
    if not journal:
        print("尚未建立實測帳本，請先執行：python trade_assistant.py init --capital 200000")
        return
    code = str(args.code).strip().upper()
    shares = int(args.shares)
    price = float(args.price)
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


def print_report(weekly_mode=False):
    journal = load_journal()
    now_tw = datetime.now(TZ_TW)
    if not journal:
        print("尚無 20 萬實測帳本（執行 `python trade_assistant.py init --capital 200000` 即可開始追蹤）。")
        return
    top100_data, by_code, macro = load_top100()
    thermo_label, _, _ = get_thermometer_info(top100_data, macro)

    init_cap = journal.get("initialCapital", 200000.0)
    cash_bal = journal.get("cashBalance", 0.0)
    fee_disc = journal.get("feeDiscount", 0.6)
    min_fee = journal.get("minFee", 1)
    positions = journal.get("positions") or {}

    pos_rows = []
    total_mv = 0.0
    total_unrealized = 0.0
    for code, pos in positions.items():
        item = by_code.get(code) or {}
        q = fetch_live_quote(code, item.get("market"))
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

        status = "正常續抱"
        stop_p = pos.get("stopLoss")
        target_p = pos.get("targetSell")
        if code.startswith("00"):
            status = "ETF 長期續抱"
        elif stop_p and curr <= stop_p:
            status = "🔴 已破防守價！"
        elif stop_p and curr <= stop_p * 1.02:
            status = "🟡 逼近防守價"
        elif target_p and curr >= target_p:
            status = "🎯 已達停利目標"

        pos_rows.append({
            "code": code,
            "name": pos.get("name", code),
            "strategy": pos.get("strategy", "穩健"),
            "shares": sh,
            "avgCost": pos["avgCost"],
            "curr": curr,
            "mv": mv,
            "netPnl": net_pnl,
            "roi": roi,
            "stop": stop_p,
            "target": target_p,
            "status": status,
        })

    sells = [t for t in (journal.get("trades") or []) if t.get("action") == "SELL"]
    total_realized = sum(safe_float(t.get("realizedPnl"), 0.0) or 0.0 for t in sells)
    total_equity = cash_bal + total_mv
    total_pnl = total_equity - init_cap
    total_roi = (total_pnl / init_cap * 100.0) if init_cap > 0 else 0.0
    holding_ratio = (total_mv / total_equity * 100.0) if total_equity > 0 else 0.0

    title = "📊 20 萬系統實測週報" if weekly_mode else "💼 20 萬實測帳戶即時狀態"
    print(f"# {title}（{now_tw.strftime('%Y-%m-%d %H:%M')}）\n")
    print(f"- **初始資金**：{init_cap:,.0f} 元（起始日：{journal.get('startDate')}）")
    print(f"- **目前總資產**：**{total_equity:,.0f} 元**（累計總損益 **{total_pnl:+,.0f} 元 / {total_roi:+.2f}%**）")
    print(f"- **目前持股比例**：**{holding_ratio:.1f}%**（持股總市值約 {total_mv:,.0f} 元｜剩餘可動用資金 {cash_bal:,.0f} 元｜大盤溫度計建議：{thermo_label}）")
    print(f"- **損益拆分**：未實現淨損益 {total_unrealized:+,.0f} 元｜已實現淨損益 {total_realized:+,.0f} 元")

    if weekly_mode:
        bm_start = safe_float(journal.get("benchmarkStartPrice"))
        bm_q = fetch_live_quote("0050", "TWSE")
        bm_curr = (bm_q["price"] if bm_q else None) or safe_float((by_code.get("0050") or {}).get("price"))
        if bm_start and bm_curr:
            bm_roi = ((bm_curr - bm_start) / bm_start) * 100.0
            alpha = total_roi - bm_roi
            print(f"- **同期 0050 大盤對照**：0050 自 {bm_start} → {bm_curr}（{bm_roi:+.2f}%）｜實測超額報酬 **{alpha:+.2f}%**")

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

    p_chk = sub.add_parser("check", help="盤中下單前檢查哨")
    p_chk.add_argument("code", help="股票或 ETF 代號")
    p_chk.add_argument("budget", type=float, help="預計投入預算（新台幣）")
    p_chk.add_argument("--strategy", default="AUTO", choices=["AUTO", "穩健", "強勢", "ETF"])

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

    sub.add_parser("summary", help="顯示目前 20 萬實測帳戶即時狀態")
    sub.add_parser("weekly", help="產生每週 20 萬實測週報")

    args = parser.parse_args()
    if args.cmd == "init":
        cmd_init(args)
    elif args.cmd == "check":
        cmd_check(args)
    elif args.cmd == "buy":
        cmd_buy(args)
    elif args.cmd == "sell":
        cmd_sell(args)
    elif args.cmd == "summary":
        print_report(weekly_mode=False)
    elif args.cmd == "weekly":
        print_report(weekly_mode=True)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
