"""Meridian 子午線 · Satellite v2 動態無前視股票池與下市清算模組（純 Python 標準庫）。

開發邊界與防失真紀律：
- 本模組位於 desktop_dev/ 隔離研發區，絕不修改任何線上檔案與 v6.1 門檻。
- 嚴格無前視（Point-in-Time, PIT）：
  1. 對每個市場交易日 d，僅使用 <= d 之近 liquidity_window 個交易日平均成交值
     （close * volume）計算流動性排名，絕不引用未來任何一日之報價或存續狀態。
  2. 完整支援已下市個股：只要在 d 當日有有效報價且近視窗流動性達標即可入池，
     下市無報價後當日立即自然移出，徹底去除存活者偏差。
  3. 自動排除所有 00 開頭 ETF（含 0050、0056、00631L 等）與強制黑名單槓反 ETF，
     以及呼叫端額外指定之 excluded_codes。
"""

from __future__ import annotations

from collections import deque
from typing import Any, Deque, Dict, Iterable, List, Optional, Sequence, Set, Tuple

__all__ = [
    "FORBIDDEN_CODES",
    "build_pit_universe_by_date",
    "detect_delisting_dates",
    "calc_delisting_settlement_price",
    "summarize_universe_turnover",
]

# 強制禁止之槓桿／反向 ETF 黑名單（與 research/phase4_lab.py 口徑一致）
FORBIDDEN_CODES: Set[str] = {
    "00631L",
    "00632R",
    "00675L",
    "00676R",
    "00685L",
    "00686R",
}


def _normalize_code(code: str) -> str:
    """正規化台股代號（去除 .TW / .TWO 後綴並轉大寫）。"""
    return str(code).strip().upper().split(".")[0]


def _is_excluded_code(norm_code: str, extra_excluded: Set[str]) -> bool:
    """判斷代號是否屬於應排除之標的（空值、00 開頭 ETF、槓反黑名單或自訂排除清單）。"""
    if not norm_code:
        return True
    if norm_code.startswith("00"):
        return True
    if norm_code in FORBIDDEN_CODES:
        return True
    if norm_code in extra_excluded:
        return True
    return False


def _extract_valid_bar(bar: Optional[Dict[str, Any]]) -> Optional[Tuple[float, float]]:
    """萃取有效報價之 (close, volume)；若無報價或收盤價 <= 0 回傳 None。"""
    if not bar:
        return None
    try:
        close = float(bar.get("close", 0.0) or 0.0)
        volume = float(bar.get("volume", 0.0) or 0.0)
    except (TypeError, ValueError):
        return None
    if close <= 0.0:
        return None
    return close, max(0.0, volume)


def _normalize_bars_map(
    bars_by_code: Optional[Dict[str, Dict[str, Dict[str, float]]]],
) -> Dict[str, Dict[str, Dict[str, float]]]:
    """將 bars_by_code 之鍵名正規化並合併同代號之日 K 字典。"""
    normalized: Dict[str, Dict[str, Dict[str, float]]] = {}
    for raw_code, day_bars in (bars_by_code or {}).items():
        norm = _normalize_code(raw_code)
        if not norm or not day_bars:
            continue
        if norm not in normalized:
            normalized[norm] = dict(day_bars)
        else:
            normalized[norm].update(day_bars)
    return normalized


