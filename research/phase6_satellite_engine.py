"""Meridian 子午線 · 月營收衛星倉 v2 回測引擎（去存活者偏差＋降換手＋大盤開關）。

設計邊界與防失真紀律（純 Python 標準庫、繁體中文註解）：
1. 隔離區模組：位於 desktop_dev/，絕不修改線上 v6.1 門檻或外層核心模組。
2. 嚴格無前視偏差（Zero Lookahead）：
   - 月營收透過 research/phase5_revenue_lab.py 嚴格對齊次月 11 日（含）以後才生效。
   - 每日 PIT 母池由 desktop_dev/satellite_v2_universe.py 僅以 <= d 歷史成交值建構。
   - 每月訊號日收盤確認目標持股，於次一交易日（T+1）開盤價執行換股。
3. 降換手進出緩衝帶（Hysteresis Buffer）：
   - 新買進須符合 YoY >= buy_min_yoy、站上 ma_period（若啟用則創 12M 新高）且排名前 top_k。
   - 已持股只要仍在當期母池、未跌破 ma_period、YoY >= hold_min_yoy 且排名前 hold_rank_buffer 內即續抱。
4. 大盤風險開關與下市強制清算：
   - 當 0050 收盤低於 regime_ma_period 均線時，暫停開新倉（僅保留未觸發出場之既有持股）。
   - 遇下市股最後有效交易日，強制以 calc_delisting_settlement_price 清算入現金並記錄於 delisted_exits。
"""

from __future__ import annotations

import os
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from research.phase6_satellite_universe import (  # noqa: E402
    build_pit_universe_by_date,
    calc_delisting_settlement_price,
    detect_delisting_dates,
    summarize_universe_turnover,
)
from research.backtest_engine import (  # noqa: E402
    calc_portfolio_metrics,
    calc_trade_cost,
)
from research.phase4_lab import _normalize_code  # noqa: E402
from research.phase5_revenue_lab import (  # noqa: E402
    build_monthly_rebalance_dates,
    get_latest_known_revenue,
    index_monthly_revenues,
    revenue_available_date,
)

__all__ = [
    "revenue_available_date",
    "calc_subperiod_metrics",
    "simulate_revenue_satellite_v2",
    "simulate_core_satellite_blend",
    "format_satellite_v2_markdown",
]


# =====================================================================
# 1. 內部輔助：因果均線、零股買進試算與子期間指標
# =====================================================================

def _precompute_causal_features(
    market_dates: Sequence[str],
    bars_by_code: Dict[str, Dict[str, Dict[str, float]]],
    ma_period: int = 60,
    liq_window: int = 20,
) -> Dict[str, Dict[str, Dict[str, float]]]:
    """嚴格因果預計算各股每日收盤價、ma_period 均線與近 liq_window 日均成交值。"""
    ma_n = max(1, int(ma_period))
    liq_n = max(1, int(liq_window))
    features: Dict[str, Dict[str, Dict[str, float]]] = {}

    for code, day_bars in bars_by_code.items():
        closes: List[float] = []
        turnovers: List[float] = []
        close_sum = 0.0
        to_sum = 0.0
        code_feats: Dict[str, Dict[str, float]] = {}

        for d in market_dates:
            b = day_bars.get(d)
            if not b:
                continue
            c = float(b.get("close", 0.0) or 0.0)
            if c <= 0:
                continue
            v = max(0.0, float(b.get("volume", 0.0) or 0.0))
            to_val = c * v

            closes.append(c)
            close_sum += c
            if len(closes) > ma_n:
                close_sum -= closes[-ma_n - 1]

            turnovers.append(to_val)
            to_sum += to_val
            if len(turnovers) > liq_n:
                to_sum -= turnovers[-liq_n - 1]

            ma_val = (close_sum / ma_n) if len(closes) >= ma_n else 0.0
            avg_to = (to_sum / min(len(turnovers), liq_n)) if turnovers else 0.0
            code_feats[d] = {
                "close": c,
                "ma": ma_val,
                "avg_turnover": avg_to,
            }
        features[code] = code_feats
    return features


