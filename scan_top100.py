import json
import os
import re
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


def clean_sub_sector(industry_str, code):
    if (code and str(code).startswith("00")) or industry_str == "ETF":
        return "ETF"
    s = str(industry_str or "").strip()
    if not s or s in ("大盤", "Index", "其他", "上櫃指數股票型基金(ETF)", "指數投資證券(ETN)"):
        return ""
    alias = {
        "電腦及週邊設備業": "電腦週邊",
        "電子零組件業": "電子零組件",
        "半導體業": "半導體",
        "通信網路業": "通信網路",
        "光電業": "光電",
        "其他電子業": "其他電子",
        "資訊服務業": "資訊服務",
        "電子通路業": "電子通路",
        "電機機械": "電機重電",
        "金融保險業": "金融保險",
        "金融業": "金融保險",
        "航運業": "航運",
        "生技醫療業": "生技醫療",
        "綠能環保": "綠能環保",
        "數位雲端": "數位雲端",
        "居家生活": "居家生活",
        "運動休閒": "運動休閒",
    }
    if s in alias:
        return alias[s]
    if len(s) >= 3 and s.endswith("業"):
        return s[:-1]
    return s


def fetch_stock_info():
    meta = {}
    try:
        r = requests.get("https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockInfo", timeout=20)
        for row in r.json().get("data", []):
            code = str(row.get("stock_id", "")).strip()
            if code:
                raw_ind = row.get("industry_category", "")
                cat, sector = map_industry(raw_ind, code)
                sub_sec = clean_sub_sector(raw_ind, code)
                existing = meta.get(code)
                if not existing or (sub_sec and not existing.get("subSector")):
                    meta[code] = {
                        "name": row.get("stock_name", code),
                        "cat": cat,
                        "sector": sector,
                        "subSector": sub_sec,
                    }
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


def _parse_pos_float(val, allow_zero=False):
    """安全解析正浮點數，缺值、'-'、'N/A' 或不合理值一律回傳 None（防呆絕不變 0）"""
    if val is None:
        return None
    s = str(val).replace(",", "").replace("%", "").strip()
    if not s or s in ("-", "--", "N/A", "NaN", "null"):
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    if allow_zero:
        return round(v, 2) if v >= 0 else None
    return round(v, 2) if v > 0 else None


def _parse_tw_date(raw_str):
    """將民國年（115/12/02、115年12月02日、1151202）或西元年（2026-12-02、20261202）轉為 YYYY-MM-DD"""
    s = str(raw_str or "").strip()
    if not s:
        return ""
    m = re.search(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})", s)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    m = re.search(r"(\d{3})[-/年](\d{1,2})[-/月](\d{1,2})", s)
    if m:
        return f"{int(m.group(1)) + 1911:04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    digits = re.sub(r"\D", "", s)
    if len(digits) == 8 and digits.startswith(("19", "20")):
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    if len(digits) == 7:
        return f"{int(digits[:3]) + 1911:04d}-{digits[3:5]}-{digits[5:7]}"
    return ""


def _is_today_in_period(period_str, today_iso):
    """判斷今日（YYYY-MM-DD）是否落在處置起迄期間內（例如 115/12/01～115/12/14）"""
    s = str(period_str or "").strip()
    if not s:
        return False
    parts = re.split(r"[~～\-至到]+", s)
    dates = [_parse_tw_date(p) for p in parts]
    dates = [d for d in dates if d]
    if len(dates) >= 2:
        return dates[0] <= today_iso <= dates[1]
    if len(dates) == 1:
        return dates[0] == today_iso
    return False


def fetch_valuation_map():
    """全市場 1 次 GET 取得上市＋上櫃本益比(PE)、殖利率(DY)、股價淨值比(PB)（0 FinMind 額度）"""
    val_map = {}
    headers = {"User-Agent": "Mozilla/5.0"}
    # 1) 上市 TWSE BWIBBU_ALL
    try:
        r = requests.get("https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL", headers=headers, timeout=20)
        if r.ok:
            for row in r.json():
                code = str(row.get("Code") or row.get("證券代號") or "").strip().upper()
                if not code:
                    continue
                val_map[code] = {
                    "pe": _parse_pos_float(row.get("PEratio") or row.get("本益比")),
                    "dy": _parse_pos_float(row.get("DividendYield") or row.get("殖利率(%)"), allow_zero=True),
                    "pb": _parse_pos_float(row.get("PBratio") or row.get("股價淨值比")),
                }
    except Exception:
        pass
    # 2) 上櫃 TPEx 本益比/殖利率/股淨比
    try:
        r = requests.get("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis", headers=headers, timeout=20)
        if r.ok:
            for row in r.json():
                code = str(row.get("SecuritiesCompanyCode") or row.get("股票代號") or "").strip().upper()
                if not code or code in val_map:
                    continue
                val_map[code] = {
                    "pe": _parse_pos_float(row.get("PriceEarningRatio") or row.get("本益比")),
                    "dy": _parse_pos_float(row.get("DividendYield") or row.get("YieldRatio") or row.get("殖利率(%)"), allow_zero=True),
                    "pb": _parse_pos_float(row.get("PriceBookRatio") or row.get("股價淨值比")),
                }
    except Exception:
        pass
    return val_map


