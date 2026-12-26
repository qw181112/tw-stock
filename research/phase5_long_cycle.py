"""Meridian 子午線 · Phase 5 路線 A：20 年台美 ETF 與大盤全週期壓力測試（2006–2026，純 Python 標準庫）。

開發邊界：
- 本模組位於 research/，僅供 Phase 5 路線 A 離線研究與回測驗證，絕不修改線上 v6.1 門檻。
- 正式否決 00631L（台灣 50 正 2）與任何槓桿／反向 ETF，於入口強制攔截。
- 嚴格遵守三方共識防失真口徑（TEAM_BOARD 2026-12-19 17:01–17:03）：
  1. 美股代理（QQQ / SPY）一律透過 USD/TWD（TWD=X）換算為「台幣含息還原價」作為實戰主口徑，
     並扣除可調年化費用率差額（預設 25 bps 模擬 00662 內扣差）與單邊交易／換匯摩擦。
  2. 早期免費資料健檢必做：優先輸出各標的實際可用起算日、交易日覆蓋率與年度配息筆數，
     若 2006–2007 缺漏則誠實依共同起算日標註，絕不靜默錯算。
  3. 極簡對照組（防過度擬合、禁止窮舉比例）：
     - 0050 Buy & Hold（含息再投入）
     - 純 0050 + 120MA（連 2 日收破 / ±1.5% 緩衝）
     - 台美靜態 80/20 與 70/30（0050 / QQQ 台幣含息，年度或半年再平衡；可選附 SPY 對照）
  4. 必列壓力指標：全期間 CAGR / MDD / Calmar / 最長套牢日、滾動 1/3/5 年最差情境與正報酬機率、
     六次危機（2008 / 2011 / 2015 / 2018 / 2020 / 2022）個別最大回撤子表、
     120MA 盤整年假突破鞭打次數與耗損。
"""

from __future__ import annotations

import math
import os
import sys
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from research.backtest_engine import (  # noqa: E402
    calc_portfolio_metrics,
    calc_trade_cost,
)
from research.phase4_lab import (  # noqa: E402
    FORBIDDEN_CODES,
    TrendFilter120MA,
    _assert_not_forbidden_etf,
    _calc_max_etf_buy_shares,
    _lookup_code_map,
    _normalize_code,
    align_etf_total_return_series,
    simulate_0050_120ma_phase4,
)
from research.phase4_stress_tests import calc_rolling_1y_stats  # noqa: E402

__all__ = [
    "DEFAULT_CRISIS_WINDOWS",
    "DEFAULT_ROLLING_HORIZONS",
    "ALLOWED_STATIC_WEIGHTS",
    "ALLOWED_REBALANCE_FREQS",
    "DEFAULT_ANNUAL_FEE_DRAG_BPS",
    "DEFAULT_US_FX_FRICTION_PCT",
    "check_data_coverage",
    "format_data_coverage_markdown",
    "sanitize_yf_0050_split_glitch",
    "build_fx_adjusted_tr_series",
    "simulate_buy_and_hold_reinvest",
    "simulate_static_allocation",
    "calc_crisis_drawdowns",
    "calc_whipsaw_stats",
    "calc_multi_horizon_rolling",
    "format_phase5_long_cycle_markdown",
    "run_phase5_long_cycle",
    "splice_twii_backfill_0050",
    "calc_twd_appreciation_shock",
]

DEFAULT_ANNUAL_FEE_DRAG_BPS: float = 25.0
DEFAULT_US_FX_FRICTION_PCT: float = 0.1
SYNTHETIC_US_BASE_PRICE_TWD: float = 50.0  # 將美股代理正規化為貼近 00662 的台幣單價，避免 QQQ 單股 1.6 萬造成 20 萬小帳戶整股誤差

ALLOWED_STATIC_WEIGHTS: Tuple[Tuple[float, float], ...] = (
    (0.80, 0.20),
    (0.70, 0.30),
)
ALLOWED_REBALANCE_FREQS: Tuple[str, ...] = ("annual", "semiannual")

DEFAULT_CRISIS_WINDOWS: Tuple[Tuple[str, str, str], ...] = (
    ("2008 金融海嘯", "2008-01-01", "2009-03-31"),
    ("2011 歐債危機", "2011-01-01", "2011-12-31"),
    ("2015 陸股股災", "2015-04-01", "2016-02-29"),
    ("2018 貿易戰", "2018-01-01", "2018-12-31"),
    ("2020 疫情熔斷", "2020-01-01", "2020-04-30"),
    ("2022 暴力升息", "2022-01-01", "2022-12-31"),
)

DEFAULT_ROLLING_HORIZONS: Tuple[Tuple[str, int], ...] = (
    ("1Y", 252),
    ("3Y", 756),
    ("5Y", 1260),
)


# =====================================================================
# 內部格式化與匯率工具
# =====================================================================

def _fmt_pct(val: Optional[float], signed: bool = True) -> str:
    if val is None:
        return "-"
    return f"{val:+.2f}%" if signed else f"{val:.2f}%"


def _fmt_num(val: Optional[float], digits: int = 2) -> str:
    if val is None:
        return "-"
    return f"{val:.{digits}f}"


def _extract_fx_close_map(
    trading_dates: Sequence[str],
    fx_bars: Optional[Dict[str, Any]],
    max_daily_jump_pct: float = 15.0,
    min_valid_fx: float = 20.0,
    max_valid_fx: float = 45.0,
) -> Dict[str, float]:
    """對 USD/TWD 匯率序列進行無前視偏差前值填補與單日離群髒報價過濾。

    Yahoo Finance 的 TWD=X 偶有單日異常針刺（例如 2011 年底與 2015 年初單日驟降），
    凡超出合理台幣區間 [20, 45] 或相較前一有效匯率單日跳動 >= 15% 者視為髒報價，改沿用前值。
    """
    if not fx_bars:
        return {}
    out: Dict[str, float] = {}
    last_fx: Optional[float] = None
    for day in trading_dates:
        raw = fx_bars.get(day)
        val = 0.0
        if isinstance(raw, dict):
            val = float(raw.get("close", 0.0) or raw.get("open", 0.0) or 0.0)
        elif raw is not None:
            val = float(raw or 0.0)

        is_valid = min_valid_fx <= val <= max_valid_fx
        if is_valid and last_fx is not None and max_daily_jump_pct > 0:
            jump_pct = abs((val / last_fx) - 1.0) * 100.0
            if jump_pct >= max_daily_jump_pct:
                is_valid = False

        if is_valid:
            last_fx = val
            out[day] = val
        elif last_fx is not None:
            out[day] = last_fx
    return out


def _is_rebalance_day(prev_day: Optional[str], curr_day: str, freq: str) -> bool:
    """判斷 curr_day 是否跨越年度或半年度再平衡邊界。"""
    if prev_day is None:
        return False
    if freq == "annual":
        return curr_day[:4] != prev_day[:4]
    if freq == "semiannual":
        prev_half = (prev_day[:4], 1 if int(prev_day[5:7]) <= 6 else 2)
        curr_half = (curr_day[:4], 1 if int(curr_day[5:7]) <= 6 else 2)
        return curr_half != prev_half
    raise ValueError(f"不支援的再平衡頻率：{freq}（僅允許 {ALLOWED_REBALANCE_FREQS}）")


# =====================================================================
# 1. 早期免費資料健檢防呆（起算日、缺漏率、年度配息覆蓋筆數）
# =====================================================================

