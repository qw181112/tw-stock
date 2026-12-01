import json
import os
import time
from datetime import datetime, timedelta, timezone
import requests

TW_TZ = timezone(timedelta(hours=8))


def map_industry(industry_str, code):
    if (code and code.startswith("00")) or industry_str == "ETF":
        return "ETF", "ETF"
    if not industry_str:
        return "TRAD", "傳產其他"
    if "金融" in industry_str:
        return "FIN", "金融股"
    if any(k in industry_str for k in ["半導體", "電子", "電腦", "光電", "通信", "資訊"]):
        return "TECH", "科技電子"
    return "TRAD", "傳產其他"


def is_leveraged_or_inverse_etf(code, name):
    c = str(code or "").upper()
    n = str(name or "").upper()
    if c.startswith("00") and (c.endswith("L") or c.endswith("R")):
        return True
    return any(k in n for k in ["正2", "反1", "2X", "-1X", "槓桿", "反向"])


def calc_ma(arr, period):
    if len(arr) < period:
        return None
    return round(sum(arr[-period:]) / period, 2)


def calc_rsi(arr, period=6):
    if len(arr) <= period:
        return None
    gains, losses = 0.0, 0.0
    for j in range(len(arr) - period, len(arr)):
        d = arr[j] - arr[j - 1]
        if d > 0:
            gains += d
        else:
            losses += abs(d)
    if losses == 0:
        return 50.0 if gains == 0 else 100.0
    rs = gains / losses
    return round(100.0 - (100.0 / (1.0 + rs)), 1)


def calc_kd(closes, highs, lows, period=9):
    k, d = 50.0, 50.0
    for i in range(len(closes)):
        start = max(0, i - period + 1)
        low = min(lows[start : i + 1])
        high = max(highs[start : i + 1])
        rsv = 50.0 if high == low else ((closes[i] - low) / (high - low)) * 100.0
        k = (2.0 / 3.0) * k + (1.0 / 3.0) * rsv
        d = (2.0 / 3.0) * d + (1.0 / 3.0) * k
    return round(k, 1), round(d, 1)


def fetch_stock_info():
    meta = {}
    try:
        r = requests.get("https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockInfo", timeout=20)
        for row in r.json().get("data", []):
            code = str(row.get("stock_id", "")).strip()
            if code:
                cat, sector = map_industry(row.get("industry_category", ""), code)
                meta[code] = {"name": row.get("stock_name", code), "cat": cat, "sector": sector}
    except Exception:
        pass
    return meta


def fetch_twse_top100():
    url = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
    r = requests.get(url, timeout=25)
    r.raise_for_status()
    rows = r.json()
    valid = []
    for row in rows:
        code = str(row.get("Code", "")).strip()
        if not code or len(code) > 6 or (len(code) == 4 and not code.isdigit()):
            continue
        try:
            tv = float(str(row.get("TradeValue", "0")).replace(",", ""))
            cp = float(str(row.get("ClosingPrice", "0")).replace(",", ""))
            vol = float(str(row.get("TradeVolume", "0")).replace(",", ""))
        except ValueError:
            continue
        if cp > 0 and tv > 0:
            valid.append({
                "code": code,
                "name": row.get("Name", code),
                "trade_value": tv,
                "close": cp,
                "volume_lots": round(vol / 1000),
                "market": "TWSE",
            })
    valid.sort(key=lambda x: x["trade_value"], reverse=True)
    return valid[:100]


