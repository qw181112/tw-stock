#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Meridian 子午線 · 2027/4（滿 60 交易日）事前驗收憲法一鍵裁判腳本
純 Python 標準庫、$0 免費、完全唯讀 pick_history.json，不動任何線上 v6.1 規則。

憲法口徑（PROJECT_MEMORY.md 第 23 點，2026-12-26 紅隊與分析師核定）：
1. 強制採用「同標的 5 交易日去重獨立事件」口徑（不虛膨連續入選樣本數）。
2. 樣本數硬門檻：單一策略已到期之去重獨立事件須 >= 40 筆；未滿 40 筆自動延長影子追蹤。
3. 真實淨超額與統計顯著門檻：
   - 保守 T+1 收盤進場，持有 H 個交易日（T+1+H 收盤出場，含除權息還原）
   - 扣除元大 6 折手續費（雙邊各 0.1425% × 0.6）、賣出證交稅（個股 0.3% / ETF 0.1%）
     與單邊 0.3% 零股滑價（雙邊 0.6%；可選測 0.5% 壓力滑價）
   - 對同期 0050 平均淨超額報酬須 > 0%，且 Bootstrap 90% 信賴區間下緣須 > 0%。

用法：
  python research/constitution_validator.py
  python research/constitution_validator.py --version v6.1 --horizon 5
  python research/constitution_validator.py --slippage 0.005 --json
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import pick_tracker as pt  # noqa: E402

TZ_TW = timezone(timedelta(hours=8))

# Windows 終端機繁中輸出防呆
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

# 2027/4 事前驗收憲法常數
CONSTITUTION_MIN_EVENTS = 40
CONSTITUTION_DEDUP_WINDOW = 5
DEFAULT_SLIPPAGE_ONE_WAY = 0.003   # 0.3% 單邊零股滑價基準
DEFAULT_FEE_RATE = 0.001425        # 券商牌價手續費 0.1425%
DEFAULT_FEE_DISCOUNT = 0.6         # 元大電子下單 6 折
STOCK_TAX_RATE = 0.003             # 個股賣出證交稅 0.3%
ETF_TAX_RATE = 0.001               # ETF 賣出證交稅 0.1%
DEFAULT_BOOTSTRAP_SAMPLES = 2000
DEFAULT_BOOTSTRAP_SEED = 42
DEFAULT_CI_LEVEL = 0.90
V61_START_DATE = "2026-12-14"


@dataclass(frozen=True)
class IndependentEvent:
    bucket: str
    pick_date: str
    entry_date: str
    exit_date: str
    code: str
    name: str
    is_etf: bool
    entry_price: float
    exit_price_raw: float
    exdiv_gap: float
    gross_ret_pct: float
    net_ret_pct: float
    bench_0050_ret_pct: float
    net_excess_pct: float


@dataclass(frozen=True)
class BucketVerdict:
    bucket_key: str
    bucket_label: str
    version_mode: str
    horizon_days: int
    slippage_one_way: float
    dedup_window_days: int
    min_events_required: int
    raw_signals: int
    dedup_skipped: int
    pending_events: int
    missing_price_events: int
    matured_events: int
    win_rate_pct: Optional[float]
    beat_0050_rate_pct: Optional[float]
    avg_gross_ret_pct: Optional[float]
    avg_net_ret_pct: Optional[float]
    avg_bench_ret_pct: Optional[float]
    avg_net_excess_pct: Optional[float]
    ci_low_pct: Optional[float]
    ci_high_pct: Optional[float]
    status: str        # "PENDING" | "PASS" | "FAIL"
    status_label: str