def _backward_adjust_for_splits(
    bars: Dict[str, Dict[str, float]],
    divs: Optional[Dict[str, float]],
    splits: Optional[Dict[str, float]],
) -> Tuple[Dict[str, Dict[str, float]], Dict[str, float]]:
    """將未還原拆分之原始 OHLC 與股利依拆股表往前還原（與 yfinance auto_adjust=False 口徑一致）。"""
    if not splits:
        return bars, dict(divs or {})
    valid_splits = sorted(
        (str(d), float(r)) for d, r in splits.items() if float(r or 0.0) > 0 and abs(float(r) - 1.0) > 1e-9
    )
    if not valid_splits:
        return bars, dict(divs or {})

    def _cum_factor_for(date_str: str) -> float:
        factor = 1.0
        for sp_d, ratio in valid_splits:
            if date_str < sp_d:
                factor *= ratio
        return factor

    adj_bars: Dict[str, Dict[str, float]] = {}
    for d, b in bars.items():
        fac = _cum_factor_for(str(d))
        if fac == 1.0:
            adj_bars[d] = dict(b)
        else:
            nb = dict(b)
            for k in ("open", "high", "low", "close"):
                if k in nb and nb[k] is not None:
                    nb[k] = float(nb[k]) / fac
            adj_bars[d] = nb

    adj_divs: Dict[str, float] = {}
    for d, amt in (divs or {}).items():
        fac = _cum_factor_for(str(d))
        adj_divs[d] = float(amt) / fac
    return adj_bars, adj_divs


def sanitize_yf_0050_split_glitch(
    bars_0050: Dict[str, Dict[str, float]],
    divs_0050: Optional[Dict[str, float]] = None,
    split_ratio: float = 4.0,
) -> Tuple[Dict[str, Dict[str, float]], Dict[str, float], Dict[str, Any]]:
    """自動偵測並修復 Yahoo Finance 0050.TW 歷史拆股還原斷層（冪等安全，絕不重複縮放）。

    已知 Yahoo Finance 髒資料實測口徑（0050 於 2025/6 執行 1 拆 4）：
    1. 股價斷層：2014-01-02（含）起已除以 4，但 2014-01-02 之前漏除以 4（單日出現約 -75% 假跳空）。
    2. 配息斷層：2015-10-26（含）起已除以 4（0.50 元），但 2013-10-24（1.35 元）與
       2014-10-24（1.55 元）仍為未除 4 原始值。
    若未來 Yahoo Finance 官方修正該斷層，偵測條件不成立時將自動跳過，不會重複除以 4。
    """
    adj_bars: Dict[str, Dict[str, float]] = {d: dict(b) for d, b in (bars_0050 or {}).items()}
    adj_divs: Dict[str, float] = {d: float(v) for d, v in (divs_0050 or {}).items()}

    sorted_dates = sorted(adj_bars.keys())
    price_split_date: Optional[str] = None
    price_jump_pct: Optional[float] = None
    prev_close: Optional[float] = None

    for d in sorted_dates:
        c = float(adj_bars[d].get("close", 0.0) or 0.0)
        if c <= 0:
            continue
        if prev_close is not None and prev_close > 0 and "2014-01-01" <= d <= "2014-01-15":
            ret_pct = ((c / prev_close) - 1.0) * 100.0
            if ret_pct <= -65.0:
                price_split_date = d
                price_jump_pct = round(ret_pct, 2)
                break
        prev_close = c

    price_fixed_days = 0
    if price_split_date is not None:
        for d in sorted_dates:
            if d < price_split_date:
                nb = adj_bars[d]
                for k in ("open", "high", "low", "close"):
                    if k in nb and nb[k] is not None:
                        nb[k] = float(nb[k]) / split_ratio
                price_fixed_days += 1

    div_fixed_records: List[Dict[str, Any]] = []
    for d in sorted(adj_divs.keys()):
        amt = float(adj_divs[d] or 0.0)
        if "2008-01-01" <= d < "2015-01-01" and amt >= 1.0:
            new_amt = round(amt / split_ratio, 6)
            adj_divs[d] = new_amt
            div_fixed_records.append({
                "date": d,
                "before": round(amt, 6),
                "after": new_amt,
            })

    summary: Dict[str, Any] = {
        "applied": bool(price_fixed_days > 0 or div_fixed_records),
        "split_ratio": split_ratio,
        "price_split_date": price_split_date,
        "price_jump_pct": price_jump_pct,
        "price_fixed_days": price_fixed_days,
        "div_fixed_count": len(div_fixed_records),
        "div_fixed_records": div_fixed_records,
    }
    return adj_bars, adj_divs, summary