def fetch_tpex_top20():
    """抓取櫃買中心（上櫃 TPEx）當日成交值前 20 名熱門股／ETF（0 FinMind 額度）"""
    url = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes"
    try:
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=25)
        r.raise_for_status()
        rows = r.json()
    except Exception:
        return []
    valid = []
    for row in rows:
        code = str(row.get("SecuritiesCompanyCode", "")).strip().upper()
        if not _is_stock_or_etf_code(code) or (len(code) == 4 and not code.isdigit()):
            continue
        try:
            tv = float(str(row.get("TransactionAmount", "0")).replace(",", ""))
            cp = float(str(row.get("Close", "0")).replace(",", ""))
            vol = float(str(row.get("TradingShares", "0")).replace(",", ""))
        except ValueError:
            continue
        if cp > 0 and tv > 0:
            valid.append({
                "code": code,
                "name": str(row.get("CompanyName", code)).strip(),
                "trade_value": tv,
                "close": cp,
                "volume_lots": round(vol / 1000),
                "market": "TPEX",
            })
    valid.sort(key=lambda x: x["trade_value"], reverse=True)
    return valid[:20]


def fetch_monthly_revenue_yoy():
    """透過證交所＋櫃買官方 OpenAPI 一次抓齊全台股最新月營收年增率 YoY%（0 FinMind 額度）"""
    rev_map = {}
    endpoints = [
        "https://openapi.twse.com.tw/v1/opendata/t187ap05_L",
        "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap05_O",
    ]
    for url in endpoints:
        try:
            r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=20)
            if not r.ok:
                continue
            for row in r.json():
                code = str(row.get("公司代號", "")).strip().upper()
                raw_yoy = str(row.get("營業收入-去年同月增減(%)", "")).replace(",", "").strip()
                if not code or not raw_yoy or raw_yoy in ("-", "N/A", "NaN"):
                    continue
                try:
                    yoy_val = round(float(raw_yoy), 1)
                except ValueError:
                    continue
                rev_map[code] = {
                    "revYoY": yoy_val,
                    "revMonth": str(row.get("資料年月", "")).strip(),
                }
        except Exception:
            continue
    return rev_map


