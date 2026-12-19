"""Meridian 子午線 · Phase 4 D-05 附加壓力測試獨立附錄模組（純 Python 標準庫）。

嚴格遵守三方共識 D-05「留 3 砍 1」裁決：
1. [優先] 滾動 1 年進場日測試（252 交易日）：P10 / 中位數 / 正報酬機率 / 最差 1 年報酬與區間。
2. [優先] 滑價 × 執行價敏感度矩陣：單邊滑價 (0.1% / 0.25% / 0.5%) × (T+1 開盤 / T+1 收盤)，
   直接複用 research/phase4_lab.py 主軸模擬引擎，不重複實作策略邏輯。
3. [輕量] 恐慌日相關性矩陣：0050 / 0051 / 00662 / 00713（若資料含 0056 自動納入，嚴格攔截 00631L），
   以含息還原總報酬分別計算「單日跌 > 1.5%」與「5 日滾動週頻跌 > 3%（消解 00662 台美時差）」相關係數矩陣。
4. [剔除] 蒙地卡羅隨機打亂：因低頻換手筆數少且 60/40 HWM 具路徑相依性會失真，正式剔除並以滾動 1 年取代。
"""

from __future__ import annotations

import math
import os
import sys
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from research.phase4_lab import (  # noqa: E402
    VALID_EXEC_PRICE_MODES,
    _assert_not_forbidden_etf,
    _lookup_code_map,
    _normalize_code,
    align_etf_total_return_series,
    simulate_0050_120ma_phase4,
    simulate_fixed_60_40,
    simulate_swap_0050_active,
    simulate_tw_style_dual_momentum,
    simulate_tw_us_dual_momentum,
)

__all__ = [
    "DEFAULT_SLIPPAGE_LEVELS",
    "DEFAULT_SENSITIVITY_KEYS",
    "calc_rolling_1y_stats",
    "build_rolling_1y_report",
    "format_rolling_1y_markdown",
    "run_slippage_exec_sensitivity",
    "format_sensitivity_markdown",
    "calc_panic_correlation_matrices",
    "format_panic_correlation_markdown",
    "run_phase4_d05_appendix",
]

DEFAULT_SLIPPAGE_LEVELS: Tuple[float, ...] = (0.1, 0.25, 0.5)
DEFAULT_SENSITIVITY_KEYS: Tuple[str, ...] = (
    "0050_120ma_direct",
    "swap_0050_direct",
    "fixed_60_40_direct",
    "dual_mom_tw_us_120d",
    "dual_mom_tw_style_120d",
)


# =====================================================================
# 統計輔助工具（純標準庫）
# =====================================================================

def _percentile(sorted_vals: Sequence[float], q: float) -> Optional[float]:
    """線性插值百分位（q 介於 0.0 ~ 1.0）。"""
    n = len(sorted_vals)
    if n == 0:
        return None
    if n == 1:
        return float(sorted_vals[0])
    pos = max(0.0, min(1.0, float(q))) * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo]) * (1.0 - frac) + float(sorted_vals[hi]) * frac


def _pearson_corr(xs: Sequence[float], ys: Sequence[float]) -> Optional[float]:
    """計算兩序列之 Pearson 相關係數（樣本數 < 2 或標準差為 0 回傳 None）。"""
    n = min(len(xs), len(ys))
    if n < 2:
        return None
    mx = sum(xs[:n]) / n
    my = sum(ys[:n]) / n
    cov = 0.0
    vx = 0.0
    vy = 0.0
    for i in range(n):
        dx = xs[i] - mx
        dy = ys[i] - my
        cov += dx * dy
        vx += dx * dx
        vy += dy * dy
    if vx <= 1e-18 or vy <= 1e-18:
        return None
    return round(cov / math.sqrt(vx * vy), 3)


def _fmt_pct(val: Optional[float], signed: bool = True) -> str:
    if val is None:
        return "-"
    return f"{val:+.2f}%" if signed else f"{val:.2f}%"