def fetch_ex_div_info(now_tw):
    """全市場免費查詢上市＋上櫃『今日除權息集合』與『近 15 個交易日（約 23 日曆天）除權息缺口表』（0 FinMind 額度）"""
    today_iso = now_tw.strftime("%Y-%m-%d")
    today_ymd = now_tw.strftime("%Y%m%d")
    start_dt = now_tw - timedelta(days=23)
    start_iso = start_dt.strftime("%Y-%m-%d")
    start_ymd = start_dt.strftime("%Y%m%d")
    ex_today_set = set()
    recent_ex_map = {}
    headers = {"User-Agent": "Mozilla/5.0"}

    def _record_ex(code, d_iso, gap_val):
        if not code or not d_iso:
            return
        if d_iso == today_iso:
            ex_today_set.add(code)
        if start_iso <= d_iso <= today_iso:
            prev_rec = recent_ex_map.get(code)
            g = round(float(gap_val), 2) if (gap_val is not None and gap_val > 0) else 0.0
            if not prev_rec or d_iso >= prev_rec["date"]:
                recent_ex_map[code] = {"date": d_iso, "gap": g}

    # 1) 上市近 23 日除權息計算結果表（TWSE RWD TWT49U，1 次 GET 同時拿今日與近 15 交易日息值缺口）
    try:
        url = f"https://www.twse.com.tw/rwd/zh/exRight/TWT49U?startDate={start_ymd}&endDate={today_ymd}&response=json"
        r = requests.get(url, headers=headers, timeout=18)
        if r.ok:
            payload = r.json()
            if payload.get("stat") == "OK":
                fields = payload.get("fields") or []
                idx_date = next((i for i, h in enumerate(fields) if "日期" in str(h)), 0)
                idx_code = next((i for i, h in enumerate(fields) if "代號" in str(h)), 1)
                idx_before = next((i for i, h in enumerate(fields) if "前收盤價" in str(h)), None)
                idx_ref = next((i for i, h in enumerate(fields) if "除權息參考價" in str(h) or "參考價" in str(h)), None)
                idx_val = next((i for i, h in enumerate(fields) if "權值+息值" in str(h) or "息值" in str(h)), None)
                for row in payload.get("data") or []:
                    if not row or len(row) <= max(idx_date, idx_code):
                        continue
                    code = str(row[idx_code]).strip().upper()
                    d_iso = _parse_tw_date(row[idx_date])
                    gap = None
                    if idx_before is not None and idx_ref is not None and len(row) > max(idx_before, idx_ref):
                        b_px = _parse_pos_float(row[idx_before])
                        r_px = _parse_pos_float(row[idx_ref])
                        if b_px and r_px and b_px > r_px:
                            gap = round(b_px - r_px, 2)
                    if gap is None and idx_val is not None and len(row) > idx_val:
                        gap = _parse_pos_float(row[idx_val])
                    _record_ex(code, d_iso, gap)
    except Exception:
        pass

    # 2) 上櫃近 23 日除權息計算結果表（TPEx exDailyQ）
    try:
        tpex_start = f"{start_dt.year - 1911}/{start_dt.month:02d}/{start_dt.day:02d}"
        tpex_end = f"{now_tw.year - 1911}/{now_tw.month:02d}/{now_tw.day:02d}"
        u_tpex = f"https://www.tpex.org.tw/www/zh-tw/bulletin/exDailyQ?startDate={tpex_start}&endDate={tpex_end}&response=json"
        r2 = requests.get(u_tpex, headers=headers, timeout=18)
        if r2.ok:
            p2 = r2.json()
            tables = p2.get("tables") or []
            rows2 = (tables[0].get("data") if tables else None) or p2.get("aaData") or []
            fields2 = (tables[0].get("fields") if tables else None) or []
            idx_d2 = next((i for i, h in enumerate(fields2) if "日期" in str(h)), 0)
            idx_c2 = next((i for i, h in enumerate(fields2) if "代號" in str(h)), 1)
            idx_b2 = next((i for i, h in enumerate(fields2) if "前一日收盤" in str(h) or "前收盤" in str(h)), 3)
            idx_r2 = next((i for i, h in enumerate(fields2) if "除權息參考價" in str(h) or "參考價" in str(h)), 4)
            for row in rows2:
                if not row or len(row) <= max(idx_d2, idx_c2):
                    continue
                code = str(row[idx_c2]).strip().upper()
                d_iso = _parse_tw_date(row[idx_d2])
                gap = None
                if len(row) > max(idx_b2, idx_r2):
                    b_px = _parse_pos_float(row[idx_b2])
                    r_px = _parse_pos_float(row[idx_r2])
                    if b_px and r_px and b_px > r_px:
                        gap = round(b_px - r_px, 2)
                _record_ex(code, d_iso, gap)
    except Exception:
        pass

    # 3) 上市預告表 + 上櫃當日與預告表（OpenAPI List 補充今日除息）
    endpoints = [
        ("https://openapi.twse.com.tw/v1/exchangeReport/TWT48U_ALL", ["Code", "股票代號"], ["Date", "除權息日期"], ["CashDividend", "現金股利"]),
        ("https://www.tpex.org.tw/openapi/v1/tpex_exright_daily", ["SecuritiesCompanyCode", "股票代號"], ["Date", "除權息日期"], ["CashDividend", "除息參考價"]),
        ("https://www.tpex.org.tw/openapi/v1/tpex_exright_prepost", ["SecuritiesCompanyCode", "股票代號"], ["ExRrightsExDividendDate", "ExRightsExDividendDate", "Date"], ["CashDividend"]),
    ]
    for url, code_keys, date_keys, div_keys in endpoints:
        try:
            r = requests.get(url, headers=headers, timeout=18)
            if not r.ok:
                continue
            rows = r.json()
            if not isinstance(rows, list):
                continue
            for row in rows:
                code = ""
                for ck in code_keys:
                    if row.get(ck):
                        code = str(row.get(ck)).strip().upper()
                        break
                if not code:
                    continue
                gap_v = None
                for vk in div_keys:
                    if row.get(vk) is not None:
                        gap_v = _parse_pos_float(row.get(vk))
                        if gap_v:
                            break
                for dk in date_keys:
                    d_iso = _parse_tw_date(row.get(dk)) if row.get(dk) else ""
                    if d_iso:
                        _record_ex(code, d_iso, gap_v)
                        break
        except Exception:
            continue
    return ex_today_set, recent_ex_map