def _precompute_regime_flags(
    market_dates: Sequence[str],
    bench_0050_bars: Optional[Dict[str, Dict[str, float]]],
    regime_ma_period: Optional[int],
) -> Dict[str, bool]:
    """依 0050 歷史收盤與 regime_ma_period 均線建立每日大盤風險開關（True=允許開新倉）。"""
    if not bench_0050_bars or regime_ma_period is None or int(regime_ma_period) <= 0:
        return {d: True for d in market_dates}

    ma_n = int(regime_ma_period)
    closes: List[float] = []
    close_sum = 0.0
    flags: Dict[str, bool] = {}
    last_flag = True

    for d in market_dates:
        b = bench_0050_bars.get(d)
        c = float(b.get("close", 0.0) or 0.0) if b else 0.0
        if c > 0:
            closes.append(c)
            close_sum += c
            if len(closes) > ma_n:
                close_sum -= closes[-ma_n - 1]
            if len(closes) >= ma_n:
                ma_val = close_sum / ma_n
                last_flag = bool(c >= ma_val)
            else:
                last_flag = True
        flags[d] = last_flag
    return flags


def _calc_max_buy_shares(
    budget: float,
    unit_price: float,
    fee_discount: float,
    slippage_pct: float,
) -> int:
    """在預算內以零股制計算最大可買股數，確保含手續費與滑價不超支。"""
    if budget <= 0 or unit_price <= 0:
        return 0
    eff_px = unit_price * (1.0 + slippage_pct / 100.0)
    shares = int(budget // eff_px)
    while shares > 0:
        cost = calc_trade_cost(
            price=unit_price,
            shares=shares,
            side="BUY",
            is_etf=False,
            fee_discount=fee_discount,
            slippage_pct=slippage_pct,
        )
        if unit_price * shares + cost <= budget + 1e-6:
            return shares
        shares -= 1
    return 0


def _extract_exec_open_price(bar: Optional[Dict[str, float]]) -> float:
    """取得 T+1 開盤換股價格（若缺 open 欄位則退回 close）。"""
    if not bar:
        return 0.0
    op = float(bar.get("open", 0.0) or 0.0)
    if op > 0:
        return op
    return float(bar.get("close", 0.0) or 0.0)


def _calc_subperiod_metrics(
    equity_curve: Sequence[Tuple[str, float]],
    start_date: str = "2022-01-01",
    end_date: str = "2023-12-31",
) -> Optional[Dict[str, Any]]:
    """計算指定子期間（預設 2022–2023 非大牛市區間）之報酬、CAGR、MDD 與 Calmar。"""
    sub = [(d, eq) for d, eq in equity_curve if start_date <= d <= end_date and eq > 0]
    if len(sub) < 2:
        return None
    eq0 = float(sub[0][1])
    eq1 = float(sub[-1][1])
    tot_ret = ((eq1 / eq0) - 1.0) * 100.0
    years = max(len(sub) / 252.0, 1.0 / 252.0)
    cagr = (((eq1 / eq0) ** (1.0 / years)) - 1.0) * 100.0

    peak = eq0
    mdd = 0.0
    for _, v in sub:
        fv = float(v)
        if fv >= peak:
            peak = fv
        else:
            dd = ((fv - peak) / peak) * 100.0
            if dd < mdd:
                mdd = dd
    calmar = (cagr / abs(mdd)) if mdd < -1e-6 else (99.0 if cagr > 0 else 0.0)
    return {
        "start_date": sub[0][0],
        "end_date": sub[-1][0],
        "days": len(sub),
        "total_ret_pct": round(tot_ret, 2),
        "cagr_pct": round(cagr, 2),
        "mdd_pct": round(mdd, 2),
        "calmar": round(calmar, 2),
        "calmar_ratio": round(calmar, 2),
    }


def _normalize_equity_curve_map(curve: Sequence[Any]) -> Dict[str, float]:
    """支援將 List[Tuple[str, float]] 或 List[Dict] 統一轉為 {date: equity} 查表。"""
    out: Dict[str, float] = {}
    for row in curve or ():
        if isinstance(row, dict):
            d = str(row.get("date", ""))
            eq = float(row.get("equity", 0.0) or 0.0)
        elif isinstance(row, (tuple, list)) and len(row) >= 2:
            d = str(row[0])
            eq = float(row[1] or 0.0)
        else:
            continue
        if d and eq > 0:
            out[d] = eq
    return out


def _period_key(date_str: str, freq: str) -> str:
    """依再平衡頻率產生期間鍵值，供判斷是否跨期觸發再平衡。"""
    f = str(freq or "annual").lower().strip()
    if f == "annual":
        return date_str[:4]
    if f == "quarterly":
        month = int(date_str[5:7])
        q = (month - 1) // 3 + 1
        return f"{date_str[:4]}-Q{q}"
    if f == "monthly":
        return date_str[:7]
    return "NONE"


# =====================================================================
# 2. 核心公開函式：月營收衛星倉 v2 模擬引擎
# =====================================================================

def simulate_revenue_satellite_v2(
    bars_by_code: Dict[str, Dict[str, Dict[str, float]]],
    raw_revenues_by_code: Dict[str, Sequence[Dict[str, Any]]],
    market_dates: Sequence[str],
    bench_0050_bars: Optional[Dict[str, Dict[str, float]]] = None,
    pit_universe_by_date: Optional[Dict[str, Sequence[str]]] = None,
    top_k: int = 5,
    hold_rank_buffer: int = 15,
    buy_min_yoy: float = 20.0,
    hold_min_yoy: float = 0.0,
    require_12m_high: bool = False,
    ma_period: int = 60,
    regime_ma_period: Optional[int] = None,
    delisting_haircut: float = 0.0,
    initial_capital: float = 200_000.0,
    slippage_rate: float = 0.001,
    fee_discount: float = 0.6,
) -> Dict[str, Any]:
    """模擬月營收衛星倉 v2（去存活者偏差＋降換手緩衝帶＋大盤開關＋下市強制清算）。"""
    dates = [str(d) for d in (market_dates or ())]
    if not dates:
        return {
            "equity_curve": [],
            "metrics": {
                "cagr_pct": 0.0,
                "mdd_pct": 0.0,
                "calmar": 0.0,
                "total_cost_twd": 0.0,
                "cost_pct_of_init": 0.0,
                "trade_count": 0,
                "annual_trades": 0.0,
            },
            "trades": [],
            "delisted_exits": [],
            "subperiod_2022_2023": None,
            "rebalance_log": [],
        }

    norm_bars: Dict[str, Dict[str, Dict[str, float]]] = {
        _normalize_code(k): v for k, v in (bars_by_code or {}).items()
    }
    indexed_revenues = index_monthly_revenues(raw_revenues_by_code)

    # 若未傳入動態 PIT 母池，自動依無前視流動性排名建立
    if pit_universe_by_date is None:
        pit_map: Dict[str, List[str]] = build_pit_universe_by_date(norm_bars)
    else:
        pit_map = {
            str(d): [_normalize_code(c) for c in codes]
            for d, codes in pit_universe_by_date.items()
        }

    universe_summary = summarize_universe_turnover(pit_map)
    delisting_map = detect_delisting_dates(norm_bars, dates)

    price_features = _precompute_causal_features(dates, norm_bars, ma_period=ma_period)
    regime_flags = _precompute_regime_flags(dates, bench_0050_bars, regime_ma_period)
    rebal_signal_set = set(build_monthly_rebalance_dates(dates, anchor_day=11))

    slippage_pct = float(slippage_rate) * 100.0
    k_limit = max(1, int(top_k))
    rank_buf = max(1, int(hold_rank_buffer))

    cash = float(initial_capital)
    holdings: Dict[str, int] = {}
    last_known_close: Dict[str, float] = {}

    pending_sell_codes: Optional[List[str]] = None
    pending_buy_codes: Optional[List[str]] = None

    equity_curve: List[Tuple[str, float]] = []
    metric_curve: List[Dict[str, Any]] = []
    trades: List[Dict[str, Any]] = []
    delisted_exits: List[Dict[str, Any]] = []
    rebalance_log: List[Dict[str, Any]] = []

    total_cost_twd = 0.0
    trade_count = 0

    for d in dates:
        # -------------------------------------------------------------
        # 步驟 1：執行前一日收盤確認之月度調倉指令（於當日 T+1 開盤價換股）
        # -------------------------------------------------------------
        if pending_sell_codes is not None or pending_buy_codes is not None:
            sells = list(pending_sell_codes or ())
            buys = list(pending_buy_codes or ())
            pending_sell_codes = None
            pending_buy_codes = None

            # 1a) 先賣出不再續抱之持股
            for code in sells:
                sh = holdings.get(code, 0)
                if sh <= 0:
                    continue
                b = norm_bars.get(code, {}).get(d)
                sell_px = _extract_exec_open_price(b)
                if sell_px <= 0:
                    continue
                holdings.pop(code, None)
                cost = calc_trade_cost(
                    price=sell_px,
                    shares=sh,
                    side="SELL",
                    is_etf=False,
                    fee_discount=fee_discount,
                    slippage_pct=slippage_pct,
                )
                proceeds = max(0.0, sell_px * sh - cost)
                cash += proceeds
                total_cost_twd += cost
                trade_count += 1
                trades.append({
                    "date": d,
                    "code": code,
                    "side": "SELL",
                    "shares": sh,
                    "price": round(sell_px, 2),
                    "cost": round(cost, 2),
                    "reason": "月度調倉出場",
                })

            # 1b) 依目前總資產等權重分配預算，買進新入選標的
            valid_buys: List[Tuple[str, float]] = []
            for code in buys:
                if holdings.get(code, 0) > 0:
                    continue
                b = norm_bars.get(code, {}).get(d)
                buy_px = _extract_exec_open_price(b)
                if buy_px > 0:
                    valid_buys.append((code, buy_px))

            if valid_buys and cash > 0:
                stock_val_open = 0.0
                for c_hold, sh_hold in holdings.items():
                    b_hold = norm_bars.get(c_hold, {}).get(d)
                    px_hold = _extract_exec_open_price(b_hold) or last_known_close.get(c_hold, 0.0)
                    stock_val_open += sh_hold * px_hold
                total_eq_open = cash + stock_val_open
                slot_budget = total_eq_open / float(k_limit)

                for idx_b, (code, buy_px) in enumerate(valid_buys):
                    remaining_slots = len(valid_buys) - idx_b
                    budget = min(slot_budget, cash / float(remaining_slots))
                    add_sh = _calc_max_buy_shares(
                        budget=budget,
                        unit_price=buy_px,
                        fee_discount=fee_discount,
                        slippage_pct=slippage_pct,
                    )
                    if add_sh <= 0:
                        continue
                    cost = calc_trade_cost(
                        price=buy_px,
                        shares=add_sh,
                        side="BUY",
                        is_etf=False,
                        fee_discount=fee_discount,
                        slippage_pct=slippage_pct,
                    )
                    cash -= buy_px * add_sh + cost
                    holdings[code] = holdings.get(code, 0) + add_sh
                    last_known_close[code] = buy_px
                    total_cost_twd += cost
                    trade_count += 1
                    trades.append({
                        "date": d,
                        "code": code,
                        "side": "BUY",
                        "shares": add_sh,
                        "price": round(buy_px, 2),
                        "cost": round(cost, 2),
                        "reason": "月度調倉買進",
                    })

        # -------------------------------------------------------------
        # 步驟 2：更新當日收盤價並處理下市股最後交易日強制清算
        # -------------------------------------------------------------
        for code in list(holdings.keys()):
            b = norm_bars.get(code, {}).get(d)
            if b and float(b.get("close", 0.0) or 0.0) > 0:
                last_known_close[code] = float(b["close"])

            if delisting_map.get(code) == d and holdings.get(code, 0) > 0:
                sh = holdings.pop(code)
                ref_close = last_known_close.get(code, 0.0)
                settle_px = calc_delisting_settlement_price(
                    ref_close, haircut_pct=delisting_haircut
                )
                if settle_px > 0:
                    cost = calc_trade_cost(
                        price=settle_px,
                        shares=sh,
                        side="SELL",
                        is_etf=False,
                        fee_discount=fee_discount,
                        slippage_pct=slippage_pct,
                    )
                else:
                    cost = 0.0
                proceeds = max(0.0, settle_px * sh - cost)
                cash += proceeds
                total_cost_twd += cost
                trade_count += 1

                delist_rec = {
                    "date": d,
                    "code": code,
                    "shares": sh,
                    "last_close": round(ref_close, 2),
                    "haircut_pct": float(delisting_haircut),
                    "settlement_price": round(settle_px, 4),
                    "cost": round(cost, 2),
                    "proceeds": round(proceeds, 2),
                    "reason": "下市強制清算",
                }
                delisted_exits.append(delist_rec)
                trades.append({
                    "date": d,
                    "code": code,
                    "side": "DELIST_SELL",
                    "shares": sh,
                    "price": round(settle_px, 4),
                    "cost": round(cost, 2),
                    "reason": "下市強制清算",
                })

        # -------------------------------------------------------------
        # 步驟 3：計算當日收盤總資產與部位比例
        # -------------------------------------------------------------
        stock_val = sum(
            sh * last_known_close.get(code, 0.0)
            for code, sh in holdings.items()
            if sh > 0
        )
        equity = cash + stock_val
        exp_pct = (stock_val / equity * 100.0) if equity > 0 else 0.0
        eq_rounded = round(equity, 2)
        equity_curve.append((d, eq_rounded))
        metric_curve.append({
            "date": d,
            "equity": eq_rounded,
            "cash": round(cash, 2),
            "exposure_pct": round(exp_pct, 2),
            "n_positions": len(holdings),
        })

        # -------------------------------------------------------------
        # 步驟 4：若當日為月度訊號日，收盤後產生明日（T+1）換股指令
        # -------------------------------------------------------------
        if d in rebal_signal_set:
            pool_codes = pit_map.get(d, [])
            hold_candidates: List[Dict[str, Any]] = []

            for code in pool_codes:
                f_day = price_features.get(code, {}).get(d)
                if not f_day:
                    continue
                c_px = f_day["close"]
                ma_val = f_day["ma"]
                if c_px <= 0:
                    continue
                # 均線濾網：未跌破 ma_period（收盤 >= MA）
                if ma_period > 1 and (ma_val <= 0 or c_px < ma_val):
                    continue
                rev_rec = get_latest_known_revenue(indexed_revenues.get(code, ()), d)
                if not rev_rec or rev_rec.get("yoy_pct") is None:
                    continue
                yoy_val = float(rev_rec["yoy_pct"])
                if yoy_val < float(hold_min_yoy):
                    continue
                hold_candidates.append({
                    "code": code,
                    "yoy_pct": yoy_val,
                    "is_12m_high": bool(rev_rec.get("is_12m_high", False)),
                    "avg_turnover": f_day["avg_turnover"],
                })

            # 依月營收 YoY 由高到低排序（同分以日均成交值與代號決定性排序）
            hold_candidates.sort(
                key=lambda x: (x["yoy_pct"], x["avg_turnover"], x["code"]),
                reverse=True,
            )
            hold_rank_map = {
                cand["code"]: rank for rank, cand in enumerate(hold_candidates, start=1)
            }

            # 4a) 進出緩衝帶判斷既有持股：未跌破均線、YoY >= hold_min_yoy 且排名前 hold_rank_buffer 即續抱
            kept_codes: List[str] = []
            sell_codes: List[str] = []
            for code in sorted(holdings.keys()):
                if holdings[code] <= 0:
                    continue
                rank = hold_rank_map.get(code)
                if rank is not None and rank <= rank_buf:
                    kept_codes.append(code)
                else:
                    sell_codes.append(code)

            # 4b) 大盤風險開關：0050 低於 regime_ma_period 時暫停開新倉
            regime_open = regime_flags.get(d, True)
            new_buy_codes: List[str] = []
            if regime_open and len(kept_codes) < k_limit:
                buy_candidates = [
                    c for c in hold_candidates
                    if c["yoy_pct"] >= float(buy_min_yoy)
                    and (not require_12m_high or c["is_12m_high"])
                ]
                top_buy_pool = buy_candidates[:k_limit]
                kept_set = set(kept_codes)
                for cand in top_buy_pool:
                    if len(kept_codes) + len(new_buy_codes) >= k_limit:
                        break
                    if cand["code"] not in kept_set:
                        new_buy_codes.append(cand["code"])

            pending_sell_codes = sell_codes
            pending_buy_codes = new_buy_codes
            rebalance_log.append({
                "signal_date": d,
                "regime_open": regime_open,
                "pool_size": len(pool_codes),
                "kept_codes": kept_codes,
                "sell_codes": sell_codes,
                "new_buy_codes": new_buy_codes,
                "target_codes": kept_codes + new_buy_codes,
            })

    # 彙整全期間績效指標
    metrics = calc_portfolio_metrics(
        equity_curve=metric_curve,
        closed_trades=[],
        initial_capital=initial_capital,
    )
    years = max(len(dates) / 252.0, 1.0 / 252.0)
    cost_pct = (
        round((total_cost_twd / float(initial_capital)) * 100.0, 2)
        if initial_capital > 0
        else 0.0
    )
    annual_trades = round(trade_count / years, 2)

    metrics["calmar"] = metrics.get("calmar_ratio", 0.0)
    metrics["total_cost_twd"] = round(total_cost_twd, 2)
    metrics["cost_pct_of_init"] = cost_pct
    metrics["cost_pct_of_capital"] = cost_pct
    metrics["trade_count"] = trade_count
    metrics["n_trades"] = trade_count
    metrics["annual_trades"] = annual_trades
    metrics["annualized_trades"] = annual_trades
    metrics["delisted_count"] = len(delisted_exits)

    subperiod_2022_2023 = _calc_subperiod_metrics(
        equity_curve, start_date="2022-01-01", end_date="2023-12-31"
    )

    return {
        "equity_curve": equity_curve,
        "metrics": metrics,
        "trades": trades,
        "delisted_exits": delisted_exits,
        "subperiod_2022_2023": subperiod_2022_2023,
        "rebalance_log": rebalance_log,
        "universe_summary": universe_summary,
    }


# =====================================================================
# 3. 核心＋衛星組合再平衡模擬
# =====================================================================

def simulate_core_satellite_blend(
    core_equity_curve: Sequence[Any],
    satellite_equity_curve: Sequence[Any],
    core_weight: float = 0.80,
    sat_weight: float = 0.20,
    rebalance_freq: str = "annual",
    initial_capital: float = 200_000.0,
    rebalance_cost_rate: float = 0.004,
) -> Dict[str, Any]:
    """計算核心＋衛星組合（預設 80/20 年度再平衡）之淨值曲線與績效指標（含年調移轉摩擦成本）。"""
    core_map = _normalize_equity_curve_map(core_equity_curve)
    sat_map = _normalize_equity_curve_map(satellite_equity_curve)
    common_dates = sorted(set(core_map.keys()) & set(sat_map.keys()))

    if not common_dates:
        return {
            "equity_curve": [],
            "metrics": {
                "cagr_pct": 0.0,
                "mdd_pct": 0.0,
                "calmar": 0.0,
                "total_ret_pct": 0.0,
                "rebalance_count": 0,
            },
            "rebalance_dates": [],
            "rebalance_count": 0,
            "core_weight": float(core_weight),
            "sat_weight": float(sat_weight),
            "rebalance_freq": rebalance_freq,
            "subperiod_2022_2023": None,
        }

    w_sum = float(core_weight) + float(sat_weight)
    w_core = (float(core_weight) / w_sum) if w_sum > 0 else 0.80
    w_sat = (float(sat_weight) / w_sum) if w_sum > 0 else 0.20

    d0 = common_dates[0]
    core_val = float(initial_capital) * w_core
    sat_val = float(initial_capital) * w_sat
    prev_core_eq = core_map[d0]
    prev_sat_eq = sat_map[d0]
    prev_period = _period_key(d0, rebalance_freq)

    equity_curve: List[Tuple[str, float]] = [(d0, round(float(initial_capital), 2))]
    metric_curve: List[Dict[str, Any]] = [
        {"date": d0, "equity": round(float(initial_capital), 2), "exposure_pct": 100.0}
    ]
    rebalance_dates: List[str] = []
    total_rebalance_cost = 0.0
    cost_rate = max(0.0, float(rebalance_cost_rate))

    for d in common_dates[1:]:
        cur_core_eq = core_map[d]
        cur_sat_eq = sat_map[d]
        core_val *= cur_core_eq / prev_core_eq
        sat_val *= cur_sat_eq / prev_sat_eq
        total_eq = core_val + sat_val

        cur_period = _period_key(d, rebalance_freq)
        if cur_period != "NONE" and cur_period != prev_period:
            target_core_pre = total_eq * w_core
            transfer_amt = abs(core_val - target_core_pre)
            reb_cost = round(transfer_amt * cost_rate, 2)
            total_rebalance_cost += reb_cost
            total_eq = max(0.0, total_eq - reb_cost)
            core_val = total_eq * w_core
            sat_val = total_eq * w_sat
            rebalance_dates.append(d)
            prev_period = cur_period

        eq_rounded = round(total_eq, 2)
        equity_curve.append((d, eq_rounded))
        metric_curve.append({"date": d, "equity": eq_rounded, "exposure_pct": 100.0})
        prev_core_eq = cur_core_eq
        prev_sat_eq = cur_sat_eq

    metrics = calc_portfolio_metrics(
        equity_curve=metric_curve,
        closed_trades=[],
        initial_capital=initial_capital,
    )
    metrics["calmar"] = metrics.get("calmar_ratio", 0.0)
    metrics["rebalance_count"] = len(rebalance_dates)
    metrics["trade_count"] = len(rebalance_dates)
    metrics["total_cost_twd"] = round(total_rebalance_cost, 2)
    metrics["cost_pct_of_init"] = (
        round((total_rebalance_cost / float(initial_capital)) * 100.0, 2)
        if initial_capital > 0
        else 0.0
    )
    years = max(len(common_dates) / 252.0, 1.0 / 252.0)
    metrics["annual_trades"] = round(len(rebalance_dates) / years, 2)

    subperiod_2022_2023 = _calc_subperiod_metrics(
        equity_curve, start_date="2022-01-01", end_date="2023-12-31"
    )

    return {
        "equity_curve": equity_curve,
        "metrics": metrics,
        "rebalance_dates": rebalance_dates,
        "rebalance_count": len(rebalance_dates),
        "core_weight": round(w_core, 4),
        "sat_weight": round(w_sat, 4),
        "rebalance_freq": rebalance_freq,
        "subperiod_2022_2023": subperiod_2022_2023,
    }


# =====================================================================
# 4. 繁體中文 Markdown 比較總表輸出
# =====================================================================

def _fmt_pct(val: Optional[float], signed: bool = True) -> str:
    if val is None:
        return "-"
    return f"{float(val):+.2f}%" if signed else f"{float(val):.2f}%"


def format_satellite_v2_markdown(results_by_name: Dict[str, Dict[str, Any]]) -> str:
    """產出月營收衛星倉 v2 與核心衛星組合之繁體中文 Markdown 比較總表。"""
    if not results_by_name:
        return "## Meridian 月營收衛星倉 v2 回測比較總表\n\n（目前無可比較之回測結果）"

    lines: List[str] = [
        "## Meridian 月營收衛星倉 v2（去存活者偏差＋降換手）回測比較總表",
        "",
        "### 表 1｜全期間核心績效比較",
        "| 策略名稱 | 總報酬 | CAGR | MDD | Calmar | 交易次數 | 年化交易 | 累計成本(元) | 成本佔比 | 下市清算 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]

    has_subperiod = False
    for name, res in results_by_name.items():
        m = (res or {}).get("metrics", {}) or {}
        if (res or {}).get("subperiod_2022_2023"):
            has_subperiod = True
        tot_ret = m.get("total_ret_pct", m.get("total_return_pct"))
        cagr = m.get("cagr_pct")
        mdd = m.get("mdd_pct")
        calmar = m.get("calmar", m.get("calmar_ratio", 0.0))
        t_cnt = m.get("trade_count", m.get("n_trades", 0))
        ann_t = m.get("annual_trades", m.get("annualized_trades", 0.0))
        cost_twd = m.get("total_cost_twd", 0.0)
        cost_pct = m.get("cost_pct_of_init", m.get("cost_pct_of_capital", 0.0))
        delist_cnt = len((res or {}).get("delisted_exits", []) or [])

        lines.append(
            f"| {name} | {_fmt_pct(tot_ret)} | {_fmt_pct(cagr)} | {_fmt_pct(mdd)} | "
            f"{float(calmar or 0.0):.2f} | {int(t_cnt or 0)} | {float(ann_t or 0.0):.1f} | "
            f"{float(cost_twd or 0.0):,.0f} | {_fmt_pct(cost_pct, signed=False)} | {delist_cnt} 檔 |"
        )

    if has_subperiod:
        lines.extend([
            "",
            "### 表 2｜2022–2023 非大牛市子期間壓力測試",
            "| 策略名稱 | 子期間總報酬 | 子期間 CAGR | 子期間 MDD | 子期間 Calmar |",
            "| --- | ---: | ---: | ---: | ---: |",
        ])
        for name, res in results_by_name.items():
            sp = (res or {}).get("subperiod_2022_2023")
            if sp:
                cal_sp = sp.get("calmar", sp.get("calmar_ratio", 0.0))
                lines.append(
                    f"| {name} | {_fmt_pct(sp.get('total_ret_pct'))} | {_fmt_pct(sp.get('cagr_pct'))} | "
                    f"{_fmt_pct(sp.get('mdd_pct'))} | {float(cal_sp or 0.0):.2f} |"
                )
            else:
                lines.append(f"| {name} | - | - | - | - |")

    return "\n".join(lines)


calc_subperiod_metrics = _calc_subperiod_metrics

