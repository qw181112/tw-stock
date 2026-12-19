"""Meridian 子午線 · Phase 4 五組同台 PK 研究原型模組（純 Python 標準庫）。

開發邊界：
- 本模組位於 desktop_dev/，僅供 Phase 4 原型開發與離線驗證，絕不修改任何線上檔案與 v6.1 門檻。
- 正式否決 00631L（台灣 50 正 2）與任何槓桿／反向 ETF，於入口強制攔截。
- 嚴格遵守分析師核定之防失真口徑：
  1. 0050 / 0051 / 00662 / 00713 統一以台股掛牌真實含息還原總報酬計算動能與 120MA，並前值填補對齊休市日。
  2. 雙動能回看期僅允許 60 日與 120 日（粗顆粒防過擬合）。
  3. 雙動能固定於「每月最後一交易日收盤產訊號 → 次月第一交易日開盤換倉」（全數破 120MA 或動能轉負轉現金）。
  4. 0050 120MA 濾網僅測 3 組粗顆粒預設：直接收破（direct）/ 連 2 日收破（2day）/ ±1.5% 對稱緩衝帶（band15）。
  5. 主動池硬約束：同細分族群（subSector）最多同時持有 1 檔。
  6. 完整交易成本：元大 6 折手續費（零股低消 1 元、整股 20 元）、個股賣出稅 0.3%、ETF 賣出稅 0.1%、單邊滑價 0.1%。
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
    calc_entry_fill,
    calc_exit_fill,
    calc_portfolio_metrics,
    calc_position_size,
    calc_trade_cost,
    classify_warning_group,
    round_robin_candidates,
)
from research.strategy_lab import (  # noqa: E402
    _ImprovedPosition,
    _get_above20_pct,
    evaluate_subperiod_stability,
)
from scan_top100 import is_leveraged_or_inverse_etf  # noqa: E402

__all__ = [
    "FORBIDDEN_CODES",
    "VALID_MA_FILTER_MODES",
    "VALID_DUAL_MOMENTUM_LOOKBACKS",
    "VALID_EXEC_PRICE_MODES",
    "get_sub_sector",
    "align_etf_total_return_series",
    "TrendFilter120MA",
    "calc_subperiod_metrics",
    "simulate_0050_120ma_phase4",
    "simulate_swap_0050_active",
    "simulate_fixed_60_40",
    "simulate_dual_momentum_etf",
    "simulate_tw_us_dual_momentum",
    "simulate_tw_style_dual_momentum",
    "build_phase4_pk_table",
    "format_phase4_pk_markdown",
    "run_phase4_five_way_pk",
]

FORBIDDEN_CODES: Set[str] = {"00631L", "00632R", "00675L", "00676R", "00685L", "00686R"}
VALID_MA_FILTER_MODES: Tuple[str, ...] = ("direct", "2day", "band15")
VALID_DUAL_MOMENTUM_LOOKBACKS: Tuple[int, ...] = (60, 120)
VALID_EXEC_PRICE_MODES: Tuple[str, ...] = ("open", "close")


# =====================================================================
# 共用防呆與對齊工具
# =====================================================================

def _normalize_code(code: str) -> str:
    """正規化台股代號（去除 .TW / .TWO 後綴並轉大寫）。"""
    return str(code).strip().upper().split(".")[0]


def _assert_not_forbidden_etf(code: str, name: str = "") -> None:
    """強制攔截正式否決之 00631L（正 2）與任何槓桿／反向 ETF。"""
    norm = _normalize_code(code)
    if norm in FORBIDDEN_CODES or is_leveraged_or_inverse_etf(norm, name):
        raise ValueError(f"紅線攔截：{code} 屬於正式否決之槓桿／反向 ETF（含 00631L），嚴禁納入回測")


def _lookup_code_map(mapping: Optional[Dict[str, Any]], code: str) -> Dict[str, Any]:
    """同時相容 '0050'、'0050.TW'、'0050.TWO' 鍵名查找。"""
    if not mapping:
        return {}
    if code in mapping:
        return mapping[code] or {}
    norm = _normalize_code(code)
    for cand in (norm, f"{norm}.TW", f"{norm}.TWO"):
        if cand in mapping:
            return mapping[cand] or {}
    return {}


def get_sub_sector(sig: Dict[str, Any]) -> str:
    """依 HANDOFF 介面慣例萃取細分族群（subSector 優先，缺失回退 sector，仍空回傳空字串）。"""
    return str(sig.get("subSector") or sig.get("sector") or "").strip()


def _validate_exec_mode(exec_price_mode: str) -> str:
    """驗證執行價模式僅允許 'open'（T+1 開盤）或 'close'（T+1 收盤）。"""
    m = str(exec_price_mode).lower().strip()
    if m not in VALID_EXEC_PRICE_MODES:
        raise ValueError(f"執行價模式僅允許 {VALID_EXEC_PRICE_MODES}，收到 {exec_price_mode}")
    return m


def _resolve_exit_fill(
    bar: Optional[Dict[str, float]],
    prev_close: float,
    exec_mode: str,
) -> Optional[float]:
    """依 exec_mode（'open' / 'close'）計算出場價，並沿用 calc_exit_fill 之停牌與跌停鎖死防呆。"""
    open_fill = calc_exit_fill(bar, prev_close)
    if open_fill is None:
        return None
    if exec_mode == "close" and bar:
        c = float(bar.get("close", 0.0) or 0.0)
        return c if c > 0 else open_fill
    return open_fill


def align_etf_total_return_series(
    trading_dates: Sequence[str],
    bars_by_code: Dict[str, Dict[str, Dict[str, float]]],
    dividends_by_code: Optional[Dict[str, Dict[str, float]]] = None,
    splits_by_code: Optional[Dict[str, Dict[str, float]]] = None,
    codes: Optional[Sequence[str]] = None,
    ma_period: int = 120,
) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """統一計算各檔 ETF 的「休市日前值填補」與「無前視偏差含息還原總報酬序列」及 120MA。

    口徑說明：
    - 嚴格無前視偏差：第 t 日的含息還原價 tr_close[t] 僅使用 <= t 日收盤價與現金股利遞推：
        r_t = ((C_t * split_t + D_t) / C_{t-1}) - 1
        TR_t = TR_{t-1} * (1 + r_t)
      其中首個有效交易日設 TR_0 = C_0，使量級與收盤價一致且完全消除除息跳空假破線。
    - 休市／停牌日處理：當日無報價或收盤 <= 0 時，沿用前一個有效交易日收盤價填補（r_t = 0），
      同時標記 is_tradable[day] = False，確保交易模擬絕不在休市／停牌日成交。
    """
    target_codes = list(codes) if codes is not None else list(bars_by_code.keys())
    out: Dict[str, Dict[str, Dict[str, Any]]] = {}

    for raw_code in target_codes:
        norm = _normalize_code(raw_code)
        _assert_not_forbidden_etf(norm)
        day_bars = _lookup_code_map(bars_by_code, raw_code)
        day_divs = _lookup_code_map(dividends_by_code, raw_code)
        day_splits = _lookup_code_map(splits_by_code, raw_code)

        tr_close: Dict[str, float] = {}
        raw_close: Dict[str, float] = {}
        open_map: Dict[str, Optional[float]] = {}
        is_tradable: Dict[str, bool] = {}
        ma_tr: Dict[str, Optional[float]] = {}

        last_raw: Optional[float] = None
        last_tr: Optional[float] = None
        tr_window: List[float] = []

        for day in trading_dates:
            bar = day_bars.get(day)
            c = float(bar.get("close", 0.0) or 0.0) if bar else 0.0
            o = float(bar.get("open", 0.0) or 0.0) if bar else 0.0
            vol = float(bar.get("volume", 0.0) or 0.0) if bar else 0.0

            if c > 0:
                div_amt = float(day_divs.get(day, 0.0) or 0.0)
                split_ratio = float(day_splits.get(day, 1.0) or 1.0)
                if split_ratio <= 0:
                    split_ratio = 1.0

                if last_raw is None or last_tr is None:
                    curr_tr = c
                else:
                    daily_ret = ((c * split_ratio + div_amt) / last_raw) - 1.0
                    curr_tr = last_tr * (1.0 + daily_ret)

                last_raw = c
                last_tr = curr_tr
                tr_close[day] = curr_tr
                raw_close[day] = c
                open_map[day] = o if o > 0 else c
                # 若測試資料未提供 volume 欄位（None）但有有效 OHLC，視為可交易；若明示 volume == 0 則視為停牌不可交易
                has_vol_field = bar is not None and ("volume" in bar)
                is_tradable[day] = (vol > 0) if has_vol_field else True
            elif last_raw is not None and last_tr is not None:
                # 休市／暫停交易日：前值填補（含息總報酬與收盤價皆維持前日，標記不可成交）
                tr_close[day] = last_tr
                raw_close[day] = last_raw
                open_map[day] = None
                is_tradable[day] = False
            else:
                open_map[day] = None
                is_tradable[day] = False

            if day in tr_close:
                tr_window.append(tr_close[day])
                if len(tr_window) > ma_period:
                    tr_window.pop(0)
                ma_tr[day] = (sum(tr_window) / float(ma_period)) if len(tr_window) == ma_period else None
            else:
                ma_tr[day] = None

        out[norm] = {
            "tr_close": tr_close,
            "raw_close": raw_close,
            "open": open_map,
            "is_tradable": is_tradable,
            "ma120_tr": ma_tr,
        }
    return out


class TrendFilter120MA:
    """0050 120MA 3 組粗顆粒趨勢濾網狀態機（含息還原價）。

    模式限定（防 Overfitting）：
    - "direct"：收盤 > 120MA 持有、收盤 < 120MA 轉現金。
    - "2day"：收盤 > 120MA 持有、連續 2 個有效交易日收盤 < 120MA 才轉現金。
    - "band15"：±1.5% 對稱緩衝帶（> 120MA * 1.015 買回、< 120MA * 0.985 轉現金，帶內維持原狀）。
    """

    def __init__(self, mode: str = "direct") -> None:
        m = str(mode).lower().strip()
        if m not in VALID_MA_FILTER_MODES:
            raise ValueError(
                f"防 Overfitting 紅線：120MA 濾網僅允許 {VALID_MA_FILTER_MODES}，收到 {mode}"
            )
        self.mode = m
        self.in_market = False
        self.below_streak = 0

    def update(self, tr_close: Optional[float], ma120_tr: Optional[float], is_tradable: bool = True) -> bool:
        """於 T 日收盤更新濾網狀態並回傳下一交易日應持有（True）或轉現金（False）。"""
        if tr_close is None or ma120_tr is None or tr_close <= 0 or ma120_tr <= 0:
            return self.in_market
        if not is_tradable:
            # 休市／停牌填補日不推進連跌計數亦不切換訊號
            return self.in_market

        if self.mode == "direct":
            if not self.in_market and tr_close > ma120_tr:
                self.in_market = True
            elif self.in_market and tr_close < ma120_tr:
                self.in_market = False
            return self.in_market

        if self.mode == "2day":
            if tr_close < ma120_tr:
                self.below_streak += 1
            else:
                self.below_streak = 0
            if not self.in_market and tr_close > ma120_tr:
                self.in_market = True
            elif self.in_market and self.below_streak >= 2:
                self.in_market = False
            return self.in_market

        # band15: ±1.5% 對稱緩衝帶
        upper = ma120_tr * 1.015
        lower = ma120_tr * 0.985
        if not self.in_market and tr_close > upper:
            self.in_market = True
        elif self.in_market and tr_close < lower:
            self.in_market = False
        return self.in_market


# =====================================================================
# 2022–2023 非大牛市子期間獨立報表工具
# =====================================================================

def _calc_slice_perf(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """計算指定淨值切片之獨立總報酬、CAGR、MDD、Calmar 與平均持股比例。"""
    if len(rows) < 2:
        return {
            "days": len(rows),
            "start_date": rows[0]["date"] if rows else None,
            "end_date": rows[-1]["date"] if rows else None,
            "total_ret_pct": None,
            "cagr_pct": None,
            "mdd_pct": None,
            "calmar_ratio": None,
            "avg_exposure_pct": None,
        }
    equities = [float(r["equity"]) for r in rows]
    exposures = [float(r.get("exposure_pct", 0.0) or 0.0) for r in rows]
    n_days = len(equities)
    years = max(n_days / 252.0, 1.0 / 252.0)

    start_eq = equities[0]
    end_eq = equities[-1]
    total_ret = ((end_eq - start_eq) / start_eq) * 100.0 if start_eq > 0 else 0.0
    cagr = (((end_eq / start_eq) ** (1.0 / years)) - 1.0) * 100.0 if (start_eq > 0 and end_eq > 0) else -100.0

    peak = equities[0]
    mdd = 0.0
    for eq in equities:
        if eq >= peak:
            peak = eq
        elif peak > 0:
            dd = ((eq - peak) / peak) * 100.0
            if dd < mdd:
                mdd = dd

    calmar = round(cagr / abs(mdd), 2) if mdd < 0 else (99.0 if cagr > 0 else 0.0)
    return {
        "days": n_days,
        "start_date": str(rows[0]["date"]),
        "end_date": str(rows[-1]["date"]),
        "total_ret_pct": round(total_ret, 2),
        "cagr_pct": round(cagr, 2),
        "mdd_pct": round(mdd, 2),
        "calmar_ratio": calmar,
        "avg_exposure_pct": round(sum(exposures) / n_days, 1),
    }


def calc_subperiod_metrics(equity_curve: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """獨立拆出 2022–2023 非大牛市子期間（合併＋2022 空頭年＋2023 盤整年）之 CAGR / MDD / Calmar。"""
    rows_22_23 = [r for r in equity_curve if int(str(r["date"])[:4]) <= 2023]
    rows_2022 = [r for r in equity_curve if int(str(r["date"])[:4]) == 2022]
    rows_2023 = [r for r in equity_curve if int(str(r["date"])[:4]) == 2023]
    return {
        "combined_2022_2023": _calc_slice_perf(rows_22_23),
        "bear_2022": _calc_slice_perf(rows_2022),
        "sideways_2023": _calc_slice_perf(rows_2023),
    }


# =====================================================================
# 輔助：買入／賣出 ETF 計算（完整零股／整股手續費＋證交稅＋滑價）
# =====================================================================

def _calc_max_etf_buy_shares(
    budget: float,
    price: float,
    fee_discount: float,
    slippage_pct: float,
) -> Tuple[int, float]:
    """計算指定預算下最多可買進之 ETF 股數與實際買進交易成本。"""
    if budget <= 0 or price <= 0:
        return 0, 0.0
    est_rate = (0.001425 * fee_discount) + (slippage_pct / 100.0)
    qty = int(math.floor(budget / (price * (1.0 + est_rate))))
    while qty > 0:
        cost = calc_trade_cost(
            price, qty, "buy", is_etf=True, fee_discount=fee_discount, slippage_pct=slippage_pct
        )
        if price * qty + cost <= budget + 1e-9:
            return qty, cost
        qty -= 1
    return 0, 0.0


def _collect_active_candidates(
    day_sigs: Sequence[Dict[str, Any]],
    held_tks: Set[str],
    active_mode: str,
    above20: Optional[float],
    score_threshold_a: int,
    max_take: int,
) -> List[Dict[str, Any]]:
    """依模式或 v6.1 大盤溫度計收集乾淨主動候選（不含 ETF 與警示股）。"""
    m = str(active_mode).upper()
    use_a = False
    use_b = False
    if m == "A":
        use_a = True
    elif m == "B":
        use_b = True
    elif m == "AB":
        use_a = True
        use_b = True
    else:  # REGIME：大盤站上 20MA >= 60% 偏多打 B，其餘打 A
        if above20 is not None and float(above20) >= 60.0:
            use_b = True
        else:
            use_a = True

    cands_a: List[Dict[str, Any]] = []
    cands_b: List[Dict[str, Any]] = []
    for s in day_sigs:
        if s.get("etfMode") or _normalize_code(str(s.get("code", ""))).startswith("00"):
            continue
        tk = str(s.get("yf_ticker") or s.get("code"))
        if tk in held_tks:
            continue
        if use_a and int(s.get("score", 0) or 0) >= score_threshold_a:
            if classify_warning_group(s, for_breakout=False) == "clean":
                cands_a.append({"tk": tk, "code": str(s.get("code", tk)), "item": s, "strategy": "A"})
        if use_b and s.get("isBreakout") and s.get("breakoutTier") == "MAIN":
            if classify_warning_group(s, for_breakout=True) == "clean":
                cands_b.append({"tk": tk, "code": str(s.get("code", tk)), "item": s, "strategy": "B"})

    cands_a.sort(key=lambda x: (-int(x["item"].get("score", 0) or 0), x["code"]))
    cands_b.sort(key=lambda x: (-int(x["item"].get("momentumScore", 0) or 0), x["code"]))

    if m == "AB":
        merged = round_robin_candidates(cands_a, cands_b, max_total=max_take)
        for c in merged:
            c.setdefault("strategy", c.get("pickedStrategy", "A"))
        return merged
    return (cands_b if use_b else cands_a)[:max_take]


# =====================================================================
# 組 3：純 0050 + 120MA（冠軍基準，含息還原價＋3 組濾網）
# =====================================================================

def simulate_0050_120ma_phase4(
    trading_dates: Sequence[str],
    bars_0050: Dict[str, Dict[str, float]],
    dividends_0050: Optional[Dict[str, float]] = None,
    ma_filter_mode: str = "direct",
    initial_capital: float = 200000.0,
    fee_discount: float = 0.6,
    slippage_pct: float = 0.1,
    bench_0050_tr: Optional[Dict[str, float]] = None,
    exec_price_mode: str = "open",
) -> Dict[str, Any]:
    """組 3：純 0050 + 120MA（含息還原價判斷＋3 組粗顆粒濾網，T 日收盤訊號 → T+1 執行）。"""
    exec_mode = _validate_exec_mode(exec_price_mode)
    filt = TrendFilter120MA(mode=ma_filter_mode)
    aligned = align_etf_total_return_series(
        trading_dates=trading_dates,
        bars_by_code={"0050": bars_0050},
        dividends_by_code={"0050": dividends_0050 or {}},
        codes=["0050"],
        ma_period=120,
    )["0050"]
    divs = dividends_0050 or {}

    cash = float(initial_capital)
    shares = 0
    entry_date = ""
    entry_price = 0.0
    entry_cost = 0.0
    divs_received = 0.0
    hold_days = 0
    pending_target_in: Optional[bool] = None
    last_close = 0.0

    equity_curve: List[Dict[str, Any]] = []
    closed_trades: List[Dict[str, Any]] = []

    for day in trading_dates:
        bar = bars_0050.get(day)
        tradable = aligned["is_tradable"].get(day, False)
        raw_c = aligned["raw_close"].get(day, 0.0)

        # 1) 股利入帳
        if shares > 0:
            div_amt = float(divs.get(day, 0.0) or 0.0)
            if div_amt > 0:
                payout = round(div_amt * shares, 2)
                cash += payout
                divs_received += payout

        # 2) T+1 開盤執行昨日排程
        if tradable and bar and pending_target_in is not None:
            prev_c = last_close if last_close > 0 else raw_c
            if (not pending_target_in) and shares > 0:
                fill = _resolve_exit_fill(bar, prev_c, exec_mode)
                if fill is not None:
                    exit_cost = calc_trade_cost(
                        fill, shares, "sell", is_etf=True,
                        fee_discount=fee_discount, slippage_pct=slippage_pct,
                    )
                    cash += fill * shares - exit_cost
                    net_pnl = (fill - entry_price) * shares + divs_received - entry_cost - exit_cost
                    closed_trades.append({
                        "code": "0050",
                        "strategy": f"0050_120MA_{filt.mode}",
                        "entry_date": entry_date,
                        "exit_date": day,
                        "entry_price": round(entry_price, 2),
                        "exit_price": round(fill, 2),
                        "shares": shares,
                        "holding_days": hold_days,
                        "net_pnl": round(net_pnl, 2),
                        "total_cost": round(entry_cost + exit_cost, 2),
                        "dividends": round(divs_received, 2),
                        "r_multiple": None,
                        "ever_reached_8pct": False,
                        "reason": f"120MA({filt.mode})轉現金",
                    })
                    shares = 0
                    entry_date = ""
                    entry_price = 0.0
                    entry_cost = 0.0
                    divs_received = 0.0
                    hold_days = 0
                    pending_target_in = None
            elif pending_target_in and shares == 0:
                o = aligned["open"].get(day) if exec_mode == "open" else (raw_c if raw_c > 0 else None)
                if o and o > 0:
                    qty, cost = _calc_max_etf_buy_shares(cash, o, fee_discount, slippage_pct)
                    if qty >= 1:
                        cash -= o * qty + cost
                        shares = qty
                        entry_date = day
                        entry_price = o
                        entry_cost = cost
                        divs_received = 0.0
                        hold_days = 0
                pending_target_in = None
            else:
                pending_target_in = None

        if shares > 0:
            hold_days += 1

        # 3) 收盤更新含息還原 120MA 濾網狀態
        if raw_c > 0:
            last_close = raw_c
        tr_c = aligned["tr_close"].get(day)
        ma120 = aligned["ma120_tr"].get(day)
        if ma120 is not None and ma120 > 0:
            want_in = filt.update(tr_c, ma120, is_tradable=tradable)
            if want_in and shares == 0:
                pending_target_in = True
            elif (not want_in) and shares > 0:
                pending_target_in = False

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
        net_pnl = (last_close - entry_price) * shares + divs_received - entry_cost - exit_cost
        closed_trades.append({
            "code": "0050",
            "strategy": f"0050_120MA_{filt.mode}",
            "entry_date": entry_date,
            "exit_date": trading_dates[-1] if trading_dates else "",
            "entry_price": round(entry_price, 2),
            "exit_price": round(last_close, 2),
            "shares": shares,
            "holding_days": hold_days,
            "net_pnl": round(net_pnl, 2),
            "total_cost": round(entry_cost + exit_cost, 2),
            "dividends": round(divs_received, 2),
            "r_multiple": None,
            "ever_reached_8pct": False,
            "reason": "回測期末結算",
        })

    tr_bench = bench_0050_tr or aligned["tr_close"]
    metrics = calc_portfolio_metrics(equity_curve, closed_trades, initial_capital, bench_0050_tr=tr_bench)
    mode_labels = {"direct": "直接收破", "2day": "連2日收破", "band15": "±1.5%緩衝"}
    return {
        "name": f"組3｜純0050+120MA({mode_labels[filt.mode]})",
        "key": f"0050_120ma_{filt.mode}",
        "category": "組3基準",
        "metrics": metrics,
        "subperiod_2022_2023": calc_subperiod_metrics(equity_curve),
        "equity_curve": equity_curve,
        "closed_trades": closed_trades,
    }


# =====================================================================
# 組 1：每筆抽換版（0050 停泊上限 80% ＋ 主動開倉抽換／出場回流）
# =====================================================================

def simulate_swap_0050_active(
    trading_dates: Sequence[str],
    signals_by_date: Dict[str, List[Dict[str, Any]]],
    bar_lookup: Dict[str, Dict[str, Dict[str, float]]],
    bars_0050: Dict[str, Dict[str, float]],
    dividends_by_tk: Dict[str, Dict[str, float]],
    thermo_by_date: Dict[str, Dict[str, Any]],
    ma_filter_mode: str = "direct",
    active_mode: str = "REGIME",
    b_stop_mode: str = "2day",
    initial_capital: float = 200000.0,
    max_0050_park_ratio: float = 0.80,
    max_active_positions: int = 2,
    max_risk_per_trade: float = 3000.0,
    max_total_risk: float = 6000.0,
    chase_limit_pct: float = 5.0,
    fee_discount: float = 0.6,
    slippage_pct: float = 0.1,
    score_threshold_a: int = 80,
    bench_0050_tr: Optional[Dict[str, float]] = None,
    excluded_dates_by_tk: Optional[Dict[str, Set[str]]] = None,
    exec_price_mode: str = "open",
) -> Dict[str, Any]:
    """組 1：每筆抽換版。

    - 閒置資金停泊 0050（0050 停泊＋主動市值合計不超過總資產 80%，保留至少 20% 活錢緩衝）。
    - 主動單開倉時若活錢現金不足，即時賣出 0050 抽換現金（計入完整 ETF 賣出稅費滑價）。
    - 主動單出場回流後，若 0050 120MA 濾網為多頭且活錢超過緩衝，於隔日開盤買回 0050 停泊。
    - 主動池強制套用「同細分族群最多持有 1 檔」硬約束。
    """
    exec_mode = _validate_exec_mode(exec_price_mode)
    filt = TrendFilter120MA(mode=ma_filter_mode)
    divs_0050 = _lookup_code_map(dividends_by_tk, "0050")
    aligned = align_etf_total_return_series(
        trading_dates=trading_dates,
        bars_by_code={"0050": bars_0050},
        dividends_by_code={"0050": divs_0050},
        codes=["0050"],
        ma_period=120,
    )["0050"]

    cash = float(initial_capital)
    shares_0050 = 0
    avg_cost_0050 = 0.0
    last_close_0050 = 0.0
    pending_0050_hedge_sell = False
    pending_0050_park_buy = False

    positions: Dict[str, _ImprovedPosition] = {}
    pos_sub_sectors: Dict[str, str] = {}
    pending_entries: List[Dict[str, Any]] = []
    closed_trades: List[Dict[str, Any]] = []
    equity_curve: List[Dict[str, Any]] = []
    excl_map = excluded_dates_by_tk or {}
    recent_divs: Dict[str, List[Tuple[int, float]]] = {}
    last_close_by_tk: Dict[str, float] = {}

    swap_count = 0
    swap_cost_twd = 0.0

    for day_idx, day in enumerate(trading_dates):
        bar_0050 = bars_0050.get(day)
        tradable_0050 = aligned["is_tradable"].get(day, False)
        raw_c_0050 = aligned["raw_close"].get(day, 0.0)
        open_0050 = aligned["open"].get(day) if exec_mode == "open" else (raw_c_0050 if tradable_0050 and raw_c_0050 > 0 else None)

        # 1) 股利入帳（0050 ＋ 主動持股）
        if shares_0050 > 0:
            d0050 = float(divs_0050.get(day, 0.0) or 0.0)
            if d0050 > 0:
                cash += round(d0050 * shares_0050, 2)
        for tk, pos in list(positions.items()):
            div_amt = float(_lookup_code_map(dividends_by_tk, tk).get(day, 0.0) or 0.0)
            if div_amt > 0 and pos.shares > 0:
                payout = round(div_amt * pos.shares, 2)
                cash += payout
                pos.dividends_received += payout
                recent_divs.setdefault(tk, []).append((day_idx, div_amt))

        # 2) T+1：0050 破 120MA 避險賣出
        if pending_0050_hedge_sell and shares_0050 > 0 and tradable_0050 and bar_0050:
            prev_c0 = last_close_0050 if last_close_0050 > 0 else raw_c_0050
            fill0 = _resolve_exit_fill(bar_0050, prev_c0, exec_mode)
            if fill0 is not None:
                c_sell = calc_trade_cost(
                    fill0, shares_0050, "sell", is_etf=True,
                    fee_discount=fee_discount, slippage_pct=slippage_pct,
                )
                cash += fill0 * shares_0050 - c_sell
                net_pnl0 = (fill0 - avg_cost_0050) * shares_0050 - c_sell
                closed_trades.append({
                    "code": "0050",
                    "strategy": "SWAP_PARK_0050",
                    "entry_date": day,
                    "exit_date": day,
                    "entry_price": round(avg_cost_0050, 2),
                    "exit_price": round(fill0, 2),
                    "shares": shares_0050,
                    "holding_days": 1,
                    "net_pnl": round(net_pnl0, 2),
                    "total_cost": round(c_sell, 2),
                    "r_multiple": None,
                    "ever_reached_8pct": False,
                    "reason": f"0050破120MA({filt.mode})避險清倉",
                })
                shares_0050 = 0
                avg_cost_0050 = 0.0
                pending_0050_hedge_sell = False

        # 3) T+1 開盤：主動持股出場
        for tk, pos in list(positions.items()):
            if not pos.pending_action:
                continue
            bar = bar_lookup.get(tk, {}).get(day)
            prev_c = last_close_by_tk.get(tk, pos.entry_price)
            fill = _resolve_exit_fill(bar, prev_c, exec_mode)
            if fill is None:
                continue
            if pos.pending_action == "HALF" and pos.shares >= 2:
                sell_shares = pos.shares // 2
                cost = calc_trade_cost(
                    fill, sell_shares, "sell", is_etf=pos.is_etf,
                    fee_discount=fee_discount, slippage_pct=slippage_pct,
                )
                cash += fill * sell_shares - cost
                pos.realized_pnl += (fill - pos.entry_price) * sell_shares - cost
                pos.total_cost += cost
                pos.shares -= sell_shares
                pos.half_sold = True
                pos.breakeven_active = True
                pos.pending_action = None
                pos.pending_reason = ""
            else:
                sell_shares = pos.shares
                cost = calc_trade_cost(
                    fill, sell_shares, "sell", is_etf=pos.is_etf,
                    fee_discount=fee_discount, slippage_pct=slippage_pct,
                )
                cash += fill * sell_shares - cost
                pos.total_cost += cost
                net_pnl = (
                    pos.realized_pnl
                    + (fill - pos.entry_price) * sell_shares
                    - cost
                    + pos.dividends_received
                    - pos.entry_cost
                )
                r_mult = round(net_pnl / pos.initial_risk, 3) if pos.initial_risk > 0 else None
                closed_trades.append({
                    "code": pos.code,
                    "strategy": f"SWAP_{pos.strategy}",
                    "entry_date": pos.entry_date,
                    "exit_date": day,
                    "entry_price": round(pos.entry_price, 2),
                    "exit_price": round(fill, 2),
                    "shares": pos.initial_shares,
                    "holding_days": pos.holding_days,
                    "net_pnl": round(net_pnl, 2),
                    "total_cost": round(pos.total_cost, 2),
                    "dividends": round(pos.dividends_received, 2),
                    "r_multiple": r_mult,
                    "ever_reached_8pct": pos.ever_reached_8pct,
                    "reason": pos.pending_reason,
                })
                positions.pop(tk, None)
                pos_sub_sectors.pop(tk, None)

        # 4) T+1 開盤：主動新進場（現金不足時即時賣出 0050 抽換，並檢查同細分族群上限 1 檔）
        if pending_entries:
            thermo = thermo_by_date.get(day, {})
            thermo_hi = float(thermo.get("hi", 70) or 70)
            for cand in pending_entries:
                if len(positions) >= max_active_positions:
                    break
                tk = cand["tk"]
                if tk in positions or day in excl_map.get(tk, set()):
                    continue
                item = cand["item"]
                sub_sec = get_sub_sector(item)
                if sub_sec and sub_sec in pos_sub_sectors.values():
                    continue  # 同細分族群最多持有 1 檔

                bar = bar_lookup.get(tk, {}).get(day)
                prev_c = float(item.get("price", 0.0) or 0.0)
                fill_px = calc_entry_fill(prev_c, bar, mode=exec_mode, chase_limit_pct=chase_limit_pct)
                if fill_px is None:
                    continue

                strat = cand["strategy"]
                stop_px = float(item.get("breakoutStop") or item.get("stopLoss") or round(fill_px * 0.94, 1))
                if strat == "A":
                    stop_px = float(item.get("stopLoss") or round(fill_px * 0.93, 1))
                if stop_px >= fill_px:
                    stop_px = round(fill_px * 0.94, 1)

                active_val = sum(
                    p.shares * last_close_by_tk.get(k, p.entry_price)
                    for k, p in positions.items()
                )
                px0_ref = open_0050 or last_close_0050 or raw_c_0050
                park_val = shares_0050 * px0_ref
                total_eq = cash + active_val + park_val
                # 可動用資金 = 活錢現金 + 可抽換 0050（若當日 0050 可交易）
                swappable_cash = (park_val * 0.995) if (tradable_0050 and open_0050 and shares_0050 > 0) else 0.0
                avail_cash = cash + swappable_cash

                cur_total_risk = sum(
                    p.current_risk_twd(fee_discount=fee_discount, slippage_pct=slippage_pct)
                    for p in positions.values()
                )
                qty, init_risk = calc_position_size(
                    entry_price=fill_px,
                    stop_price=stop_px,
                    cash_available=avail_cash,
                    total_equity=total_eq,
                    current_invested=active_val,
                    thermo_hi_pct=thermo_hi,
                    current_total_risk=cur_total_risk,
                    max_risk_per_trade=max_risk_per_trade,
                    max_total_risk=max_total_risk,
                    max_positions=max_active_positions,
                    is_etf=False,
                    fee_discount=fee_discount,
                    slippage_pct=slippage_pct,
                )
                if qty < 1:
                    continue

                buy_cost = calc_trade_cost(
                    fill_px, qty, "buy", is_etf=False,
                    fee_discount=fee_discount, slippage_pct=slippage_pct,
                )
                need_cash = fill_px * qty + buy_cost

                # 若現金不足，賣出所需股數之 0050 抽換
                if need_cash > cash:
                    if not (tradable_0050 and open_0050 and shares_0050 > 0):
                        continue
                    shortfall = need_cash - cash
                    sell_est_rate = (0.001425 * fee_discount) + 0.001 + (slippage_pct / 100.0)
                    sell_qty = int(math.ceil(shortfall / (open_0050 * (1.0 - sell_est_rate))))
                    sell_qty = min(shares_0050, max(1, sell_qty))
                    c_swap = calc_trade_cost(
                        open_0050, sell_qty, "sell", is_etf=True,
                        fee_discount=fee_discount, slippage_pct=slippage_pct,
                    )
                    proceeds = open_0050 * sell_qty - c_swap
                    if cash + proceeds < need_cash:
                        if sell_qty < shares_0050:
                            sell_qty = min(shares_0050, sell_qty + 1)
                            c_swap = calc_trade_cost(
                                open_0050, sell_qty, "sell", is_etf=True,
                                fee_discount=fee_discount, slippage_pct=slippage_pct,
                            )
                            proceeds = open_0050 * sell_qty - c_swap
                    if cash + proceeds < need_cash:
                        continue
                    cash += proceeds
                    shares_0050 -= sell_qty
                    swap_count += 1
                    swap_cost_twd += c_swap
                    closed_trades.append({
                        "code": "0050",
                        "strategy": "SWAP_OUT_0050",
                        "entry_date": day,
                        "exit_date": day,
                        "entry_price": round(avg_cost_0050, 2),
                        "exit_price": round(open_0050, 2),
                        "shares": sell_qty,
                        "holding_days": 1,
                        "net_pnl": round((open_0050 - avg_cost_0050) * sell_qty - c_swap, 2),
                        "total_cost": round(c_swap, 2),
                        "r_multiple": None,
                        "ever_reached_8pct": False,
                        "reason": "抽換賣0050開主動單",
                    })
                    if shares_0050 == 0:
                        avg_cost_0050 = 0.0

                if need_cash > cash + 1e-9:
                    continue
                cash -= need_cash
                positions[tk] = _ImprovedPosition(
                    code=str(item.get("code", tk.split(".")[0])),
                    name=str(item.get("name", "")),
                    strategy=strat,
                    entry_date=day,
                    entry_price=fill_px,
                    shares=qty,
                    stop_loss=stop_px,
                    target_sell=float(item.get("targetSell") or 0.0),
                    vol_peak_60=item.get("volPeak60"),
                    breakout_stop=item.get("breakoutStop"),
                    key_bull_low_20=item.get("keyBullLow20"),
                    is_etf=False,
                    is_prototype_etf=False,
                    initial_risk=max(1.0, init_risk),
                    entry_cost=buy_cost,
                    b_stop_mode=b_stop_mode,
                )
                if sub_sec:
                    pos_sub_sectors[tk] = sub_sec
            pending_entries = []

        # 5) T+1 開盤：0050 多頭停泊（上限總資產 80%，保留 >= 20% 活錢緩衝）
        if pending_0050_park_buy and tradable_0050 and open_0050 and open_0050 > 0:
            active_val = sum(
                p.shares * last_close_by_tk.get(k, p.entry_price)
                for k, p in positions.items()
            )
            park_val = shares_0050 * open_0050
            total_eq = cash + active_val + park_val
            target_total_invested = total_eq * float(max_0050_park_ratio)
            buy_room = min(cash, target_total_invested - (active_val + park_val))
            # 僅當可停泊金額 >= 3,000 元才回補，避免微額碎股頻繁摩擦
            if buy_room >= 3000.0:
                qty_b, c_b = _calc_max_etf_buy_shares(buy_room, open_0050, fee_discount, slippage_pct)
                if qty_b >= 1:
                    prev_notional = avg_cost_0050 * shares_0050
                    cash -= open_0050 * qty_b + c_b
                    shares_0050 += qty_b
                    avg_cost_0050 = (prev_notional + open_0050 * qty_b) / shares_0050
                    swap_count += 1
                    swap_cost_twd += c_b
            pending_0050_park_buy = False

        # 6) 收盤更新與訊號排程
        if raw_c_0050 > 0:
            last_close_0050 = raw_c_0050

        tr_c = aligned["tr_close"].get(day)
        ma120 = aligned["ma120_tr"].get(day)
        if ma120 is not None and ma120 > 0:
            want_in = filt.update(tr_c, ma120, is_tradable=tradable_0050)
            if not want_in and shares_0050 > 0:
                pending_0050_hedge_sell = True
                pending_0050_park_buy = False
            elif want_in:
                pending_0050_hedge_sell = False
                pending_0050_park_buy = True

        day_sigs = signals_by_date.get(day, [])
        sig_by_tk = {str(s.get("yf_ticker") or s.get("code")): s for s in day_sigs}
        thermo = thermo_by_date.get(day, {})
        above20 = _get_above20_pct(thermo)

        for tk, pos in list(positions.items()):
            bar = bar_lookup.get(tk, {}).get(day)
            if bar and float(bar.get("close", 0.0) or 0.0) > 0:
                last_close_by_tk[tk] = float(bar["close"])
            curr_c = last_close_by_tk.get(tk, pos.entry_price)
            sig = sig_by_tk.get(tk, {})
            gap_sum = sum(amt for (d_i, amt) in recent_divs.get(tk, []) if 0 <= (day_idx - d_i) <= 15)
            act, reason = pos.evaluate_close_v3(
                curr_price=curr_c,
                ma5=sig.get("ma5"),
                ma10=sig.get("ma10"),
                ma20=sig.get("ma20"),
                above20_ratio=above20,
                recent_ex_div_gap=gap_sum,
                fee_discount=fee_discount,
                slippage_pct=slippage_pct,
            )
            if act:
                pos.pending_action = act
                pos.pending_reason = reason

        open_after_exit = sum(1 for p in positions.values() if p.pending_action != "FULL")
        if open_after_exit < max_active_positions:
            pending_entries = _collect_active_candidates(
                day_sigs=day_sigs,
                held_tks=set(positions.keys()),
                active_mode=active_mode,
                above20=above20,
                score_threshold_a=score_threshold_a,
                max_take=max_active_positions - open_after_exit + 4,
            )

        active_val = sum(p.shares * last_close_by_tk.get(k, p.entry_price) for k, p in positions.items())
        park_val = shares_0050 * last_close_0050
        eq = cash + active_val + park_val
        exp_pct = ((active_val + park_val) / eq * 100.0) if eq > 0 else 0.0
        equity_curve.append({
            "date": day,
            "equity": round(eq, 2),
            "cash": round(cash, 2),
            "exposure_pct": round(exp_pct, 1),
            "open_positions": len(positions) + (1 if shares_0050 > 0 else 0),
        })

    tr_bench = bench_0050_tr or aligned["tr_close"]
    metrics = calc_portfolio_metrics(equity_curve, closed_trades, initial_capital, bench_0050_tr=tr_bench)
    mode_labels = {"direct": "直接收破", "2day": "連2日收破", "band15": "±1.5%緩衝"}
    return {
        "name": f"組1｜每筆抽換版({mode_labels[filt.mode]})",
        "key": f"swap_0050_{filt.mode}",
        "category": "組1每筆抽換",
        "metrics": metrics,
        "subperiod_2022_2023": calc_subperiod_metrics(equity_curve),
        "swap_stats": {"swap_count": swap_count, "swap_cost_twd": round(swap_cost_twd, 2)},
        "equity_curve": equity_curve,
        "closed_trades": closed_trades,
    }


# =====================================================================
# 組 2：60/40 固定分倉簡化版（再平衡 3 細則 ＋ HWM 雙軌熔斷 ＋ 同細分族群上限 1 檔）
# =====================================================================

def simulate_fixed_60_40(
    trading_dates: Sequence[str],
    signals_by_date: Dict[str, List[Dict[str, Any]]],
    bar_lookup: Dict[str, Dict[str, Dict[str, float]]],
    bars_0050: Dict[str, Dict[str, float]],
    dividends_by_tk: Dict[str, Dict[str, float]],
    thermo_by_date: Dict[str, Dict[str, Any]],
    ma_filter_mode: str = "direct",
    active_mode: str = "REGIME",
    b_stop_mode: str = "2day",
    initial_capital: float = 200000.0,
    passive_target_ratio: float = 0.60,
    rebalance_drift_threshold: float = 0.10,
    max_active_positions: int = 2,
    max_risk_per_trade: float = 3000.0,
    max_total_risk: float = 6000.0,
    yellow_dd_twd: float = -8000.0,
    yellow_recover_dd_twd: float = -4000.0,
    red_dd_twd: float = -15000.0,
    red_cooldown_days: int = 10,
    post_red_recover_profit: float = 4000.0,
    total_equity_floor: float = 170000.0,
    chase_limit_pct: float = 5.0,
    fee_discount: float = 0.6,
    slippage_pct: float = 0.1,
    score_threshold_a: int = 80,
    bench_0050_tr: Optional[Dict[str, float]] = None,
    excluded_dates_by_tk: Optional[Dict[str, Set[str]]] = None,
    allow_trim_0050_rebalance: bool = False,
    exec_price_mode: str = "open",
) -> Dict[str, Any]:
    """組 2：60/40 固定分倉簡化版（12 萬 0050 / 8 萬主動池）。

    嚴格實作分析師定案全部細則：
    - 每月再平衡 3 細則：
      (1) 被動池總值對總資產比例偏離 60% 逾 10 個百分點（>70% 或 <50%）才調整。
      (2) 只動用閒置現金，絕不強制砍掉仍在持有的主動單（且預設 allow_trim_0050_rebalance=False 不強賣多頭 0050）。
      (3) 0050 破 120MA 轉出的避險現金嚴格隔離，不得挪入主動池，且避險期間暫停買入 0050 再平衡。
    - 主動軌道 HWM 高點回落雙軌熔斷（與再平衡資金完全脫鉤）：
      * 純交易損益曲線 = 主動累計已實現損益 + 主動未實現損益。
      * 黃燈（-8,000）：單筆風險減半至 1,500；回落收斂至 -4,000 以內或連贏 2 筆解除（禁換月自動解除）。
      * 紅燈（-15,000）：強制停權 10 交易日；重啟時重置 HWM 至當日水位並從半倉起步，須新基準獲利 +4,000 或連贏 2 筆恢復全倉。
      * 總體安全網：總資產 < 170,000（-15%）強制停開新主動單。
    - 主動池硬約束：上限 2 檔、單筆風險 <= 3,000、總風險 <= 6,000、同細分族群最多持有 1 檔。
    """
    exec_mode = _validate_exec_mode(exec_price_mode)
    filt = TrendFilter120MA(mode=ma_filter_mode)
    divs_0050 = _lookup_code_map(dividends_by_tk, "0050")
    aligned = align_etf_total_return_series(
        trading_dates=trading_dates,
        bars_by_code={"0050": bars_0050},
        dividends_by_code={"0050": divs_0050},
        codes=["0050"],
        ma_period=120,
    )["0050"]

    passive_cash = float(initial_capital) * float(passive_target_ratio)
    passive_hedge_cash = 0.0  # 0050 破 120MA 嚴格隔離避險現金
    passive_shares = 0
    passive_avg_cost = 0.0
    last_close_0050 = 0.0
    pending_passive_action: Optional[str] = None  # "BUY" | "SELL" | None

    active_cash = float(initial_capital) - passive_cash
    positions: Dict[str, _ImprovedPosition] = {}
    pos_sub_sectors: Dict[str, str] = {}
    pending_entries: List[Dict[str, Any]] = []
    closed_trades: List[Dict[str, Any]] = []
    equity_curve: List[Dict[str, Any]] = []
    excl_map = excluded_dates_by_tk or {}
    recent_divs: Dict[str, List[Tuple[int, float]]] = {}
    last_close_by_tk: Dict[str, float] = {}

    # 每月再平衡排程（月底收盤檢視 → 次月首日開盤執行）
    pending_rebalance: Optional[str] = None  # "PASSIVE_TO_ACTIVE" | "ACTIVE_TO_PASSIVE" | None

    # 主動軌道純交易損益曲線與雙軌熔斷狀態機（與再平衡資金完全脫鉤）
    active_realized_pnl = 0.0
    active_hwm = 0.0
    active_hwm_reset_base = 0.0
    breaker_state = "NORMAL"  # "NORMAL" | "YELLOW" | "RED"
    post_red_half = False
    red_cooldown_left = 0
    win_streak = 0

    risk_events: List[Dict[str, Any]] = []
    rebalance_events: List[Dict[str, Any]] = []

    def _calc_active_unrealized_pnl() -> float:
        total = 0.0
        for ptk, p in positions.items():
            px = last_close_by_tk.get(ptk, p.entry_price)
            # 納入已減碼實現損益與股利，扣除買進成本
            total += p.realized_pnl + (px - p.entry_price) * p.shares + p.dividends_received - p.entry_cost
        return total

    n_days = len(trading_dates)
    for day_idx, day in enumerate(trading_dates):
        bar_0050 = bars_0050.get(day)
        tradable_0050 = aligned["is_tradable"].get(day, False)
        raw_c_0050 = aligned["raw_close"].get(day, 0.0)
        open_0050 = aligned["open"].get(day) if exec_mode == "open" else (raw_c_0050 if tradable_0050 and raw_c_0050 > 0 else None)

        # 1) 股利入帳（被動與主動嚴格分帳）
        if passive_shares > 0:
            d0050 = float(divs_0050.get(day, 0.0) or 0.0)
            if d0050 > 0:
                payout0 = round(d0050 * passive_shares, 2)
                if filt.in_market:
                    passive_cash += payout0
                else:
                    passive_hedge_cash += payout0

        for tk, pos in list(positions.items()):
            div_amt = float(_lookup_code_map(dividends_by_tk, tk).get(day, 0.0) or 0.0)
            if div_amt > 0 and pos.shares > 0:
                payout = round(div_amt * pos.shares, 2)
                active_cash += payout
                pos.dividends_received += payout
                recent_divs.setdefault(tk, []).append((day_idx, div_amt))

        # 2) T+1：被動池 0050 趨勢濾網執行
        if tradable_0050 and bar_0050 and pending_passive_action:
            prev_c0 = last_close_0050 if last_close_0050 > 0 else raw_c_0050
            if pending_passive_action == "SELL" and passive_shares > 0:
                fill0 = _resolve_exit_fill(bar_0050, prev_c0, exec_mode)
                if fill0 is not None:
                    c_sell = calc_trade_cost(
                        fill0, passive_shares, "sell", is_etf=True,
                        fee_discount=fee_discount, slippage_pct=slippage_pct,
                    )
                    # 嚴格隔離進 passive_hedge_cash，絕不挪入主動池
                    passive_hedge_cash += fill0 * passive_shares - c_sell
                    closed_trades.append({
                        "code": "0050",
                        "strategy": f"FIXED60_0050_{filt.mode}",
                        "entry_date": day,
                        "exit_date": day,
                        "entry_price": round(passive_avg_cost, 2),
                        "exit_price": round(fill0, 2),
                        "shares": passive_shares,
                        "holding_days": 1,
                        "net_pnl": round((fill0 - passive_avg_cost) * passive_shares - c_sell, 2),
                        "total_cost": round(c_sell, 2),
                        "r_multiple": None,
                        "ever_reached_8pct": False,
                        "reason": f"被動池0050破120MA({filt.mode})轉隔離避險現金",
                    })
                    passive_shares = 0
                    passive_avg_cost = 0.0
                    pending_passive_action = None
            elif pending_passive_action == "BUY":
                # 解除避險時解凍避險現金歸回 passive_cash 買回 0050
                if passive_hedge_cash > 0:
                    passive_cash += passive_hedge_cash
                    passive_hedge_cash = 0.0
                if open_0050 and open_0050 > 0 and passive_cash > 0:
                    qty0, cost0 = _calc_max_etf_buy_shares(passive_cash, open_0050, fee_discount, slippage_pct)
                    if qty0 >= 1:
                        prev_notional = passive_avg_cost * passive_shares
                        passive_cash -= open_0050 * qty0 + cost0
                        passive_shares += qty0
                        passive_avg_cost = (prev_notional + open_0050 * qty0) / passive_shares
                pending_passive_action = None

        # 3) T+1 開盤：主動持股出場（更新純交易已實現損益與連勝紀錄）
        for tk, pos in list(positions.items()):
            if not pos.pending_action:
                continue
            bar = bar_lookup.get(tk, {}).get(day)
            prev_c = last_close_by_tk.get(tk, pos.entry_price)
            fill = _resolve_exit_fill(bar, prev_c, exec_mode)
            if fill is None:
                continue
            if pos.pending_action == "HALF" and pos.shares >= 2:
                sell_shares = pos.shares // 2
                cost = calc_trade_cost(
                    fill, sell_shares, "sell", is_etf=pos.is_etf,
                    fee_discount=fee_discount, slippage_pct=slippage_pct,
                )
                active_cash += fill * sell_shares - cost
                pos.realized_pnl += (fill - pos.entry_price) * sell_shares - cost
                pos.total_cost += cost
                pos.shares -= sell_shares
                pos.half_sold = True
                pos.breakeven_active = True
                pos.pending_action = None
                pos.pending_reason = ""
            else:
                sell_shares = pos.shares
                cost = calc_trade_cost(
                    fill, sell_shares, "sell", is_etf=pos.is_etf,
                    fee_discount=fee_discount, slippage_pct=slippage_pct,
                )
                active_cash += fill * sell_shares - cost
                pos.total_cost += cost
                net_pnl = (
                    pos.realized_pnl
                    + (fill - pos.entry_price) * sell_shares
                    - cost
                    + pos.dividends_received
                    - pos.entry_cost
                )
                active_realized_pnl += net_pnl
                if net_pnl > 0:
                    win_streak += 1
                else:
                    win_streak = 0

                r_mult = round(net_pnl / pos.initial_risk, 3) if pos.initial_risk > 0 else None
                closed_trades.append({
                    "code": pos.code,
                    "strategy": f"FIXED40_{pos.strategy}",
                    "entry_date": pos.entry_date,
                    "exit_date": day,
                    "entry_price": round(pos.entry_price, 2),
                    "exit_price": round(fill, 2),
                    "shares": pos.initial_shares,
                    "holding_days": pos.holding_days,
                    "net_pnl": round(net_pnl, 2),
                    "total_cost": round(pos.total_cost, 2),
                    "dividends": round(pos.dividends_received, 2),
                    "r_multiple": r_mult,
                    "ever_reached_8pct": pos.ever_reached_8pct,
                    "reason": pos.pending_reason,
                })
                positions.pop(tk, None)
                pos_sub_sectors.pop(tk, None)

        # 4) 次月首日開盤執行每月再平衡（嚴格遵守 3 細則）
        if pending_rebalance:
            px0_ref = open_0050 or last_close_0050 or raw_c_0050
            passive_val = passive_shares * px0_ref + passive_cash + passive_hedge_cash
            active_val = active_cash + sum(
                p.shares * last_close_by_tk.get(k, p.entry_price) for k, p in positions.items()
            )
            tot_eq = passive_val + active_val
            target_passive = tot_eq * float(passive_target_ratio)

            if pending_rebalance == "ACTIVE_TO_PASSIVE":
                # 細則 (2) 只動用閒置現金不砍主動單；細則 (3) 避險期間暫停買入 0050 再平衡
                if filt.in_market and tradable_0050 and open_0050 and open_0050 > 0:
                    need = max(0.0, target_passive - passive_val)
                    transfer = min(need, active_cash)
                    if transfer >= 1000.0:
                        active_cash -= transfer
                        passive_cash += transfer
                        qty_r, c_r = _calc_max_etf_buy_shares(passive_cash, open_0050, fee_discount, slippage_pct)
                        if qty_r >= 1:
                            prev_n = passive_avg_cost * passive_shares
                            passive_cash -= open_0050 * qty_r + c_r
                            passive_shares += qty_r
                            passive_avg_cost = (prev_n + open_0050 * qty_r) / passive_shares
                        rebalance_events.append({
                            "date": day,
                            "direction": "ACTIVE_TO_PASSIVE",
                            "amount": round(transfer, 2),
                        })
            elif pending_rebalance == "PASSIVE_TO_ACTIVE":
                # 細則 (3) 0050 破 120MA 轉出之 passive_hedge_cash 嚴格隔離不得挪入主動池
                if filt.in_market and passive_hedge_cash == 0.0:
                    excess = max(0.0, passive_val - target_passive)
                    transferred = 0.0
                    # 先撥被動閒置現金
                    from_cash = min(excess, passive_cash)
                    if from_cash > 0:
                        passive_cash -= from_cash
                        active_cash += from_cash
                        transferred += from_cash
                        excess -= from_cash
                    # 僅於顯式開啟 allow_trim_0050_rebalance 時才減碼超額 0050（預設 False 不強賣贏家 0050）
                    if allow_trim_0050_rebalance and excess >= 1000.0 and tradable_0050 and open_0050 and open_0050 > 0 and passive_shares > 0:
                        sell_qty = min(passive_shares, int(math.floor(excess / open_0050)))
                        if sell_qty >= 1:
                            c_s = calc_trade_cost(
                                open_0050, sell_qty, "sell", is_etf=True,
                                fee_discount=fee_discount, slippage_pct=slippage_pct,
                            )
                            proceeds = open_0050 * sell_qty - c_s
                            passive_shares -= sell_qty
                            active_cash += proceeds
                            transferred += proceeds
                            if passive_shares == 0:
                                passive_avg_cost = 0.0
                    if transferred > 0:
                        rebalance_events.append({
                            "date": day,
                            "direction": "PASSIVE_TO_ACTIVE",
                            "amount": round(transferred, 2),
                        })
            pending_rebalance = None

        # 5) 紅燈停權倒數推進（於開倉前檢核）
        if breaker_state == "RED":
            if red_cooldown_left > 0:
                red_cooldown_left -= 1
            if red_cooldown_left == 0:
                # 重啟：同步重置 HWM 至重啟當日純交易損益水位，並從半倉（YELLOW）起步
                curr_cum_pnl = active_realized_pnl + _calc_active_unrealized_pnl()
                active_hwm = curr_cum_pnl
                active_hwm_reset_base = curr_cum_pnl
                breaker_state = "YELLOW"
                post_red_half = True
                win_streak = 0
                risk_events.append({
                    "date": day,
                    "event": "RED_RESTART_HALF",
                    "reset_hwm": round(active_hwm, 2),
                })

        # 6) T+1 開盤：主動新進場（檢核總體安全網、紅燈停權、黃燈減半、同細分族群上限 1 檔）
        px0_now = open_0050 or last_close_0050 or raw_c_0050
        active_invested_now = sum(
            p.shares * last_close_by_tk.get(k, p.entry_price) for k, p in positions.items()
        )
        total_eq_now = passive_shares * px0_now + passive_cash + passive_hedge_cash + active_cash + active_invested_now
        can_open_active = (breaker_state != "RED") and (total_eq_now >= total_equity_floor)
        if not can_open_active and total_eq_now < total_equity_floor and pending_entries:
            risk_events.append({"date": day, "event": "TOTAL_EQUITY_FLOOR_BLOCK", "equity": round(total_eq_now, 2)})

        if pending_entries and can_open_active:
            thermo = thermo_by_date.get(day, {})
            thermo_hi = float(thermo.get("hi", 70) or 70)
            eff_max_risk_per_trade = (
                max_risk_per_trade * 0.5 if breaker_state == "YELLOW" else max_risk_per_trade
            )
            eff_max_total_risk = (
                max_total_risk * 0.5 if breaker_state == "YELLOW" else max_total_risk
            )

            for cand in pending_entries:
                if len(positions) >= max_active_positions:
                    break
                tk = cand["tk"]
                if tk in positions or day in excl_map.get(tk, set()):
                    continue
                item = cand["item"]
                sub_sec = get_sub_sector(item)
                if sub_sec and sub_sec in pos_sub_sectors.values():
                    continue  # 同細分族群最多持有 1 檔

                bar = bar_lookup.get(tk, {}).get(day)
                prev_c = float(item.get("price", 0.0) or 0.0)
                fill_px = calc_entry_fill(prev_c, bar, mode=exec_mode, chase_limit_pct=chase_limit_pct)
                if fill_px is None:
                    continue

                strat = cand["strategy"]
                stop_px = float(item.get("breakoutStop") or item.get("stopLoss") or round(fill_px * 0.94, 1))
                if strat == "A":
                    stop_px = float(item.get("stopLoss") or round(fill_px * 0.93, 1))
                if stop_px >= fill_px:
                    stop_px = round(fill_px * 0.94, 1)

                active_invested = sum(
                    p.shares * last_close_by_tk.get(k, p.entry_price) for k, p in positions.items()
                )
                active_pool_eq = active_cash + active_invested
                cur_total_risk = sum(
                    p.current_risk_twd(fee_discount=fee_discount, slippage_pct=slippage_pct)
                    for p in positions.values()
                )
                qty, init_risk = calc_position_size(
                    entry_price=fill_px,
                    stop_price=stop_px,
                    cash_available=active_cash,
                    total_equity=active_pool_eq,
                    current_invested=active_invested,
                    thermo_hi_pct=thermo_hi,
                    current_total_risk=cur_total_risk,
                    max_risk_per_trade=eff_max_risk_per_trade,
                    max_total_risk=eff_max_total_risk,
                    max_positions=max_active_positions,
                    is_etf=False,
                    fee_discount=fee_discount,
                    slippage_pct=slippage_pct,
                )
                if qty < 1:
                    continue
                buy_cost = calc_trade_cost(
                    fill_px, qty, "buy", is_etf=False,
                    fee_discount=fee_discount, slippage_pct=slippage_pct,
                )
                if fill_px * qty + buy_cost > active_cash + 1e-9:
                    continue
                active_cash -= fill_px * qty + buy_cost
                positions[tk] = _ImprovedPosition(
                    code=str(item.get("code", tk.split(".")[0])),
                    name=str(item.get("name", "")),
                    strategy=strat,
                    entry_date=day,
                    entry_price=fill_px,
                    shares=qty,
                    stop_loss=stop_px,
                    target_sell=float(item.get("targetSell") or 0.0),
                    vol_peak_60=item.get("volPeak60"),
                    breakout_stop=item.get("breakoutStop"),
                    key_bull_low_20=item.get("keyBullLow20"),
                    is_etf=False,
                    is_prototype_etf=False,
                    initial_risk=max(1.0, init_risk),
                    entry_cost=buy_cost,
                    b_stop_mode=b_stop_mode,
                )
                if sub_sec:
                    pos_sub_sectors[tk] = sub_sec
        pending_entries = []

        # 7) 收盤更新：0050 120MA 濾網 ＋ 主動持股出場評估
        if raw_c_0050 > 0:
            last_close_0050 = raw_c_0050

        tr_c = aligned["tr_close"].get(day)
        ma120 = aligned["ma120_tr"].get(day)
        if ma120 is not None and ma120 > 0:
            want_in = filt.update(tr_c, ma120, is_tradable=tradable_0050)
            if want_in and (passive_shares == 0 or passive_hedge_cash > 0 or passive_cash >= 3000.0):
                pending_passive_action = "BUY"
            elif (not want_in) and passive_shares > 0:
                pending_passive_action = "SELL"

        day_sigs = signals_by_date.get(day, [])
        sig_by_tk = {str(s.get("yf_ticker") or s.get("code")): s for s in day_sigs}
        thermo = thermo_by_date.get(day, {})
        above20 = _get_above20_pct(thermo)

        for tk, pos in list(positions.items()):
            bar = bar_lookup.get(tk, {}).get(day)
            if bar and float(bar.get("close", 0.0) or 0.0) > 0:
                last_close_by_tk[tk] = float(bar["close"])
            curr_c = last_close_by_tk.get(tk, pos.entry_price)
            sig = sig_by_tk.get(tk, {})
            gap_sum = sum(amt for (d_i, amt) in recent_divs.get(tk, []) if 0 <= (day_idx - d_i) <= 15)
            act, reason = pos.evaluate_close_v3(
                curr_price=curr_c,
                ma5=sig.get("ma5"),
                ma10=sig.get("ma10"),
                ma20=sig.get("ma20"),
                above20_ratio=above20,
                recent_ex_div_gap=gap_sum,
                fee_discount=fee_discount,
                slippage_pct=slippage_pct,
            )
            if act:
                pos.pending_action = act
                pos.pending_reason = reason

        # 8) 更新主動軌道純交易損益 HWM 與雙軌熔斷狀態（完全脫鉤再平衡轉帳）
        active_cum_pnl = active_realized_pnl + _calc_active_unrealized_pnl()
        if active_cum_pnl > active_hwm:
            active_hwm = active_cum_pnl
        active_dd_twd = active_cum_pnl - active_hwm

        if breaker_state != "RED":
            if active_dd_twd <= red_dd_twd:
                breaker_state = "RED"
                post_red_half = False
                red_cooldown_left = int(red_cooldown_days)
                win_streak = 0
                risk_events.append({
                    "date": day,
                    "event": "RED_TRIGGERED",
                    "active_dd_twd": round(active_dd_twd, 2),
                })
            elif breaker_state == "NORMAL" and active_dd_twd <= yellow_dd_twd:
                breaker_state = "YELLOW"
                post_red_half = False
                win_streak = 0
                risk_events.append({
                    "date": day,
                    "event": "YELLOW_TRIGGERED",
                    "active_dd_twd": round(active_dd_twd, 2),
                })
            elif breaker_state == "YELLOW":
                recovered = False
                if post_red_half:
                    if (active_cum_pnl - active_hwm_reset_base) >= post_red_recover_profit or win_streak >= 2:
                        recovered = True
                else:
                    if active_dd_twd >= yellow_recover_dd_twd or win_streak >= 2:
                        recovered = True
                if recovered:
                    breaker_state = "NORMAL"
                    post_red_half = False
                    risk_events.append({
                        "date": day,
                        "event": "YELLOW_CLEARED",
                        "active_dd_twd": round(active_dd_twd, 2),
                        "win_streak": win_streak,
                    })

        # 9) 挑選明日主動候選
        open_after_exit = sum(1 for p in positions.values() if p.pending_action != "FULL")
        if open_after_exit < max_active_positions and breaker_state != "RED":
            pending_entries = _collect_active_candidates(
                day_sigs=day_sigs,
                held_tks=set(positions.keys()),
                active_mode=active_mode,
                above20=above20,
                score_threshold_a=score_threshold_a,
                max_take=max_active_positions - open_after_exit + 4,
            )

        # 10) 月底收盤檢視每月再平衡條件（偏離 > 10% 才排程次月首日執行）
        passive_val_eod = passive_shares * last_close_0050 + passive_cash + passive_hedge_cash
        active_invested_eod = sum(
            p.shares * last_close_by_tk.get(k, p.entry_price) for k, p in positions.items()
        )
        active_val_eod = active_cash + active_invested_eod
        eq_eod = passive_val_eod + active_val_eod

        is_month_end = (day_idx < n_days - 1) and (str(day)[:7] != str(trading_dates[day_idx + 1])[:7])
        if is_month_end and eq_eod > 0:
            passive_ratio = passive_val_eod / eq_eod
            if passive_ratio > (passive_target_ratio + rebalance_drift_threshold):
                pending_rebalance = "PASSIVE_TO_ACTIVE"
            elif passive_ratio < (passive_target_ratio - rebalance_drift_threshold):
                pending_rebalance = "ACTIVE_TO_PASSIVE"

        invested_total = passive_shares * last_close_0050 + active_invested_eod
        exp_pct = (invested_total / eq_eod * 100.0) if eq_eod > 0 else 0.0
        equity_curve.append({
            "date": day,
            "equity": round(eq_eod, 2),
            "cash": round(passive_cash + passive_hedge_cash + active_cash, 2),
            "exposure_pct": round(exp_pct, 1),
            "open_positions": len(positions) + (1 if passive_shares > 0 else 0),
            "breaker_state": breaker_state,
            "active_cum_pnl": round(active_cum_pnl, 2),
        })

    tr_bench = bench_0050_tr or aligned["tr_close"]
    metrics = calc_portfolio_metrics(equity_curve, closed_trades, initial_capital, bench_0050_tr=tr_bench)
    mode_labels = {"direct": "直接收破", "2day": "連2日收破", "band15": "±1.5%緩衝"}
    return {
        "name": f"組2｜60/40固定分倉({mode_labels[filt.mode]})",
        "key": f"fixed_60_40_{filt.mode}",
        "category": "組2固定分倉",
        "metrics": metrics,
        "subperiod_2022_2023": calc_subperiod_metrics(equity_curve),
        "risk_events": risk_events,
        "rebalance_events": rebalance_events,
        "equity_curve": equity_curve,
        "closed_trades": closed_trades,
    }


# =====================================================================
# 組 4 & 組 5：雙動能 ETF 輪動（台美雙動能 / 純台股風格雙動能）
# =====================================================================

def simulate_dual_momentum_etf(
    trading_dates: Sequence[str],
    bars_by_code: Dict[str, Dict[str, Dict[str, float]]],
    dividends_by_code: Optional[Dict[str, Dict[str, float]]] = None,
    candidate_codes: Sequence[str] = ("0050", "00662", "00713"),
    lookback_days: int = 120,
    ma_period: int = 120,
    initial_capital: float = 200000.0,
    fee_discount: float = 0.6,
    slippage_pct: float = 0.1,
    bench_0050_tr: Optional[Dict[str, float]] = None,
    strategy_name: Optional[str] = None,
    strategy_key: Optional[str] = None,
    category: str = "雙動能ETF",
    exec_price_mode: str = "open",
) -> Dict[str, Any]:
    """雙動能 ETF 月底輪動引擎（嚴格遵守分析師 3 項防失真執行口徑）。

    防失真硬規則：
    1. 四檔 ETF 統一採台股掛牌真實含息還原總報酬計算動能與 120MA，並前值填補對齊休市日。
    2. lookback_days 僅允許 60 或 120（嚴禁多參數最佳化）。
    3. 固定於「每月最後一交易日收盤產訊號 → 次月第一交易日開盤換倉」；
       若所有候選 ETF 皆破 120MA 或動能 <= 0，全數轉入活錢現金。
    4. 嚴格攔截 00631L（正 2）與任何槓桿／反向 ETF。
    5. 完整計入元大 6 折手續費、ETF 賣出證交稅 0.1%、單邊滑價 0.1%。
    """
    exec_mode = _validate_exec_mode(exec_price_mode)
    if int(lookback_days) not in VALID_DUAL_MOMENTUM_LOOKBACKS:
        raise ValueError(
            f"防 Overfitting 紅線：雙動能回看期僅允許 {VALID_DUAL_MOMENTUM_LOOKBACKS}，收到 {lookback_days}"
        )

    norm_cands = [_normalize_code(c) for c in candidate_codes]
    if not norm_cands:
        raise ValueError("候選 ETF 清單不可為空")
    for c in norm_cands:
        _assert_not_forbidden_etf(c)

    aligned_map = align_etf_total_return_series(
        trading_dates=trading_dates,
        bars_by_code=bars_by_code,
        dividends_by_code=dividends_by_code,
        codes=norm_cands,
        ma_period=ma_period,
    )

    cash = float(initial_capital)
    held_code: Optional[str] = None
    held_shares = 0
    entry_date = ""
    entry_price = 0.0
    entry_cost = 0.0
    divs_received = 0.0
    hold_days = 0

    pending_target: Optional[str] = None  # "CASH" 或候選 ETF 代號，None 表示無排程
    equity_curve: List[Dict[str, Any]] = []
    closed_trades: List[Dict[str, Any]] = []
    rotation_log: List[Dict[str, Any]] = []

    n_days = len(trading_dates)
    for day_idx, day in enumerate(trading_dates):
        # 1) 持有 ETF 除息現金入帳
        if held_code and held_shares > 0:
            day_divs = _lookup_code_map(dividends_by_code, held_code)
            div_amt = float(day_divs.get(day, 0.0) or 0.0)
            if div_amt > 0:
                payout = round(div_amt * held_shares, 2)
                cash += payout
                divs_received += payout

        # 2) 次月第一個交易日開盤執行換倉（若休市／跌停鎖死則順延下一個可交易日）
        if pending_target is not None:
            # 2a) 若目前持股與目標不同，先賣出原持股
            sell_done = True
            if held_code and held_shares > 0 and held_code != pending_target:
                sell_done = False
                if aligned_map[held_code]["is_tradable"].get(day, False):
                    bar_old = _lookup_code_map(bars_by_code, held_code).get(day)
                    prev_c_old = aligned_map[held_code]["raw_close"].get(
                        trading_dates[day_idx - 1], entry_price
                    ) if day_idx > 0 else entry_price
                    fill_sell = _resolve_exit_fill(bar_old, prev_c_old, exec_mode)
                    if fill_sell is not None:
                        c_sell = calc_trade_cost(
                            fill_sell, held_shares, "sell", is_etf=True,
                            fee_discount=fee_discount, slippage_pct=slippage_pct,
                        )
                        cash += fill_sell * held_shares - c_sell
                        net_pnl = (fill_sell - entry_price) * held_shares + divs_received - entry_cost - c_sell
                        closed_trades.append({
                            "code": held_code,
                            "strategy": f"DUAL_MOM_{lookback_days}D",
                            "entry_date": entry_date,
                            "exit_date": day,
                            "entry_price": round(entry_price, 2),
                            "exit_price": round(fill_sell, 2),
                            "shares": held_shares,
                            "holding_days": hold_days,
                            "net_pnl": round(net_pnl, 2),
                            "total_cost": round(entry_cost + c_sell, 2),
                            "dividends": round(divs_received, 2),
                            "r_multiple": None,
                            "ever_reached_8pct": False,
                            "reason": f"月底雙動能換倉->{pending_target}",
                        })
                        held_code = None
                        held_shares = 0
                        entry_date = ""
                        entry_price = 0.0
                        entry_cost = 0.0
                        divs_received = 0.0
                        hold_days = 0
                        sell_done = True

            # 2b) 原持股已清空（或原本就空手），依目標買進新 ETF 或保留現金
            if sell_done:
                if pending_target == "CASH":
                    pending_target = None
                elif held_code == pending_target:
                    # 目標與現持股相同，零動作不換手
                    pending_target = None
                else:
                    if aligned_map[pending_target]["is_tradable"].get(day, False):
                        open_new = (
                            aligned_map[pending_target]["open"].get(day)
                            if exec_mode == "open"
                            else aligned_map[pending_target]["raw_close"].get(day)
                        )
                        if open_new and open_new > 0:
                            qty_new, c_buy = _calc_max_etf_buy_shares(
                                cash, open_new, fee_discount, slippage_pct
                            )
                            if qty_new >= 1:
                                cash -= open_new * qty_new + c_buy
                                held_code = pending_target
                                held_shares = qty_new
                                entry_date = day
                                entry_price = open_new
                                entry_cost = c_buy
                                divs_received = 0.0
                                hold_days = 0
                            pending_target = None

        if held_code and held_shares > 0:
            hold_days += 1

        # 3) 每月最後一個交易日收盤產訊號 → 排程次月第一交易日開盤換倉
        is_month_end = (day_idx < n_days - 1) and (str(day)[:7] != str(trading_dates[day_idx + 1])[:7])
        if is_month_end and day_idx >= lookback_days:
            prev_lb_day = trading_dates[day_idx - lookback_days]
            best_code: Optional[str] = None
            best_mom: float = -1e9
            scores_snapshot: Dict[str, Optional[float]] = {}

            for code in norm_cands:
                tr_now = aligned_map[code]["tr_close"].get(day)
                tr_lb = aligned_map[code]["tr_close"].get(prev_lb_day)
                ma120 = aligned_map[code]["ma120_tr"].get(day)
                if tr_now is None or tr_lb is None or tr_lb <= 0 or ma120 is None or ma120 <= 0:
                    scores_snapshot[code] = None
                    continue
                mom = (tr_now / tr_lb) - 1.0
                scores_snapshot[code] = round(mom * 100.0, 2)
                # 雙重條件：含息絕對動能 > 0 且 含息價站上 120MA
                if mom > 0.0 and tr_now > ma120:
                    if mom > best_mom:
                        best_mom = mom
                        best_code = code

            next_target = best_code if best_code is not None else "CASH"
            pending_target = next_target
            rotation_log.append({
                "signal_date": day,
                "exec_date": trading_dates[day_idx + 1],
                "target": next_target,
                "momentum_pct": scores_snapshot,
            })

        # 4) 記錄每日淨值曲線
        pos_val = 0.0
        if held_code and held_shares > 0:
            c_held = aligned_map[held_code]["raw_close"].get(day, entry_price)
            pos_val = held_shares * c_held
        eq = cash + pos_val
        exp_pct = (pos_val / eq * 100.0) if eq > 0 else 0.0
        equity_curve.append({
            "date": day,
            "equity": round(eq, 2),
            "cash": round(cash, 2),
            "exposure_pct": round(exp_pct, 1),
            "open_positions": 1 if held_shares > 0 else 0,
            "held_code": held_code or "CASH",
        })

    # 期末結算未平倉 ETF 僅供統計
    if held_code and held_shares > 0 and trading_dates:
        last_day = trading_dates[-1]
        last_c = aligned_map[held_code]["raw_close"].get(last_day, entry_price)
        if last_c > 0:
            c_exit = calc_trade_cost(
                last_c, held_shares, "sell", is_etf=True,
                fee_discount=fee_discount, slippage_pct=slippage_pct,
            )
            net_pnl = (last_c - entry_price) * held_shares + divs_received - entry_cost - c_exit
            closed_trades.append({
                "code": held_code,
                "strategy": f"DUAL_MOM_{lookback_days}D",
                "entry_date": entry_date,
                "exit_date": last_day,
                "entry_price": round(entry_price, 2),
                "exit_price": round(last_c, 2),
                "shares": held_shares,
                "holding_days": hold_days,
                "net_pnl": round(net_pnl, 2),
                "total_cost": round(entry_cost + c_exit, 2),
                "dividends": round(divs_received, 2),
                "r_multiple": None,
                "ever_reached_8pct": False,
                "reason": "回測期末結算",
            })

    tr_bench = bench_0050_tr
    if tr_bench is None and "0050" in aligned_map:
        tr_bench = aligned_map["0050"]["tr_close"]

    metrics = calc_portfolio_metrics(equity_curve, closed_trades, initial_capital, bench_0050_tr=tr_bench)
    cands_tag = "/".join(norm_cands)
    return {
        "name": strategy_name or f"雙動能ETF({cands_tag}, {lookback_days}D)",
        "key": strategy_key or f"dual_mom_{'_'.join(norm_cands)}_{lookback_days}d",
        "category": category,
        "metrics": metrics,
        "subperiod_2022_2023": calc_subperiod_metrics(equity_curve),
        "rotation_log": rotation_log,
        "equity_curve": equity_curve,
        "closed_trades": closed_trades,
    }


def simulate_tw_us_dual_momentum(
    trading_dates: Sequence[str],
    bars_by_code: Dict[str, Dict[str, Dict[str, float]]],
    dividends_by_code: Optional[Dict[str, Dict[str, float]]] = None,
    lookback_days: int = 120,
    initial_capital: float = 200000.0,
    fee_discount: float = 0.6,
    slippage_pct: float = 0.1,
    bench_0050_tr: Optional[Dict[str, float]] = None,
    exec_price_mode: str = "open",
) -> Dict[str, Any]:
    """新增組 A（組 4）：台美雙動能 ETF 輪動（0050 / 00662 / 00713 / 現金）。"""
    return simulate_dual_momentum_etf(
        trading_dates=trading_dates,
        bars_by_code=bars_by_code,
        dividends_by_code=dividends_by_code,
        candidate_codes=("0050", "00662", "00713"),
        lookback_days=lookback_days,
        initial_capital=initial_capital,
        fee_discount=fee_discount,
        slippage_pct=slippage_pct,
        bench_0050_tr=bench_0050_tr,
        strategy_name=f"組4(組A)｜台美雙動能ETF({lookback_days}D)",
        strategy_key=f"dual_mom_tw_us_{lookback_days}d",
        category="組4台美雙動能",
        exec_price_mode=exec_price_mode,
    )


def simulate_tw_style_dual_momentum(
    trading_dates: Sequence[str],
    bars_by_code: Dict[str, Dict[str, Dict[str, float]]],
    dividends_by_code: Optional[Dict[str, Dict[str, float]]] = None,
    lookback_days: int = 120,
    initial_capital: float = 200000.0,
    fee_discount: float = 0.6,
    slippage_pct: float = 0.1,
    bench_0050_tr: Optional[Dict[str, float]] = None,
    exec_price_mode: str = "open",
) -> Dict[str, Any]:
    """新增組 B（組 5）：純台股風格雙動能 ETF 輪動（0050 / 0051 / 00713 / 現金）。"""
    return simulate_dual_momentum_etf(
        trading_dates=trading_dates,
        bars_by_code=bars_by_code,
        dividends_by_code=dividends_by_code,
        candidate_codes=("0050", "0051", "00713"),
        lookback_days=lookback_days,
        initial_capital=initial_capital,
        fee_discount=fee_discount,
        slippage_pct=slippage_pct,
        bench_0050_tr=bench_0050_tr,
        strategy_name=f"組5(組B)｜純台風格雙動能ETF({lookback_days}D)",
        strategy_key=f"dual_mom_tw_style_{lookback_days}d",
        category="組5純台雙動能",
        exec_price_mode=exec_price_mode,
    )


# =====================================================================
# 5 組同台 PK 報表與驗收檢核（Calmar >= 1.65 ＋ MDD 不惡化 ＋ 三段無崩潰）
# =====================================================================

def build_phase4_pk_table(
    results: Sequence[Dict[str, Any]],
    benchmark_key: str = "0050_120ma_direct",
    min_calmar: float = 1.65,
) -> List[Dict[str, Any]]:
    """彙整 Phase 4 五組同台 PK 總表，自動比對 Calmar >= 1.65、MDD 不惡化與 2022-2023 子期間數據。"""
    bench_row = next((r for r in results if r.get("key") == benchmark_key), None)
    bench_mdd = (
        float(bench_row["metrics"].get("mdd_pct", -100.0))
        if bench_row and "metrics" in bench_row and "error" not in bench_row["metrics"]
        else None
    )

    table: List[Dict[str, Any]] = []
    for res in results:
        m = res.get("metrics") or {}
        if "error" in m:
            continue
        stab = evaluate_subperiod_stability(m.get("yearly_breakdown") or [])
        sub22_23 = res.get("subperiod_2022_2023") or calc_subperiod_metrics(res.get("equity_curve") or [])
        calmar = float(m.get("calmar_ratio", 0.0) or 0.0)
        mdd = float(m.get("mdd_pct", 0.0) or 0.0)
        mdd_ok = (mdd >= bench_mdd) if bench_mdd is not None else True
        accepted = (calmar >= min_calmar) and mdd_ok and bool(stab["passed"])

        table.append({
            "key": res.get("key", ""),
            "name": res.get("name", ""),
            "category": res.get("category", ""),
            "total_ret_pct": m.get("total_ret_pct", 0.0),
            "cagr_pct": m.get("cagr_pct", 0.0),
            "mdd_pct": mdd,
            "calmar_ratio": calmar,
            "annualized_trades": m.get("annualized_trades", 0.0),
            "cost_pct_of_capital": m.get("cost_pct_of_capital", 0.0),
            "avg_exposure_pct": m.get("avg_exposure_pct", 0.0),
            "subperiod_passed": bool(stab["passed"]),
            "subperiod_detail": stab["detail"],
            "mdd_not_worse": mdd_ok,
            "accepted": accepted,
            "sub_2022_2023": sub22_23["combined_2022_2023"],
            "sub_2022": sub22_23["bear_2022"],
            "sub_2023": sub22_23["sideways_2023"],
        })
    return table


def _fmt_pct(val: Optional[float], signed: bool = True) -> str:
    if val is None:
        return "-"
    return f"{val:+.2f}%" if signed else f"{val:.2f}%"


def _fmt_num(val: Optional[float]) -> str:
    if val is None:
        return "-"
    return f"{val:.2f}"


def format_phase4_pk_markdown(table: Sequence[Dict[str, Any]]) -> str:
    """輸出 Phase 4 五組同台 PK 總表 ＋ 獨立 2022–2023 非大牛市子期間 Markdown 報表。"""
    lines: List[str] = [
        "### Phase 4 五組同台 PK 總表（驗收門檻：Calmar >= 1.65 且 MDD 不惡化、三段無崩潰）",
        "",
        "| 策略名稱 | 年化CAGR | 最大回撤MDD | Calmar | 年化交易 | 成本佔比 | 平均持股 | 三段無崩潰 | MDD不惡化 | 驗收判定 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in table:
        stab_txt = "PASS" if r.get("subperiod_passed") else "FAIL"
        mdd_txt = "PASS" if r.get("mdd_not_worse") else "NO"
        acc_txt = "PASS" if r.get("accepted") else "NO"
        lines.append(
            f"| {r['name']} | {r['cagr_pct']:+.2f}% | {r['mdd_pct']:.2f}% | {r['calmar_ratio']:.2f} "
            f"| {r['annualized_trades']:.1f}筆 | {r['cost_pct_of_capital']:.1f}% | {r['avg_exposure_pct']:.1f}% "
            f"| {stab_txt} | {mdd_txt} | {acc_txt} |"
        )

    lines.extend([
        "",
        "### 2022 空頭年 ＋ 2023 盤整年（非大牛市子期間獨立報表）",
        "",
        "| 策略名稱 | 22-23 CAGR | 22-23 MDD | 22-23 Calmar | 2022空頭報酬 | 2022空頭MDD | 2023盤整報酬 | 2023盤整MDD |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ])
    for r in table:
        s2223 = r.get("sub_2022_2023") or {}
        s22 = r.get("sub_2022") or {}
        s23 = r.get("sub_2023") or {}
        lines.append(
            f"| {r['name']} "
            f"| {_fmt_pct(s2223.get('cagr_pct'))} | {_fmt_pct(s2223.get('mdd_pct'), signed=False)} | {_fmt_num(s2223.get('calmar_ratio'))} "
            f"| {_fmt_pct(s22.get('total_ret_pct'))} | {_fmt_pct(s22.get('mdd_pct'), signed=False)} "
            f"| {_fmt_pct(s23.get('total_ret_pct'))} | {_fmt_pct(s23.get('mdd_pct'), signed=False)} |"
        )
    return "\n".join(lines)


def run_phase4_five_way_pk(
    trading_dates: Sequence[str],
    signals_by_date: Dict[str, List[Dict[str, Any]]],
    bar_lookup: Dict[str, Dict[str, Dict[str, float]]],
    etf_bars_by_code: Dict[str, Dict[str, Dict[str, float]]],
    dividends_by_tk: Dict[str, Dict[str, float]],
    thermo_by_date: Dict[str, Dict[str, Any]],
    initial_capital: float = 200000.0,
    fee_discount: float = 0.6,
    slippage_pct: float = 0.1,
    active_mode: str = "REGIME",
    b_stop_mode: str = "2day",
    excluded_dates_by_tk: Optional[Dict[str, Set[str]]] = None,
    allow_trim_0050_rebalance: bool = False,
    exec_price_mode: str = "open",
) -> Dict[str, Any]:
    """一鍵執行 Phase 4 完整 5 組同台 PK（含 3 組 120MA 濾網 × 2 組雙動能回看期）。"""
    exec_mode = _validate_exec_mode(exec_price_mode)
    bars_0050 = _lookup_code_map(etf_bars_by_code, "0050")
    divs_0050 = _lookup_code_map(dividends_by_tk, "0050")
    aligned_0050 = align_etf_total_return_series(
        trading_dates=trading_dates,
        bars_by_code={"0050": bars_0050},
        dividends_by_code={"0050": divs_0050},
        codes=["0050"],
        ma_period=120,
    )["0050"]
    bench_0050_tr = aligned_0050["tr_close"]

    results: List[Dict[str, Any]] = []

    # 組 3：純 0050 + 120MA（3 組濾網）
    for mode in VALID_MA_FILTER_MODES:
        results.append(
            simulate_0050_120ma_phase4(
                trading_dates=trading_dates,
                bars_0050=bars_0050,
                dividends_0050=divs_0050,
                ma_filter_mode=mode,
                initial_capital=initial_capital,
                fee_discount=fee_discount,
                slippage_pct=slippage_pct,
                bench_0050_tr=bench_0050_tr,
                exec_price_mode=exec_mode,
            )
        )

    # 組 1：每筆抽換版（3 組濾網）
    for mode in VALID_MA_FILTER_MODES:
        results.append(
            simulate_swap_0050_active(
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
                exec_price_mode=exec_mode,
            )
        )

    # 組 2：60/40 固定分倉簡化版（3 組濾網）
    for mode in VALID_MA_FILTER_MODES:
        results.append(
            simulate_fixed_60_40(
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
                exec_price_mode=exec_mode,
            )
        )

    # 組 4（組 A）：台美雙動能 ETF（60D / 120D）
    for lb in VALID_DUAL_MOMENTUM_LOOKBACKS:
        results.append(
            simulate_tw_us_dual_momentum(
                trading_dates=trading_dates,
                bars_by_code=etf_bars_by_code,
                dividends_by_code=dividends_by_tk,
                lookback_days=lb,
                initial_capital=initial_capital,
                fee_discount=fee_discount,
                slippage_pct=slippage_pct,
                bench_0050_tr=bench_0050_tr,
                exec_price_mode=exec_mode,
            )
        )

    # 組 5（組 B）：純台股風格雙動能 ETF（60D / 120D）
    for lb in VALID_DUAL_MOMENTUM_LOOKBACKS:
        results.append(
            simulate_tw_style_dual_momentum(
                trading_dates=trading_dates,
                bars_by_code=etf_bars_by_code,
                dividends_by_code=dividends_by_tk,
                lookback_days=lb,
                initial_capital=initial_capital,
                fee_discount=fee_discount,
                slippage_pct=slippage_pct,
                bench_0050_tr=bench_0050_tr,
                exec_price_mode=exec_mode,
            )
        )

    table = build_phase4_pk_table(results, benchmark_key="0050_120ma_direct", min_calmar=1.65)
    markdown = format_phase4_pk_markdown(table)
    return {
        "results": results,
        "table": table,
        "markdown": markdown,
    }