def fetch_disposition_set(now_tw):
    """全市場 1 次 GET 取得上市＋上櫃現行處置股集合（防新手踩入 5/20 分盤流動性陷阱）"""
    today_iso = now_tw.strftime("%Y-%m-%d")
    disp_set = set()
    headers = {"User-Agent": "Mozilla/5.0"}
    # 1) 上市處置有價證券
    try:
        r = requests.get("https://www.twse.com.tw/rwd/zh/announcement/punish?response=json", headers=headers, timeout=18)
        if r.ok:
            payload = r.json()
            fields = payload.get("fields") or []
            idx_code = next((i for i, h in enumerate(fields) if "代號" in str(h)), None)
            idx_period = next((i for i, h in enumerate(fields) if "處置起迄時間" in str(h) or "期間" in str(h)), None)
            if idx_code is not None:
                for row in payload.get("data") or []:
                    if not row or len(row) <= idx_code:
                        continue
                    code = str(row[idx_code]).strip().upper()
                    period = str(row[idx_period]) if (idx_period is not None and len(row) > idx_period) else ""
                    if code and (not period or _is_today_in_period(period, today_iso)):
                        disp_set.add(code)
    except Exception:
        pass
    # 2) 上櫃處置有價證券
    try:
        r = requests.get("https://www.tpex.org.tw/openapi/v1/tpex_disposal_information", headers=headers, timeout=18)
        if r.ok:
            rows = r.json()
            if isinstance(rows, list):
                for row in rows:
                    code = str(row.get("SecuritiesCompanyCode") or row.get("股票代號") or "").strip().upper()
                    period = str(row.get("DispositionPeriod") or row.get("處置起迄時間") or "")
                    if code and (not period or _is_today_in_period(period, today_iso)):
                        disp_set.add(code)
    except Exception:
        pass
    return disp_set


def calc_vol_peak_high(highs, vols, lookback=60):
    """純重用既有的日線陣列，計算近 60 個交易日單日最大成交量當天的最高價（前波套牢壓力區，0 網路請求）"""
    if not highs or not vols:
        return None
    n = min(len(highs), len(vols), lookback)
    if n <= 0:
        return None
    h_slice = highs[-n:]
    v_slice = vols[-n:]
    max_vol = max(v_slice)
    if max_vol <= 0:
        return None
    peak_idx = max(range(n), key=lambda i: v_slice[i])
    return round(float(h_slice[peak_idx]), 2)


def calc_key_bull_low(opens, closes, lows, vols, lookback=20):
    """純重用既有的日線陣列，抓近 20 個交易日內最近一根「量 > 前5日均量1.5倍 且 實體紅K漲幅 >= 3%」的當日最低價（0 網路請求）"""
    if not opens or not closes or not lows or not vols:
        return None
    n = min(len(opens), len(closes), len(lows), len(vols))
    if n < 6:
        return None
    start_idx = max(5, n - lookback)
    for i in range(n - 1, start_idx - 1, -1):
        prev5_avg = sum(vols[i - 5:i]) / 5.0
        o = opens[i]
        c = closes[i]
        if prev5_avg <= 0 or o <= 0:
            continue
        if vols[i] > prev5_avg * 1.5 and c > o and ((c - o) / o) >= 0.03:
            return round(float(lows[i]), 2)
    return None