def analyze_stock(code, fallback_name, meta, start_date, market="TWSE", rev_map=None):
    url = f"https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockPrice&data_id={code}&start_date={start_date}"
    r = requests.get(url, timeout=15)
    rows = [x for x in r.json().get("data", []) if float(x.get("close", 0)) > 0 and x.get("date")]
    rows.sort(key=lambda x: x["date"])
    if len(rows) < 10:
        return None

    closes = [float(x["close"]) for x in rows]
    highs = [float(x.get("max") or x["close"]) for x in rows]
    lows = [float(x.get("min") or x["close"]) for x in rows]
    vols = [float(x.get("Trading_Volume", 0)) for x in rows]
    curr = closes[-1]
    prev = closes[-2]
    chg = round(curr - prev, 2)
    chg_pct = round((chg / prev) * 100, 2) if prev else 0.0
    chg5_base = closes[-6] if len(closes) >= 6 else closes[0]
    chg5_pct = round(((curr - chg5_base) / chg5_base) * 100, 2) if chg5_base else chg_pct
    vol_lots = round(vols[-1] / 1000)

    info = meta.get(code)
    if info:
        name, cat, sector = info["name"], info["cat"], info["sector"]
    else:
        cat, sector = map_industry("", code)
        name = fallback_name

    # Volume-price & liquidity signal (today vs prior 5-day avg volume + hard 1,000-lot liquidity floor)
    vol_signal = ""
    low_liquidity = vol_lots < 1000
    vol_drought = False
    vol_ratio = 1.0
    if len(vols) >= 6:
        avg5_vol = sum(vols[-6:-1]) / 5.0
        if avg5_vol > 0:
            ratio = vols[-1] / avg5_vol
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

    # Guard against leveraged/inverse ETFs, limit-up chasing, and 5-day overheated surge (> +15%)
    lev_inv = is_leveraged_or_inverse_etf(code, name)
    if lev_inv:
        vol_signal = "⚠️ 槓桿/反向ETF"
    elif chg_pct >= 8.5 and "⚠️" not in vol_signal:
        vol_signal = f"⚠️ 短線急漲 (+{chg_pct:.1f}%)"
    elif chg5_pct > 15.0 and "⚠️" not in vol_signal:
        vol_signal = f"⚠️ 5日已大漲 (+{chg5_pct:.1f}%)"

    ma10 = calc_ma(closes, 10)
    ma20 = calc_ma(closes, 20)
    ma60 = calc_ma(closes, 60)
    ma240 = calc_ma(closes, 240)
    rsi = calc_rsi(closes, 6)
    k_val, d_val = calc_kd(closes, highs, lows, 9)

    recent_slice = closes[-20:]
    short_slice = closes[-10:]
    recent_low, short_low, recent_high, short_high = min(recent_slice), min(short_slice), max(recent_slice), max(short_slice)
    vol_pct = min(0.08, max(0.015, ((recent_high - recent_low) / recent_low) * 0.25)) if recent_low > 0 else 0.025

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

    etf_mode = code.startswith("00") or sector == "ETF"
    rev_entry = None if etf_mode else (rev_map or {}).get(code)
    rev_yoy = rev_entry["revYoY"] if rev_entry else None
    rev_month = rev_entry["revMonth"] if rev_entry else ""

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

    # Penalties & fundamental check: below 60MA (-15), low liquidity (-20), leveraged/inverse ETF (-15), revYoY (+/-5)
    if ma60 and curr < ma60:
        score -= 15
    if low_liquidity or vol_drought:
        score -= 20
    if lev_inv:
        score -= 15
    if rev_yoy is not None:
        if rev_yoy >= 10.0:
            score += 5
        elif rev_yoy <= -20.0:
            score -= 5

    score = min(100, max(10, round(score)))
    if low_liquidity or vol_drought:
        score = min(score, 59)

    reasons = []
    if ma240:
        reasons.append(f"站穩年線 ({ma240}) 之上" if curr >= ma240 else f"位於年線 ({ma240}) 下方築底")
    if ma60:
        reasons.append(f"守住季線 ({ma60}) 支撐" if curr >= ma60 else f"回測季線 ({ma60}) 下方")
    reasons.append(f"KD 黃金交叉 ({k_val}/{d_val})" if k_val > d_val else f"KD 偏弱整理 ({k_val}/{d_val})")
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

    # Momentum / Breakout pre-score (chip bonus/filter added after T86/TPEx chip fetch)
    day_range = highs[-1] - lows[-1]
    close_pos = ((curr - lows[-1]) / day_range) if day_range > 0 else 1.0
    breakout_stop = min(round(curr * 0.96, 1), round(max(ma10 or (curr * 0.94), curr * 0.94), 1))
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
    mom_reasons = []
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

        if rev_yoy is not None:
            if rev_yoy >= 10.0:
                mom_score += 5
            elif rev_yoy <= -20.0:
                mom_score -= 5

    return {
        "code": code,
        "name": name,
        "market": market,
        "cat": cat,
        "sector": sector,
        "etfMode": etf_mode,
        "price": curr,
        "chg": chg,
        "chgPct": chg_pct,
        "chg5Pct": chg5_pct,
        "revYoY": rev_yoy,
        "revMonth": rev_month,
        "volumeLots": vol_lots,
        "volRatio": vol_ratio,
        "volSignal": vol_signal,
        "aboveMa20": bool(ma20 and curr >= ma20),
        "lastDate": rows[-1]["date"],
        "historyDates": [r["date"] for r in rows[-90:]],
        "historyCloses": [round(float(r["close"]), 2) for r in rows[-90:]],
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
        "chipNet5": 0,
        "breakoutReasons": " · ".join(mom_reasons[:3]),
        "score": score,
        "trendLabel": trend_label,
        "reasonText": " · ".join(reasons[:3]),
    }


