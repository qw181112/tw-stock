"""Meridian 子午線 · 階段三研究實驗室（純 Python 標準庫）。

嚴格遵守分析師核定之研究順序與 4 條防 Overfitting 紅線：
1. 僅於獨立 research/ 進行研究比較，絕不修改任何線上檔案與鎖定中的 v6.1 門檻。
2. 第一步：方案 3（0050 趨勢濾網基準線：60MA / 120MA），建立 Calmar Ratio 與 MDD 及格線。
3. 第二步：方案 2（策略 C：低換手動能輪動，僅測 20 日月調倉與 10 日雙週調倉），
   強制綁定「動能崩盤防線（大盤 0050 破 60MA / 溫度偏空避險 ＋ 單檔硬停損）」與台股零股成交限制。
4. 第三步：方案 1（現有 A+B 出場改良＋大盤溫度計切換，策略 B 僅測跌破 10MA 逾 2% 與連 2 日收破 10MA；
   策略 A 加入 15 日時間停損與偏多放寬減半門檻）。
5. 同台並列總表：含三段子期間（2022-2023 / 2024-2025 / 近 1 年）崩潰檢核。
"""

from __future__ import annotations

import math
import statistics
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from research.backtest_engine import (
    Position,
    calc_entry_fill,
    calc_exit_fill,
    calc_portfolio_metrics,
    calc_position_size,
    calc_trade_cost,
)

__all__ = [
    "simulate_0050_buy_and_hold",
    "simulate_0050_trend_filter",
    "simulate_momentum_rotation",
    "simulate_ab_improved",
    "evaluate_subperiod_stability",
    "build_comparison_table",
    "format_comparison_markdown",
]


def _get_above20_pct(thermo: Optional[Dict[str, Any]]) -> Optional[float]:
    """同時相容 Colab THERMO_BY_DATE (above_ma20_pct) 與線上 JSON (above20Ratio)。"""
    if not thermo:
        return None
    val = thermo.get("above_ma20_pct")
    if val is None:
        val = thermo.get("above20Ratio")
    return float(val) if val is not None else None


def _calc_ma_by_date(
    dates: Sequence[str],
    closes_by_date: Dict[str, float],
    period: int,
) -> Dict[str, Optional[float]]:
    """嚴格無未來函數計算指定均線（僅使用 <= 當日收盤價）。"""
    out: Dict[str, Optional[float]] = {}
    window: List[float] = []
    for d in dates:
        px = closes_by_date.get(d)
        if px is not None and px > 0:
            window.append(float(px))
            if len(window) > period:
                window.pop(0)
        if len(window) == period:
            out[d] = sum(window) / float(period)
        else:
            out[d] = None
    return out


def _extract_0050_series(
    trading_dates: Sequence[str],
    bars_0050: Dict[str, Dict[str, float]],
) -> Dict[str, float]:
    """從 0050 日線表萃取收盤價序列。"""
    out: Dict[str, float] = {}
    for d in trading_dates:
        b = bars_0050.get(d)
        if b and float(b.get("close", 0.0) or 0.0) > 0:
            out[d] = float(b["close"])
    return out


# =====================================================================
# 第一步：方案 3 — 0050 買進持有 & 0050 趨勢濾網基準線（60MA / 120MA）
# =====================================================================