def calc_atr(highs, lows, closes, period=14):
    """純重用既有日線陣列，計算近 14 日平均真實波幅 ATR(14)（0 網路請求）"""
    if not highs or not lows or not closes:
        return None
    n = min(len(highs), len(lows), len(closes))
    if n < 2:
        return None
    trs = []
    for i in range(1, n):
        h, l, prev_c = float(highs[i]), float(lows[i]), float(closes[i - 1])
        if h <= 0 or l <= 0 or prev_c <= 0:
            continue
        tr = max(h - l, abs(h - prev_c), abs(l - prev_c))
        trs.append(tr)
    if len(trs) < min(5, period):
        return None
    window = trs[-period:] if len(trs) >= period else trs
    return round(sum(window) / len(window), 2)


def calc_rs_bonus(rs5, rs20, chg_pct, taiex_last_chg, etf_mode):
    """v6.1 相對大盤強弱溫和加減分（非 ETF 適用；ETF 僅記錄數值不扣分）"""
    if etf_mode:
        return 0, ""
    is_resilient = (taiex_last_chg is not None and taiex_last_chg <= -0.8 and chg_pct >= 0)
    if (rs5 is not None and rs20 is not None and rs5 >= 2.0 and rs20 >= 3.0) or is_resilient:
        tag = "逆勢抗跌" if is_resilient else f"相對強勢 (RS20 {rs20:+.1f}%)"
        return 6, tag
    if (rs20 is not None and rs20 >= 3.0) or (rs5 is not None and rs5 >= 3.0):
        return 3, ""
    if rs5 is not None and rs20 is not None and rs5 <= -3.0 and rs20 <= -5.0:
        return -5, ""
    return 0, ""