def check_data_coverage(
    trading_dates: Sequence[str],
    bars_by_code: Dict[str, Dict[str, Dict[str, float]]],
    dividends_by_code: Optional[Dict[str, Dict[str, float]]] = None,
    fx_bars: Optional[Dict[str, Any]] = None,
    required_codes: Optional[Sequence[str]] = None,
    splits_by_code: Optional[Dict[str, Dict[str, float]]] = None,
    split_anomaly_threshold_pct: float = 30.0,
    div_yield_anomaly_threshold_pct: float = 8.0,
) -> Dict[str, Any]:
    """檢查各標的實際可用起算日、交易日覆蓋率、年度配息筆數、疑似未還原拆股跳空與異常高單筆配息。"""
    dates = list(trading_dates)
    rows: List[Dict[str, Any]] = []
    warnings: List[str] = []

    req_norms: Set[str] = {
        _normalize_code(c) for c in (required_codes or ("0050", "QQQ"))
    }
    first_dates_req: List[str] = []
    last_dates_req: List[str] = []

    for raw_code in bars_by_code.keys():
        norm = _normalize_code(raw_code)
        _assert_not_forbidden_etf(norm)
        day_bars = _lookup_code_map(bars_by_code, raw_code)
        day_divs = _lookup_code_map(dividends_by_code, raw_code)
        day_splits = _lookup_code_map(splits_by_code, raw_code)

        valid_days: List[str] = []
        anomalies: List[Dict[str, Any]] = []
        prev_close: Optional[float] = None
        for d in dates:
            b = day_bars.get(d)
            c = float(b.get("close", 0.0) or 0.0) if b else 0.0
            if c > 0:
                valid_days.append(d)
                if prev_close is not None and prev_close > 0:
                    sp_ratio = float(day_splits.get(d, 1.0) or 1.0)
                    if sp_ratio <= 0:
                        sp_ratio = 1.0
                    ret_pct = (((c * sp_ratio) / prev_close) - 1.0) * 100.0
                    if abs(ret_pct) >= split_anomaly_threshold_pct:
                        anomalies.append({
                            "date": d,
                            "ret_pct": round(ret_pct, 2),
                            "prev_close": prev_close,
                            "close": c,
                        })
                prev_close = c

        first_d = valid_days[0] if valid_days else None
        last_d = valid_days[-1] if valid_days else None
        span_days = (
            [d for d in dates if first_d <= d <= last_d]
            if (first_d and last_d)
            else []
        )
        missing_in_span = max(0, len(span_days) - len(valid_days))
        cov_pct = round((len(valid_days) / len(span_days)) * 100.0, 2) if span_days else 0.0

        div_dates = [
            d for d, amt in day_divs.items()
            if float(amt or 0.0) > 0 and (first_d is None or d >= first_d) and (last_d is None or d <= last_d)
        ]
        div_years = sorted({str(d)[:4] for d in div_dates})
        span_years = sorted({str(d)[:4] for d in span_days})

        # 檢查單筆配息殖利率是否異常（抓出 Yahoo Finance 漏除拆股倍數導致之假高息）
        div_anomalies: List[Dict[str, Any]] = []
        if div_yield_anomaly_threshold_pct > 0 and div_dates and valid_days:
            last_close_by_day: Dict[str, float] = {}
            running_close = 0.0
            for d in dates:
                b = day_bars.get(d)
                c = float(b.get("close", 0.0) or 0.0) if b else 0.0
                if c > 0:
                    running_close = c
                if running_close > 0:
                    last_close_by_day[d] = running_close
            for d in sorted(div_dates):
                amt = float(day_divs.get(d, 0.0) or 0.0)
                ref_c = last_close_by_day.get(d, 0.0)
                if ref_c > 0 and amt > 0:
                    y_pct = (amt / ref_c) * 100.0
                    if y_pct >= div_yield_anomaly_threshold_pct:
                        div_anomalies.append({
                            "date": d,
                            "amount": round(amt, 6),
                            "ref_close": round(ref_c, 4),
                            "yield_pct": round(y_pct, 2),
                        })

        if norm in req_norms:
            if first_d and last_d:
                first_dates_req.append(first_d)
                last_dates_req.append(last_d)
            else:
                warnings.append(f"必要標的 {norm} 無有效日線資料。")

        if first_d and first_d > "2008-01-01":
            warnings.append(f"{norm} 實際起算日為 {first_d}（晚於 2008 金融海嘯起點）。")
        elif first_d and first_d > "2006-06-30" and norm == "0050":
            warnings.append(f"0050 早期（2006–2007）資料起算於 {first_d}，將誠實依共同起算日標註。")

        if norm != "^TWII" and len(span_years) >= 3 and len(div_years) == 0:
            warnings.append(f"{norm} 配息紀錄為 0 筆，請確認 yfinance dividends 是否正常抓取。")

        if anomalies:
            first_a = anomalies[0]
            warnings.append(
                f"{norm} 偵測到 {len(anomalies)} 筆單日異常跳空（>= ±{split_anomaly_threshold_pct:.0f}%，"
                f"首筆 {first_a['date']} {first_a['ret_pct']:+.1f}%），請確認是否漏調股票拆分或髒資料。"
            )

        if div_anomalies:
            first_da = div_anomalies[0]
            warnings.append(
                f"{norm} 偵測到 {len(div_anomalies)} 筆單筆異常高配息（>= {div_yield_anomaly_threshold_pct:.0f}%，"
                f"首筆 {first_da['date']} 配 {first_da['amount']} / 價 {first_da['ref_close']} = {first_da['yield_pct']:.1f}%），"
                f"請確認配息是否漏除拆股倍數。"
            )

        rows.append({
            "code": norm,
            "first_date": first_d,
            "last_date": last_d,
            "valid_days": len(valid_days),
            "span_days": len(span_days),
            "missing_days": missing_in_span,
            "coverage_pct": cov_pct,
            "div_events": len(div_dates),
            "div_years_covered": len(div_years),
            "span_years": len(span_years),
            "anomaly_count": len(anomalies),
            "anomalies": anomalies,
            "div_anomaly_count": len(div_anomalies),
            "div_anomalies": div_anomalies,
        })

    if fx_bars is not None:
        fx_valid = []
        fx_outliers = []
        fx_last: Optional[float] = None
        for d in dates:
            raw = fx_bars.get(d)
            val = float(raw.get("close", 0.0) or 0.0) if isinstance(raw, dict) else float(raw or 0.0)
            if val > 0:
                is_outlier = not (20.0 <= val <= 45.0)
                if not is_outlier and fx_last is not None and abs((val / fx_last) - 1.0) * 100.0 >= 15.0:
                    is_outlier = True
                if is_outlier:
                    fx_outliers.append({"date": d, "value": round(val, 4), "prev": round(fx_last, 4) if fx_last else None})
                else:
                    fx_valid.append(d)
                    fx_last = val
        fx_first = fx_valid[0] if fx_valid else None
        fx_last_d = fx_valid[-1] if fx_valid else None
        fx_span = [d for d in dates if fx_first <= d <= fx_last_d] if (fx_first and fx_last_d) else []
        fx_cov = round((len(fx_valid) / len(fx_span)) * 100.0, 2) if fx_span else 0.0
        if fx_first and fx_last_d:
            first_dates_req.append(fx_first)
            last_dates_req.append(fx_last_d)
        else:
            warnings.append("USD/TWD 匯率序列無有效資料。")
        if fx_outliers:
            warnings.append(
                f"USD/TWD 匯率已自動過濾 {len(fx_outliers)} 筆單日離群髒報價（>= ±15% 或超出 [20, 45]，"
                f"首筆 {fx_outliers[0]['date']}={fx_outliers[0]['value']}），改沿用前值防假針刺。"
            )
        rows.append({
            "code": "USD/TWD",
            "first_date": fx_first,
            "last_date": fx_last_d,
            "valid_days": len(fx_valid),
            "span_days": len(fx_span),
            "missing_days": max(0, len(fx_span) - len(fx_valid)),
            "coverage_pct": fx_cov,
            "div_events": 0,
            "div_years_covered": 0,
            "span_years": len({d[:4] for d in fx_span}),
            "anomaly_count": len(fx_outliers),
            "anomalies": fx_outliers,
        })

    common_start = max(first_dates_req) if first_dates_req else (dates[0] if dates else None)
    common_end = min(last_dates_req) if last_dates_req else (dates[-1] if dates else None)
    common_dates = (
        [d for d in dates if common_start <= d <= common_end]
        if (common_start and common_end and common_start <= common_end)
        else []
    )

    return {
        "rows": rows,
        "common_start_date": common_start,
        "common_end_date": common_end,
        "common_trading_days": len(common_dates),
        "warnings": warnings,
    }