def simulate_0050_buy_and_hold(
    trading_dates: Sequence[str],
    bars_0050: Dict[str, Dict[str, float]],
    dividends_0050: Optional[Dict[str, float]] = None,
    initial_capital: float = 200000.0,
    fee_discount: float = 0.6,
    slippage_pct: float = 0.1,
    bench_0050_tr: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """0050 買進持有原版基準（真實含股利、元大 6 折手續費與 0.1% 滑價）。"""
    divs = dividends_0050 or {}
    cash = float(initial_capital)
    shares = 0
    entry_price = 0.0
    entry_cost = 0.0
    divs_received = 0.0
    last_close = 0.0
    equity_curve: List[Dict[str, Any]] = []
    closed_trades: List[Dict[str, Any]] = []

    for day in trading_dates:
        bar = bars_0050.get(day)
        if bar and float(bar.get("close", 0.0) or 0.0) > 0:
            c = float(bar["close"])
            if shares > 0:
                div_amt = float(divs.get(day, 0.0) or 0.0)
                if div_amt > 0:
                    payout = round(div_amt * shares, 2)
                    cash += payout
                    divs_received += payout
            if shares == 0:
                o = float(bar.get("open", c) or c)
                if o > 0:
                    fill_px = o
                    est_rate = (0.001425 * fee_discount) + (slippage_pct / 100.0)
                    qty = int(cash / (fill_px * (1.0 + est_rate)))
                    if qty >= 1:
                        cost = calc_trade_cost(
                            fill_px, qty, "buy", is_etf=True,
                            fee_discount=fee_discount, slippage_pct=slippage_pct,
                        )
                        if fill_px * qty + cost <= cash:
                            cash -= fill_px * qty + cost
                            shares = qty
                            entry_price = fill_px
                            entry_cost = cost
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
        net_pnl = (last_close - entry_price) * shares + divs_received - entry_cost - exit_cost
        closed_trades.append({
            "code": "0050",
            "strategy": "BH_0050",
            "entry_date": trading_dates[0] if trading_dates else "",
            "exit_date": trading_dates[-1] if trading_dates else "",
            "entry_price": round(entry_price, 2),
            "exit_price": round(last_close, 2),
            "shares": shares,
            "holding_days": len(trading_dates),
            "net_pnl": round(net_pnl, 2),
            "total_cost": round(entry_cost + exit_cost, 2),
            "dividends": round(divs_received, 2),
            "r_multiple": None,
            "ever_reached_8pct": False,
            "reason": "回測期末結算",
        })

    metrics = calc_portfolio_metrics(
        equity_curve, closed_trades, initial_capital, bench_0050_tr=bench_0050_tr
    )
    return {
        "name": "0050 買進持有",
        "key": "0050_bh",
        "category": "基準線",
        "metrics": metrics,
        "equity_curve": equity_curve,
        "closed_trades": closed_trades,
    }


def simulate_0050_trend_filter(
    trading_dates: Sequence[str],
    bars_0050: Dict[str, Dict[str, float]],
    dividends_0050: Optional[Dict[str, float]] = None,
    ma_period: int = 60,
    initial_capital: float = 200000.0,
    fee_discount: float = 0.6,
    slippage_pct: float = 0.1,
    bench_0050_tr: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """方案 3：0050 趨勢濾網基準線（站上 MA 持有、跌破轉現金，T+1 開盤執行）。

    嚴守防 Overfitting 紅線：ma_period 僅建議使用 60 或 120 兩組粗顆粒預設值。
    """
    if ma_period not in (60, 120):
        raise ValueError("防 Overfitting 紅線：0050 趨勢濾網僅允許 60MA 或 120MA")

    divs = dividends_0050 or {}
    closes_map = _extract_0050_series(trading_dates, bars_0050)
    ma_map = _calc_ma_by_date(trading_dates, closes_map, ma_period)

    cash = float(initial_capital)
    shares = 0
    entry_date = ""
    entry_price = 0.0
    entry_cost = 0.0
    divs_received = 0.0
    hold_days = 0
    pending_action: Optional[str] = None  # "BUY" | "SELL" | None
    last_close = 0.0
    equity_curve: List[Dict[str, Any]] = []
    closed_trades: List[Dict[str, Any]] = []

    for day in trading_dates:
        bar = bars_0050.get(day)
        c = float(bar.get("close", 0.0) or 0.0) if bar else 0.0

        # 1) 股利入帳
        if shares > 0:
            div_amt = float(divs.get(day, 0.0) or 0.0)
            if div_amt > 0:
                payout = round(div_amt * shares, 2)
                cash += payout
                divs_received += payout

        # 2) T+1 開盤執行昨日排程
        if bar and pending_action:
            prev_c = last_close if last_close > 0 else c
            if pending_action == "SELL" and shares > 0:
                fill = calc_exit_fill(bar, prev_c)
                if fill is not None:
                    exit_cost = calc_trade_cost(
                        fill, shares, "sell", is_etf=True,
                        fee_discount=fee_discount, slippage_pct=slippage_pct,
                    )
                    proceeds = fill * shares - exit_cost
                    cash += proceeds
                    net_pnl = (fill - entry_price) * shares + divs_received - entry_cost - exit_cost
                    closed_trades.append({
                        "code": "0050",
                        "strategy": f"TREND_{ma_period}MA",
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
                        "reason": f"跌破{ma_period}MA轉現金",
                    })
                    shares = 0
                    entry_date = ""
                    entry_price = 0.0
                    entry_cost = 0.0
                    divs_received = 0.0
                    hold_days = 0
                    pending_action = None
            elif pending_action == "BUY" and shares == 0:
                o = float(bar.get("open", c) or c)
                if o > 0:
                    est_rate = (0.001425 * fee_discount) + (slippage_pct / 100.0)
                    qty = int(cash / (o * (1.0 + est_rate)))
                    if qty >= 1:
                        cost = calc_trade_cost(
                            o, qty, "buy", is_etf=True,
                            fee_discount=fee_discount, slippage_pct=slippage_pct,
                        )
                        if o * qty + cost <= cash:
                            cash -= o * qty + cost
                            shares = qty
                            entry_date = day
                            entry_price = o
                            entry_cost = cost
                            divs_received = 0.0
                            hold_days = 0
                pending_action = None

        if shares > 0:
            hold_days += 1

        # 3) 收盤更新指標並排程隔日訊號（嚴格無未來函數）
        if c > 0:
            last_close = c
            ma_val = ma_map.get(day)
            if ma_val is not None and ma_val > 0:
                if shares == 0 and c > ma_val:
                    pending_action = "BUY"
                elif shares > 0 and c < ma_val:
                    pending_action = "SELL"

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

    # 期末以最後收盤結算未平倉部位（僅供統計，不重複改寫現金曲線）
    if shares > 0 and last_close > 0:
        exit_cost = calc_trade_cost(
            last_close, shares, "sell", is_etf=True,
            fee_discount=fee_discount, slippage_pct=slippage_pct,
        )
        net_pnl = (last_close - entry_price) * shares + divs_received - entry_cost - exit_cost
        closed_trades.append({
            "code": "0050",
            "strategy": f"TREND_{ma_period}MA",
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

    metrics = calc_portfolio_metrics(
        equity_curve, closed_trades, initial_capital, bench_0050_tr=bench_0050_tr
    )
    return {
        "name": f"方案3｜0050趨勢({ma_period}MA)",
        "key": f"0050_trend_{ma_period}ma",
        "category": "方案3基準",
        "metrics": metrics,
        "equity_curve": equity_curve,
        "closed_trades": closed_trades,
    }


# =====================================================================
# 第二步：方案 2 — 策略 C（低換手動能輪動 ＋ 動能崩盤防線）
# =====================================================================

def _precompute_stock_stats_for_c(
    trading_dates: Sequence[str],
    bar_lookup: Dict[str, Dict[str, Dict[str, float]]],
    bench_closes: Dict[str, float],
) -> Dict[str, Dict[str, Dict[str, float]]]:
    """預計算每檔個股在每個交易日的平滑動能分數、MA20、MA60、20日波動率（嚴格無未來函數）。"""
    stats_by_tk: Dict[str, Dict[str, Dict[str, float]]] = {}
    bench_list: List[Tuple[str, float]] = [
        (d, bench_closes[d]) for d in trading_dates if d in bench_closes and bench_closes[d] > 0
    ]
    bench_idx_map = {d: idx for idx, (d, _) in enumerate(bench_list)}

    for tk, day_bars in bar_lookup.items():
        # 排除 00 開頭 ETF（策略 C 主打主動個股主流輪動）
        code = tk.split(".")[0]
        if code.startswith("00"):
            continue
        seq_dates: List[str] = []
        seq_closes: List[float] = []
        seq_vols: List[float] = []
        tk_stats: Dict[str, Dict[str, float]] = {}

        for d in trading_dates:
            b = day_bars.get(d)
            if not b:
                continue
            c = float(b.get("close", 0.0) or 0.0)
            v = float(b.get("volume", 0.0) or 0.0)
            if c <= 0:
                continue
            seq_dates.append(d)
            seq_closes.append(c)
            seq_vols.append(v)
            n = len(seq_closes)
            if n < 61:
                continue

            ma20 = sum(seq_closes[-20:]) / 20.0
            ma60 = sum(seq_closes[-60:]) / 60.0
            avg_val20 = sum(seq_closes[-20 + k] * seq_vols[-20 + k] for k in range(20)) / 20.0

            ret20 = (c - seq_closes[-21]) / seq_closes[-21] * 100.0
            ret60 = (c - seq_closes[-61]) / seq_closes[-61] * 100.0

            # 對照 0050 同區間超額強弱
            b_idx = bench_idx_map.get(d)
            b_ret20 = 0.0
            b_ret60 = 0.0
            if b_idx is not None and b_idx >= 60:
                bc = bench_list[b_idx][1]
                b_ret20 = (bc - bench_list[b_idx - 20][1]) / bench_list[b_idx - 20][1] * 100.0
                b_ret60 = (bc - bench_list[b_idx - 60][1]) / bench_list[b_idx - 60][1] * 100.0

            # 20 日報酬率標準差（波動平滑因子，避免妖股霸榜）
            daily_r = [
                (seq_closes[k] - seq_closes[k - 1]) / seq_closes[k - 1] * 100.0
                for k in range(n - 20, n)
                if seq_closes[k - 1] > 0
            ]
            vol20 = statistics.pstdev(daily_r) if len(daily_r) >= 2 else 1.0
            excess_mom = 0.5 * (ret20 - b_ret20) + 0.5 * (ret60 - b_ret60)
            smooth_score = excess_mom / max(vol20, 1.0)

            tk_stats[d] = {
                "close": c,
                "ma20": ma20,
                "ma60": ma60,
                "vol20": vol20,
                "avg_val20": avg_val20,
                "smooth_score": smooth_score,
            }
        stats_by_tk[tk] = tk_stats
    return stats_by_tk


def simulate_momentum_rotation(
    trading_dates: Sequence[str],
    bar_lookup: Dict[str, Dict[str, Dict[str, float]]],
    bars_0050: Dict[str, Dict[str, float]],
    dividends_by_tk: Dict[str, Dict[str, float]],
    thermo_by_date: Dict[str, Dict[str, Any]],
    rebalance_days: int = 20,
    max_positions: int = 3,
    keep_rank_limit: int = 15,
    initial_capital: float = 200000.0,
    max_risk_per_trade: float = 3000.0,
    max_total_risk: float = 10000.0,
    chase_limit_pct: float = 5.0,
    fee_discount: float = 0.6,
    slippage_pct: float = 0.1,
    bench_0050_tr: Optional[Dict[str, float]] = None,
    excluded_dates_by_tk: Optional[Dict[str, Set[str]]] = None,
    active_universe_by_date: Optional[Dict[str, Set[str]]] = None,
) -> Dict[str, Any]:
    """方案 2：策略 C（低換手動能輪動 ＋ 動能崩盤防線）。

    硬紅線：
    - rebalance_days 僅允許 20（月調倉）或 10（雙週調倉）。
    - 大盤防空濾網：0050 < 60MA 或大盤溫度計偏空（above20Ratio < 20）時，停止開新倉並 T+1 降倉避險。
    - 單檔硬停損：進場鎖定 max(entry * 0.92, ma20)，並以損定倉單筆風險 <= 3,000、總風險 <= 10,000，
      每日收盤檢核，跌破停損或破 60MA 即於 T+1 出場，絕不裸奔死等調倉日。
    - 真實成交限制：T+1 漲停買不到、單日暴漲 > +5% 不追高、排除處置股、完整手續費/稅/滑價。
    """
    if rebalance_days not in (10, 20):
        raise ValueError("防 Overfitting 紅線：策略 C 僅允許 20 日（月調倉）或 10 日（雙週調倉）")

    bench_closes = _extract_0050_series(trading_dates, bars_0050)
    bench_ma60 = _calc_ma_by_date(trading_dates, bench_closes, 60)
    stats_by_tk = _precompute_stock_stats_for_c(trading_dates, bar_lookup, bench_closes)
    excl_map = excluded_dates_by_tk or {}

    cash = float(initial_capital)
    positions: Dict[str, Dict[str, Any]] = {}
    pending_exits: Dict[str, str] = {}
    pending_entries: List[Dict[str, Any]] = []
    closed_trades: List[Dict[str, Any]] = []
    equity_curve: List[Dict[str, Any]] = []
    last_close_by_tk: Dict[str, float] = {}

    for day_idx, day in enumerate(trading_dates):
        # 1) 現金股利入帳
        for tk, pos in list(positions.items()):
            div_amt = float(dividends_by_tk.get(tk, {}).get(day, 0.0) or 0.0)
            if div_amt > 0 and pos["shares"] > 0:
                payout = round(div_amt * pos["shares"], 2)
                cash += payout
                pos["dividends"] += payout

        # 2) T+1 開盤執行昨日排程之出場單（跌停鎖死順延）
        for tk, reason in list(pending_exits.items()):
            pos = positions.get(tk)
            if not pos:
                pending_exits.pop(tk, None)
                continue
            bar = bar_lookup.get(tk, {}).get(day)
            prev_c = last_close_by_tk.get(tk, pos["entry_price"])
            fill = calc_exit_fill(bar, prev_c)
            if fill is None:
                continue  # 跌停鎖死順延
            shares = pos["shares"]
            cost = calc_trade_cost(
                fill, shares, "sell", is_etf=False,
                fee_discount=fee_discount, slippage_pct=slippage_pct,
            )
            cash += fill * shares - cost
            total_cost = pos["entry_cost"] + cost
            net_pnl = (fill - pos["entry_price"]) * shares + pos["dividends"] - total_cost
            init_risk = pos["initial_risk"]
            r_mult = round(net_pnl / init_risk, 3) if init_risk > 0 else None
            closed_trades.append({
                "code": pos["code"],
                "strategy": f"C_{rebalance_days}D",
                "entry_date": pos["entry_date"],
                "exit_date": day,
                "entry_price": round(pos["entry_price"], 2),
                "exit_price": round(fill, 2),
                "shares": shares,
                "holding_days": pos["holding_days"],
                "net_pnl": round(net_pnl, 2),
                "total_cost": round(total_cost, 2),
                "dividends": round(pos["dividends"], 2),
                "r_multiple": r_mult,
                "ever_reached_8pct": pos["ever_reached_8pct"],
                "reason": reason,
            })
            positions.pop(tk, None)
            pending_exits.pop(tk, None)

        # 3) T+1 開盤執行昨日排程之進場單（漲停鎖死買不到、單日暴漲 > +5% 不追高）
        if pending_entries:
            cur_eq = cash + sum(
                p["shares"] * float(
                    (bar_lookup.get(k, {}).get(day) or {}).get("open")
                    or last_close_by_tk.get(k, p["entry_price"])
                )
                for k, p in positions.items()
            )
            for cand in pending_entries:
                if len(positions) >= max_positions:
                    break
                tk = cand["tk"]
                if tk in positions:
                    continue
                if day in excl_map.get(tk, set()):
                    continue
                bar = bar_lookup.get(tk, {}).get(day)
                prev_c = cand["signal_close"]
                fill_px = calc_entry_fill(
                    prev_c, bar, mode="open", chase_limit_pct=chase_limit_pct
                )
                if fill_px is None:
                    continue

                # 單檔硬停損價：取 max(進場價 * 0.92, ma20)，最緊不超過進場價 * 0.96（保留合理波動空間）
                ma20_ref = cand["ma20"]
                raw_stop = max(fill_px * 0.92, ma20_ref)
                stop_px = round(min(raw_stop, fill_px * 0.96), 2)
                if stop_px >= fill_px:
                    stop_px = round(fill_px * 0.92, 2)

                cur_total_risk = sum(p["current_risk"] for p in positions.values())
                cur_invested = sum(
                    p["shares"] * last_close_by_tk.get(k, p["entry_price"])
                    for k, p in positions.items()
                )
                thermo_hi_pct = float(thermo_by_date.get(day, {}).get("hi", 85) or 85)
                qty, init_risk = calc_position_size(
                    entry_price=fill_px,
                    stop_price=stop_px,
                    cash_available=cash,
                    total_equity=cur_eq,
                    current_invested=cur_invested,
                    thermo_hi_pct=thermo_hi_pct,
                    current_total_risk=cur_total_risk,
                    max_risk_per_trade=max_risk_per_trade,
                    max_total_risk=max_total_risk,
                    max_positions=max_positions,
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
                total_need = fill_px * qty + buy_cost
                if total_need > cash:
                    continue
                cash -= total_need
                init_risk = max(1.0, init_risk)
                positions[tk] = {
                    "code": tk.split(".")[0],
                    "entry_date": day,
                    "entry_price": fill_px,
                    "shares": qty,
                    "stop_loss": stop_px,
                    "initial_risk": init_risk,
                    "current_risk": init_risk,
                    "entry_cost": buy_cost,
                    "dividends": 0.0,
                    "holding_days": 0,
                    "ever_reached_8pct": False,
                }
            pending_entries = []

        # 4) 更新當日收盤價與動能崩盤防線檢查（每日收盤必檢，絕不死等調倉日）
        for tk in list(positions.keys()):
            b = bar_lookup.get(tk, {}).get(day)
            if b and float(b.get("close", 0.0) or 0.0) > 0:
                last_close_by_tk[tk] = float(b["close"])

        b0050_c = bench_closes.get(day)
        b0050_m60 = bench_ma60.get(day)
        thermo = thermo_by_date.get(day, {})
        above20 = _get_above20_pct(thermo)
        market_crash_guard = False
        if b0050_c is not None and b0050_m60 is not None and b0050_c < b0050_m60:
            market_crash_guard = True
        if above20 is not None and float(above20) < 20.0:
            market_crash_guard = True

        # 4a) 單檔每日收盤硬停損 / 大盤防空清倉
        for tk, pos in list(positions.items()):
            pos["holding_days"] += 1
            curr_c = last_close_by_tk.get(tk, pos["entry_price"])
            if pos["entry_price"] > 0 and ((curr_c - pos["entry_price"]) / pos["entry_price"] * 100.0) >= 8.0:
                pos["ever_reached_8pct"] = True
            if tk in pending_exits:
                continue
            if market_crash_guard:
                pending_exits[tk] = "動能崩盤防線：大盤破60MA/溫度偏空避險"
                continue
            st = stats_by_tk.get(tk, {}).get(day)
            if curr_c < pos["stop_loss"]:
                pending_exits[tk] = "單檔硬停損出場"
                continue
            if st and curr_c < st["ma60"]:
                pending_exits[tk] = "跌破60MA趨勢轉弱出場"
                continue

        # 4b) 到達調倉日且大盤未觸發防空警報 → 依平滑相對強弱再平衡
        if not market_crash_guard and (day_idx % rebalance_days == 0):
            active_set = active_universe_by_date.get(day) if active_universe_by_date else None
            ranked: List[Tuple[float, str, Dict[str, float]]] = []
            for tk, tk_map in stats_by_tk.items():
                if active_set is not None and tk not in active_set:
                    continue
                if day in excl_map.get(tk, set()):
                    continue
                st = tk_map.get(day)
                if not st:
                    continue
                if st["close"] <= st["ma60"]:
                    continue
                if st["smooth_score"] <= 0:
                    continue
                ranked.append((st["smooth_score"], tk, st))
            ranked.sort(key=lambda x: x[0], reverse=True)
            top_keep_set = {tk for _, tk, _ in ranked[:keep_rank_limit]}

            # 現持股若跌出前 keep_rank_limit 名，於隔日換股
            for tk in list(positions.keys()):
                if tk not in pending_exits and tk not in top_keep_set:
                    pending_exits[tk] = f"調倉日動能跌出前{keep_rank_limit}名換股"

            # 預計騰出席次後挑選新進場候選
            remaining_open = sum(1 for tk in positions if tk not in pending_exits)
            need_slots = max(0, max_positions - remaining_open)
            if need_slots > 0:
                for _score, tk, st in ranked:
                    if tk in positions:
                        continue
                    pending_entries.append({
                        "tk": tk,
                        "signal_close": st["close"],
                        "ma20": st["ma20"],
                    })
                    if len(pending_entries) >= need_slots + 2:
                        break  # 多留 2 檔遞補（防隔日漲停或暴漲 > +5% 買不到）

        # 5) 記錄每日淨值曲線
        pos_val = sum(
            pos["shares"] * last_close_by_tk.get(tk, pos["entry_price"])
            for tk, pos in positions.items()
        )
        eq = cash + pos_val
        exp_pct = (pos_val / eq * 100.0) if eq > 0 else 0.0
        equity_curve.append({
            "date": day,
            "equity": round(eq, 2),
            "cash": round(cash, 2),
            "exposure_pct": round(exp_pct, 1),
            "open_positions": len(positions),
        })

    metrics = calc_portfolio_metrics(
        equity_curve, closed_trades, initial_capital, bench_0050_tr=bench_0050_tr
    )
    label_freq = "月調倉20D" if rebalance_days == 20 else "雙週10D"
    return {
        "name": f"方案2｜策略C動能({label_freq})",
        "key": f"strategy_c_{rebalance_days}d",
        "category": "方案2策略C",
        "metrics": metrics,
        "equity_curve": equity_curve,
        "closed_trades": closed_trades,
    }


# =====================================================================
# 第三步：方案 1 — 現有 A+B 出場改良 ＋ 大盤溫度計切換
# =====================================================================

class _ImprovedPosition(Position):
    """研究層改良版出場狀態機（僅供方案 1 回測，不動線上 Position）。

    - 策略 B（兩組粗顆粒預設）：
      * b_stop_mode == "buf2"：10MA 防線給予 2% 緩衝（ma10 * 0.98），減少洗盤換手。
      * b_stop_mode == "2day"：連續 2 個交易日收破 10MA 才觸發全出（但破 breakoutStop/保本價仍即時停損）。
    - 策略 A：
      * 時間停損：持有滿 15 日且報酬在 -2%~+2% 區間、且收盤破 20MA → 釋放殭屍股名額。
      * 偏多減半門檻：大盤溫度 >= 60% 時，減半乖離門檻由 +8% 放寬至 +12%（且不觸發低於 +12% 之 target/volPeak 過早減半）。
    """

    def __init__(self, *args: Any, b_stop_mode: str = "buf2", **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.b_stop_mode = b_stop_mode
        self.below_ma10_streak = 0

    def evaluate_close_v3(
        self,
        curr_price: float,
        ma5: Optional[float] = None,
        ma10: Optional[float] = None,
        ma20: Optional[float] = None,
        above20_ratio: Optional[float] = None,
        recent_ex_div_gap: float = 0.0,
        fee_discount: float = 0.6,
        slippage_pct: float = 0.1,
    ) -> Tuple[Optional[str], str]:
        self.holding_days += 1
        if curr_price <= 0 or self.entry_price <= 0:
            return None, ""

        eff_price = float(curr_price) + max(0.0, float(recent_ex_div_gap or 0.0))
        gain_pct = ((eff_price - self.entry_price) / self.entry_price) * 100.0
        if gain_pct > self.max_gain_pct:
            self.max_gain_pct = gain_pct
        if gain_pct >= 8.0:
            self.ever_reached_8pct = True

        if self.is_prototype_etf:
            return None, ""

        be_px = self.breakeven_price(fee_discount=fee_discount, slippage_pct=slippage_pct)
        is_bull_regime = above20_ratio is not None and float(above20_ratio) >= 60.0

        if self.strategy == "A":
            if self.ever_reached_8pct:
                self.breakeven_active = True
            active_stop = max(self.stop_loss, be_px) if (self.breakeven_active or self.half_sold) else self.stop_loss
            if active_stop > 0 and eff_price < active_stop:
                reason = "跌破成本保本價全出" if (self.breakeven_active or self.half_sold) else "跌破策略A防守價停損"
                return "FULL", reason

            # 策略 A 改良 1：15 日時間停損清殭屍股（-2% ~ +2% 踏步且破 20MA）
            if (
                self.holding_days >= 15
                and -2.0 <= gain_pct <= 2.0
                and ma20 is not None
                and ma20 > 0
                and eff_price < ma20
            ):
                return "FULL", "策略A滿15日殭屍股破20MA時間停損"

            # 策略 A 改良 2：偏多溫度 >= 60% 放寬減半門檻至 +12%
            if not self.half_sold and gain_pct > 0:
                bias10 = ((curr_price - ma10) / ma10 * 100.0) if (ma10 and ma10 > 0) else 0.0
                if is_bull_regime:
                    if gain_pct >= 12.0 or bias10 >= 12.0:
                        return "HALF", "策略A偏多市達+12%階梯減碼50%拉保本"
                else:
                    hit_target = self.target_sell > 0 and curr_price >= self.target_sell
                    hit_peak = self.vol_peak_60 is not None and self.vol_peak_60 > 0 and curr_price >= self.vol_peak_60
                    hit_bias = bias10 >= 8.0
                    if hit_target or hit_peak or hit_bias:
                        return "HALF", "策略A震盪市達+8%階梯減碼50%拉保本"
            return None, ""

        # 策略 B 改良（降換手）
        base_cands = [x for x in (self.breakout_stop, self.key_bull_low_20) if x is not None and x > 0]
        base_hard = max(base_cands) if base_cands else self.stop_loss
        if self.breakeven_active or self.half_sold:
            base_hard = max(base_hard, be_px)

        if self.b_stop_mode == "buf2":
            # 10MA 緩衝 2%（ma10 * 0.98）
            ma10_buf = (ma10 * 0.98) if (ma10 and ma10 > 0) else 0.0
            hard_stop = max(base_hard, ma10_buf)
            if hard_stop > 0 and eff_price < hard_stop:
                return "FULL", "策略B跌破10MA(-2%緩衝)/硬防線全出"
        else:
            # 2day：破硬防線（breakoutStop / keyBullLow20 / 保本）即時出；10MA 須連 2 日收破才全出
            if base_hard > 0 and eff_price < base_hard:
                return "FULL", "策略B跌破初始防線/保本全出"
            if ma10 is not None and ma10 > 0 and eff_price < ma10:
                self.below_ma10_streak += 1
            else:
                self.below_ma10_streak = 0
            if self.below_ma10_streak >= 2:
                return "FULL", "策略B連2日收破10MA全出"

        if not self.half_sold:
            bias10 = ((curr_price - ma10) / ma10 * 100.0) if (ma10 and ma10 > 0) else 0.0
            if bias10 >= 15.0:
                return "HALF", "策略B 10MA正乖離>=15%過熱減碼50%拉保本"
            if self.max_gain_pct > 5.0 and ma5 is not None and ma5 > 0 and eff_price < ma5:
                return "HALF", "策略B跌破5MA減碼50%並拉保本"
        return None, ""


def simulate_ab_improved(
    trading_dates: Sequence[str],
    signals_by_date: Dict[str, List[Dict[str, Any]]],
    bar_lookup: Dict[str, Dict[str, Dict[str, float]]],
    dividends_by_tk: Dict[str, Dict[str, float]],
    thermo_by_date: Dict[str, Dict[str, Any]],
    mode: str = "REGIME",
    b_stop_mode: str = "buf2",
    initial_capital: float = 200000.0,
    max_positions: int = 3,
    max_risk_per_trade: float = 3000.0,
    max_total_risk: float = 10000.0,
    chase_limit_pct: float = 5.0,
    fee_discount: float = 0.6,
    slippage_pct: float = 0.1,
    score_threshold_a: int = 80,
    bench_0050_tr: Optional[Dict[str, float]] = None,
    excluded_dates_by_tk: Optional[Dict[str, Set[str]]] = None,
) -> Dict[str, Any]:
    """方案 1：改良版 A / B 與大盤溫度計切換（REGIME）回測。

    參數限制（防 Overfitting 紅線）：
    - mode: "B"（純改良 B）、"A"（純改良 A）、"REGIME"（偏多 >=60% 打 B，震盪/弱勢 <60% 打 A）
    - b_stop_mode: 僅允許 "buf2"（跌破 10MA 逾 2%）或 "2day"（連 2 日收破 10MA）
    """
    m = str(mode).upper()
    if m not in ("A", "B", "REGIME"):
        raise ValueError(f"不支援的方案 1 模式：{mode}")
    if b_stop_mode not in ("buf2", "2day"):
        raise ValueError("防 Overfitting 紅線：策略 B 改良僅允許 buf2 或 2day")

    cash = float(initial_capital)
    positions: Dict[str, _ImprovedPosition] = {}
    pending_entries: List[Dict[str, Any]] = []
    closed_trades: List[Dict[str, Any]] = []
    equity_curve: List[Dict[str, Any]] = []
    excl_map = excluded_dates_by_tk or {}
    recent_divs: Dict[str, List[Tuple[int, float]]] = {}
    last_close_by_tk: Dict[str, float] = {}

    for day_idx, day in enumerate(trading_dates):
        # 1) 股利入帳
        for tk, pos in list(positions.items()):
            div_amt = float(dividends_by_tk.get(tk, {}).get(day, 0.0) or 0.0)
            if div_amt > 0 and pos.shares > 0:
                payout = round(div_amt * pos.shares, 2)
                cash += payout
                pos.dividends_received += payout
                recent_divs.setdefault(tk, []).append((day_idx, div_amt))

        # 2) T+1 出場執行
        for tk, pos in list(positions.items()):
            if not pos.pending_action:
                continue
            bar = bar_lookup.get(tk, {}).get(day)
            prev_c = last_close_by_tk.get(tk, pos.entry_price)
            fill = calc_exit_fill(bar, prev_c)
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
                    "strategy": pos.strategy,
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

        # 3) T+1 進場執行
        if pending_entries:
            thermo = thermo_by_date.get(day, {})
            thermo_hi = float(thermo.get("hi", 70) or 70) / 100.0
            cur_eq = cash + sum(
                p.shares * float(
                    (bar_lookup.get(k, {}).get(day) or {}).get("open")
                    or last_close_by_tk.get(k, p.entry_price)
                )
                for k, p in positions.items()
            )
            for cand in pending_entries:
                if len(positions) >= max_positions:
                    break
                tk = cand["tk"]
                if tk in positions:
                    continue
                if day in excl_map.get(tk, set()):
                    continue
                cur_pos_val = sum(
                    p.shares * last_close_by_tk.get(k, p.entry_price)
                    for k, p in positions.items()
                )
                if cur_eq > 0 and (cur_pos_val / cur_eq) >= thermo_hi:
                    break

                bar = bar_lookup.get(tk, {}).get(day)
                prev_c = float(cand["item"].get("price", 0.0) or 0.0)
                fill_px = calc_entry_fill(
                    prev_c, bar, mode="open", chase_limit_pct=chase_limit_pct
                )
                if fill_px is None:
                    continue

                item = cand["item"]
                strat = cand["strategy"]
                is_etf = bool(item.get("isEtf"))
                is_proto_etf = is_etf and not bool(item.get("isLevInv"))
                stop_px = float(item.get("breakoutStop") or item.get("stopLoss") or round(fill_px * 0.94, 1))
                if strat == "A":
                    stop_px = float(item.get("stopLoss") or round(fill_px * 0.93, 1))
                if stop_px >= fill_px:
                    stop_px = round(fill_px * 0.94, 1)

                cur_total_risk = sum(
                    p.current_risk_twd(fee_discount=fee_discount, slippage_pct=slippage_pct)
                    for p in positions.values()
                )
                qty, init_risk = calc_position_size(
                    entry_price=fill_px,
                    stop_price=stop_px,
                    cash_available=cash,
                    total_equity=cur_eq,
                    current_invested=cur_pos_val,
                    thermo_hi_pct=thermo_hi * 100.0,
                    current_total_risk=cur_total_risk,
                    max_risk_per_trade=max_risk_per_trade,
                    max_total_risk=max_total_risk,
                    max_positions=max_positions,
                    is_etf=is_etf,
                    fee_discount=fee_discount,
                    slippage_pct=slippage_pct,
                )
                if qty < 1:
                    continue
                buy_cost = calc_trade_cost(
                    fill_px, qty, "buy", is_etf=is_etf,
                    fee_discount=fee_discount, slippage_pct=slippage_pct,
                )
                if fill_px * qty + buy_cost > cash:
                    continue
                cash -= fill_px * qty + buy_cost
                init_risk = max(1.0, init_risk) if not is_proto_etf else 0.0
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
                    is_etf=is_etf,
                    is_prototype_etf=is_proto_etf,
                    initial_risk=init_risk,
                    entry_cost=buy_cost,
                    b_stop_mode=b_stop_mode,
                )
            pending_entries = []

        # 4) 當日收盤訊號整理與出場評估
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
            gap_sum = sum(
                amt for (d_idx, amt) in recent_divs.get(tk, []) if 0 <= (day_idx - d_idx) <= 15
            )
            action, reason = pos.evaluate_close_v3(
                curr_price=curr_c,
                ma5=sig.get("ma5"),
                ma10=sig.get("ma10"),
                ma20=sig.get("ma20"),
                above20_ratio=above20,
                recent_ex_div_gap=gap_sum,
                fee_discount=fee_discount,
                slippage_pct=slippage_pct,
            )
            if action:
                pos.pending_action = action
                pos.pending_reason = reason

        # 5) 挑選明日進場候選（依模式或大盤溫度計切換）
        open_after_exit = sum(1 for p in positions.values() if p.pending_action != "FULL")
        if open_after_exit < max_positions:
            use_b = False
            use_a = False
            if m == "B":
                use_b = True
            elif m == "A":
                use_a = True
            else:
                # REGIME：大盤站上 20MA >= 60% 偏多順勢打 B；< 60% 打 A
                if above20 is not None and float(above20) >= 60.0:
                    use_b = True
                else:
                    use_a = True

            cands_b: List[Dict[str, Any]] = []
            cands_a: List[Dict[str, Any]] = []
            for s in day_sigs:
                tk = str(s.get("yf_ticker") or s.get("code"))
                if tk in positions:
                    continue
                if use_b and s.get("isBreakout") and s.get("breakoutTier") == "MAIN":
                    if "⚠️" not in str(s.get("breakoutReasons", "")):
                        cands_b.append({"tk": tk, "item": s, "strategy": "B"})
                if use_a and int(s.get("score", 0) or 0) >= score_threshold_a:
                    if "⚠️" not in str(s.get("volSignal", "")):
                        cands_a.append({"tk": tk, "item": s, "strategy": "A"})

            cands_b.sort(key=lambda x: int(x["item"].get("momentumScore", 0) or 0), reverse=True)
            cands_a.sort(key=lambda x: int(x["item"].get("score", 0) or 0), reverse=True)
            pending_entries = (cands_b if use_b else cands_a)[: max_positions - open_after_exit + 2]

        # 6) 淨值曲線
        pos_val = sum(
            pos.shares * last_close_by_tk.get(tk, pos.entry_price)
            for tk, pos in positions.items()
        )
        eq = cash + pos_val
        exp_pct = (pos_val / eq * 100.0) if eq > 0 else 0.0
        equity_curve.append({
            "date": day,
            "equity": round(eq, 2),
            "cash": round(cash, 2),
            "exposure_pct": round(exp_pct, 1),
            "open_positions": len(positions),
        })

    metrics = calc_portfolio_metrics(
        equity_curve, closed_trades, initial_capital, bench_0050_tr=bench_0050_tr
    )
    b_tag = "10MA-2%" if b_stop_mode == "buf2" else "連2日破10MA"
    if m == "B":
        name = f"方案1｜改良B({b_tag})"
        key = f"improved_b_{b_stop_mode}"
    elif m == "A":
        name = "方案1｜改良A(清殭屍+偏多12%)"
        key = "improved_a"
    else:
        name = f"方案1｜溫度切換AB({b_tag})"
        key = f"improved_regime_{b_stop_mode}"

    return {
        "name": name,
        "key": key,
        "category": "方案1改良",
        "metrics": metrics,
        "equity_curve": equity_curve,
        "closed_trades": closed_trades,
    }


# =====================================================================
# 同台並列總表 ＆ 三段子期間防崩潰檢核
# =====================================================================

def evaluate_subperiod_stability(
    yearly_breakdown: Sequence[Dict[str, Any]],
    max_sub_mdd_pct: float = -25.0,
    min_sub_ret_pct: float = -20.0,
) -> Dict[str, Any]:
    """檢核「2022-2023 / 2024-2025 / 近1年」三段子期間是否皆無崩潰。"""
    if not yearly_breakdown:
        return {"passed": False, "detail": "無子期間資料", "periods": []}
    failed_periods: List[str] = []
    summary_parts: List[str] = []
    for row in yearly_breakdown:
        p = str(row.get("period", ""))
        ret = float(row.get("strategy_ret_pct", 0.0) or 0.0)
        mdd = float(row.get("mdd_pct", 0.0) or 0.0)
        summary_parts.append(f"{p}:{ret:+.1f}%(MDD {mdd:.1f}%)")
        if ret < min_sub_ret_pct or mdd < max_sub_mdd_pct:
            failed_periods.append(p)
    return {
        "passed": len(failed_periods) == 0,
        "failed_periods": failed_periods,
        "detail": " / ".join(summary_parts),
    }


def build_comparison_table(
    results: Sequence[Dict[str, Any]],
    benchmark_key: str = "0050_trend_60ma",
) -> List[Dict[str, Any]]:
    """將三方案與 0050 結果彙整為同台並列總表，自動比對方案 3 及格線與子期間穩定度。"""
    bench_row = next((r for r in results if r.get("key") == benchmark_key), None)
    bench_calmar = (
        float(bench_row["metrics"].get("calmar_ratio", 0.0))
        if bench_row and "metrics" in bench_row
        else 0.0
    )

    table: List[Dict[str, Any]] = []
    for res in results:
        m = res.get("metrics") or {}
        if "error" in m:
            continue
        stab = evaluate_subperiod_stability(m.get("yearly_breakdown") or [])
        calmar = float(m.get("calmar_ratio", 0.0) or 0.0)
        beats_bench = calmar >= bench_calmar if bench_row else None
        table.append({
            "key": res.get("key", ""),
            "name": res.get("name", ""),
            "category": res.get("category", ""),
            "total_ret_pct": m.get("total_ret_pct", 0.0),
            "cagr_pct": m.get("cagr_pct", 0.0),
            "mdd_pct": m.get("mdd_pct", 0.0),
            "calmar_ratio": calmar,
            "win_rate_pct": m.get("win_rate_pct", 0.0),
            "profit_loss_ratio": m.get("profit_loss_ratio", 0.0),
            "avg_r_multiple": m.get("avg_r_multiple", 0.0),
            "annualized_trades": m.get("annualized_trades", 0.0),
            "cost_pct_of_capital": m.get("cost_pct_of_capital", 0.0),
            "avg_exposure_pct": m.get("avg_exposure_pct", 0.0),
            "subperiod_passed": stab["passed"],
            "subperiod_detail": stab["detail"],
            "beats_trend_bench": beats_bench,
        })
    return table


def format_comparison_markdown(table: Sequence[Dict[str, Any]]) -> str:
    """將同台並列總表轉為易讀 Markdown 表格（供 Colab 與分析師復盤用）。"""
    headers = [
        "策略名稱", "年化CAGR", "最大回撤MDD", "Calmar",
        "勝率", "賺賠比", "平均R", "年化交易", "成本佔比", "子期間無崩潰", "勝過方案3",
    ]
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
    ]
    for r in table:
        stab_txt = "PASS" if r.get("subperiod_passed") else "FAIL"
        beat_txt = "-" if r.get("beats_trend_bench") is None else ("PASS" if r["beats_trend_bench"] else "NO")
        lines.append(
            f"| {r['name']} | {r['cagr_pct']:+.2f}% | {r['mdd_pct']:.2f}% | {r['calmar_ratio']:.2f} "
            f"| {r['win_rate_pct']:.1f}% | {r['profit_loss_ratio']:.2f} | {r['avg_r_multiple']:+.3f} "
            f"| {r['annualized_trades']:.1f}筆 | {r['cost_pct_of_capital']:.1f}% | {stab_txt} | {beat_txt} |"
        )
    return "\n".join(lines)