def analyze_stock(code, fallback_name, meta, start_date, market="TWSE", rev_map=None, val_map=None, ex_div_set=None, recent_ex_map=None, disp_set=None, market_bench=None):
    url = f"https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockPrice&data_id={code}&start_date={start_date}"
    r = requests.get(url, timeout=15)
    rows = [x for x in r.json().get("data", []) if float(x.get("close", 0)) > 0 and x.get("date")]
    rows.sort(key=lambda x: x["date"])
    if len(rows) < 10:
        return None

    opens = [float(x.get("open") or x["close"]) for x in rows]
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
    chg20_base = closes[-21] if len(closes) >= 21 else closes[0]
    chg20_pct = round(((curr - chg20_base) / chg20_base) * 100, 2) if chg20_base else chg5_pct
    vol_lots = round(vols[-1] / 1000)

    info = meta.get(code)
    if info:
        name, cat, sector, sub_sector = info["name"], info["cat"], info["sector"], info.get("subSector", "")
    else:
        cat, sector = map_industry("", code)
        sub_sector = "ETF" if cat == "ETF" else ""
        name = fallback_name
    avg_vol5_lots = round((sum(vols[-5:]) / min(5, len(vols))) / 1000, 1) if vols else float(vol_lots)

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

    ma5 = calc_ma(closes, 5)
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
    val_entry = (val_map or {}).get(code) or {}
    pe_val = None if etf_mode else val_entry.get("pe")
    dy_val = val_entry.get("dy")
    pb_val = None if etf_mode else val_entry.get("pb")
    has_val_universe = bool(val_map and len(val_map) > 100)
    is_no_pe = bool((not etf_mode) and has_val_universe and (pe_val is None))
    vol_peak_60 = calc_vol_peak_high(highs, vols, lookback=60)
    vol_peak_dist_pct = round(((vol_peak_60 - curr) / curr) * 100, 2) if (vol_peak_60 and curr > 0) else None
    key_bull_low_20 = calc_key_bull_low(opens, closes, lows, vols, lookback=20)
    atr14 = calc_atr(highs, lows, closes, period=14)
    atr_pct = round((atr14 / curr) * 100, 2) if (atr14 and curr > 0) else None
    atr_stop = None if (etf_mode or not atr14) else round(max(0.1, curr - 1.5 * atr14), 1)
    high_swing = (not etf_mode) and (atr_pct is not None and atr_pct >= 5.5)
    bench = market_bench or {}
    taiex_chg5 = bench.get("taiexChg5Pct")
    taiex_chg20 = bench.get("taiexChg20Pct")
    taiex_last_chg = bench.get("taiexLastChgPct")
    rs5 = round(chg5_pct - taiex_chg5, 2) if taiex_chg5 is not None else None
    rs20 = round(chg20_pct - taiex_chg20, 2) if taiex_chg20 is not None else None
    rs_bonus, rs_tag = calc_rs_bonus(rs5, rs20, chg_pct, taiex_last_chg, etf_mode)
    is_ex_div_today = code in (ex_div_set or set())
    recent_ex_div = (recent_ex_map or {}).get(code)
    is_disposition = code in (disp_set or set())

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

    # 策略 A 止跌承接濾網：當日收紅 K (收 > 開) 或 長下影線 >= 0.4，給予 +5 分
    curr_open = opens[-1]
    curr_high = highs[-1]
    curr_low = lows[-1]
    lower_shadow_ratio = ((min(curr_open, curr) - curr_low) / (curr_high - curr_low)) if curr_high > curr_low else 0.0
    has_support_candle = (curr > curr_open) or (lower_shadow_ratio >= 0.4)
    if has_support_candle:
        score += 5

    # v6.1 相對大盤強弱溫和加減分（置於低流動性 59 分上限前，絕不突破低量上限）
    score += rs_bonus

    score = min(100, max(10, round(score)))
    if low_liquidity or vol_drought:
        score = min(score, 59)

    reasons = []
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

        # v6.1 相對大盤強弱加減分 ＋ 前波大量套牢壓力過濾
        mom_score += rs_bonus
        if rs_tag:
            mom_reasons.append(rs_tag)
        if vol_peak_dist_pct is not None and 0.5 <= vol_peak_dist_pct <= 5.0:
            mom_score -= 8
            mom_reasons.append(f"⚠️ 緊鄰前波壓力 (+{vol_peak_dist_pct:.1f}%)")
        elif vol_peak_dist_pct is not None and vol_peak_dist_pct <= 0:
            mom_reasons.append("已過前波套牢")

    # 確保所有 ⚠️ 警示項目絕不被截斷（供前端/日報排序與避雷分組）
    warn_mom = [x for x in mom_reasons if "⚠️" in x]
    normal_mom = [x for x in mom_reasons if "⚠️" not in x]
    kept_mom = (normal_mom[: max(1, 4 - len(warn_mom))] + warn_mom)[:4]

    return {
        "code": code,
        "name": name,
        "market": market,
        "cat": cat,
        "sector": sector,
        "subSector": sub_sector or sector,
        "etfMode": etf_mode,
        "price": curr,
        "chg": chg,
        "chgPct": chg_pct,
        "chg5Pct": chg5_pct,
        "chg20Pct": chg20_pct,
        "rs5": rs5,
        "rs20": rs20,
        "revYoY": rev_yoy,
        "revMonth": rev_month,
        "pe": pe_val,
        "dy": dy_val,
        "pb": pb_val,
        "volPeak60": vol_peak_60,
        "volPeakDistPct": vol_peak_dist_pct,
        "keyBullLow20": key_bull_low_20,
        "atr14": atr14,
        "atrPct": atr_pct,
        "atrStop": atr_stop,
        "highSwing": high_swing,
        "isExDivToday": is_ex_div_today,
        "recentExDiv": recent_ex_div,
        "isDisposition": is_disposition,
        "isNoPe": is_no_pe,
        "marginNet5": None,
        "isMarginKnife": False,
        "avgVol5Lots": avg_vol5_lots,
        "volumeLots": vol_lots,
        "volRatio": vol_ratio,
        "volSignal": vol_signal,
        "aboveMa20": bool(ma20 and curr >= ma20),
        "lastDate": rows[-1]["date"],
        "historyDates": [r["date"] for r in rows[-90:]],
        "historyCloses": [round(float(r["close"]), 2) for r in rows[-90:]],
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
        "chipNet5": 0,
        "breakoutReasons": " · ".join(kept_mom),
        "score": score,
        "trendLabel": trend_label,
        "reasonText": " · ".join(reasons[:4]),
    }


def evaluate_margin_knife(net5, margin_net5, curr_px, avg_vol5_lots, etf_mode=False):
    """v6.3 融資接刀純標記判定（不扣分、不改排序）：
    非 ETF + 近 5 日外資投信合計賣超 (net5 < 0) + 近 5 日融資淨增 (>=400張 或 金額>=2,500萬元) + 佔 5 日均量 >= 10%
    """
    if etf_mode or margin_net5 is None:
        return False
    if net5 >= 0 or margin_net5 <= 0:
        return False
    avg5 = float(avg_vol5_lots or 0)
    if avg5 <= 0 or (margin_net5 / avg5) < 0.10:
        return False
    margin_amt = margin_net5 * 1000.0 * float(curr_px or 0)
    return bool(margin_net5 >= 400 or margin_amt >= 25_000_000)