def apply_t86_chip_filter(results, chips_by_code):
    """將證交所 T86 近 5 日外資＋投信合計買賣超納入低接扣分與突破順風加分（缺資料時轉強候補強制淘汰）"""
    chips_map = chips_by_code or {}
    for item in results:
        ch = chips_map.get(item["code"])
        f5 = sum(ch.get("f", [])) if ch else 0
        t5 = sum(ch.get("t", [])) if ch else 0
        net5 = f5 + t5
        item["chipNet5"] = net5
        vol_lots = max(1, int(item.get("volumeLots", 0)))
        heavy_sell = net5 <= -1000 and abs(net5) >= vol_lots * 0.5

        # 1) 穩健低接扣分與警示
        if heavy_sell:
            item["score"] = max(10, int(item["score"]) - 10)
            if "⚠️" not in str(item.get("volSignal", "")):
                item["volSignal"] = f"⚠️ 法人近5日賣超 ({net5}張)"
            if "法人近5日賣超" not in item.get("reasonText", ""):
                item["reasonText"] = (item.get("reasonText", "") + f" · ⚠️ 法人近5日賣超 ({net5}張)").strip(" ·")

        # 2) 強勢突破法人順風評分（重賣超直接取消；轉強候補強制要求達實質買超門檻）
        meaningful_buy = net5 >= max(200, int(vol_lots * 0.015))
        if item.get("isBreakout"):
            if heavy_sell or (item.get("breakoutTier") == "CANDIDATE" and not meaningful_buy):
                item["isBreakout"] = False
                item["breakoutTier"] = ""
                item["momentumScore"] = 0
            else:
                ms = int(item.get("momentumScore", 0))
                if f5 > 0 and t5 > 0 and meaningful_buy:
                    ms += 25
                    chip_note = "外資投信近 5 日同步買超"
                elif meaningful_buy:
                    ms += 18
                    chip_note = f"法人近 5 日淨買超 (+{net5}張)"
                else:
                    ms += 10
                    chip_note = "法人近 5 日籌碼中性"
                item["momentumScore"] = min(100, max(10, ms))
                br_txt = item.get("breakoutReasons", "")
                item["breakoutReasons"] = (br_txt + " · " + chip_note).strip(" ·")


