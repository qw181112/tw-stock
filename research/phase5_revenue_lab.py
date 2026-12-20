"""Meridian 子午線 · Phase 5 衛星倉研發：近 5 年月營收基本面個股選股回測（純 Python 標準庫）。

開發邊界與防失真紀律：
- 本模組位於 research/，僅供離線研究與 Colab 回測驗證，絕不修改線上 v6.1 門檻。
- 嚴格防前視偏差（No Lookahead）：
  1. 台灣上市櫃公司 Y 年 M 月營收之法定公告截止日為次月 10 日；一律嚴格對齊
     「次月 11 日（含）之後第一個交易日」才可使用該月營收訊號（若資料源提供更晚的
     announcement_date，則取較晚者），絕不提前偷看。
  2. 每月訊號日收盤確認後，一律於次一交易日（T+1）執行換股並扣除真實交易成本
     （手續費 6 折低消 20 元、賣出證交稅 0.3%、單邊滑價 0.1%）。
- 防過度擬合：鎖定極簡對照組（YoY >= 20% / 創 12M 新高 / 流動性 >= 1 億 / 站上 60MA），
  同台對照 0050 買進持有與純 0050 + 120MA，並單獨列出 2022–2023 非大牛市子期間績效。
- 誠實揭露限制：若輸入股票池為現今高流動性個股，報表會明確標註「存活者偏差」提醒。
"""

from __future__ import annotations

import datetime
import math
import os
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from research.backtest_engine import (  # noqa: E402
    calc_portfolio_metrics,
    calc_trade_cost,
)
from research.phase4_lab import (  # noqa: E402
    _assert_not_forbidden_etf,
    _lookup_code_map,
    _normalize_code,
    simulate_0050_120ma_phase4,
)
from research.phase5_long_cycle import (  # noqa: E402
    simulate_buy_and_hold_reinvest,
)

__all__ = [
    "revenue_available_date",
    "index_monthly_revenues",
    "get_latest_known_revenue",
    "build_monthly_rebalance_dates",
    "screen_revenue_candidates",
    "simulate_revenue_satellite",
    "format_phase5_revenue_markdown",
    "run_phase5_revenue_comparison",
]

DEFAULT_MIN_YOY_PCT: float = 20.0
DEFAULT_MIN_AVG_TURNOVER_TWD: float = 100_000_000.0  # 近 20 日日均成交值 >= 1 億元
DEFAULT_MA_PERIOD: int = 60
DEFAULT_LIQUIDITY_WINDOW: int = 20
DEFAULT_STALE_DAYS: int = 65


# =====================================================================
# 1. 月營收公告日防前視對齊與基本面指標索引
# =====================================================================

def revenue_available_date(
    rev_year: int,
    rev_month: int,
    announcement_date: Optional[str] = None,
    statutory_day: int = 11,
) -> str:
    """回傳 Y 年 M 月營收最早可無前視使用之日期（法定次月 11 日，若有更晚公告日則取較晚者）。"""
    if not (1 <= int(rev_month) <= 12):
        raise ValueError(f"無效營收月份：{rev_month}")
    next_year = int(rev_year) + (1 if int(rev_month) == 12 else 0)
    next_month = 1 if int(rev_month) == 12 else int(rev_month) + 1
    statutory_str = f"{next_year:04d}-{next_month:02d}-{int(statutory_day):02d}"
    if announcement_date and len(str(announcement_date)) >= 10:
        ann = str(announcement_date)[:10]
        return ann if ann > statutory_str else statutory_str
    return statutory_str


def _ym_key(year: int, month: int) -> int:
    return int(year) * 12 + int(month)