def apply_t86_chip_filter(results, chips_by_code, margin_net5_map=None):
    """將證交所 T86 近 5 日外資＋投信合計買賣超納入低接扣分與突破順風加分（缺資料時轉強候補強制淘汰）"""
    chips_map = chips_by_code or {}
    m_map = margin_net5_map or {}
    for item in results:
        ch = chips_map.get(item["code"])
        f5 = sum(ch.get("f", [])) if ch else 0
        t5 = sum(ch.get("t", [])) if ch else 0
        net5 = f5 + t5
        item["chipNet5"] = net5
        m_net5 = m_map.get(item["code"])
        item["marginNet5"] = m_net5
        item["isMarginKnife"] = evaluate_margin_knife(
            net5=net5,
            margin_net5=m_net5,
            curr_px=item.get("price"),
            avg_vol5_lots=item.get("avgVol5Lots") or item.get("volumeLots"),
            etf_mode=bool(item.get("etfMode")),
        )
        vol_lots = max(1, int(item.get("volumeLots", 0)))
        heavy_sell = net5 <= -1000 and abs(net5) >= vol_lots * 0.5

        # 1) 穩健低接扣分與警示
        if heavy_sell:
            item["score"] = max(10, int(item["score"]) - 10)
            if "⚠️" not in str(item.get("volSignal", "")):
                item["volSignal"] = f"⚠️ 法人近5日賣超 ({net5}張)"
            if "法人近5日賣超" not in item.get("reasonText", ""):
                item["reasonText"] = (item.get("reasonText", "") + f" · ⚠️ 法人近5日賣超 ({net5}張)").strip(" ·")

        # 2) 強勢突破法人順風評分（重賣超直接取消；金額制 >= 3,000 萬元且達當日量 1.5% 占比門檻）
        curr_px = float(item.get("price") or 0)
        net5_amt = net5 * 1000.0 * curr_px
        meaningful_buy = (net5_amt >= 30_000_000) and (net5 >= max(10, int(vol_lots * 0.015)))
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


def fetch_inst_detail_bfi82u(now_tw):
    """全市場 1 次 GET 抓取證交所 BFI82U 當日三大法人買進／賣出／差額明細（含自營商自行買賣與避險拆分，單位：億元）"""
    headers = {"User-Agent": "Mozilla/5.0"}
    for offset in range(0, 7):
        d = now_tw - timedelta(days=offset)
        if d.weekday() >= 5:
            continue
        ymd = d.strftime("%Y%m%d")
        iso = d.strftime("%Y-%m-%d")
        try:
            url = f"https://www.twse.com.tw/rwd/zh/fund/BFI82U?type=day&dayDate={ymd}&response=json"
            r = requests.get(url, headers=headers, timeout=18)
            if not r.ok:
                continue
            payload = r.json()
            if payload.get("stat") != "OK" or not payload.get("data"):
                continue
            rows_out = []
            total_row = None
            for row in payload["data"]:
                if not row or len(row) < 4:
                    continue
                raw_name = str(row[0]).strip()
                if "外資自營商" in raw_name and "不含" not in raw_name:
                    continue
                buy_b = round(_parse_tw_int(row[1]) / 1e8, 2)
                sell_b = round(_parse_tw_int(row[2]) / 1e8, 2)
                net_b = round(_parse_tw_int(row[3]) / 1e8, 2)
                if "合計" in raw_name:
                    total_row = {"buy": buy_b, "sell": sell_b, "net": net_b}
                    continue
                disp_name = "外資及陸資" if "外資及陸資" in raw_name else raw_name
                rows_out.append({"name": disp_name, "buy": buy_b, "sell": sell_b, "net": net_b})
            if rows_out and total_row:
                return {"date": iso, "rows": rows_out, "total": total_row}
        except Exception:
            continue
    return None


def calc_market_volatility(taiex_rows):
    """計算大盤近 5 日振幅、高波動震盪警戒與 5/20 日報酬基準（0 額外 API）"""
    if not taiex_rows or len(taiex_rows) < 2:
        return None
    closes = [float(x["close"]) for x in taiex_rows]
    highs = [float(x.get("max") or x["close"]) for x in taiex_rows]
    lows = [float(x.get("min") or x["close"]) for x in taiex_rows]
    n = len(closes)
    day_ranges = []
    day_chgs = []
    for i in range(1, n):
        prev_c = closes[i - 1]
        if prev_c <= 0:
            continue
        rng_pct = ((highs[i] - lows[i]) / prev_c) * 100.0
        chg_pct = ((closes[i] - prev_c) / prev_c) * 100.0
        day_ranges.append(rng_pct)
        day_chgs.append(chg_pct)
    if not day_ranges:
        return None
    recent5_r = day_ranges[-5:]
    recent5_c = day_chgs[-5:]
    last_range = round(day_ranges[-1], 2)
    avg_range5 = round(sum(recent5_r) / len(recent5_r), 2)
    big_swing_days5 = sum(1 for r, c in zip(recent5_r, recent5_c) if r >= 1.8 or abs(c) >= 1.5)
    high_vol = (avg_range5 >= 1.8) or (last_range >= 2.5) or (big_swing_days5 >= 3)

    curr = closes[-1]
    base5 = closes[-6] if n >= 6 else closes[0]
    base20 = closes[-21] if n >= 21 else closes[0]
    taiex_chg5 = round(((curr - base5) / base5) * 100.0, 2) if base5 > 0 else 0.0
    taiex_chg20 = round(((curr - base20) / base20) * 100.0, 2) if base20 > 0 else taiex_chg5
    taiex_last_chg = round(day_chgs[-1], 2)
    return {
        "lastRangePct": last_range,
        "avgRange5Pct": avg_range5,
        "bigSwingDays5": big_swing_days5,
        "highVolatility": high_vol,
        "taiexChg5Pct": taiex_chg5,
        "taiexChg20Pct": taiex_chg20,
        "taiexLastChgPct": taiex_last_chg,
    }