def calc_net_return_pct(
    entry_price: float,
    exit_price_raw: float,
    *,
    exdiv_gap: float = 0.0,
    is_etf: bool = False,
    slippage_one_way: float = DEFAULT_SLIPPAGE_ONE_WAY,
    fee_rate: float = DEFAULT_FEE_RATE,
    fee_discount: float = DEFAULT_FEE_DISCOUNT,
) -> Tuple[float, float]:
    """計算單筆交易之毛報酬 (%) 與扣除費稅滑價後之淨報酬 (%)。

    除權息現金缺口（exdiv_gap）視同現金股利入帳，不重複扣減賣出滑價與證交稅。
    """
    if entry_price <= 0 or exit_price_raw <= 0:
        raise ValueError("進出場價格必須大於 0")
    gap = max(0.0, float(exdiv_gap or 0.0))
    gross_ret = ((exit_price_raw + gap) / entry_price - 1.0) * 100.0

    eff_fee = fee_rate * fee_discount
    tax_rate = ETF_TAX_RATE if is_etf else STOCK_TAX_RATE
    buy_cost = entry_price * (1.0 + slippage_one_way) * (1.0 + eff_fee)
    sell_net = exit_price_raw * (1.0 - slippage_one_way) * (1.0 - eff_fee - tax_rate) + gap
    net_ret = (sell_net / buy_cost - 1.0) * 100.0
    return round(gross_ret, 4), round(net_ret, 4)


def bootstrap_mean_ci(
    values: Sequence[float],
    *,
    n_boot: int = DEFAULT_BOOTSTRAP_SAMPLES,
    ci_level: float = DEFAULT_CI_LEVEL,
    seed: int = DEFAULT_BOOTSTRAP_SEED,
) -> Tuple[Optional[float], Optional[float]]:
    """以固定隨機種子執行非參數 Bootstrap，回傳平均值之信賴區間 [下緣, 上緣]。"""
    n = len(values)
    if n == 0:
        return None, None
    if n == 1:
        v = round(float(values[0]), 4)
        return v, v

    rng = random.Random(seed)
    vals = [float(v) for v in values]
    means: List[float] = []
    inv_n = 1.0 / n
    for _ in range(max(100, int(n_boot))):
        total = 0.0
        for _j in range(n):
            total += vals[rng.randrange(n)]
        means.append(total * inv_n)
    means.sort()

    alpha = max(0.001, min(0.5, (1.0 - ci_level) / 2.0))
    m_len = len(means)
    lo_idx = max(0, min(m_len - 1, int(alpha * (m_len - 1))))
    hi_idx = max(0, min(m_len - 1, int((1.0 - alpha) * (m_len - 1))))
    return round(means[lo_idx], 4), round(means[hi_idx], 4)


def _snapshot_matches_version(d_str: str, snap: Dict[str, Any], version_mode: str) -> bool:
    if version_mode == "all":
        return True
    if version_mode == "v6.1":
        ver = str(snap.get("strategyVersion") or "").strip().lower()
        return ver == "v6.1" or d_str >= V61_START_DATE
    raise ValueError(f"不支援的 version_mode：{version_mode}")


def _pick_has_core_warning(pick: Dict[str, Any]) -> bool:
    if "coreWarning" in pick:
        return bool(pick.get("coreWarning"))
    warns = pick.get("warnings") or []
    if warns:
        return any(str(w) != "前波壓力" for w in warns)
    return bool(pick.get("hasWarning"))