def fetch_macro_snapshot(now_tw):
    start_35 = (now_tw - timedelta(days=35)).strftime("%Y-%m-%d")
    start_14 = (now_tw - timedelta(days=14)).strftime("%Y-%m-%d")
    macro = {}

    # 1. TAIEX + Margin Balance (15 trading days)
    taiex_rows = []
    try:
        r = requests.get(
            f"https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockPrice&data_id=TAIEX&start_date={start_35}",
            timeout=20,
        )
        taiex_rows = [
            x for x in r.json().get("data", []) if float(x.get("close", 0)) > 0 and x.get("date")
        ]
        taiex_rows.sort(key=lambda x: x["date"])
    except Exception:
        pass

    margin_map = {}
    try:
        r = requests.get(
            f"https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockTotalMarginPurchaseShortSale&start_date={start_35}",
            timeout=20,
        )
        for row in r.json().get("data", []):
            if row.get("date") and row.get("name") == "MarginPurchaseMoney" and float(row.get("TodayBalance", 0)) > 0:
                raw_val = float(row["TodayBalance"])
                billion_val = raw_val / 1e8 if raw_val > 1e10 else raw_val / 1e5
                margin_map[row["date"]] = round(billion_val, 2)
    except Exception:
        pass

    if taiex_rows:
        last_t = taiex_rows[-1]
        macro["taiexClose"] = float(last_t["close"])
        macro["taiexSpread"] = float(last_t.get("spread", 0) or 0)
        macro["taiexMoneyBillion"] = round(float(last_t.get("Trading_money", 0) or 0) / 1e8, 1)
        macro["latestMarketDate"] = last_t["date"]

        recent15 = taiex_rows[-15:]
        dates = [x["date"] for x in recent15]
        closes = [float(x["close"]) for x in recent15]
        last_m = None
        margins = []
        for d in dates:
            if d in margin_map:
                last_m = margin_map[d]
            margins.append(last_m)
        macro["taiexSeries"] = {
            "dates": dates,
            "labels": [d[5:] for d in dates],
            "closes": closes,
            "marginBillion": margins,
        }

    # 2. TX Futures (Day & Night)
    try:
        r = requests.get(
            f"https://api.finmindtrade.com/api/v4/data?dataset=TaiwanFuturesDaily&data_id=TX&start_date={start_14}",
            timeout=20,
        )
        valid_tx = [
            x
            for x in r.json().get("data", [])
            if float(x.get("close", 0)) > 0 and "/" not in str(x.get("contract_date", ""))
        ]

        def pick_latest(rows):
            if not rows:
                return None
            max_d = max(x["date"] for x in rows)
            same_day = [x for x in rows if x["date"] == max_d]
            same_day.sort(key=lambda x: float(x.get("volume", 0) or 0), reverse=True)
            return same_day[0]

        day_last = pick_latest([x for x in valid_tx if x.get("trading_session") in ("position", "", None)])
        if day_last:
            tx_c = float(day_last["close"])
            macro["txClose"] = tx_c
            macro["txDaySpread"] = float(day_last.get("spread", 0) or 0)
            macro["txDayDate"] = day_last["date"]
            if "taiexClose" in macro and macro.get("latestMarketDate") == day_last["date"]:
                macro["txSpread"] = round(tx_c - macro["taiexClose"], 2)

        night_last = pick_latest([x for x in valid_tx if x.get("trading_session") == "after_market"])
        if night_last:
            macro["txNightClose"] = float(night_last["close"])
            macro["txNightSpread"] = float(night_last.get("spread", 0) or 0)
            macro["txNightDate"] = night_last["date"]
    except Exception:
        pass

    # 3. USD/TWD Exchange Rate
    try:
        r = requests.get(
            f"https://api.finmindtrade.com/api/v4/data?dataset=TaiwanExchangeRate&data_id=USD&start_date={start_14}",
            timeout=20,
        )
        fx_rows = sorted([x for x in r.json().get("data", []) if x.get("date")], key=lambda x: x["date"])
        if fx_rows:
            last_fx = fx_rows[-1]
            sb = float(last_fx.get("spot_buy", 0) or 0)
            ss = float(last_fx.get("spot_sell", 0) or 0)
            if sb > 0 and ss > 0:
                macro["usdTwd"] = round((sb + ss) / 2.0, 3)
                macro["fxSpotBuy"] = sb
                macro["fxSpotSell"] = ss
                macro["fxDate"] = last_fx["date"]
    except Exception:
        pass

    # 4. Market-wide Institutional Investors (15 trading days)
    try:
        r = requests.get(
            f"https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockTotalInstitutionalInvestors&start_date={start_35}",
            timeout=20,
        )
        by_date = {}
        for row in r.json().get("data", []):
            d = row.get("date")
            if not d:
                continue
            if d not in by_date:
                by_date[d] = {"foreign": 0.0, "trust": 0.0, "dealer": 0.0}
            net_b = (float(row.get("buy", 0) or 0) - float(row.get("sell", 0) or 0)) / 1e8
            name = row.get("name", "")
            if "Foreign" in name:
                by_date[d]["foreign"] += net_b
            elif "Investment_Trust" in name:
                by_date[d]["trust"] += net_b
            elif "Dealer" in name:
                by_date[d]["dealer"] += net_b
        dates = sorted(by_date.keys())[-15:]
        if dates:
            foreign = [round(by_date[d]["foreign"], 2) for d in dates]
            trust = [round(by_date[d]["trust"], 2) for d in dates]
            dealer = [round(by_date[d]["dealer"], 2) for d in dates]
            total = [round(foreign[i] + trust[i] + dealer[i], 2) for i in range(len(dates))]
            macro["marketChips"] = {
                "dates": dates,
                "labels": [d[5:] for d in dates],
                "foreign": foreign,
                "trust": trust,
                "dealer": dealer,
                "total": total,
            }
    except Exception:
        pass

    return macro


def _parse_tw_int(val):
    try:
        return int(str(val).replace(",", "").strip())
    except Exception:
        return 0


def _is_stock_or_etf_code(code):
    if not code:
        return False
    if len(code) <= 5:
        return True
    return len(code) == 6 and code.startswith("00")


