"""Meridian 子午線 · 2020-12 真實歷史母池（去存活者偏差）與 FinMind 下市股 fallback 模組。

設計目標：
1. 抓取 TWSE（上市）與 TPEx（上櫃）於 2020-12 真實交易日之個股成交金額，
   合併排名取出前 120 大非 ETF 普通股（4 碼純數字、排除 00 開頭），
   存為靜態基準檔 research/data/universe_202012_top120.json（只抓一次、永久重用）。
2. 下載歷史日線時優先使用 yfinance；若已下市股於 yfinance 無資料，
   自動 fallback 至 FinMind TaiwanStockPrice（具本機斷點快取與額度上限防呆）。
3. 強制輸出 120 檔載入／yfinance／FinMind 補齊／已下市／缺漏統計表。
"""

from __future__ import annotations

import json
import os
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

__all__ = [
    "DEFAULT_SAMPLE_DATES_202012",
    "parse_twse_mi_index_turnover",
    "parse_tpex_daily_close_turnover",
    "merge_rank_historical_universe",
    "fetch_and_save_universe_202012",
    "load_universe_202012",
    "fetch_finmind_stock_price_cached",
    "format_universe_load_stats_markdown",
]

# 2020 年 12 月均勻抽樣 4 個交易日（避免單日異常爆量干擾排名）
DEFAULT_SAMPLE_DATES_202012: Tuple[Tuple[str, str], ...] = (
    ("20201207", "109/12/07"),
    ("20201215", "109/12/15"),
    ("20201223", "109/12/23"),
    ("20201231", "109/12/31"),
)


def _to_float_clean(raw: Any) -> float:
    if raw is None:
        return 0.0
    s = str(raw).replace(",", "").strip()
    if not s or s in ("--", "---", "N/A", "X"):
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def _is_valid_common_stock_code(code: str) -> bool:
    c = str(code or "").strip()
    return len(c) == 4 and c.isdigit() and not c.startswith("00")