def index_monthly_revenues(
    raw_revenues_by_code: Dict[str, Sequence[Dict[str, Any]]],
    statutory_day: int = 11,
) -> Dict[str, List[Dict[str, Any]]]:
    """將各股原始月營收整理為依 available_date 排序之無前視索引，並預先計算 YoY / MoM / 12M 新高。"""
    indexed: Dict[str, List[Dict[str, Any]]] = {}

    for raw_code, rows in (raw_revenues_by_code or {}).items():
        code = _normalize_code(raw_code)
        # 同一 (year, month) 去重，保留最後一筆有效正數營收
        by_ym: Dict[Tuple[int, int], Dict[str, Any]] = {}
        for r in rows or []:
            try:
                y = int(r.get("year") or r.get("revenue_year") or 0)
                m = int(r.get("month") or r.get("revenue_month") or 0)
                rev = float(r.get("revenue", 0.0) or 0.0)
            except (TypeError, ValueError):
                continue
            if y < 1990 or not (1 <= m <= 12) or rev <= 0:
                continue
            ann = r.get("announcement_date") or r.get("date")
            # FinMind 的 date 欄位通常是營收歸屬月份 1 號（如 2024-04-01 代表 3 月營收），
            # 不可誤當作提早公告日；revenue_available_date 會強制取 max(法定次月11日, ann)
            avail = revenue_available_date(y, m, announcement_date=ann, statutory_day=statutory_day)
            by_ym[(y, m)] = {
                "year": y,
                "month": m,
                "ym_id": _ym_key(y, m),
                "revenue": rev,
                "available_date": avail,
            }

        ordered = sorted(by_ym.values(), key=lambda x: (x["year"], x["month"]))
        rev_map = {(x["year"], x["month"]): x["revenue"] for x in ordered}
        out_list: List[Dict[str, Any]] = []

        for idx, rec in enumerate(ordered):
            y, m, rev = rec["year"], rec["month"], rec["revenue"]
            prev_y_rev = rev_map.get((y - 1, m))
            yoy_pct = round(((rev / prev_y_rev) - 1.0) * 100.0, 2) if (prev_y_rev and prev_y_rev > 0) else None

            prev_m_y = y - 1 if m == 1 else y
            prev_m = 12 if m == 1 else m - 1
            prev_m_rev = rev_map.get((prev_m_y, prev_m))
            mom_pct = round(((rev / prev_m_rev) - 1.0) * 100.0, 2) if (prev_m_rev and prev_m_rev > 0) else None

            # 創近 12 個月新高：至少需有過去 11 個月（共 12 筆連續或近 12 個月窗格）之紀錄
            window_12 = [
                ordered[j]["revenue"]
                for j in range(max(0, idx - 11), idx + 1)
                if rec["ym_id"] - ordered[j]["ym_id"] < 12
            ]
            is_12m_high = bool(len(window_12) >= 12 and rev >= max(window_12) - 1e-9)

            out_list.append({
                "year": y,
                "month": m,
                "revenue": rev,
                "available_date": rec["available_date"],
                "yoy_pct": yoy_pct,
                "mom_pct": mom_pct,
                "is_12m_high": is_12m_high,
            })

        out_list.sort(key=lambda x: (x["available_date"], x["year"], x["month"]))
        indexed[code] = out_list

    return indexed


def get_latest_known_revenue(
    indexed_records: Sequence[Dict[str, Any]],
    as_of_date: str,
    max_stale_days: int = DEFAULT_STALE_DAYS,
) -> Optional[Dict[str, Any]]:
    """嚴格回傳 as_of_date 當下已公開（available_date <= as_of_date）且未過期之最新月營收。"""
    latest: Optional[Dict[str, Any]] = None
    for rec in indexed_records:
        if rec["available_date"] <= as_of_date:
            latest = rec
        else:
            break
    if latest is None:
        return None
    if max_stale_days > 0:
        try:
            d_now = datetime.date.fromisoformat(as_of_date[:10])
            d_avail = datetime.date.fromisoformat(latest["available_date"][:10])
            if (d_now - d_avail).days > max_stale_days:
                return None
        except ValueError:
            pass
    return latest


# =====================================================================
# 2. 月度調倉日曆與無前視基本面＋技術面篩選器
# =====================================================================

def build_monthly_rebalance_dates(
    trading_dates: Sequence[str],
    anchor_day: int = 11,
) -> List[str]:
    """找出每個月 anchor_day（預設 11 日，法定月營收公告截止隔天）含之後的第一個交易日。"""
    rebal: List[str] = []
    seen_ym: set[str] = set()
    for d in trading_dates:
        ym = d[:7]
        if ym in seen_ym:
            continue
        try:
            day_num = int(d[8:10])
        except ValueError:
            continue
        if day_num >= anchor_day:
            rebal.append(d)
            seen_ym.add(ym)
    return rebal