def fetch_twse_t86_5days(now_tw):
    """抓取證交所 T86 近 5 個交易日全市場個股三大法人買賣超（單位：張，0 FinMind 額度）"""
    headers = {"User-Agent": "Mozilla/5.0"}
    dates_asc = []
    day_maps = {}

    for offset in range(0, 15):
        if len(dates_asc) >= 5:
            break
        d = now_tw - timedelta(days=offset)
        if d.weekday() >= 5:
            continue
        ymd = d.strftime("%Y%m%d")
        mmdd = d.strftime("%m-%d")
        try:
            url = f"https://www.twse.com.tw/rwd/zh/fund/T86?date={ymd}&selectType=ALL&response=json"
            r = requests.get(url, headers=headers, timeout=20)
            if not r.ok:
                continue
            payload = r.json()
            if payload.get("stat") != "OK" or not payload.get("data") or not payload.get("fields"):
                continue
            fields = payload["fields"]
            idx_code = next((i for i, h in enumerate(fields) if "代號" in h), 0)
            idx_f1 = next((i for i, h in enumerate(fields) if "外陸資買賣超股數" in h), None)
            idx_f2 = next((i for i, h in enumerate(fields) if "外資自營商買賣超股數" in h), None)
            idx_t = next((i for i, h in enumerate(fields) if "投信買賣超股數" in h), None)
            idx_d_sum = next((i for i, h in enumerate(fields) if h.strip() == "自營商買賣超股數"), None)
            idx_d1 = next((i for i, h in enumerate(fields) if "自營商買賣超股數(自行買賣)" in h), None)
            idx_d2 = next((i for i, h in enumerate(fields) if "自營商買賣超股數(避險)" in h), None)

            day_dict = {}
            for row in payload["data"]:
                if not row or len(row) <= idx_code:
                    continue
                code = str(row[idx_code]).strip().upper()
                if not _is_stock_or_etf_code(code):
                    continue
                f_shares = (_parse_tw_int(row[idx_f1]) if idx_f1 is not None else 0) + (_parse_tw_int(row[idx_f2]) if idx_f2 is not None else 0)
                t_shares = _parse_tw_int(row[idx_t]) if idx_t is not None else 0
                if idx_d_sum is not None:
                    d_shares = _parse_tw_int(row[idx_d_sum])
                else:
                    d_shares = (_parse_tw_int(row[idx_d1]) if idx_d1 is not None else 0) + (_parse_tw_int(row[idx_d2]) if idx_d2 is not None else 0)
                day_dict[code] = (round(f_shares / 1000), round(t_shares / 1000), round(d_shares / 1000))

            if day_dict:
                dates_asc.append(mmdd)
                day_maps[mmdd] = day_dict
        except Exception:
            pass
        time.sleep(0.3)

    if not dates_asc:
        return [], {}

    dates_asc.reverse()
    all_codes = set()
    for dm in day_maps.values():
        all_codes.update(dm.keys())

    chips_by_code = {}
    for code in sorted(all_codes):
        f_arr = [day_maps[dt].get(code, (0, 0, 0))[0] for dt in dates_asc]
        t_arr = [day_maps[dt].get(code, (0, 0, 0))[1] for dt in dates_asc]
        d_arr = [day_maps[dt].get(code, (0, 0, 0))[2] for dt in dates_asc]
        if any(f_arr) or any(t_arr) or any(d_arr):
            chips_by_code[code] = {"f": f_arr, "t": t_arr, "d": d_arr}

    return dates_asc, chips_by_code