def fetch_macro_snapshot(now_tw):
    start_45 = (now_tw - timedelta(days=45)).strftime("%Y-%m-%d")
    start_35 = (now_tw - timedelta(days=35)).strftime("%Y-%m-%d")
    start_14 = (now_tw - timedelta(days=14)).strftime("%Y-%m-%d")
    macro = {}

    # 1. TAIEX + Margin Balance (45 calendar days for 20D RS & 5D volatility, 15D chart series)
    taiex_rows = []
    try:
        r = requests.get(
            f"https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockPrice&data_id=TAIEX&start_date={start_45}",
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
        market_vol = calc_market_volatility(taiex_rows)
        if market_vol:
            macro["marketVol"] = market_vol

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

    # 5. Official TWSE BFI82U Daily Institutional Buy/Sell/Net Detail (with Dealer Self vs Hedging split)
    inst_detail = fetch_inst_detail_bfi82u(now_tw)
    if inst_detail:
        macro["instDetail"] = inst_detail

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


def _mmdd_to_date(mmdd, now_tw):
    """將 chips_dates 的 MM-DD 轉回正確年份的 datetime（處理跨年 12 月 vs 1 月）"""
    try:
        m, d = [int(x) for x in str(mmdd).split("-")]
        yr = now_tw.year
        if m > now_tw.month + 1:
            yr -= 1
        return datetime(yr, m, d, tzinfo=TW_TZ)
    except Exception:
        return None


def fetch_margin_net5_map(chips_dates, now_tw):
    """利用已知的近 5 個交易日首尾日期，僅以全市場 2+2 次 GET（TWSE MI_MARGN + TPEx balance，0 FinMind 額度）
    計算每檔個股近 5 個交易日融資餘額淨增減（單位：張）。
    """
    if not chips_dates:
        return {}
    first_dt = _mmdd_to_date(chips_dates[0], now_tw)
    last_dt = _mmdd_to_date(chips_dates[-1], now_tw)
    if not first_dt or not last_dt:
        return {}
    headers = {"User-Agent": "Mozilla/5.0"}
    out = {}

    def _fetch_twse_margin_day(dt_obj):
        ymd = dt_obj.strftime("%Y%m%d")
        url = f"https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?date={ymd}&selectType=ALL&response=json"
        r = requests.get(url, headers=headers, timeout=18)
        if not r.ok:
            return {}
        payload = r.json()
        if payload.get("stat") != "OK":
            return {}
        for tb in payload.get("tables") or []:
            fields = [str(f).strip() for f in (tb.get("fields") or [])]
            if not any("代號" in f for f in fields) or not any("今日餘額" in f or "資餘額" in f for f in fields):
                continue
            idx_c = next((i for i, f in enumerate(fields) if "代號" in f), 0)
            # 第一組出現的前日餘額／今日餘額即為「融資」（第二組為融券）
            idx_prev = next((i for i, f in enumerate(fields) if "前日餘額" in f or "前資餘額" in f), None)
            idx_curr = next((i for i, f in enumerate(fields) if "今日餘額" in f or "資餘額" in f), None)
            if idx_prev is None or idx_curr is None:
                continue
            day_res = {}
            for row in tb.get("data") or []:
                if not row or len(row) <= max(idx_c, idx_prev, idx_curr):
                    continue
                c = str(row[idx_c]).strip().upper()
                if _is_stock_or_etf_code(c):
                    day_res[c] = (_parse_tw_int(row[idx_prev]), _parse_tw_int(row[idx_curr]))
            if day_res:
                return day_res
        return {}

    def _fetch_tpex_margin_day(dt_obj):
        roc_d = f"{dt_obj.year - 1911}/{dt_obj.month:02d}/{dt_obj.day:02d}"
        url = f"https://www.tpex.org.tw/www/zh-tw/margin/balance?date={roc_d}&response=json"
        r = requests.get(url, headers=headers, timeout=18)
        if not r.ok:
            return {}
        payload = r.json()
        tables = payload.get("tables") or []
        rows = (tables[0].get("data") if tables else None) or payload.get("aaData") or []
        fields = [str(f).strip() for f in ((tables[0].get("fields") if tables else None) or [])]
        idx_c = next((i for i, f in enumerate(fields) if "代號" in f), 0)
        idx_prev = next((i for i, f in enumerate(fields) if "前資餘額" in f or "前日餘額" in f), 2)
        idx_curr = next((i for i, f in enumerate(fields) if ("資餘額" in f and "前" not in f) or "今日餘額" in f), 6)
        day_res = {}
        for row in rows:
            if not row or len(row) <= max(idx_c, idx_prev, idx_curr):
                continue
            c = str(row[idx_c]).strip().upper()
            if _is_stock_or_etf_code(c):
                day_res[c] = (_parse_tw_int(row[idx_prev]), _parse_tw_int(row[idx_curr]))
        return day_res

    try:
        tw_first = _fetch_twse_margin_day(first_dt)
        time.sleep(0.25)
        tw_last = _fetch_twse_margin_day(last_dt) if last_dt != first_dt else tw_first
        for c, (_, curr_bal) in tw_last.items():
            if c in tw_first:
                prev_bal = tw_first[c][0]
                out[c] = int(curr_bal - prev_bal)
    except Exception:
        pass

    try:
        tp_first = _fetch_tpex_margin_day(first_dt)
        time.sleep(0.25)
        tp_last = _fetch_tpex_margin_day(last_dt) if last_dt != first_dt else tp_first
        for c, (_, curr_bal) in tp_last.items():
            if c in tp_first and c not in out:
                prev_bal = tp_first[c][0]
                out[c] = int(curr_bal - prev_bal)
    except Exception:
        pass

    return out


def build_top_sub_sectors(results, top_n=3):
    """零額外 API 統計當日 Top 120 強勢前 3 次族群（排除 ETF 與未滿 2 檔之孤立分類）"""
    buckets = {}
    for it in results or []:
        if it.get("etfMode"):
            continue
        sub = str(it.get("subSector") or "").strip()
        if not sub or sub in ("ETF", "傳產其他", "科技電子"):
            continue
        buckets.setdefault(sub, []).append(it)

    ranked = []
    for sub, arr in buckets.items():
        if len(arr) < 2:
            continue
        cnt = len(arr)
        up_cnt = sum(1 for x in arr if float(x.get("chgPct") or 0) > 0)
        avg_chg = round(sum(float(x.get("chgPct") or 0) for x in arr) / cnt, 2)
        above20_cnt = sum(1 for x in arr if x.get("aboveMa20"))
        leader = max(arr, key=lambda x: (float(x.get("chgPct") or 0), float(x.get("volumeLots") or 0)))
        ranked.append({
            "name": sub,
            "count": cnt,
            "upCount": up_cnt,
            "aboveMa20Count": above20_cnt,
            "avgChgPct": avg_chg,
            "leaderCode": leader.get("code", ""),
            "leaderName": leader.get("name", ""),
            "leaderChgPct": round(float(leader.get("chgPct") or 0), 2),
        })
    ranked.sort(key=lambda x: (x["avgChgPct"], x["upCount"] / max(1, x["count"]), x["count"]), reverse=True)
    return ranked[:top_n]


def main():
    now_tw = datetime.now(TW_TZ)
    start_date = (now_tw - timedelta(days=400)).strftime("%Y-%m-%d")
    meta = fetch_stock_info()
    rev_map = fetch_monthly_revenue_yoy()
    val_map = fetch_valuation_map()
    ex_div_set, recent_ex_map = fetch_ex_div_info(now_tw)
    disp_set = fetch_disposition_set(now_tw)
    top100_raw = fetch_twse_top100()
    tpex_top20 = fetch_tpex_top20()
    seen_codes = {x["code"] for x in top100_raw}
    pool_raw = list(top100_raw) + [x for x in tpex_top20 if x["code"] not in seen_codes]

    macro = fetch_macro_snapshot(now_tw)
    market_bench = macro.get("marketVol") or {}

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
                val_map=val_map,
                ex_div_set=ex_div_set,
                recent_ex_map=recent_ex_map,
                disp_set=disp_set,
                market_bench=market_bench,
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

    chips_dates, chips_by_code = fetch_twse_t86_5days(now_tw)
    tpex_codes = [x["code"] for x in results if x.get("market") == "TPEX"]
    tpex_chips = fetch_tpex_chips_5days(tpex_codes, chips_dates, now_tw)
    chips_by_code.update(tpex_chips)
    margin_net5_map = fetch_margin_net5_map(chips_dates, now_tw)

    apply_t86_chip_filter(results, chips_by_code, margin_net5_map=margin_net5_map)
    results.sort(key=lambda x: (1 if "⚠️" in str(x.get("volSignal", "")) else 0, -x["score"]))

    breadth = {
        "total": total,
        "upCount": sum(1 for x in results if x["chg"] > 0),
        "aboveMa20Count": sum(1 for x in results if x.get("aboveMa20")),
        "avgChgPct": round(sum(x["chgPct"] for x in results) / total, 2) if total else 0.0,
    }
    top_sub_sectors = build_top_sub_sectors(results, top_n=3)
    payload = {
        "strategyVersion": "v6.1",
        "updatedAt": now_tw.strftime("%Y-%m-%d %H:%M"),
        "count": total,
        "twseCount": sum(1 for x in results if x.get("market", "TWSE") == "TWSE"),
        "tpexCount": sum(1 for x in results if x.get("market") == "TPEX"),
        "breadth": breadth,
        "topSubSectors": top_sub_sectors,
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