def _precompute_price_features(
    trading_dates: Sequence[str],
    bars_by_code: Dict[str, Dict[str, Dict[str, float]]],
    ma_period: int = DEFAULT_MA_PERIOD,
    liq_window: int = DEFAULT_LIQUIDITY_WINDOW,
) -> Dict[str, Dict[str, Dict[str, float]]]:
    """預先計算各股每日無前視 MA 與近 N 日日均成交值（僅使用當日含以前之歷史資料）。"""
    feats: Dict[str, Dict[str, Dict[str, float]]] = {}
    for raw_code, day_bars in (bars_by_code or {}).items():
        code = _normalize_code(raw_code)
        closes: List[float] = []
        turnovers: List[float] = []
        close_sum = 0.0
        to_sum = 0.0
        code_feats: Dict[str, Dict[str, float]] = {}

        for d in trading_dates:
            b = day_bars.get(d)
            if not b:
                continue
            c = float(b.get("close", 0.0) or 0.0)
            v = float(b.get("volume", 0.0) or 0.0)
            if c <= 0:
                continue
            to_val = c * max(0.0, v)

            closes.append(c)
            close_sum += c
            if len(closes) > ma_period:
                close_sum -= closes[-ma_period - 1]

            turnovers.append(to_val)
            to_sum += to_val
            if len(turnovers) > liq_window:
                to_sum -= turnovers[-liq_window - 1]

            ma_val = (close_sum / ma_period) if len(closes) >= ma_period else 0.0
            avg_to = (to_sum / liq_window) if len(turnovers) >= liq_window else 0.0
            code_feats[d] = {
                "close": c,
                "ma": ma_val,
                "avg_turnover": avg_to,
            }
        feats[code] = code_feats
    return feats


def screen_revenue_candidates(
    signal_date: str,
    universe_codes: Sequence[str],
    indexed_revenues: Dict[str, List[Dict[str, Any]]],
    price_features: Dict[str, Dict[str, Dict[str, float]]],
    min_yoy_pct: float = DEFAULT_MIN_YOY_PCT,
    require_12m_high: bool = False,
    min_avg_turnover_twd: float = DEFAULT_MIN_AVG_TURNOVER_TWD,
    require_above_ma: bool = True,
    top_n: int = 5,
) -> List[Dict[str, Any]]:
    """於 signal_date 當日收盤篩選符合月營收成長＋流動性＋中期均線條件之個股清單。"""
    candidates: List[Dict[str, Any]] = []
    for raw_code in universe_codes:
        code = _normalize_code(raw_code)
        f_day = price_features.get(code, {}).get(signal_date)
        if not f_day:
            continue
        close_px = f_day["close"]
        ma_val = f_day["ma"]
        avg_to = f_day["avg_turnover"]

        if close_px <= 0 or avg_to < min_avg_turnover_twd:
            continue
        if require_above_ma and (ma_val <= 0 or close_px <= ma_val):
            continue

        rev_rec = get_latest_known_revenue(indexed_revenues.get(code, ()), signal_date)
        if not rev_rec or rev_rec["yoy_pct"] is None:
            continue
        if rev_rec["yoy_pct"] < min_yoy_pct:
            continue
        if require_12m_high and not rev_rec["is_12m_high"]:
            continue

        candidates.append({
            "code": code,
            "close": close_px,
            "ma": round(ma_val, 2),
            "avg_turnover_m": round(avg_to / 1_000_000.0, 1),
            "rev_ym": f"{rev_rec['year']:04d}-{rev_rec['month']:02d}",
            "yoy_pct": rev_rec["yoy_pct"],
            "mom_pct": rev_rec["mom_pct"],
            "is_12m_high": rev_rec["is_12m_high"],
        })

    # 極簡透明排序：依月營收 YoY 由高到低，同分以成交值高者優先
    candidates.sort(key=lambda x: (x["yoy_pct"], x["avg_turnover_m"], x["code"]), reverse=True)
    return candidates[: max(1, int(top_n))]


# =====================================================================
# 3. 月度輪動衛星倉模擬引擎（含真實台股摩擦成本與股利入帳）
# =====================================================================