def fetch_tpex_chips_5days(tpex_codes, chips_dates, now_tw):
    """補抓上櫃前 20 檔的近 5 個交易日三大法人買賣超（單位：張，對齊 TWSE chips_dates）"""
    if not tpex_codes or not chips_dates:
        return {}
    start_14 = (now_tw - timedelta(days=16)).strftime("%Y-%m-%d")
    out = {}
    for code in tpex_codes:
        try:
            url = f"https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockInstitutionalInvestorsBuySell&data_id={code}&start_date={start_14}"
            r = requests.get(url, timeout=12)
            if not r.ok:
                continue
            by_mmdd = {}
            for row in r.json().get("data", []):
                d = str(row.get("date", ""))
                if len(d) < 10:
                    continue
                mmdd = d[5:10]
                if mmdd not in by_mmdd:
                    by_mmdd[mmdd] = [0.0, 0.0, 0.0]
                net_shares = float(row.get("buy", 0) or 0) - float(row.get("sell", 0) or 0)
                nm = str(row.get("name", ""))
                if "Foreign" in nm:
                    by_mmdd[mmdd][0] += net_shares
                elif "Investment_Trust" in nm:
                    by_mmdd[mmdd][1] += net_shares
                elif "Dealer" in nm:
                    by_mmdd[mmdd][2] += net_shares
            f_arr = [round(by_mmdd.get(dt, [0.0, 0.0, 0.0])[0] / 1000) for dt in chips_dates]
            t_arr = [round(by_mmdd.get(dt, [0.0, 0.0, 0.0])[1] / 1000) for dt in chips_dates]
            d_arr = [round(by_mmdd.get(dt, [0.0, 0.0, 0.0])[2] / 1000) for dt in chips_dates]
            if any(f_arr) or any(t_arr) or any(d_arr):
                out[code] = {"f": f_arr, "t": t_arr, "d": d_arr}
        except Exception:
            pass
        time.sleep(0.2)
    return out


def main():
    now_tw = datetime.now(TW_TZ)
    start_date = (now_tw - timedelta(days=400)).strftime("%Y-%m-%d")
    meta = fetch_stock_info()
    rev_map = fetch_monthly_revenue_yoy()
    top100_raw = fetch_twse_top100()
    tpex_top20 = fetch_tpex_top20()
    seen_codes = {x["code"] for x in top100_raw}
    pool_raw = list(top100_raw) + [x for x in tpex_top20 if x["code"] not in seen_codes]

    results = []
    for idx, item in enumerate(pool_raw, 1):
        try:
            analyzed = analyze_stock(
                item["code"],
                item["name"],
                meta,
                start_date,
                market=item.get("market", "TWSE"),
                rev_map=rev_map,
            )
            if analyzed:
                analyzed["volumeRank"] = idx
                results.append(analyzed)
        except Exception:
            pass
        time.sleep(0.35)

    total = len(results)
    if total == 0:
        print("Warning: 0 stocks analyzed; preserving existing top100.json without overwriting.")
        return

    macro = fetch_macro_snapshot(now_tw)
    chips_dates, chips_by_code = fetch_twse_t86_5days(now_tw)
    tpex_codes = [x["code"] for x in results if x.get("market") == "TPEX"]
    tpex_chips = fetch_tpex_chips_5days(tpex_codes, chips_dates, now_tw)
    chips_by_code.update(tpex_chips)

    apply_t86_chip_filter(results, chips_by_code)
    results.sort(key=lambda x: (1 if "⚠️" in str(x.get("volSignal", "")) else 0, -x["score"]))

    breadth = {
        "total": total,
        "upCount": sum(1 for x in results if x["chg"] > 0),
        "aboveMa20Count": sum(1 for x in results if x.get("aboveMa20")),
        "avgChgPct": round(sum(x["chgPct"] for x in results) / total, 2) if total else 0.0,
    }
    payload = {
        "updatedAt": now_tw.strftime("%Y-%m-%d %H:%M"),
        "count": total,
        "twseCount": sum(1 for x in results if x.get("market", "TWSE") == "TWSE"),
        "tpexCount": sum(1 for x in results if x.get("market") == "TPEX"),
        "breadth": breadth,
        "macro": macro,
        "chipsDates": chips_dates,
        "chipsByCode": chips_by_code,
        "items": results,
    }
    with open("top100.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"Generated top100.json with {total} stocks (TWSE {payload['twseCount']} + TPEX {payload['tpexCount']}), breadth={breadth}")


if __name__ == "__main__":
    main()