def parse_twse_mi_index_turnover(payload: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """解析 TWSE MI_INDEX JSON（相容舊版 data9 與新版 tables 結構），回傳 {code: {name, turnover, market}}。"""
    out: Dict[str, Dict[str, Any]] = {}
    rows: List[Sequence[Any]] = []
    fields: List[str] = []

    if isinstance(payload.get("tables"), list):
        for tbl in payload["tables"]:
            t_fields = [str(f) for f in (tbl.get("fields") or [])]
            if any("證券代號" in f for f in t_fields) and any("成交金額" in f for f in t_fields):
                fields = t_fields
                rows = tbl.get("data") or []
                break
    elif isinstance(payload.get("data9"), list):
        fields = [str(f) for f in (payload.get("fields9") or [])]
        rows = payload.get("data9") or []

    if not rows:
        return out

    idx_code = next((i for i, f in enumerate(fields) if "證券代號" in f), 0)
    idx_name = next((i for i, f in enumerate(fields) if "證券名稱" in f), 1)
    idx_val = next((i for i, f in enumerate(fields) if "成交金額" in f), 4)

    for r in rows:
        if len(r) <= max(idx_code, idx_name, idx_val):
            continue
        code = str(r[idx_code]).strip()
        if not _is_valid_common_stock_code(code):
            continue
        val = _to_float_clean(r[idx_val])
        if val <= 0:
            continue
        out[code] = {
            "code": code,
            "name": str(r[idx_name]).strip(),
            "market": "TWSE",
            "turnover": val,
        }
    return out


def parse_tpex_daily_close_turnover(
    payload: Dict[str, Any],
    expected_roc_prefix: Optional[str] = None,
) -> Dict[str, Dict[str, Any]]:
    """解析 TPEx 上櫃每日收盤行情 JSON（相容 aaData 與 tables 結構，強制驗證日期防誤吃最新日）。"""
    out: Dict[str, Dict[str, Any]] = {}
    if expected_roc_prefix:
        raw_dt = str(payload.get("date") or payload.get("reportDate") or "").strip()
        if not raw_dt and isinstance(payload.get("tables"), list) and payload["tables"]:
            raw_dt = str(payload["tables"][0].get("date") or "").strip()
        if raw_dt and (expected_roc_prefix not in raw_dt and expected_roc_prefix.replace("/", "") not in raw_dt):
            return out
    rows: List[Sequence[Any]] = []
    idx_code, idx_name, idx_val = 0, 1, 9

    if isinstance(payload.get("aaData"), list):
        rows = payload["aaData"]
    elif isinstance(payload.get("tables"), list):
        for tbl in payload["tables"]:
            t_fields = [str(f) for f in (tbl.get("fields") or [])]
            if any("代號" in f for f in t_fields) and any("成交金額" in f for f in t_fields):
                idx_code = next((i for i, f in enumerate(t_fields) if "代號" in f), 0)
                idx_name = next((i for i, f in enumerate(t_fields) if "名稱" in f), 1)
                idx_val = next((i for i, f in enumerate(t_fields) if "成交金額" in f), 9)
                rows = tbl.get("data") or []
                break

    for r in rows:
        if len(r) <= max(idx_code, idx_name, idx_val):
            continue
        code = str(r[idx_code]).strip()
        if not _is_valid_common_stock_code(code):
            continue
        val = _to_float_clean(r[idx_val])
        if val <= 0:
            continue
        out[code] = {
            "code": code,
            "name": str(r[idx_name]).strip(),
            "market": "TPEX",
            "turnover": val,
        }
    return out


def merge_rank_historical_universe(
    daily_snapshots: Sequence[Dict[str, Dict[str, Any]]],
    top_n: int = 120,
) -> List[Dict[str, Any]]:
    """彙總多日 TWSE/TPEx 成交金額快照，按總成交金額由高到低取前 top_n 名非 ETF 普通股。"""
    agg: Dict[str, Dict[str, Any]] = {}
    for snap in daily_snapshots:
        for code, info in (snap or {}).items():
            if not _is_valid_common_stock_code(code):
                continue
            val = float(info.get("turnover", 0.0) or 0.0)
            if val <= 0:
                continue
            if code not in agg:
                agg[code] = {
                    "code": code,
                    "name": str(info.get("name", "")).strip(),
                    "market": str(info.get("market", "TWSE")).upper(),
                    "total_turnover": val,
                    "days_seen": 1,
                }
            else:
                agg[code]["total_turnover"] += val
                agg[code]["days_seen"] += 1

    ranked = sorted(
        agg.values(),
        key=lambda x: (x["total_turnover"], x["code"]),
        reverse=True,
    )
    out: List[Dict[str, Any]] = []
    for idx, item in enumerate(ranked[: max(1, int(top_n))], start=1):
        out.append({
            "rank": idx,
            "code": item["code"],
            "name": item["name"],
            "market": item["market"],
            "avg_sample_turnover": round(item["total_turnover"] / max(1, item["days_seen"]), 2),
            "days_seen": item["days_seen"],
        })
    return out


def fetch_and_save_universe_202012(
    output_path: str,
    requests_mod: Any,
    top_n: int = 120,
    sample_dates: Sequence[Tuple[str, str]] = DEFAULT_SAMPLE_DATES_202012,
) -> Dict[str, Any]:
    """從 TWSE/TPEx 官方開放介面抓取 2020-12 真實成交值前 top_n 大非 ETF 並存為靜態基準 JSON。"""
    headers = {"User-Agent": "Mozilla/5.0 (Meridian-Research/1.0)"}
    snapshots: List[Dict[str, Dict[str, Any]]] = []
    fetched_dates: List[str] = []

    for twse_dt, tpex_dt in sample_dates:
        # 1) TWSE 上市
        try:
            url_twse = (
                f"https://www.twse.com.tw/exchangeReport/MI_INDEX"
                f"?response=json&date={twse_dt}&type=ALLBUT0999"
            )
            r1 = requests_mod.get(url_twse, headers=headers, timeout=25)
            if r1.status_code == 200:
                parsed = parse_twse_mi_index_turnover(r1.json() or {})
                if parsed:
                    snapshots.append(parsed)
                    fetched_dates.append(f"TWSE:{twse_dt}({len(parsed)})")
        except Exception:
            pass
        time.sleep(0.5)

        # 2) TPEx 上櫃（強制校驗回傳日期為 109/12，避免舊端點靜默回傳最新交易日造成前視偏差）
        try:
            url_tpex = (
                f"https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes"
                f"?date=2020/12/{twse_dt[6:8]}&response=json"
            )
            r2 = requests_mod.get(url_tpex, headers=headers, timeout=25)
            if r2.status_code == 200:
                parsed2 = parse_tpex_daily_close_turnover(r2.json() or {}, expected_roc_prefix="109/12")
                if parsed2:
                    snapshots.append(parsed2)
                    fetched_dates.append(f"TPEX:{tpex_dt}({len(parsed2)})")
        except Exception:
            pass
        time.sleep(0.5)

    items = merge_rank_historical_universe(snapshots, top_n=top_n)
    payload = {
        "as_of_month": "2020-12",
        "description": "TWSE + TPEx 2020-12 真實成交值前 120 大非 ETF 普通股靜態基準母池（去存活者偏差）",
        "sources": fetched_dates,
        "count": len(items),
        "items": items,
    }
    if items:
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    return payload


def load_universe_202012(json_path: str) -> Optional[Dict[str, Any]]:
    """讀取本地靜態 2020-12 歷史母池 JSON；若檔案不存在或為空回傳 None。"""
    if not os.path.exists(json_path):
        return None
    try:
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and data.get("items"):
            return data
    except Exception:
        return None
    return None


def fetch_finmind_stock_price_cached(
    code: str,
    start_date: str,
    price_cache: Dict[str, Dict[str, Dict[str, float]]],
    requests_mod: Any,
    finmind_token: str = "",
) -> Tuple[Dict[str, Dict[str, float]], bool]:
    """透過 FinMind TaiwanStockPrice 補齊已下市／缺漏個股日線（附快取與額度上限防呆）。

    回傳 (bars_dict, rate_limited_flag)。若遇 HTTP 402/429 立即回報 rate_limited=True 供外部優雅保留快取。
    """
    if code in price_cache and price_cache[code]:
        return price_cache[code], False

    params: Dict[str, Any] = {
        "dataset": "TaiwanStockPrice",
        "data_id": code,
        "start_date": start_date,
    }
    if finmind_token:
        params["token"] = finmind_token

    try:
        resp = requests_mod.get(
            "https://api.finmindtrade.com/api/v4/data",
            params=params,
            timeout=25,
        )
        if resp.status_code in (402, 429):
            return {}, True
        if resp.status_code != 200:
            return {}, False
        rows = (resp.json() or {}).get("data") or []
        bars: Dict[str, Dict[str, float]] = {}
        for r in rows:
            ds = str(r.get("date") or "")[:10]
            c = _to_float_clean(r.get("close"))
            if not ds or c <= 0:
                continue
            o = _to_float_clean(r.get("open")) or c
            h = _to_float_clean(r.get("max")) or c
            lo = _to_float_clean(r.get("min")) or c
            v = _to_float_clean(r.get("Trading_Volume"))
            bars[ds] = {
                "open": o,
                "high": h,
                "low": lo,
                "close": c,
                "volume": v,
            }
        if bars:
            price_cache[code] = bars
        return bars, False
    except Exception:
        return {}, False


def format_universe_load_stats_markdown(stats: Dict[str, Any]) -> str:
    """輸出 2020-12 歷史前 120 大母池之載入／下市／缺漏統計表。"""
    delisted_list = stats.get("delisted_codes") or []
    missing_list = stats.get("missing_codes") or []
    fm_list = stats.get("finmind_fallback_codes") or []
    lines = [
        "### 資料健檢｜2020-12 歷史前 120 大母池載入與下市統計（去存活者偏差）",
        "| 統計項目 | 數量 / 狀態 | 備註 |",
        "| --- | ---: | --- |",
        f"| 2020-12 目標母池總數 | {stats.get('target_count', 0)} 檔 | TWSE + TPEx 2020-12 真實成交值前 120 非 ETF |",
        f"| `yfinance` 成功載入 | {stats.get('yf_loaded_count', 0)} 檔 | 含日線與除息紀錄 |",
        f"| FinMind Fallback 補齊 | {len(fm_list)} 檔 | {', '.join(fm_list[:12]) if fm_list else '無需補齊'} |",
        f"| 實際有效載入總數 | {stats.get('total_loaded_count', 0)} 檔 | 同時具日線與月營收：{stats.get('with_revenue_count', 0)} 檔 |",
        f"| 期間偵測已下市／終止掛牌 | {len(delisted_list)} 檔 | {', '.join(delisted_list[:15]) if delisted_list else '無'} |",
        f"| 雙來源皆缺漏（無法載入） | {len(missing_list)} 檔 | {', '.join(missing_list[:15]) if missing_list else '無'} |",
    ]
    if stats.get("rate_limited"):
        lines.append("> ⚠️ FinMind 免費 API 觸及每小時額度上限，已自動保存本機快取，下小時重跑將無縫斷點續傳。")
    return "\n".join(lines)