def _calc_max_stock_shares(
    budget: float,
    unit_price: float,
    fee_discount: float,
    slippage_pct: float,
    allow_odd_lot: bool = True,
) -> int:
    """在預算內計算最大可買股數（20 萬小帳戶支援盤中零股；若不啟用零股則以張計算）。"""
    if budget <= 0 or unit_price <= 0:
        return 0
    step = 1 if allow_odd_lot else 1000
    eff_px = unit_price * (1.0 + slippage_pct / 100.0)
    raw_max = int(budget // eff_px)
    shares = (raw_max // step) * step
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
        shares -= step
    return 0


def simulate_revenue_satellite(
    trading_dates: Sequence[str],
    universe_codes: Sequence[str],
    bars_by_code: Dict[str, Dict[str, Dict[str, float]]],
    indexed_revenues: Dict[str, List[Dict[str, Any]]],
    price_features: Dict[str, Dict[str, Dict[str, float]]],
    dividends_by_code: Optional[Dict[str, Dict[str, float]]] = None,
    name: str = "月營收衛星倉",
    key: str = "rev_sat",
    min_yoy_pct: float = DEFAULT_MIN_YOY_PCT,
    require_12m_high: bool = False,
    min_avg_turnover_twd: float = DEFAULT_MIN_AVG_TURNOVER_TWD,
    require_above_ma: bool = True,
    top_n: int = 5,
    initial_capital: float = 200000.0,
    fee_discount: float = 0.6,
    slippage_pct: float = 0.1,
    anchor_day: int = 11,
    bench_0050_tr: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """模擬月營收基本面選股月度輪動策略（訊號日收盤確認、T+1 收盤執行，無前視偏差）。"""
    dates = list(trading_dates)
    rebal_signal_set = set(build_monthly_rebalance_dates(dates, anchor_day=anchor_day))
    norm_bars = {_normalize_code(k): v for k, v in (bars_by_code or {}).items()}
    norm_divs = {_normalize_code(k): v for k, v in (dividends_by_code or {}).items()}

    cash = float(initial_capital)
    holdings: Dict[str, int] = {}
    last_close: Dict[str, float] = {}
    pending_target_codes: Optional[List[str]] = None
    last_selected_detail: List[Dict[str, Any]] = []

    equity_curve: List[Dict[str, Any]] = []
    closed_trades: List[Dict[str, Any]] = []
    total_cost_twd = 0.0
    n_trades = 0
    rebalance_count = 0
    exposure_sum = 0.0

    for d in dates:
        # 1) 更新當日收盤價並結算除息現金股利
        for code in list(holdings.keys()):
            b = norm_bars.get(code, {}).get(d)
            if b and float(b.get("close", 0.0) or 0.0) > 0:
                last_close[code] = float(b["close"])
            dv = float(norm_divs.get(code, {}).get(d, 0.0) or 0.0)
            if dv > 0 and holdings[code] > 0:
                cash += dv * holdings[code]

        # 2) 若昨日為月度訊號日，今日（T+1）以收盤價執行換股調倉
        if pending_target_codes is not None:
            targets = list(pending_target_codes)
            pending_target_codes = None
            target_set = set(targets)
            rebalance_count += 1

            # 2a) 先賣出不再入選之持股
            for code in list(holdings.keys()):
                if code not in target_set and holdings[code] > 0:
                    b = norm_bars.get(code, {}).get(d)
                    sell_px = float(b.get("close", 0.0) or 0.0) if b else 0.0
                    if sell_px <= 0:
                        continue  # 停牌無法賣出，延至下次處理
                    sh = holdings.pop(code)
                    cost = calc_trade_cost(
                        price=sell_px,
                        shares=sh,
                        side="SELL",
                        is_etf=False,
                        fee_discount=fee_discount,
                        slippage_pct=slippage_pct,
                    )
                    cash += sell_px * sh - cost
                    total_cost_twd += cost
                    n_trades += 1
                    closed_trades.append({"date": d, "code": code, "side": "SELL", "shares": sh, "price": sell_px})

            # 2b) 計算目前總資產，每檔目標等權重為 1 / top_n（不足 top_n 檔時剩餘保留現金）
            cur_stock_val = sum(
                sh * float(norm_bars.get(c, {}).get(d, {}).get("close", last_close.get(c, 0.0)) or last_close.get(c, 0.0))
                for c, sh in holdings.items()
            )
            total_eq_now = cash + cur_stock_val
            slot_budget = total_eq_now / float(max(1, int(top_n)))

            # 2c) 若原有續抱持股超重 > 25% 才減碼釋放資金，避免小幅波動反覆摩擦
            for code in list(holdings.keys()):
                if code in target_set:
                    b = norm_bars.get(code, {}).get(d)
                    px = float(b.get("close", 0.0) or 0.0) if b else 0.0
                    if px <= 0:
                        continue
                    cur_val = holdings[code] * px
                    if cur_val > slot_budget * 1.25:
                        trim_val = cur_val - slot_budget
                        trim_sh = int(trim_val // px)
                        if trim_sh > 0 and trim_sh < holdings[code]:
                            cost = calc_trade_cost(
                                price=px,
                                shares=trim_sh,
                                side="SELL",
                                is_etf=False,
                                fee_discount=fee_discount,
                                slippage_pct=slippage_pct,
                            )
                            holdings[code] -= trim_sh
                            cash += px * trim_sh - cost
                            total_cost_twd += cost
                            n_trades += 1

            # 2d) 買進新入選或補齊低權重標的
            for code in targets:
                b = norm_bars.get(code, {}).get(d)
                buy_px = float(b.get("close", 0.0) or 0.0) if b else 0.0
                if buy_px <= 0:
                    continue
                last_close[code] = buy_px
                cur_val = holdings.get(code, 0) * buy_px
                need_val = min(cash, max(0.0, slot_budget - cur_val))
                if need_val < max(2000.0, slot_budget * 0.15):
                    continue
                add_sh = _calc_max_stock_shares(
                    budget=need_val,
                    unit_price=buy_px,
                    fee_discount=fee_discount,
                    slippage_pct=slippage_pct,
                    allow_odd_lot=True,
                )
                if add_sh > 0:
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
                    total_cost_twd += cost
                    n_trades += 1

        # 3) 計算當日收盤總資產
        stock_val = 0.0
        for code, sh in holdings.items():
            b = norm_bars.get(code, {}).get(d)
            px = float(b.get("close", 0.0) or 0.0) if b else 0.0
            if px > 0:
                last_close[code] = px
            stock_val += sh * last_close.get(code, 0.0)
        equity = cash + stock_val
        exp_pct = (stock_val / equity * 100.0) if equity > 0 else 0.0
        exposure_sum += exp_pct
        equity_curve.append({
            "date": d,
            "equity": round(equity, 2),
            "cash": round(cash, 2),
            "exposure_pct": round(exp_pct, 2),
            "n_positions": len(holdings),
        })

        # 4) 若當日為月度訊號日，收盤後產生明日（T+1）目標名單
        if d in rebal_signal_set:
            cands = screen_revenue_candidates(
                signal_date=d,
                universe_codes=universe_codes,
                indexed_revenues=indexed_revenues,
                price_features=price_features,
                min_yoy_pct=min_yoy_pct,
                require_12m_high=require_12m_high,
                min_avg_turnover_twd=min_avg_turnover_twd,
                require_above_ma=require_above_ma,
                top_n=top_n,
            )
            pending_target_codes = [c["code"] for c in cands]
            last_selected_detail = cands

    metrics = calc_portfolio_metrics(
        equity_curve=equity_curve,
        closed_trades=[],
        initial_capital=initial_capital,
        bench_0050_tr=bench_0050_tr,
    )
    metrics["avg_exposure_pct"] = round(exposure_sum / len(equity_curve), 2) if equity_curve else 0.0
    metrics["n_trades"] = n_trades
    metrics["total_cost_twd"] = round(total_cost_twd, 2)
    metrics["cost_pct_of_capital"] = round((total_cost_twd / initial_capital) * 100.0, 2) if initial_capital > 0 else 0.0

    return {
        "key": key,
        "name": name,
        "category": "revenue_satellite",
        "metrics": metrics,
        "equity_curve": equity_curve,
        "rebalance_count": rebalance_count,
        "last_selected": last_selected_detail,
        "closed_trades": closed_trades,
    }


# =====================================================================
# 4. 子期間績效計算與一鍵同台 PK 報表
# =====================================================================

def _calc_subperiod_metrics(
    equity_curve: Sequence[Dict[str, Any]],
    start_date: str,
    end_date: str,
) -> Optional[Dict[str, float]]:
    sub = [r for r in equity_curve if start_date <= r["date"] <= end_date and r["equity"] > 0]
    if len(sub) < 10:
        return None
    eq0 = float(sub[0]["equity"])
    eq1 = float(sub[-1]["equity"])
    tot_ret = ((eq1 / eq0) - 1.0) * 100.0
    years = max(len(sub) / 252.0, 1.0 / 252.0)
    cagr = (((eq1 / eq0) ** (1.0 / years)) - 1.0) * 100.0
    peak = eq0
    mdd = 0.0
    for r in sub:
        v = float(r["equity"])
        if v >= peak:
            peak = v
        else:
            dd = ((v - peak) / peak) * 100.0
            if dd < mdd:
                mdd = dd
    calmar = (cagr / abs(mdd)) if mdd < -1e-6 else 0.0
    return {
        "total_ret_pct": round(tot_ret, 2),
        "cagr_pct": round(cagr, 2),
        "mdd_pct": round(mdd, 2),
        "calmar_ratio": round(calmar, 2),
    }


def _fmt_pct(val: Optional[float], signed: bool = True) -> str:
    if val is None:
        return "-"
    return f"{val:+.2f}%" if signed else f"{val:.2f}%"


def format_phase5_revenue_markdown(report: Dict[str, Any]) -> str:
    """輸出近 5 年月營收基本面衛星倉同台 PK Markdown 報表。"""
    lines = [
        "## Phase 5（衛星倉）近 5 年月營收基本面選股回測報表",
        f"- **回測區間**：`{report['start_date']}` ～ `{report['end_date']}`（共 `{report['n_trading_days']}` 個交易日，股票池 `{report['universe_size']}` 檔）",
        "- **防前視紀律**：所有月營收嚴格對齊 **次月 11 日（含）之後第一個交易日** 才生效，訊號日收盤確認、**T+1 收盤換股**；已扣 6 折手續費、0.3% 證交稅與 0.1% 滑價。",
        "- **誠實偏差提醒**：若股票池取自現行高流動性成分股，歷史績效將含**存活者偏差**，判讀時須重點對照 2022–2023 非大牛市子期間與 MDD。",
        "",
        "### 表 1｜全期間核心績效總表（同台對照 0050）",
        "| 策略組別 | 總報酬 | CAGR | MDD | Calmar | 最長套牢日 | 平均持股 | 總交易／調倉 | 累計成本 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for res in report["results"]:
        m = res["metrics"]
        t_str = (
            f"{m.get('n_trades', 0)} 筆 / {res.get('rebalance_count', 0)} 次月調"
            if res.get("category") == "revenue_satellite"
            else f"{m.get('n_trades', 0)} 筆"
        )
        lines.append(
            f"| {res['name']} | {_fmt_pct(m.get('total_return_pct'))} | {_fmt_pct(m.get('cagr_pct'))} | "
            f"{_fmt_pct(m.get('mdd_pct'))} | {m.get('calmar_ratio', 0.0):.2f} | "
            f"{m.get('max_underwater_days', 0)} 日 | {_fmt_pct(m.get('avg_exposure_pct'), signed=False)} | "
            f"{t_str} | {_fmt_pct(m.get('cost_pct_of_capital'), signed=False)} |"
        )

    # 表 2：2022–2023 非大牛市子期間獨立驗證
    sub_label = report.get("subperiod_label", "2022–2023 非大牛市子期間")
    lines.extend([
        "",
        f"### 表 2｜{sub_label} 獨立壓力測試（檢驗抗空頭與盤整能力）",
        "| 策略組別 | 子期間總報酬 | 子期間 CAGR | 子期間 MDD | 子期間 Calmar |",
        "| --- | ---: | ---: | ---: | ---: |",
    ])
    for res in report["results"]:
        sp = res.get("subperiod_metrics")
        if sp:
            lines.append(
                f"| {res['name']} | {_fmt_pct(sp['total_ret_pct'])} | {_fmt_pct(sp['cagr_pct'])} | "
                f"{_fmt_pct(sp['mdd_pct'])} | {sp['calmar_ratio']:.2f} |"
            )
        else:
            lines.append(f"| {res['name']} | - | - | - | - |")

    # 附註：最後一次月調示範名單（取 YoY>=20% + 12M新高 + 前5檔）
    showcase = next((r for r in report["results"] if r["key"] == "rev_yoy20_12mh_top5"), None)
    if showcase and showcase.get("last_selected"):
        lines.extend(["", "### 附註｜最後一次月度調倉示範候選名單（YoY≥20% + 創12M新高 + 60MA，前 5 檔）"])
        lines.append("| 代號 | 營收月份 | 月營收 YoY | 創12M新高 | 20日均成交值(百萬) | 收盤價 | 60MA |")
        lines.append("| --- | --- | ---: | :---: | ---: | ---: | ---: |")
        for c in showcase["last_selected"]:
            lines.append(
                f"| {c['code']} | {c['rev_ym']} | {_fmt_pct(c['yoy_pct'])} | "
                f"{'是' if c['is_12m_high'] else '否'} | {c['avg_turnover_m']:,.1f} | "
                f"{c['close']:.2f} | {c['ma']:.2f} |"
            )

    return "\n".join(lines)


def run_phase5_revenue_comparison(
    trading_dates: Sequence[str],
    universe_codes: Sequence[str],
    bars_by_code: Dict[str, Dict[str, Dict[str, float]]],
    raw_revenues_by_code: Dict[str, Sequence[Dict[str, Any]]],
    dividends_by_code: Optional[Dict[str, Dict[str, float]]] = None,
    initial_capital: float = 200000.0,
    fee_discount: float = 0.6,
    slippage_pct: float = 0.1,
    min_avg_turnover_twd: float = DEFAULT_MIN_AVG_TURNOVER_TWD,
    subperiod_window: Tuple[str, str] = ("2022-01-01", "2023-12-31"),
) -> Dict[str, Any]:
    """一鍵執行近 5 年月營收基本面衛星倉 vs 0050 基準線同台 PK。"""
    dates = list(trading_dates)
    if len(dates) < 60:
        raise ValueError("有效交易日不足 60 日，無法執行月營收 60MA 基本面回測。")

    for raw_c in universe_codes:
        _assert_not_forbidden_etf(raw_c)

    indexed_revs = index_monthly_revenues(raw_revenues_by_code)
    price_feats = _precompute_price_features(dates, bars_by_code)

    bars_0050 = _lookup_code_map(bars_by_code, "0050")
    divs_0050 = _lookup_code_map(dividends_by_code, "0050")
    results: List[Dict[str, Any]] = []

    # 基準組 1 & 2：0050 買進持有 & 純 0050 + 120MA（連 2 日收破）
    if bars_0050:
        results.append(
            simulate_buy_and_hold_reinvest(
                trading_dates=dates,
                bars_etf=bars_0050,
                dividends_etf=divs_0050,
                code="0050",
                name="0050 買進持有（含息再投入）",
                key="0050_bh",
                initial_capital=initial_capital,
                fee_discount=fee_discount,
                slippage_pct=slippage_pct,
            )
        )
        res_ma = simulate_0050_120ma_phase4(
            trading_dates=dates,
            bars_0050=bars_0050,
            dividends_0050=divs_0050,
            ma_filter_mode="2day",
            initial_capital=initial_capital,
            fee_discount=fee_discount,
            slippage_pct=slippage_pct,
        )
        res_ma["category"] = "trend_120ma"
        results.append(res_ma)

    # 衛星倉極簡對照組（防過度擬合：僅 3 組核心規格）
    configs = [
        ("rev_yoy20_top5", "衛星A｜月營收 YoY≥20% + 60MA（月調·前5檔）", False, 5),
        ("rev_yoy20_12mh_top5", "衛星B｜月營收 YoY≥20% + 創12M新高 + 60MA（月調·前5檔）", True, 5),
        ("rev_yoy20_12mh_top3", "衛星C｜月營收 YoY≥20% + 創12M新高 + 60MA（月調·前3檔）", True, 3),
    ]
    for cfg_key, cfg_name, req_12m, top_n in configs:
        results.append(
            simulate_revenue_satellite(
                trading_dates=dates,
                universe_codes=universe_codes,
                bars_by_code=bars_by_code,
                indexed_revenues=indexed_revs,
                price_features=price_feats,
                dividends_by_code=dividends_by_code,
                name=cfg_name,
                key=cfg_key,
                min_yoy_pct=DEFAULT_MIN_YOY_PCT,
                require_12m_high=req_12m,
                min_avg_turnover_twd=min_avg_turnover_twd,
                require_above_ma=True,
                top_n=top_n,
                initial_capital=initial_capital,
                fee_discount=fee_discount,
                slippage_pct=slippage_pct,
            )
        )

    sp_start, sp_end = subperiod_window
    for res in results:
        res["subperiod_metrics"] = _calc_subperiod_metrics(res["equity_curve"], sp_start, sp_end)

    report: Dict[str, Any] = {
        "start_date": dates[0],
        "end_date": dates[-1],
        "n_trading_days": len(dates),
        "universe_size": len(universe_codes),
        "subperiod_label": f"{sp_start[:4]}–{sp_end[:4]} 非大牛市子期間",
        "results": results,
    }
    report["markdown"] = format_phase5_revenue_markdown(report)
    return report