def build_pit_universe_by_date(
    bars_by_code: Dict[str, Dict[str, Dict[str, float]]],
    top_n: int = 120,
    liquidity_window: int = 20,
    min_avg_turnover: float = 100_000_000.0,
    excluded_codes: Optional[Iterable[str]] = None,
) -> Dict[str, List[str]]:
    """建立每日無前視（Point-in-Time）流動性動態母池。

    規則說明：
    - 對每個市場交易日 d，僅使用 <= d 之近 liquidity_window 個市場交易日
      （自該股首次有有效報價日起算，無報價或停牌日成交值記為 0）之平均成交值
      （close * volume）排名。
    - 僅保留 d 當日有有效報價（close > 0）且平均成交值 >= min_avg_turnover 之個股，
      按平均成交值由高到低（同值依代號升冪）取前 top_n 檔。
    - 自動排除所有 00 開頭 ETF 與 00631L 等槓反 ETF，以及 excluded_codes 指定標的。
    - 支援已下市股：下市前只要當日有有效報價且流動性達標即可入池，下市無報價後自然移出。
    """
    if int(liquidity_window) <= 0:
        raise ValueError(f"liquidity_window 必須為正整數，收到：{liquidity_window}")

    win_limit = int(liquidity_window)
    limit_n = max(0, int(top_n))
    min_to = float(min_avg_turnover)

    extra_excluded: Set[str] = {
        _normalize_code(c) for c in (excluded_codes or []) if _normalize_code(c)
    }

    norm_bars = _normalize_bars_map(bars_by_code)

    # 收集全市場交易日（凡任意標的於該日有有效報價即納入市場交易日曆）
    all_dates_set: Set[str] = set()
    for day_bars in norm_bars.values():
        for d, bar in day_bars.items():
            if _extract_valid_bar(bar) is not None:
                all_dates_set.add(d)

    market_dates = sorted(all_dates_set)
    if not market_dates:
        return {}

    if limit_n == 0:
        return {d: [] for d in market_dates}

    date_to_idx: Dict[str, int] = {d: i for i, d in enumerate(market_dates)}
    daily_candidates: Dict[str, List[Tuple[float, str]]] = {d: [] for d in market_dates}

    for code, day_bars in norm_bars.items():
        if _is_excluded_code(code, extra_excluded):
            continue

        # 收集該股有效報價日與當日成交值（嚴格只用已存在資料）
        valid_turnovers_by_idx: Dict[int, float] = {}
        first_idx: Optional[int] = None
        last_idx: Optional[int] = None

        for d, bar in day_bars.items():
            idx = date_to_idx.get(d)
            if idx is None:
                continue
            parsed = _extract_valid_bar(bar)
            if parsed is None:
                continue
            close, vol = parsed
            valid_turnovers_by_idx[idx] = close * vol
            if first_idx is None or idx < first_idx:
                first_idx = idx
            if last_idx is None or idx > last_idx:
                last_idx = idx

        if first_idx is None or last_idx is None:
            continue

        # 嚴格順向滑動視窗（僅看 <= idx 之資料，零前視偏差）
        window_q: Deque[float] = deque()
        running_sum = 0.0

        for idx in range(first_idx, last_idx + 1):
            has_valid_today = idx in valid_turnovers_by_idx
            today_to = valid_turnovers_by_idx.get(idx, 0.0)

            window_q.append(today_to)
            running_sum += today_to
            if len(window_q) > win_limit:
                running_sum -= window_q.popleft()

            # 下市或當日無有效報價者不入池；當日有有效報價且均量達標者列入候選
            if not has_valid_today:
                continue

            avg_to = running_sum / float(len(window_q))
            if avg_to >= min_to:
                daily_candidates[market_dates[idx]].append((avg_to, code))

    pit_universe: Dict[str, List[str]] = {}
    for d in market_dates:
        cands = daily_candidates[d]
        cands.sort(key=lambda x: (-x[0], x[1]))
        pit_universe[d] = [code for _, code in cands[:limit_n]]

    return pit_universe


def detect_delisting_dates(
    bars_by_code: Dict[str, Dict[str, Dict[str, float]]],
    market_dates: Sequence[str],
    gap_days: int = 20,
) -> Dict[str, str]:
    """偵測在市場區間內疑似已下市之個股及其最後有效交易日。

    規則說明：
    - 若個股於 market_dates 內之最後有效交易日（close > 0）距離 market_dates[-1]
      超過 gap_days 個交易日（嚴格大於），回傳 {code: last_valid_date}。
    """
    if not bars_by_code or not market_dates:
        return {}

    ordered_dates = sorted(dict.fromkeys(market_dates))
    if not ordered_dates:
        return {}

    date_to_idx: Dict[str, int] = {d: i for i, d in enumerate(ordered_dates)}
    final_idx = len(ordered_dates) - 1
    threshold_gap = max(0, int(gap_days))

    norm_bars = _normalize_bars_map(bars_by_code)
    delisted: Dict[str, str] = {}

    for code, day_bars in norm_bars.items():
        last_valid_idx = -1
        for d, bar in day_bars.items():
            idx = date_to_idx.get(d)
            if idx is None:
                continue
            if _extract_valid_bar(bar) is not None and idx > last_valid_idx:
                last_valid_idx = idx

        if last_valid_idx < 0:
            continue

        if (final_idx - last_valid_idx) > threshold_gap:
            delisted[code] = ordered_dates[last_valid_idx]

    return delisted


def calc_delisting_settlement_price(
    last_close: float,
    haircut_pct: float = 0.0,
) -> float:
    """計算下市強制清算價。

    公式：max(0.0, float(last_close) * (1.0 - max(0.0, min(1.0, float(haircut_pct)))))。
    """
    clamped_haircut = max(0.0, min(1.0, float(haircut_pct)))
    return max(0.0, float(last_close) * (1.0 - clamped_haircut))


def summarize_universe_turnover(
    pit_universe_by_date: Dict[str, Sequence[str]],
) -> Dict[str, Any]:
    """彙總動態無前視股票池之規模、涵蓋檔數與非存活者（已移出）檔數統計。"""
    if not pit_universe_by_date:
        return {
            "total_dates": 0,
            "unique_codes_count": 0,
            "avg_pool_size": 0.0,
            "final_pool_size": 0,
            "non_survivor_codes_count": 0,
        }

    ordered_dates = sorted(pit_universe_by_date.keys())
    total_dates = len(ordered_dates)
    unique_codes: Set[str] = set()
    total_pool_slots = 0

    for d in ordered_dates:
        pool = pit_universe_by_date.get(d) or []
        total_pool_slots += len(pool)
        unique_codes.update(pool)

    final_pool = set(pit_universe_by_date.get(ordered_dates[-1]) or [])
    non_survivors = unique_codes - final_pool

    return {
        "total_dates": total_dates,
        "unique_codes_count": len(unique_codes),
        "avg_pool_size": round(total_pool_slots / float(total_dates), 2),
        "final_pool_size": len(final_pool),
        "non_survivor_codes_count": len(non_survivors),
    }