def _bucket_extractors() -> List[Tuple[str, str, Callable[[Dict[str, Any]], List[Dict[str, Any]]]]]:
    """定義憲法驗收之 5 組標準策略口徑。"""
    def _a_clean(snap: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [p for p in (snap.get("strategyA") or []) if not bool(p.get("hasWarning"))]

    def _b_all(snap: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [p for p in (snap.get("strategyB") or []) if not _pick_has_core_warning(p)]

    def _b_main(snap: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [
            p for p in (snap.get("strategyB") or [])
            if not _pick_has_core_warning(p) and str(p.get("breakoutTier") or "MAIN").upper() == "MAIN"
        ]

    def _b_cand(snap: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [
            p for p in (snap.get("strategyB") or [])
            if not _pick_has_core_warning(p) and str(p.get("breakoutTier") or "").upper() == "CANDIDATE"
        ]

    def _ab_clean(snap: Dict[str, Any]) -> List[Dict[str, Any]]:
        seen = set()
        merged: List[Dict[str, Any]] = []
        for p in _a_clean(snap) + _b_all(snap):
            c = str(p.get("code") or "").strip().upper()
            if c and c not in seen:
                seen.add(c)
                merged.append(p)
        return merged

    return [
        ("A_clean", "策略 A｜穩健低接（無警示）", _a_clean),
        ("B_all", "策略 B｜強勢突破（無核心警示）", _b_all),
        ("B_main", "策略 B｜正統突破（MAIN）", _b_main),
        ("B_cand", "策略 B｜轉強候補（CANDIDATE）", _b_cand),
        ("AB_clean", "策略 A＋B 合併（無警示）", _ab_clean),
    ]


def evaluate_bucket(
    history: Dict[str, Any],
    *,
    bucket_key: str,
    bucket_label: str,
    extractor: Callable[[Dict[str, Any]], List[Dict[str, Any]]],
    version_mode: str = "v6.1",
    horizon_days: int = 5,
    dedup_window_days: int = CONSTITUTION_DEDUP_WINDOW,
    min_events_required: int = CONSTITUTION_MIN_EVENTS,
    slippage_one_way: float = DEFAULT_SLIPPAGE_ONE_WAY,
    n_boot: int = DEFAULT_BOOTSTRAP_SAMPLES,
    ci_level: float = DEFAULT_CI_LEVEL,
    seed: int = DEFAULT_BOOTSTRAP_SEED,
    observed_trading_days: Optional[int] = None,
    min_trading_days_required: int = 0,
    lookup_cache: Optional[Tuple[List[str], Dict[str, int], Dict[str, Dict[str, float]], Dict[str, Dict[str, float]]]] = None,
) -> Tuple[BucketVerdict, List[IndependentEvent]]:
    """對單一策略分組執行同標的 5 日去重、T+1 扣費稅滑價淨超額與 Bootstrap 90% CI 憲法判定。"""
    if lookup_cache is not None:
        all_dates, date_to_idx, prices_by_code, exdiv_by_code = lookup_cache
    else:
        all_dates, prices_by_code = pt.build_price_lookup(history)
        date_to_idx = {d: idx for idx, d in enumerate(all_dates)}
        _, exdiv_by_code = pt.build_ohlc_and_exdiv_lookup(history)

    days_map = history.get("days") or {}
    bench_closes = prices_by_code.get("0050") or {}
    bench_exdiv = exdiv_by_code.get("0050") or {}

    last_event_idx_by_code: Dict[str, int] = {}
    raw_signals = 0
    dedup_skipped = 0
    pending_events = 0
    missing_price_events = 0
    events: List[IndependentEvent] = []

    for d_str in all_dates:
        snap = days_map.get(d_str)
        if not isinstance(snap, dict) or not _snapshot_matches_version(d_str, snap, version_mode):
            continue
        i0 = date_to_idx[d_str]
        picks = extractor(snap)
        for pick in picks:
            code = str(pick.get("code") or "").strip().upper()
            if not code:
                continue
            raw_signals += 1

            # 同標的 5 交易日去重：距上次獨立事件不足 dedup_window_days 個交易日視為同一波段
            prev_idx = last_event_idx_by_code.get(code)
            if prev_idx is not None and (i0 - prev_idx) < dedup_window_days:
                dedup_skipped += 1
                continue
            last_event_idx_by_code[code] = i0

            i_entry = i0 + 1
            i_exit = i_entry + horizon_days
            if i_exit >= len(all_dates):
                pending_events += 1
                continue

            d_entry = all_dates[i_entry]
            d_exit = all_dates[i_exit]

            code_closes = prices_by_code.get(code) or {}
            px_entry = code_closes.get(d_entry)
            px_exit_raw = code_closes.get(d_exit)
            b_entry = bench_closes.get(d_entry)
            b_exit_raw = bench_closes.get(d_exit)

            if not (px_entry and px_exit_raw and b_entry and b_exit_raw):
                missing_price_events += 1
                continue
            if px_entry <= 0 or px_exit_raw <= 0 or b_entry <= 0 or b_exit_raw <= 0:
                missing_price_events += 1
                continue

            exdiv_gap = pt._cum_exdiv_gap(exdiv_by_code.get(code) or {}, d_entry, d_exit)
            b_gap = pt._cum_exdiv_gap(bench_exdiv, d_entry, d_exit)

            is_etf = bool(pick.get("isEtf")) or code.startswith("00")
            gross_ret, net_ret = calc_net_return_pct(
                px_entry,
                px_exit_raw,
                exdiv_gap=exdiv_gap,
                is_etf=is_etf,
                slippage_one_way=slippage_one_way,
            )
            bench_ret = round(((b_exit_raw + b_gap) / b_entry - 1.0) * 100.0, 4)
            net_excess = round(net_ret - bench_ret, 4)

            events.append(
                IndependentEvent(
                    bucket=bucket_key,
                    pick_date=d_str,
                    entry_date=d_entry,
                    exit_date=d_exit,
                    code=code,
                    name=str(pick.get("name") or ""),
                    is_etf=is_etf,
                    entry_price=round(float(px_entry), 2),
                    exit_price_raw=round(float(px_exit_raw), 2),
                    exdiv_gap=exdiv_gap,
                    gross_ret_pct=gross_ret,
                    net_ret_pct=net_ret,
                    bench_0050_ret_pct=bench_ret,
                    net_excess_pct=net_excess,
                )
            )

    matured = len(events)
    if matured > 0:
        win_rate = round(sum(1 for e in events if e.net_ret_pct > 0) / matured * 100.0, 1)
        beat_rate = round(sum(1 for e in events if e.net_excess_pct > 0) / matured * 100.0, 1)
        avg_gross = round(sum(e.gross_ret_pct for e in events) / matured, 2)
        avg_net = round(sum(e.net_ret_pct for e in events) / matured, 2)
        avg_bench = round(sum(e.bench_0050_ret_pct for e in events) / matured, 2)
        excess_list = [e.net_excess_pct for e in events]
        avg_excess = round(sum(excess_list) / matured, 2)
        ci_lo, ci_hi = bootstrap_mean_ci(excess_list, n_boot=n_boot, ci_level=ci_level, seed=seed)
        ci_lo_r = round(ci_lo, 2) if ci_lo is not None else None
        ci_hi_r = round(ci_hi, 2) if ci_hi is not None else None
    else:
        win_rate = beat_rate = avg_gross = avg_net = avg_bench = avg_excess = None
        ci_lo_r = ci_hi_r = None

    # 2027/4 事前驗收憲法判決（強制雙重門檻：觀察交易日滿額 ＋ 去重獨立事件 >= 40 筆）
    if (
        observed_trading_days is not None
        and min_trading_days_required > 0
        and observed_trading_days < min_trading_days_required
    ):
        status = "PENDING"
        status_label = f"⏳ 觀察期未滿（{observed_trading_days}/{min_trading_days_required} 交易日，續鎖影子追蹤）"
    elif matured < min_events_required:
        status = "PENDING"
        status_label = f"⏳ 樣本不足（{matured}/{min_events_required}，續鎖影子追蹤）"
    elif avg_excess is not None and ci_lo_r is not None and avg_excess > 0.0 and ci_lo_r > 0.0:
        status = "PASS"
        status_label = "✅ 通過憲法門檻"
    else:
        status = "FAIL"
        status_label = "❌ 未達門檻（禁止上線）"

    verdict = BucketVerdict(
        bucket_key=bucket_key,
        bucket_label=bucket_label,
        version_mode=version_mode,
        horizon_days=horizon_days,
        slippage_one_way=slippage_one_way,
        dedup_window_days=dedup_window_days,
        min_events_required=min_events_required,
        raw_signals=raw_signals,
        dedup_skipped=dedup_skipped,
        pending_events=pending_events,
        missing_price_events=missing_price_events,
        matured_events=matured,
        win_rate_pct=win_rate,
        beat_0050_rate_pct=beat_rate,
        avg_gross_ret_pct=avg_gross,
        avg_net_ret_pct=avg_net,
        avg_bench_ret_pct=avg_bench,
        avg_net_excess_pct=avg_excess,
        ci_low_pct=ci_lo_r,
        ci_high_pct=ci_hi_r,
        status=status,
        status_label=status_label,
    )
    return verdict, events


def run_constitution_validation(
    history: Dict[str, Any],
    *,
    version_modes: Sequence[str] = ("v6.1", "all"),
    horizons: Sequence[int] = (5, 10),
    slippage_one_way: float = DEFAULT_SLIPPAGE_ONE_WAY,
    dedup_window_days: int = CONSTITUTION_DEDUP_WINDOW,
    min_events_required: int = CONSTITUTION_MIN_EVENTS,
    n_boot: int = DEFAULT_BOOTSTRAP_SAMPLES,
    ci_level: float = DEFAULT_CI_LEVEL,
    seed: int = DEFAULT_BOOTSTRAP_SEED,
) -> Dict[str, Any]:
    """一次執行指定版本口徑與持有天數之完整憲法驗收，回傳結構化報告字典。"""
    all_dates, prices_by_code = pt.build_price_lookup(history)
    date_to_idx = {d: idx for idx, d in enumerate(all_dates)}
    _, exdiv_by_code = pt.build_ohlc_and_exdiv_lookup(history)
    lookup_cache = (all_dates, date_to_idx, prices_by_code, exdiv_by_code)

    days_map = history.get("days") or {}
    snapshot_dates = sorted(d for d, snap in days_map.items() if isinstance(snap, dict))
    v61_dates = [d for d in snapshot_dates if _snapshot_matches_version(d, days_map[d], "v6.1")]

    sections: List[Dict[str, Any]] = []
    extractors = _bucket_extractors()
    for v_mode in version_modes:
        for h_days in horizons:
            verdicts: List[Dict[str, Any]] = []
            for b_key, b_label, fn in extractors:
                v_obj, _ = evaluate_bucket(
                    history,
                    bucket_key=b_key,
                    bucket_label=b_label,
                    extractor=fn,
                    version_mode=v_mode,
                    horizon_days=h_days,
                    dedup_window_days=dedup_window_days,
                    min_events_required=min_events_required,
                    slippage_one_way=slippage_one_way,
                    n_boot=n_boot,
                    ci_level=ci_level,
                    seed=seed,
                    observed_trading_days=len(v61_dates) if v_mode == "v6.1" else None,
                    min_trading_days_required=60 if v_mode == "v6.1" else 0,
                    lookup_cache=lookup_cache,
                )
                verdicts.append(asdict(v_obj))
            sections.append(
                {
                    "versionMode": v_mode,
                    "horizonDays": h_days,
                    "verdicts": verdicts,
                }
            )

    return {
        "generatedAt": datetime.now(TZ_TW).strftime("%Y-%m-%d %H:%M"),
        "historyUpdatedAt": history.get("updatedAt") or "",
        "totalTradingDays": len(snapshot_dates),
        "firstDate": snapshot_dates[0] if snapshot_dates else "",
        "lastDate": snapshot_dates[-1] if snapshot_dates else "",
        "v61TradingDays": len(v61_dates),
        "v61TargetDays": 60,
        "params": {
            "dedupWindowDays": dedup_window_days,
            "minEventsRequired": min_events_required,
            "slippageOneWayPct": round(slippage_one_way * 100.0, 2),
            "feeDiscount": DEFAULT_FEE_DISCOUNT,
            "bootstrapSamples": n_boot,
            "ciLevelPct": round(ci_level * 100.0, 1),
            "seed": seed,
        },
        "sections": sections,
    }


def _fmt_pct(val: Optional[float]) -> str:
    if val is None:
        return "—"
    return f"{val:+.2f}%"


def format_constitution_markdown(report: Dict[str, Any]) -> str:
    p = report["params"]
    lines = [
        "# ⚖️ Meridian 子午線 · 2027/4 事前驗收憲法進度裁判表",
        "",
        f"- **產出時間**：{report['generatedAt']}（歷史資料更新：{report['historyUpdatedAt'] or '未知'}）",
        f"- **資料覆蓋**：全歷史 `{report['totalTradingDays']}` 交易日（`{report['firstDate']} ~ {report['lastDate']}`）｜`v6.1 新制` 已累積 **`{report['v61TradingDays']} / {report['v61TargetDays']}`** 交易日",
        f"- **憲法硬門檻**：同標的 `{p['dedupWindowDays']}` 交易日去重獨立事件 **`>= {p['minEventsRequired']} 筆`** ＋ 保守 `T+1` 進場（元大 6 折手續費＋證交稅＋單邊 `{p['slippageOneWayPct']:.1f}%` 零股滑價）對同期 `0050` 平均淨超額 **`> 0%`** 且 **Bootstrap `{p['ciLevelPct']:.0f}%` CI 下緣 `> 0%`**（`n_boot={p['bootstrapSamples']}`, `seed={p['seed']}`）",
        "",
    ]

    for sec in report["sections"]:
        v_title = "v6.1 新制（2026-12-14 起・正式驗收主口徑）" if sec["versionMode"] == "v6.1" else "全歷史（2026-11-27 起・僅供輔助對照）"
        lines.append(f"## {v_title}｜持有 {sec['horizonDays']} 交易日（T+1 → T+{sec['horizonDays'] + 1}）")
        lines.append("")
        lines.append("| 策略分組 | 原始訊號 | 去重略過 | 待到期 | 已到期獨立事件 | 扣費淨報酬 | 同期 0050 | 平均淨超額 | Bootstrap 90% CI | 憲法判決 |")
        lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |")
        for v in sec["verdicts"]:
            ci_str = (
                f"[{v['ci_low_pct']:+.2f}%, {v['ci_high_pct']:+.2f}%]"
                if v["ci_low_pct"] is not None and v["ci_high_pct"] is not None
                else "—"
            )
            lines.append(
                f"| {v['bucket_label']} | {v['raw_signals']} | {v['dedup_skipped']} | {v['pending_events']} | "
                f"**{v['matured_events']} / {v['min_events_required']}** | {_fmt_pct(v['avg_net_ret_pct'])} | "
                f"{_fmt_pct(v['avg_bench_ret_pct'])} | **{_fmt_pct(v['avg_net_excess_pct'])}** | {ci_str} | {v['status_label']} |"
            )
        lines.append("")

    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Meridian 2027/4 事前驗收憲法一鍵裁判腳本")
    parser.add_argument("--history", default=pt.HISTORY_PATH, help="pick_history.json 路徑")
    parser.add_argument("--version", choices=("v6.1", "all", "both"), default="both", help="檢視版本口徑")
    parser.add_argument("--horizon", choices=("5", "10", "both"), default="both", help="持有天數（T+1 進場後）")
    parser.add_argument("--slippage", type=float, default=DEFAULT_SLIPPAGE_ONE_WAY, help="單邊零股滑價（預設 0.003 = 0.3%%）")
    parser.add_argument("--dedup-days", type=int, default=CONSTITUTION_DEDUP_WINDOW, help="同標的去重交易日數（預設 5）")
    parser.add_argument("--min-events", type=int, default=CONSTITUTION_MIN_EVENTS, help="獨立事件硬門檻（預設 40）")
    parser.add_argument("--bootstrap", type=int, default=DEFAULT_BOOTSTRAP_SAMPLES, help="Bootstrap 重抽次數（預設 2000）")
    parser.add_argument("--seed", type=int, default=DEFAULT_BOOTSTRAP_SEED, help="Bootstrap 隨機種子（預設 42）")
    parser.add_argument("--json", action="store_true", help="輸出 JSON 格式")
    args = parser.parse_args(argv)

    if not os.path.exists(args.history):
        print(f"找不到選股歷史檔：{args.history}", file=sys.stderr)
        return 1

    with open(args.history, "r", encoding="utf-8") as f:
        history = json.load(f)

    v_modes = ("v6.1", "all") if args.version == "both" else (args.version,)
    horizons = (5, 10) if args.horizon == "both" else (int(args.horizon),)
    report = run_constitution_validation(
        history,
        version_modes=v_modes,
        horizons=horizons,
        slippage_one_way=args.slippage,
        dedup_window_days=args.dedup_days,
        min_events_required=args.min_events,
        n_boot=args.bootstrap,
        seed=args.seed,
    )

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_constitution_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