def format_data_coverage_markdown(coverage: Dict[str, Any]) -> str:
    """輸出早期資料健檢 Markdown 表格。"""
    lines = [
        "### 表 1｜早期資料覆蓋率、配息與拆股異常健檢表",
        f"- **共同有效區間**：`{coverage.get('common_start_date') or '-'}` ～ "
        f"`{coverage.get('common_end_date') or '-'}`（共 `{coverage.get('common_trading_days', 0)}` 個交易日）",
        "",
        "| 標的 | 實際起算日 | 迄日 | 有效日數 | 區間缺漏日 | 覆蓋率 | 配息筆數 | 有配息年數 / 總年數 | 異常跳空 |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in coverage.get("rows", []):
        div_ratio = f"{r['div_years_covered']} / {r['span_years']}" if r["code"] not in ("USD/TWD", "^TWII") else "-"
        lines.append(
            f"| {r['code']} | {r['first_date'] or '-'} | {r['last_date'] or '-'} | "
            f"{r['valid_days']} | {r['missing_days']} | {r['coverage_pct']:.1f}% | "
            f"{r['div_events']} | {div_ratio} | {r.get('anomaly_count', 0)} |"
        )
    if coverage.get("warnings"):
        lines.append("")
        lines.append("**資料健檢提醒**：")
        for w in coverage["warnings"]:
            lines.append(f"- {w}")
    return "\n".join(lines)


# =====================================================================
# 2. 匯率換算與年化費用率差額調整之含息還原序列
# =====================================================================

def build_fx_adjusted_tr_series(
    trading_dates: Sequence[str],
    bars_by_code: Dict[str, Dict[str, Dict[str, float]]],
    dividends_by_code: Optional[Dict[str, Dict[str, float]]] = None,
    fx_bars: Optional[Dict[str, Any]] = None,
    usd_codes: Sequence[str] = ("QQQ", "SPY"),
    annual_fee_drag_bps: float = DEFAULT_ANNUAL_FEE_DRAG_BPS,
    ma_period: int = 120,
    splits_by_code: Optional[Dict[str, Dict[str, float]]] = None,
) -> Dict[str, Dict[str, Any]]:
    """建立統一的含息還原序列：台股沿用原幣台幣，美股代理換算台幣並扣減年化內扣差。

    防失真重點：
    - 嚴格無前視偏差：USD/TWD 匯率僅前值填補，費用率差額逐日累乘扣減。
    - 選用參數 `splits_by_code`（預設 None 相容 yfinance auto_adjust=False）；若傳入未還原拆分資料
      則自動透傳給 `align_etf_total_return_series` 消除拆股斷層。
    - 美股代理提供 `tr_close_twd`（主口徑：台幣含息扣內扣差）、`synthetic_twd_price`（以 50 元起算之
      等值台幣淨值，消除 QQQ 單股高價在小資金整股買賣的失真）與 `tr_close_usd`（原幣對照）。
    """
    if annual_fee_drag_bps < 0 or annual_fee_drag_bps > 500:
        raise ValueError(f"annual_fee_drag_bps 須介於 0 ~ 500 bps，收到 {annual_fee_drag_bps}")

    aligned = align_etf_total_return_series(
        trading_dates=trading_dates,
        bars_by_code=bars_by_code,
        dividends_by_code=dividends_by_code,
        splits_by_code=splits_by_code,
        ma_period=ma_period,
    )
    fx_map = _extract_fx_close_map(trading_dates, fx_bars)
    usd_set = {_normalize_code(c) for c in usd_codes}
    daily_drag_factor = (1.0 - (float(annual_fee_drag_bps) / 10000.0)) ** (1.0 / 252.0)

    for code, entry in aligned.items():
        if code not in usd_set:
            entry["currency"] = "TWD"
            entry["tr_close_twd"] = dict(entry["tr_close"])
            entry["synthetic_twd_price"] = dict(entry["tr_close"])
            entry["synthetic_twd_open"] = {
                d: (entry["open"][d] if entry["open"].get(d) else entry["tr_close"].get(d))
                for d in trading_dates
                if d in entry["tr_close"]
            }
            continue

        if not fx_map:
            raise ValueError(f"轉換美股代理 {code} 為台幣時必須提供有效的 USD/TWD 匯率序列 fx_bars")

        tr_usd = entry["tr_close"]
        raw_usd = entry["raw_close"]
        open_usd = entry["open"]

        tr_twd: Dict[str, float] = {}
        syn_close: Dict[str, float] = {}
        syn_open: Dict[str, Optional[float]] = {}
        fx_used: Dict[str, float] = {}

        cum_drag = 1.0
        base_twd_tr: Optional[float] = None
        seen_first = False

        for day in trading_dates:
            u_tr = tr_usd.get(day)
            fx = fx_map.get(day)
            if u_tr is None or fx is None or u_tr <= 0 or fx <= 0:
                syn_open[day] = None
                continue
            if seen_first:
                cum_drag *= daily_drag_factor
            else:
                seen_first = True

            net_twd_tr = u_tr * fx * cum_drag
            if base_twd_tr is None:
                base_twd_tr = net_twd_tr

            syn_c = SYNTHETIC_US_BASE_PRICE_TWD * (net_twd_tr / base_twd_tr)
            tr_twd[day] = net_twd_tr
            syn_close[day] = syn_c
            fx_used[day] = fx

            o_u = open_usd.get(day)
            r_u = raw_usd.get(day)
            if o_u is not None and r_u is not None and o_u > 0 and r_u > 0:
                syn_open[day] = syn_c * (o_u / r_u)
            else:
                syn_open[day] = syn_c

        entry["currency"] = "USD_TO_TWD"
        entry["tr_close_usd"] = dict(tr_usd)
        entry["tr_close_twd"] = tr_twd
        entry["synthetic_twd_price"] = syn_close
        entry["synthetic_twd_open"] = syn_open
        entry["fx_rate"] = fx_used
        entry["annual_fee_drag_bps"] = float(annual_fee_drag_bps)

    return aligned


# =====================================================================
# 3. 買進持有（含息再投入）與台美靜態再平衡模擬器
# =====================================================================

def simulate_buy_and_hold_reinvest(
    trading_dates: Sequence[str],
    bars_etf: Dict[str, Dict[str, float]],
    dividends_etf: Optional[Dict[str, float]] = None,
    code: str = "0050",
    name: str = "0050 買進持有（含息再投入）",
    key: str = "0050_bh",
    initial_capital: float = 200000.0,
    fee_discount: float = 0.6,
    slippage_pct: float = 0.1,
    bench_0050_tr: Optional[Dict[str, float]] = None,
    splits_etf: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """20 年期公平對照基準：買進持有且於除息後次日開盤將現金股利再投入，完整計入手續費與滑價。"""
    norm = _normalize_code(code)
    _assert_not_forbidden_etf(norm)
    divs = dividends_etf or {}
    splits = splits_etf or {}

    cash = float(initial_capital)
    shares = 0
    total_cost_paid = 0.0
    total_divs = 0.0
    last_close = 0.0
    entry_date = ""
    pending_reinvest = False

    equity_curve: List[Dict[str, Any]] = []
    closed_trades: List[Dict[str, Any]] = []

    for day in trading_dates:
        # 若傳入未還原拆分資料，拆股日先行調整既有持股股數（避免假腰斬）
        sp_ratio = float(splits.get(day, 1.0) or 1.0)
        if shares > 0 and sp_ratio > 0 and abs(sp_ratio - 1.0) > 1e-9:
            shares = int(round(shares * sp_ratio))

        bar = bars_etf.get(day)
        c = float(bar.get("close", 0.0) or 0.0) if bar else 0.0
        o = float(bar.get("open", c) or c) if bar else 0.0

        if c > 0:
            # 1. 初次建倉或除息再投入（於開盤買進）
            if (shares == 0 or pending_reinvest) and o > 0:
                qty, cost = _calc_max_etf_buy_shares(cash, o, fee_discount, slippage_pct)
                if qty >= 1:
                    cash -= o * qty + cost
                    shares += qty
                    total_cost_paid += cost
                    if not entry_date:
                        entry_date = day
                pending_reinvest = False

            # 2. 除息日領取現金股利，排程於下一個有效交易日開盤再投入
            if shares > 0:
                div_amt = float(divs.get(day, 0.0) or 0.0)
                if div_amt > 0:
                    payout = round(div_amt * shares, 2)
                    cash += payout
                    total_divs += payout
                    pending_reinvest = True

            last_close = c

        pos_val = shares * last_close
        eq = cash + pos_val
        exp_pct = (pos_val / eq * 100.0) if eq > 0 else 0.0
        equity_curve.append({
            "date": day,
            "equity": round(eq, 2),
            "cash": round(cash, 2),
            "exposure_pct": round(exp_pct, 1),
            "open_positions": 1 if shares > 0 else 0,
        })

    if shares > 0 and last_close > 0:
        exit_cost = calc_trade_cost(
            last_close, shares, "sell", is_etf=True,
            fee_discount=fee_discount, slippage_pct=slippage_pct,
        )
        net_pnl = (cash + shares * last_close - exit_cost) - float(initial_capital)
        closed_trades.append({
            "code": norm,
            "strategy": "BH_REINVEST",
            "entry_date": entry_date,
            "exit_date": trading_dates[-1] if trading_dates else "",
            "shares": shares,
            "dividends_received": round(total_divs, 2),
            "total_cost": round(total_cost_paid + exit_cost, 2),
            "net_pnl": round(net_pnl, 2),
            "r_multiple": None,
            "ever_reached_8pct": False,
        })

    metrics = calc_portfolio_metrics(equity_curve, closed_trades, initial_capital, bench_0050_tr)
    return {
        "name": name,
        "key": key,
        "category": "buy_and_hold",
        "metrics": metrics,
        "equity_curve": equity_curve,
        "closed_trades": closed_trades,
    }


def simulate_static_allocation(
    trading_dates: Sequence[str],
    aligned_series: Dict[str, Dict[str, Any]],
    dividends_by_code: Optional[Dict[str, Dict[str, float]]] = None,
    tw_code: str = "0050",
    us_code: str = "QQQ",
    tw_weight: float = 0.80,
    us_weight: float = 0.20,
    rebalance_freq: str = "annual",
    initial_capital: float = 200000.0,
    fee_discount: float = 0.6,
    slippage_pct: float = 0.1,
    us_fx_friction_pct: float = DEFAULT_US_FX_FRICTION_PCT,
    bench_0050_tr: Optional[Dict[str, float]] = None,
    allow_custom_weights: bool = False,
    splits_by_code: Optional[Dict[str, Dict[str, float]]] = None,
) -> Dict[str, Any]:
    """台美靜態跨市場配置（80/20 或 70/30），固定年度或半年度再平衡。

    口徑說明：
    - 台股端（0050）：以實際股價交易整股，除息現金於次日開盤再投入 0050。
    - 美股代理端（QQQ / SPY）：以台幣含息扣內扣差後之等值淨值（synthetic_twd_price）交易，
      買賣同時計入元大 6 折手續費、ETF 賣出證交稅 0.1%、基本滑價 + 額外換匯／代理摩擦 `us_fx_friction_pct`。
    - 遇單邊休市日順延至雙邊皆可交易日再執行再平衡，絕不在休市日成交。
    """
    tw_norm = _normalize_code(tw_code)
    us_norm = _normalize_code(us_code)
    _assert_not_forbidden_etf(tw_norm)
    _assert_not_forbidden_etf(us_norm)

    w_pair = (round(float(tw_weight), 2), round(float(us_weight), 2))
    if not allow_custom_weights and w_pair not in ALLOWED_STATIC_WEIGHTS:
        raise ValueError(
            f"防過度擬合紅線：台美靜態配置僅允許 {ALLOWED_STATIC_WEIGHTS}，收到 {w_pair}"
        )
    if abs(w_pair[0] + w_pair[1] - 1.0) > 1e-6:
        raise ValueError(f"權重總和必須為 1.0，收到 {w_pair}")
    if rebalance_freq not in ALLOWED_REBALANCE_FREQS:
        raise ValueError(f"再平衡頻率僅允許 {ALLOWED_REBALANCE_FREQS}，收到 {rebalance_freq}")

    tw_s = aligned_series[tw_norm]
    us_s = aligned_series[us_norm]
    tw_divs = _lookup_code_map(dividends_by_code, tw_norm)
    tw_splits = _lookup_code_map(splits_by_code, tw_norm)
    us_slip = float(slippage_pct) + float(us_fx_friction_pct)

    cash = float(initial_capital)
    tw_shares = 0
    us_shares = 0
    initialized = False
    pending_rebalance = False
    pending_tw_div_reinvest = False
    prev_day: Optional[str] = None
    rebalance_count = 0
    total_cost_paid = 0.0
    total_tw_divs = 0.0

    last_tw_close = 0.0
    last_us_close = 0.0
    equity_curve: List[Dict[str, Any]] = []
    closed_trades: List[Dict[str, Any]] = []

    for day in trading_dates:
        # 若傳入未還原拆分資料，拆股日先行調整台股持股數（美股端 synthetic_twd_price 已由 TR 還原拆分）
        tw_sp = float(tw_splits.get(day, 1.0) or 1.0)
        if tw_shares > 0 and tw_sp > 0 and abs(tw_sp - 1.0) > 1e-9:
            tw_shares = int(round(tw_shares * tw_sp))
        tw_c = float(tw_s["raw_close"].get(day, 0.0) or 0.0)
        tw_o = tw_s["open"].get(day)
        tw_ok = bool(tw_s["is_tradable"].get(day, False)) and tw_o is not None and tw_o > 0

        us_c = float(us_s["synthetic_twd_price"].get(day, 0.0) or 0.0)
        us_o = us_s["synthetic_twd_open"].get(day)
        us_ok = bool(us_s["is_tradable"].get(day, False)) and us_o is not None and us_o > 0

        if initialized and _is_rebalance_day(prev_day, day, rebalance_freq):
            pending_rebalance = True

        # 1. 初次建倉（須雙邊皆可交易）
        if not initialized and tw_ok and us_ok:
            target_tw = cash * w_pair[0]
            target_us = cash * w_pair[1]
            q_tw, c_tw = _calc_max_etf_buy_shares(target_tw, float(tw_o), fee_discount, slippage_pct)
            if q_tw >= 1:
                cash -= float(tw_o) * q_tw + c_tw
                tw_shares += q_tw
                total_cost_paid += c_tw
            q_us, c_us = _calc_max_etf_buy_shares(min(cash, target_us), float(us_o), fee_discount, us_slip)
            if q_us >= 1:
                cash -= float(us_o) * q_us + c_us
                us_shares += q_us
                total_cost_paid += c_us
            initialized = True
            pending_rebalance = False

        # 2. 年度／半年度定期再平衡（先賣超重端，再買低配端）
        elif initialized and pending_rebalance and tw_ok and us_ok:
            tw_px = float(tw_o)
            us_px = float(us_o)
            total_eq = cash + tw_shares * tw_px + us_shares * us_px
            target_tw_val = total_eq * w_pair[0]
            target_us_val = total_eq * w_pair[1]

            cur_tw_val = tw_shares * tw_px
            cur_us_val = us_shares * us_px

            trade_happened = False
            # 先賣出超配端
            if cur_tw_val > target_tw_val + tw_px:
                sell_q = min(tw_shares, int((cur_tw_val - target_tw_val) // tw_px))
                if sell_q >= 1:
                    cost = calc_trade_cost(
                        tw_px, sell_q, "sell", is_etf=True,
                        fee_discount=fee_discount, slippage_pct=slippage_pct,
                    )
                    cash += tw_px * sell_q - cost
                    tw_shares -= sell_q
                    total_cost_paid += cost
                    trade_happened = True
                    closed_trades.append({
                        "code": tw_norm,
                        "strategy": "STATIC_REBAL",
                        "exit_date": day,
                        "shares": sell_q,
                        "total_cost": round(cost, 2),
                        "net_pnl": 0.0,
                        "r_multiple": None,
                        "ever_reached_8pct": False,
                    })

            if cur_us_val > target_us_val + us_px:
                sell_q = min(us_shares, int((cur_us_val - target_us_val) // us_px))
                if sell_q >= 1:
                    cost = calc_trade_cost(
                        us_px, sell_q, "sell", is_etf=True,
                        fee_discount=fee_discount, slippage_pct=us_slip,
                    )
                    cash += us_px * sell_q - cost
                    us_shares -= sell_q
                    total_cost_paid += cost
                    trade_happened = True
                    closed_trades.append({
                        "code": us_norm,
                        "strategy": "STATIC_REBAL",
                        "exit_date": day,
                        "shares": sell_q,
                        "total_cost": round(cost, 2),
                        "net_pnl": 0.0,
                        "r_multiple": None,
                        "ever_reached_8pct": False,
                    })

            # 再買進低配端
            need_tw = max(0.0, target_tw_val - tw_shares * tw_px)
            need_us = max(0.0, target_us_val - us_shares * us_px)
            if need_tw > tw_px and cash > tw_px:
                q_tw, c_tw = _calc_max_etf_buy_shares(min(cash, need_tw), tw_px, fee_discount, slippage_pct)
                if q_tw >= 1:
                    cash -= tw_px * q_tw + c_tw
                    tw_shares += q_tw
                    total_cost_paid += c_tw
                    trade_happened = True
            if need_us > us_px and cash > us_px:
                q_us, c_us = _calc_max_etf_buy_shares(min(cash, need_us), us_px, fee_discount, us_slip)
                if q_us >= 1:
                    cash -= us_px * q_us + c_us
                    us_shares += q_us
                    total_cost_paid += c_us
                    trade_happened = True

            if trade_happened:
                rebalance_count += 1
            pending_rebalance = False
            pending_tw_div_reinvest = False

        # 3. 非再平衡日之台股除息現金再投入（與美股 TR 連續再投入保持口徑對稱）
        elif initialized and pending_tw_div_reinvest and tw_ok:
            q_tw, c_tw = _calc_max_etf_buy_shares(cash, float(tw_o), fee_discount, slippage_pct)
            if q_tw >= 1:
                cash -= float(tw_o) * q_tw + c_tw
                tw_shares += q_tw
                total_cost_paid += c_tw
            pending_tw_div_reinvest = False

        # 4. 除息現金入帳（台股端；美股端已於 tr_close_twd 含息遞推反映）
        if tw_shares > 0 and tw_c > 0:
            div_amt = float(tw_divs.get(day, 0.0) or 0.0)
            if div_amt > 0:
                payout = round(div_amt * tw_shares, 2)
                cash += payout
                total_tw_divs += payout
                pending_tw_div_reinvest = True

        if tw_c > 0:
            last_tw_close = tw_c
        if us_c > 0:
            last_us_close = us_c

        pos_val = tw_shares * last_tw_close + us_shares * last_us_close
        eq = cash + pos_val
        exp_pct = (pos_val / eq * 100.0) if eq > 0 else 0.0
        equity_curve.append({
            "date": day,
            "equity": round(eq, 2),
            "cash": round(cash, 2),
            "exposure_pct": round(exp_pct, 1),
            "open_positions": (1 if tw_shares > 0 else 0) + (1 if us_shares > 0 else 0),
        })
        prev_day = day

    metrics = calc_portfolio_metrics(equity_curve, closed_trades, initial_capital, bench_0050_tr)
    # 以實際累計交易成本更新 total_cost_twd 與 cost_pct_of_capital（避免再平衡買進成本遺漏）
    metrics["total_cost_twd"] = round(total_cost_paid, 0)
    metrics["cost_pct_of_capital"] = round((total_cost_paid / float(initial_capital)) * 100.0, 2) if initial_capital > 0 else 0.0

    pct_tw = int(round(w_pair[0] * 100))
    pct_us = int(round(w_pair[1] * 100))
    freq_zh = "年調" if rebalance_freq == "annual" else "半年調"
    return {
        "name": f"台美靜態 {pct_tw}/{pct_us}（{tw_norm}/{us_norm}台幣含息·{freq_zh}）",
        "key": f"static_{pct_tw}_{pct_us}_{us_norm.lower()}_{rebalance_freq}",
        "category": "static_tw_us",
        "rebalance_count": rebalance_count,
        "tw_dividends_received": round(total_tw_divs, 2),
        "metrics": metrics,
        "equity_curve": equity_curve,
        "closed_trades": closed_trades,
    }


# =====================================================================
# 4. 壓力指標：六次危機個別最大回撤、120MA 鞭打統計、滾動 1/3/5 年
# =====================================================================

def calc_crisis_drawdowns(
    equity_curve: Sequence[Dict[str, Any]],
    crisis_windows: Sequence[Tuple[str, str, str]] = DEFAULT_CRISIS_WINDOWS,
) -> List[Dict[str, Any]]:
    """獨立拆算六次重大危機區間之最大回撤（MDD）與區間報酬。"""
    out: List[Dict[str, Any]] = []
    for label, start_d, end_d in crisis_windows:
        rows = [r for r in equity_curve if start_d <= str(r["date"]) <= end_d]
        if len(rows) < 5:
            out.append({
                "label": label,
                "start_date": start_d,
                "end_date": end_d,
                "days": len(rows),
                "mdd_pct": None,
                "period_ret_pct": None,
            })
            continue
        equities = [float(r["equity"]) for r in rows]
        peak = equities[0]
        mdd = 0.0
        for eq in equities:
            if eq >= peak:
                peak = eq
            elif peak > 0:
                dd = ((eq - peak) / peak) * 100.0
                if dd < mdd:
                    mdd = dd
        ret = ((equities[-1] - equities[0]) / equities[0]) * 100.0 if equities[0] > 0 else 0.0
        out.append({
            "label": label,
            "start_date": str(rows[0]["date"]),
            "end_date": str(rows[-1]["date"]),
            "days": len(rows),
            "mdd_pct": round(mdd, 2),
            "period_ret_pct": round(ret, 2),
        })
    return out


def calc_whipsaw_stats(
    closed_trades: Sequence[Dict[str, Any]],
    initial_capital: float = 200000.0,
) -> Dict[str, Any]:
    """統計 120MA 趨勢濾網之假突破鞭打次數與耗損（單筆淨損益 < 0 出場計為一次鞭打）。"""
    valid_trades = [t for t in closed_trades if t.get("strategy") != "STATIC_REBAL"]
    n_trades = len(valid_trades)
    if n_trades == 0:
        return {
            "n_trades": 0,
            "whipsaw_count": 0,
            "whipsaw_rate_pct": 0.0,
            "whipsaw_loss_twd": 0.0,
            "whipsaw_loss_pct_of_capital": 0.0,
            "whipsaws_by_year": {},
            "worst_whipsaw_year": None,
            "worst_whipsaw_year_count": 0,
        }

    whipsaw_count = 0
    whipsaw_loss = 0.0
    by_year: Dict[str, int] = {}

    for t in valid_trades:
        pnl = float(t.get("net_pnl", 0.0) or 0.0)
        if pnl < 0:
            whipsaw_count += 1
            whipsaw_loss += pnl
            yr = str(t.get("exit_date") or t.get("entry_date") or "")[:4]
            if yr:
                by_year[yr] = by_year.get(yr, 0) + 1

    worst_yr = None
    worst_cnt = 0
    for yr, cnt in sorted(by_year.items()):
        if cnt > worst_cnt:
            worst_cnt = cnt
            worst_yr = yr

    return {
        "n_trades": n_trades,
        "whipsaw_count": whipsaw_count,
        "whipsaw_rate_pct": round((whipsaw_count / n_trades) * 100.0, 1),
        "whipsaw_loss_twd": round(whipsaw_loss, 0),
        "whipsaw_loss_pct_of_capital": round((whipsaw_loss / float(initial_capital)) * 100.0, 2)
        if initial_capital > 0
        else 0.0,
        "whipsaws_by_year": by_year,
        "worst_whipsaw_year": worst_yr,
        "worst_whipsaw_year_count": worst_cnt,
    }


def calc_multi_horizon_rolling(
    equity_curve: Sequence[Dict[str, Any]],
    horizons: Sequence[Tuple[str, int]] = DEFAULT_ROLLING_HORIZONS,
) -> Dict[str, Dict[str, Any]]:
    """複用 Phase 4 D-05 滾動引擎，一次輸出 1 年 / 3 年 / 5 年滾動進場日報酬分布。"""
    return {
        label: calc_rolling_1y_stats(equity_curve, window_days=days)
        for label, days in horizons
    }


# =====================================================================
# 5. 一鍵總入口與完整 Markdown 報表
# =====================================================================

def format_phase5_long_cycle_markdown(report: Dict[str, Any]) -> str:
    """輸出 Phase 5 路線 A 完整 Markdown 壓力測試報表。"""
    sections: List[str] = [
        "## Phase 5（路線 A）20 年台美 ETF 全週期壓力測試報表",
        f"- **實戰口徑**：美股代理已換算 `USD/TWD` 並扣除 `{report['annual_fee_drag_bps']:.0f} bps/年` 內扣差＋"
        f"`{report['us_fx_friction_pct']:.2f}%` 單邊換匯／代理摩擦；0050 含息再投入。",
        "",
        format_data_coverage_markdown(report["coverage"]),
        "",
        "### 表 2｜全週期核心績效總表",
        "| 策略組別 | CAGR | MDD | Calmar | 最長套牢日 | 平均持股 | 總交易／調倉 | 累計成本 | 鞭打次數 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]

    for res in report["results"]:
        m = res["metrics"]
        cat = res.get("category", "")
        if cat == "trend_120ma":
            ws = res["whipsaw"]
            ws_str = f"{ws['whipsaw_count']} / {ws['n_trades']}"
            trade_str = f"{m['n_trades']} 筆"
        elif cat == "static_tw_us":
            ws_str = "-"
            trade_str = f"{res.get('rebalance_count', 0)} 次調倉"
        else:
            ws_str = "-"
            trade_str = f"{m['n_trades']} 筆"

        sections.append(
            f"| {res['name']} | {_fmt_pct(m.get('cagr_pct'))} | {_fmt_pct(m.get('mdd_pct'))} | "
            f"{_fmt_num(m.get('calmar_ratio'))} | {m.get('max_underwater_days', 0)} 日 | "
            f"{_fmt_pct(m.get('avg_exposure_pct'), signed=False)} | {trade_str} | "
            f"{_fmt_pct(m.get('cost_pct_of_capital'), signed=False)} | {ws_str} |"
        )

    # 表 3：滾動 1 年 / 3 年 / 5 年進場日測試
    sections.extend([
        "",
        "### 表 3｜滾動 1 年 / 3 年 / 5 年進場日壓力測試（正報酬機率 / P10 / 最差區間）",
        "| 策略組別 | 1Y 正機率 | 1Y P10 | 1Y 最差 | 3Y 正機率 | 3Y 最差 | 5Y 正機率 | 5Y 最差 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for res in report["results"]:
        r1 = res["rolling"].get("1Y", {})
        r3 = res["rolling"].get("3Y", {})
        r5 = res["rolling"].get("5Y", {})
        sections.append(
            f"| {res['name']} | "
            f"{_fmt_pct(r1.get('positive_prob_pct'), signed=False)} | {_fmt_pct(r1.get('p10_pct'))} | {_fmt_pct(r1.get('worst_ret_pct'))} | "
            f"{_fmt_pct(r3.get('positive_prob_pct'), signed=False)} | {_fmt_pct(r3.get('worst_ret_pct'))} | "
            f"{_fmt_pct(r5.get('positive_prob_pct'), signed=False)} | {_fmt_pct(r5.get('worst_ret_pct'))} |"
        )

    # 表 4：六次危機個別最大回撤
    crisis_labels = [c[0] for c in report["crisis_windows"]]
    header_cols = " | ".join(crisis_labels)
    sep_cols = " | ".join(["---:"] * len(crisis_labels))
    sections.extend([
        "",
        "### 表 4｜六次重大危機個別最大回撤（MDD）",
        f"| 策略組別 | {header_cols} |",
        f"| --- | {sep_cols} |",
    ])
    for res in report["results"]:
        c_map = {c["label"]: c["mdd_pct"] for c in res["crises"]}
        vals = " | ".join(_fmt_pct(c_map.get(lbl)) for lbl in crisis_labels)
        sections.append(f"| {res['name']} | {vals} |")

    # 表 5：120MA 假突破鞭打細項
    trend_results = [r for r in report["results"] if r.get("category") == "trend_120ma"]
    if trend_results:
        sections.extend([
            "",
            "### 表 5｜120MA 趨勢濾網假突破鞭打統計",
            "| 策略組別 | 總出場筆數 | 虧損鞭打次數 | 鞭打比例 | 累計鞭打耗損 | 佔本金比 | 最痛盤整年（次數） |",
            "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
        ])
        for res in trend_results:
            ws = res["whipsaw"]
            worst_str = (
                f"{ws['worst_whipsaw_year']}（{ws['worst_whipsaw_year_count']} 次）"
                if ws["worst_whipsaw_year"]
                else "無"
            )
            sections.append(
                f"| {res['name']} | {ws['n_trades']} | {ws['whipsaw_count']} | "
                f"{ws['whipsaw_rate_pct']:.1f}% | {ws['whipsaw_loss_twd']:+,.0f} 元 | "
                f"{ws['whipsaw_loss_pct_of_capital']:+.2f}% | {worst_str} |"
            )

    # 原幣對照備註（若有計算）
    if report.get("usd_raw_reference"):
        sections.extend(["", "### 附註｜美股代理原幣總報酬參考（未計匯率與 25 bps 內扣差）"])
        for code, ref in report["usd_raw_reference"].items():
            sections.append(
                f"- `{code}`（USD 原幣）：區間總報酬 `{_fmt_pct(ref['total_ret_pct'])}`、"
                f"CAGR `{_fmt_pct(ref['cagr_pct'])}`、MDD `{_fmt_pct(ref['mdd_pct'])}`"
            )

    # ^TWII 2008 金融海嘯參考（補足 yfinance 0050 僅從 2009 起算之盲區）
    twii_ref = report.get("twii_2008_reference")
    if twii_ref:
        sections.extend([
            "",
            "### 附註｜2008 金融海嘯大盤參考（`^TWII` 價格指數，補足 `0050.TW` 2009 起算盲區）",
            f"- 觀測區間：`{twii_ref['start_date']}` ～ `{twii_ref['end_date']}`（有效 `{twii_ref['n_days']}` 日），"
            f"`^TWII` 期間最大回撤（MDD）：`{_fmt_pct(twii_ref['mdd_pct'])}`（不含息價格指數，僅供海嘯極端跌幅尺度參考）。",
        ])

    return "\n".join(sections)


def _calc_raw_series_summary(tr_map: Dict[str, float], dates: Sequence[str]) -> Optional[Dict[str, Any]]:
    vals = [float(tr_map[d]) for d in dates if d in tr_map and tr_map[d] > 0]
    if len(vals) < 2:
        return None
    years = max(len(vals) / 252.0, 1.0 / 252.0)
    tot = ((vals[-1] - vals[0]) / vals[0]) * 100.0
    cagr = (((vals[-1] / vals[0]) ** (1.0 / years)) - 1.0) * 100.0
    peak = vals[0]
    mdd = 0.0
    for v in vals:
        if v >= peak:
            peak = v
        else:
            dd = ((v - peak) / peak) * 100.0
            if dd < mdd:
                mdd = dd
    return {
        "total_ret_pct": round(tot, 2),
        "cagr_pct": round(cagr, 2),
        "mdd_pct": round(mdd, 2),
    }


def run_phase5_long_cycle(
    trading_dates: Sequence[str],
    bars_by_code: Dict[str, Dict[str, Dict[str, float]]],
    dividends_by_code: Optional[Dict[str, Dict[str, float]]] = None,
    fx_bars: Optional[Dict[str, Any]] = None,
    initial_capital: float = 200000.0,
    fee_discount: float = 0.6,
    slippage_pct: float = 0.1,
    annual_fee_drag_bps: float = DEFAULT_ANNUAL_FEE_DRAG_BPS,
    us_fx_friction_pct: float = DEFAULT_US_FX_FRICTION_PCT,
    rebalance_freq: str = "annual",
    ma_filter_modes: Sequence[str] = ("2day", "band15"),
    include_spy_ref: bool = True,
    use_common_span: bool = True,
    crisis_windows: Sequence[Tuple[str, str, str]] = DEFAULT_CRISIS_WINDOWS,
    splits_by_code: Optional[Dict[str, Dict[str, float]]] = None,
) -> Dict[str, Any]:
    """一鍵執行 Phase 5 路線 A：20 年台美 ETF 全週期壓力測試。"""
    for raw_code in bars_by_code.keys():
        _assert_not_forbidden_etf(raw_code)

    required_codes = ["0050"]
    if _lookup_code_map(bars_by_code, "QQQ"):
        required_codes.append("QQQ")
    elif _lookup_code_map(bars_by_code, "SPY"):
        required_codes.append("SPY")

    coverage = check_data_coverage(
        trading_dates=trading_dates,
        bars_by_code=bars_by_code,
        dividends_by_code=dividends_by_code,
        fx_bars=fx_bars,
        required_codes=required_codes,
        splits_by_code=splits_by_code,
    )

    if use_common_span and coverage["common_start_date"] and coverage["common_end_date"]:
        c_start = coverage["common_start_date"]
        c_end = coverage["common_end_date"]
        active_dates = [d for d in trading_dates if c_start <= d <= c_end]
    else:
        active_dates = list(trading_dates)

    if len(active_dates) < 2:
        raise ValueError("共同有效交易日不足 2 日，無法執行 20 年全週期回測。")

    usd_codes = [c for c in ("QQQ", "SPY") if _lookup_code_map(bars_by_code, c)]
    aligned = build_fx_adjusted_tr_series(
        trading_dates=active_dates,
        bars_by_code=bars_by_code,
        dividends_by_code=dividends_by_code,
        fx_bars=fx_bars,
        usd_codes=usd_codes,
        annual_fee_drag_bps=annual_fee_drag_bps,
        ma_period=120,
        splits_by_code=splits_by_code,
    )

    bars_0050 = _lookup_code_map(bars_by_code, "0050")
    divs_0050 = _lookup_code_map(dividends_by_code, "0050")
    splits_0050 = _lookup_code_map(splits_by_code, "0050")
    # 若傳入未還原拆股資料，為 simulate_0050_120ma_phase4 預先往前還原拆股以防誤觸 120MA 假破線
    bars_0050_ma, divs_0050_ma = _backward_adjust_for_splits(bars_0050, divs_0050, splits_0050)
    bench_0050_tr = aligned["0050"]["tr_close"]

    results: List[Dict[str, Any]] = []

    # 1. 0050 買進持有（含息再投入）
    results.append(
        simulate_buy_and_hold_reinvest(
            trading_dates=active_dates,
            bars_etf=bars_0050,
            dividends_etf=divs_0050,
            code="0050",
            name="0050 買進持有（含息再投入）",
            key="0050_bh",
            initial_capital=initial_capital,
            fee_discount=fee_discount,
            slippage_pct=slippage_pct,
            bench_0050_tr=bench_0050_tr,
            splits_etf=splits_0050,
        )
    )

    # 2. 純 0050 + 120MA（連 2 日收破 / ±1.5% 緩衝）
    for mode in ma_filter_modes:
        res_ma = simulate_0050_120ma_phase4(
            trading_dates=active_dates,
            bars_0050=bars_0050_ma,
            dividends_0050=divs_0050_ma,
            ma_filter_mode=mode,
            initial_capital=initial_capital,
            fee_discount=fee_discount,
            slippage_pct=slippage_pct,
            bench_0050_tr=bench_0050_tr,
        )
        res_ma["category"] = "trend_120ma"
        results.append(res_ma)

    # 3. 台美靜態 80/20 與 70/30（0050 / QQQ 台幣含息）
    if "QQQ" in aligned:
        for w_tw, w_us in ALLOWED_STATIC_WEIGHTS:
            results.append(
                simulate_static_allocation(
                    trading_dates=active_dates,
                    aligned_series=aligned,
                    dividends_by_code=dividends_by_code,
                    tw_code="0050",
                    us_code="QQQ",
                    tw_weight=w_tw,
                    us_weight=w_us,
                    rebalance_freq=rebalance_freq,
                    initial_capital=initial_capital,
                    fee_discount=fee_discount,
                    slippage_pct=slippage_pct,
                    us_fx_friction_pct=us_fx_friction_pct,
                    bench_0050_tr=bench_0050_tr,
                    splits_by_code=splits_by_code,
                )
            )

    # 4. 可選附 SPY（台幣含息）對照組
    if include_spy_ref and "SPY" in aligned:
        for w_tw, w_us in ALLOWED_STATIC_WEIGHTS:
            results.append(
                simulate_static_allocation(
                    trading_dates=active_dates,
                    aligned_series=aligned,
                    dividends_by_code=dividends_by_code,
                    tw_code="0050",
                    us_code="SPY",
                    tw_weight=w_tw,
                    us_weight=w_us,
                    rebalance_freq=rebalance_freq,
                    initial_capital=initial_capital,
                    fee_discount=fee_discount,
                    slippage_pct=slippage_pct,
                    us_fx_friction_pct=us_fx_friction_pct,
                    splits_by_code=splits_by_code,
                    bench_0050_tr=bench_0050_tr,
                )
            )

    # 補齊每組策略之六次危機 MDD、滾動 1/3/5 年與鞭打統計
    for res in results:
        res["crises"] = calc_crisis_drawdowns(res["equity_curve"], crisis_windows=crisis_windows)
        res["rolling"] = calc_multi_horizon_rolling(res["equity_curve"])
        res["whipsaw"] = (
            calc_whipsaw_stats(res["closed_trades"], initial_capital=initial_capital)
            if res.get("category") == "trend_120ma"
            else None
        )

    usd_raw_ref: Dict[str, Any] = {}
    for u_code in usd_codes:
        summary = _calc_raw_series_summary(aligned[u_code]["tr_close_usd"], active_dates)
        if summary:
            usd_raw_ref[u_code] = summary

    twii_2008_ref: Optional[Dict[str, Any]] = None
    twii_bars = _lookup_code_map(bars_by_code, "^TWII")
    if twii_bars:
        twii_curve = [
            {"date": d, "equity": float(twii_bars[d]["close"])}
            for d in trading_dates
            if "2008-01-01" <= d <= "2009-03-31"
            and d in twii_bars
            and float(twii_bars[d].get("close", 0.0) or 0.0) > 0
        ]
        if len(twii_curve) >= 20:
            c2008 = calc_crisis_drawdowns(
                twii_curve,
                crisis_windows=(("2008 金融海嘯", "2008-01-01", "2009-03-31"),),
            )[0]
            if c2008.get("mdd_pct") is not None:
                twii_2008_ref = {
                    "start_date": twii_curve[0]["date"],
                    "end_date": twii_curve[-1]["date"],
                    "n_days": len(twii_curve),
                    "mdd_pct": c2008["mdd_pct"],
                }

    report: Dict[str, Any] = {
        "coverage": coverage,
        "active_dates": active_dates,
        "annual_fee_drag_bps": float(annual_fee_drag_bps),
        "us_fx_friction_pct": float(us_fx_friction_pct),
        "rebalance_freq": rebalance_freq,
        "crisis_windows": list(crisis_windows),
        "results": results,
        "usd_raw_reference": usd_raw_ref,
        "twii_2008_reference": twii_2008_ref,
    }
    report["markdown"] = format_phase5_long_cycle_markdown(report)
    return report


def splice_twii_backfill_0050(
    bars_0050: Dict[str, Dict[str, float]],
    bars_twii: Dict[str, Dict[str, float]],
) -> Tuple[Dict[str, Dict[str, float]], Dict[str, Any]]:
    """以 ^TWII 真實日報酬反向接合補齊 0050 最早有效日之前之歷史日線（補足 2008 金融海嘯回撤）。"""
    out = dict(bars_0050 or {})
    if not out or not bars_twii:
        return out, {"applied": False, "backfilled_days": 0, "anchor_date": None, "earliest_date": None}

    valid_0050_dates = sorted(d for d, b in out.items() if float(b.get("close", 0.0) or 0.0) > 0)
    if not valid_0050_dates:
        return out, {"applied": False, "backfilled_days": 0, "anchor_date": None, "earliest_date": None}

    anchor_date = valid_0050_dates[0]
    anchor_close = float(out[anchor_date]["close"])

    # 找 ^TWII 在 <= anchor_date 的所有有效交易日
    twii_valid = sorted(
        d for d, b in bars_twii.items()
        if d <= anchor_date and float(b.get("close", 0.0) or 0.0) > 0
    )
    if len(twii_valid) < 2:
        return out, {"applied": False, "backfilled_days": 0, "anchor_date": anchor_date, "earliest_date": anchor_date}

    anchor_twii_date = twii_valid[-1]
    anchor_twii_close = float(bars_twii[anchor_twii_date]["close"])
    if anchor_twii_close <= 0:
        return out, {"applied": False, "backfilled_days": 0, "anchor_date": anchor_date, "earliest_date": anchor_date}

    scale = anchor_close / anchor_twii_close
    backfilled = 0
    for d in twii_valid:
        if d >= anchor_date or d in out:
            continue
        tb = bars_twii[d]
        tc = float(tb.get("close", 0.0) or 0.0)
        if tc <= 0:
            continue
        to = float(tb.get("open", tc) or tc)
        th = float(tb.get("high", tc) or tc)
        tl = float(tb.get("low", tc) or tc)
        out[d] = {
            "open": round(to * scale, 4),
            "high": round(th * scale, 4),
            "low": round(tl * scale, 4),
            "close": round(tc * scale, 4),
            "volume": float(tb.get("volume", 1_000_000.0) or 1_000_000.0),
        }
        backfilled += 1

    earliest = min(out.keys()) if out else anchor_date
    return out, {
        "applied": backfilled > 0,
        "backfilled_days": backfilled,
        "anchor_date": anchor_date,
        "earliest_date": earliest,
    }


def calc_twd_appreciation_shock(
    allocations: Sequence[Tuple[str, float]],
    twd_appreciation_pct: float = 10.0,
) -> List[Dict[str, Any]]:
    """計算台幣急升 shock%（USD/TWD 急貶）對不同美股權重組合之即時靜態淨值衝擊。"""
    shock = abs(float(twd_appreciation_pct)) / 100.0
    rows: List[Dict[str, Any]] = []
    for name, us_w in allocations:
        w = max(0.0, min(1.0, float(us_w)))
        # 台幣升值 s（例如 USD/TWD 由 32 降至 28.8，降幅 10%）：美元計價資產換算台幣縮水 s
        impact_pct = round(-w * shock * 100.0, 2)
        rows.append({
            "name": name,
            "us_weight_pct": round(w * 100.0, 1),
            "twd_appreciation_pct": round(shock * 100.0, 1),
            "portfolio_impact_pct": impact_pct,
        })
    return rows