def _fmt_num(val: Optional[float], digits: int = 2) -> str:
    if val is None:
        return "-"
    return f"{val:.{digits}f}"


# =====================================================================
# 附加壓力測試 1：[優先] 滾動 1 年進場日測試（P10 / 中位數 / 正報酬機率 / 最差 1 年）
# =====================================================================

def calc_rolling_1y_stats(
    equity_curve: Sequence[Dict[str, Any]],
    window_days: int = 252,
) -> Dict[str, Any]:
    """掃描淨值曲線所有連續 window_days（預設 252 交易日 = 1 年）區間之進場日報酬分布。"""
    n = len(equity_curve)
    if window_days < 2 or n < window_days:
        return {
            "window_days": window_days,
            "n_windows": 0,
            "p10_pct": None,
            "median_pct": None,
            "positive_prob_pct": None,
            "worst_ret_pct": None,
            "worst_start": None,
            "worst_end": None,
            "best_ret_pct": None,
        }

    rets: List[float] = []
    worst_ret: Optional[float] = None
    worst_start: Optional[str] = None
    worst_end: Optional[str] = None
    best_ret: Optional[float] = None

    for i in range(0, n - window_days + 1):
        eq0 = float(equity_curve[i].get("equity", 0.0) or 0.0)
        eq1 = float(equity_curve[i + window_days - 1].get("equity", 0.0) or 0.0)
        if eq0 <= 0:
            continue
        r = ((eq1 - eq0) / eq0) * 100.0
        rets.append(r)
        if worst_ret is None or r < worst_ret:
            worst_ret = r
            worst_start = str(equity_curve[i]["date"])
            worst_end = str(equity_curve[i + window_days - 1]["date"])
        if best_ret is None or r > best_ret:
            best_ret = r

    if not rets:
        return {
            "window_days": window_days,
            "n_windows": 0,
            "p10_pct": None,
            "median_pct": None,
            "positive_prob_pct": None,
            "worst_ret_pct": None,
            "worst_start": None,
            "worst_end": None,
            "best_ret_pct": None,
        }

    s_rets = sorted(rets)
    p10 = _percentile(s_rets, 0.10)
    med = _percentile(s_rets, 0.50)
    pos_prob = (sum(1 for x in rets if x > 0.0) / len(rets)) * 100.0

    return {
        "window_days": window_days,
        "n_windows": len(rets),
        "p10_pct": round(p10, 2) if p10 is not None else None,
        "median_pct": round(med, 2) if med is not None else None,
        "positive_prob_pct": round(pos_prob, 1),
        "worst_ret_pct": round(worst_ret, 2) if worst_ret is not None else None,
        "worst_start": worst_start,
        "worst_end": worst_end,
        "best_ret_pct": round(best_ret, 2) if best_ret is not None else None,
    }


def build_rolling_1y_report(
    results: Sequence[Dict[str, Any]],
    window_days: int = 252,
) -> List[Dict[str, Any]]:
    """彙整所有策略之滾動 1 年進場日測試結果表。"""
    rows: List[Dict[str, Any]] = []
    for res in results:
        st = calc_rolling_1y_stats(res.get("equity_curve") or [], window_days=window_days)
        rows.append({
            "key": res.get("key", ""),
            "name": res.get("name", ""),
            "category": res.get("category", ""),
            **st,
        })
    return rows


def format_rolling_1y_markdown(rows: Sequence[Dict[str, Any]]) -> str:
    """輸出滾動 1 年進場日測試 Markdown 表格。"""
    lines = [
        "### D-05 附錄 1｜滾動 1 年進場日測試（252 交易日，取代蒙地卡羅隨機打亂）",
        "",
        "| 策略名稱 | 滾動樣本數 | P10報酬 | 中位數報酬 | 正報酬機率 | 最差1年報酬 | 最差1年區間 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in rows:
        span = f"{r['worst_start']}~{r['worst_end']}" if r.get("worst_start") else "-"
        pos_txt = f"{r['positive_prob_pct']:.1f}%" if r.get("positive_prob_pct") is not None else "-"
        lines.append(
            f"| {r['name']} | {r.get('n_windows', 0)} "
            f"| {_fmt_pct(r.get('p10_pct'))} | {_fmt_pct(r.get('median_pct'))} "
            f"| {pos_txt} | {_fmt_pct(r.get('worst_ret_pct'))} | {span} |"
        )
    return "\n".join(lines)


# =====================================================================
# 附加壓力測試 2：[優先] 滑價 × 執行價敏感度矩陣（0.1/0.25/0.5% × 開/收盤）
# =====================================================================

def _run_single_strategy_by_key(
    key: str,
    trading_dates: Sequence[str],
    signals_by_date: Dict[str, List[Dict[str, Any]]],
    bar_lookup: Dict[str, Dict[str, Dict[str, float]]],
    etf_bars_by_code: Dict[str, Dict[str, Dict[str, float]]],
    dividends_by_tk: Dict[str, Dict[str, float]],
    thermo_by_date: Dict[str, Dict[str, Any]],
    slippage_pct: float,
    exec_price_mode: str,
    initial_capital: float = 200000.0,
    fee_discount: float = 0.6,
    active_mode: str = "REGIME",
    b_stop_mode: str = "2day",
    allow_trim_0050_rebalance: bool = False,
    excluded_dates_by_tk: Optional[Dict[str, Set[str]]] = None,
    bench_0050_tr: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """依策略鍵名直接複用 phase4_lab.py 主軸引擎執行單一參數組合。"""
    bars_0050 = _lookup_code_map(etf_bars_by_code, "0050")
    divs_0050 = _lookup_code_map(dividends_by_tk, "0050")

    if key.startswith("0050_120ma_"):
        mode = key.replace("0050_120ma_", "")
        return simulate_0050_120ma_phase4(
            trading_dates=trading_dates,
            bars_0050=bars_0050,
            dividends_0050=divs_0050,
            ma_filter_mode=mode,
            initial_capital=initial_capital,
            fee_discount=fee_discount,
            slippage_pct=slippage_pct,
            bench_0050_tr=bench_0050_tr,
            exec_price_mode=exec_price_mode,
        )
    if key.startswith("swap_0050_"):
        mode = key.replace("swap_0050_", "")
        return simulate_swap_0050_active(
            trading_dates=trading_dates,
            signals_by_date=signals_by_date,
            bar_lookup=bar_lookup,
            bars_0050=bars_0050,
            dividends_by_tk=dividends_by_tk,
            thermo_by_date=thermo_by_date,
            ma_filter_mode=mode,
            active_mode=active_mode,
            b_stop_mode=b_stop_mode,
            initial_capital=initial_capital,
            fee_discount=fee_discount,
            slippage_pct=slippage_pct,
            bench_0050_tr=bench_0050_tr,
            excluded_dates_by_tk=excluded_dates_by_tk,
            exec_price_mode=exec_price_mode,
        )
    if key.startswith("fixed_60_40_"):
        mode = key.replace("fixed_60_40_", "")
        return simulate_fixed_60_40(
            trading_dates=trading_dates,
            signals_by_date=signals_by_date,
            bar_lookup=bar_lookup,
            bars_0050=bars_0050,
            dividends_by_tk=dividends_by_tk,
            thermo_by_date=thermo_by_date,
            ma_filter_mode=mode,
            active_mode=active_mode,
            b_stop_mode=b_stop_mode,
            initial_capital=initial_capital,
            fee_discount=fee_discount,
            slippage_pct=slippage_pct,
            bench_0050_tr=bench_0050_tr,
            excluded_dates_by_tk=excluded_dates_by_tk,
            allow_trim_0050_rebalance=allow_trim_0050_rebalance,
            exec_price_mode=exec_price_mode,
        )
    if key.startswith("dual_mom_tw_us_"):
        lb = int(key.replace("dual_mom_tw_us_", "").replace("d", ""))
        return simulate_tw_us_dual_momentum(
            trading_dates=trading_dates,
            bars_by_code=etf_bars_by_code,
            dividends_by_code=dividends_by_tk,
            lookback_days=lb,
            initial_capital=initial_capital,
            fee_discount=fee_discount,
            slippage_pct=slippage_pct,
            bench_0050_tr=bench_0050_tr,
            exec_price_mode=exec_price_mode,
        )
    if key.startswith("dual_mom_tw_style_"):
        lb = int(key.replace("dual_mom_tw_style_", "").replace("d", ""))
        return simulate_tw_style_dual_momentum(
            trading_dates=trading_dates,
            bars_by_code=etf_bars_by_code,
            dividends_by_code=dividends_by_tk,
            lookback_days=lb,
            initial_capital=initial_capital,
            fee_discount=fee_discount,
            slippage_pct=slippage_pct,
            bench_0050_tr=bench_0050_tr,
            exec_price_mode=exec_price_mode,
        )
    raise ValueError(f"不支援的敏感度測試策略鍵名：{key}")


def run_slippage_exec_sensitivity(
    trading_dates: Sequence[str],
    signals_by_date: Dict[str, List[Dict[str, Any]]],
    bar_lookup: Dict[str, Dict[str, Dict[str, float]]],
    etf_bars_by_code: Dict[str, Dict[str, Dict[str, float]]],
    dividends_by_tk: Dict[str, Dict[str, float]],
    thermo_by_date: Dict[str, Dict[str, Any]],
    selected_keys: Sequence[str] = DEFAULT_SENSITIVITY_KEYS,
    slippage_levels: Sequence[float] = DEFAULT_SLIPPAGE_LEVELS,
    exec_modes: Sequence[str] = VALID_EXEC_PRICE_MODES,
    initial_capital: float = 200000.0,
    fee_discount: float = 0.6,
    active_mode: str = "REGIME",
    b_stop_mode: str = "2day",
    allow_trim_0050_rebalance: bool = False,
    excluded_dates_by_tk: Optional[Dict[str, Set[str]]] = None,
) -> List[Dict[str, Any]]:
    """執行滑價 (0.1% / 0.25% / 0.5%) × 執行價 (T+1 開盤 / T+1 收盤) 敏感度矩陣。"""
    bars_0050 = _lookup_code_map(etf_bars_by_code, "0050")
    divs_0050 = _lookup_code_map(dividends_by_tk, "0050")
    bench_0050_tr = align_etf_total_return_series(
        trading_dates=trading_dates,
        bars_by_code={"0050": bars_0050},
        dividends_by_code={"0050": divs_0050},
        codes=["0050"],
        ma_period=120,
    )["0050"]["tr_close"]

    rows: List[Dict[str, Any]] = []
    for key in selected_keys:
        cells: List[Dict[str, Any]] = []
        strat_name = key
        for exec_mode in exec_modes:
            for slip in slippage_levels:
                res = _run_single_strategy_by_key(
                    key=key,
                    trading_dates=trading_dates,
                    signals_by_date=signals_by_date,
                    bar_lookup=bar_lookup,
                    etf_bars_by_code=etf_bars_by_code,
                    dividends_by_tk=dividends_by_tk,
                    thermo_by_date=thermo_by_date,
                    slippage_pct=float(slip),
                    exec_price_mode=exec_mode,
                    initial_capital=initial_capital,
                    fee_discount=fee_discount,
                    active_mode=active_mode,
                    b_stop_mode=b_stop_mode,
                    allow_trim_0050_rebalance=allow_trim_0050_rebalance,
                    excluded_dates_by_tk=excluded_dates_by_tk,
                    bench_0050_tr=bench_0050_tr,
                )
                strat_name = res.get("name", key)
                m = res.get("metrics") or {}
                cells.append({
                    "exec_price_mode": exec_mode,
                    "slippage_pct": float(slip),
                    "cagr_pct": m.get("cagr_pct"),
                    "mdd_pct": m.get("mdd_pct"),
                    "calmar_ratio": m.get("calmar_ratio"),
                    "cost_pct_of_capital": m.get("cost_pct_of_capital"),
                })
        rows.append({
            "key": key,
            "name": strat_name,
            "cells": cells,
        })
    return rows


def format_sensitivity_markdown(matrix_rows: Sequence[Dict[str, Any]]) -> str:
    """輸出滑價 × 執行價敏感度矩陣 Markdown 表格（每格顯示 CAGR / Calmar）。"""
    lines = [
        "### D-05 附錄 2｜滑價 × 執行價敏感度矩陣（單邊滑價 0.1% / 0.25% / 0.5% × T+1 開盤 / 收盤）",
        "",
        "| 策略名稱 | 執行價 | 滑價 0.1% (CAGR / Calmar) | 滑價 0.25% (CAGR / Calmar) | 滑價 0.5% (CAGR / Calmar) |",
        "| --- | --- | --- | --- | --- |",
    ]
    mode_label = {"open": "T+1開盤", "close": "T+1收盤"}
    for row in matrix_rows:
        by_mode: Dict[str, Dict[float, Dict[str, Any]]] = {}
        for c in row.get("cells") or []:
            by_mode.setdefault(c["exec_price_mode"], {})[float(c["slippage_pct"])] = c
        for mode in ("open", "close"):
            if mode not in by_mode:
                continue
            slip_map = by_mode[mode]
            cols = []
            for s in (0.1, 0.25, 0.5):
                cell = slip_map.get(s)
                if not cell:
                    cols.append("-")
                else:
                    cols.append(f"{_fmt_pct(cell.get('cagr_pct'))} / {_fmt_num(cell.get('calmar_ratio'))}")
            lines.append(f"| {row['name']} | {mode_label[mode]} | {cols[0]} | {cols[1]} | {cols[2]} |")
    return "\n".join(lines)


# =====================================================================
# 附加壓力測試 3：[輕量] 恐慌日相關性矩陣（單日跌 >1.5% ＋ 5日週頻跌 >3%）
# =====================================================================

def _build_corr_matrix(
    codes: Sequence[str],
    series_by_code: Dict[str, List[float]],
) -> Dict[str, Dict[str, Optional[float]]]:
    mat: Dict[str, Dict[str, Optional[float]]] = {}
    for c1 in codes:
        mat[c1] = {}
        for c2 in codes:
            if c1 == c2:
                mat[c1][c2] = 1.0 if len(series_by_code.get(c1, [])) >= 2 else None
            else:
                mat[c1][c2] = _pearson_corr(series_by_code.get(c1, []), series_by_code.get(c2, []))
    return mat


def calc_panic_correlation_matrices(
    trading_dates: Sequence[str],
    etf_bars_by_code: Dict[str, Dict[str, Dict[str, float]]],
    dividends_by_code: Optional[Dict[str, Dict[str, float]]] = None,
    codes: Sequence[str] = ("0050", "0051", "00662", "00713", "0056"),
    bench_code: str = "0050",
    daily_drop_threshold_pct: float = -1.5,
    rolling_5d_drop_threshold_pct: float = -3.0,
) -> Dict[str, Any]:
    """計算恐慌日含息總報酬相關性矩陣（單日大跌 + 5 日滾動週頻大跌，消解 00662 台美時差）。"""
    available_codes: List[str] = []
    for raw_c in codes:
        norm = _normalize_code(raw_c)
        _assert_not_forbidden_etf(norm)
        if _lookup_code_map(etf_bars_by_code, raw_c):
            if norm not in available_codes:
                available_codes.append(norm)

    bench_norm = _normalize_code(bench_code)
    _assert_not_forbidden_etf(bench_norm)
    if bench_norm not in available_codes:
        raise ValueError(f"恐慌日相關性基準標的 {bench_norm} 不存在於 etf_bars_by_code 中")

    aligned = align_etf_total_return_series(
        trading_dates=trading_dates,
        bars_by_code=etf_bars_by_code,
        dividends_by_code=dividends_by_code,
        codes=available_codes,
        ma_period=120,
    )

    # 計算各標的單日含息報酬率（%）與 5 日滾動含息報酬率（%）
    daily_panic_samples: Dict[str, List[float]] = {c: [] for c in available_codes}
    rolling5_panic_samples: Dict[str, List[float]] = {c: [] for c in available_codes}
    daily_panic_dates: List[str] = []
    rolling5_panic_dates: List[str] = []

    n = len(trading_dates)
    for i in range(1, n):
        d_now = trading_dates[i]
        d_prev = trading_dates[i - 1]

        # 1) 單日恐慌日：基準 0050 單日含息報酬 < -1.5%
        b_now = aligned[bench_norm]["tr_close"].get(d_now)
        b_prev = aligned[bench_norm]["tr_close"].get(d_prev)
        if b_now is not None and b_prev is not None and b_prev > 0:
            b_ret1 = ((b_now - b_prev) / b_prev) * 100.0
            if b_ret1 < daily_drop_threshold_pct:
                all_ok = True
                day_rets: Dict[str, float] = {}
                for c in available_codes:
                    c_now = aligned[c]["tr_close"].get(d_now)
                    c_prev = aligned[c]["tr_close"].get(d_prev)
                    if c_now is None or c_prev is None or c_prev <= 0:
                        all_ok = False
                        break
                    day_rets[c] = ((c_now - c_prev) / c_prev) * 100.0
                if all_ok:
                    daily_panic_dates.append(d_now)
                    for c in available_codes:
                        daily_panic_samples[c].append(day_rets[c])

        # 2) 5 日滾動週頻恐慌日：基準 0050 5 日滾動含息報酬 < -3.0%（解決 00662 時差）
        if i >= 5:
            d_prev5 = trading_dates[i - 5]
            b_prev5 = aligned[bench_norm]["tr_close"].get(d_prev5)
            if b_now is not None and b_prev5 is not None and b_prev5 > 0:
                b_ret5 = ((b_now - b_prev5) / b_prev5) * 100.0
                if b_ret5 < rolling_5d_drop_threshold_pct:
                    all_ok5 = True
                    r5_map: Dict[str, float] = {}
                    for c in available_codes:
                        c_now = aligned[c]["tr_close"].get(d_now)
                        c_p5 = aligned[c]["tr_close"].get(d_prev5)
                        if c_now is None or c_p5 is None or c_p5 <= 0:
                            all_ok5 = False
                            break
                        r5_map[c] = ((c_now - c_p5) / c_p5) * 100.0
                    if all_ok5:
                        rolling5_panic_dates.append(d_now)
                        for c in available_codes:
                            rolling5_panic_samples[c].append(r5_map[c])

    return {
        "codes": available_codes,
        "bench_code": bench_norm,
        "daily_panic": {
            "threshold_pct": daily_drop_threshold_pct,
            "n_days": len(daily_panic_dates),
            "dates": daily_panic_dates,
            "matrix": _build_corr_matrix(available_codes, daily_panic_samples),
        },
        "rolling_5d_panic": {
            "threshold_pct": rolling_5d_drop_threshold_pct,
            "n_days": len(rolling5_panic_dates),
            "dates": rolling5_panic_dates,
            "matrix": _build_corr_matrix(available_codes, rolling5_panic_samples),
        },
    }


def _format_single_corr_table(title: str, codes: Sequence[str], matrix: Dict[str, Dict[str, Optional[float]]]) -> List[str]:
    lines = [
        f"#### {title}",
        "",
        "| 標的 | " + " | ".join(codes) + " |",
        "| --- | " + " | ".join(["---"] * len(codes)) + " |",
    ]
    for c1 in codes:
        vals = [_fmt_num(matrix.get(c1, {}).get(c2), digits=3) for c2 in codes]
        lines.append(f"| {c1} | " + " | ".join(vals) + " |")
    return lines


def format_panic_correlation_markdown(corr_result: Dict[str, Any]) -> str:
    """輸出恐慌日相關性矩陣 Markdown 表格（單日恐慌＋5 日週頻恐慌）。"""
    codes = corr_result["codes"]
    bench = corr_result["bench_code"]
    d_info = corr_result["daily_panic"]
    r5_info = corr_result["rolling_5d_panic"]

    lines = [
        "### D-05 附錄 3｜恐慌日含息報酬相關性矩陣（含 5 日週頻消解 00662 時差）",
        "",
    ]
    lines.extend(
        _format_single_corr_table(
            f"單日恐慌（{bench} 單日跌破 {d_info['threshold_pct']:.1f}%，樣本 {d_info['n_days']} 日）",
            codes,
            d_info["matrix"],
        )
    )
    lines.append("")
    lines.extend(
        _format_single_corr_table(
            f"5 日滾動週頻恐慌（{bench} 5 日累計跌破 {r5_info['threshold_pct']:.1f}%，樣本 {r5_info['n_days']} 日）",
            codes,
            r5_info["matrix"],
        )
    )
    return "\n".join(lines)


# =====================================================================
# 一鍵執行 D-05 完整三項附錄壓力測試
# =====================================================================

def run_phase4_d05_appendix(
    pk_results: Sequence[Dict[str, Any]],
    trading_dates: Sequence[str],
    signals_by_date: Dict[str, List[Dict[str, Any]]],
    bar_lookup: Dict[str, Dict[str, Dict[str, float]]],
    etf_bars_by_code: Dict[str, Dict[str, Dict[str, float]]],
    dividends_by_tk: Dict[str, Dict[str, float]],
    thermo_by_date: Dict[str, Dict[str, Any]],
    selected_sensitivity_keys: Sequence[str] = DEFAULT_SENSITIVITY_KEYS,
    initial_capital: float = 200000.0,
    fee_discount: float = 0.6,
    active_mode: str = "REGIME",
    b_stop_mode: str = "2day",
    allow_trim_0050_rebalance: bool = False,
    excluded_dates_by_tk: Optional[Dict[str, Set[str]]] = None,
) -> Dict[str, Any]:
    """一鍵產出 D-05 三項附錄壓力測試結果與完整 Markdown 附錄報表（已剔除蒙地卡羅）。"""
    rolling_rows = build_rolling_1y_report(pk_results, window_days=252)
    sensitivity_rows = run_slippage_exec_sensitivity(
        trading_dates=trading_dates,
        signals_by_date=signals_by_date,
        bar_lookup=bar_lookup,
        etf_bars_by_code=etf_bars_by_code,
        dividends_by_tk=dividends_by_tk,
        thermo_by_date=thermo_by_date,
        selected_keys=selected_sensitivity_keys,
        initial_capital=initial_capital,
        fee_discount=fee_discount,
        active_mode=active_mode,
        b_stop_mode=b_stop_mode,
        allow_trim_0050_rebalance=allow_trim_0050_rebalance,
        excluded_dates_by_tk=excluded_dates_by_tk,
    )
    panic_corr = calc_panic_correlation_matrices(
        trading_dates=trading_dates,
        etf_bars_by_code=etf_bars_by_code,
        dividends_by_code=dividends_by_tk,
    )

    markdown = "\n\n".join([
        format_rolling_1y_markdown(rolling_rows),
        format_sensitivity_markdown(sensitivity_rows),
        format_panic_correlation_markdown(panic_corr),
    ])
    return {
        "rolling_1y": rolling_rows,
        "sensitivity": sensitivity_rows,
        "panic_correlation": panic_corr,
        "markdown": markdown,
    }
