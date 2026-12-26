#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Meridian 子午線 · 2027/4 候選第 ⑤ 項「高價股張數＋金額雙軌制」歷史快照唯讀試算
純 Python 標準庫、$0 免費、完全唯讀（絕不修改線上 scan_top100.py 與 v6.1 規則）。

對照口徑（2026-12-21 分析師核定，動工前必先以歷史快照試算觸發檔數差異）：
1. low_liquidity（低流動性）：
   - 舊口徑（v6.1）：vol_lots < 1,000
   - 新雙軌口徑：(vol_lots < 1,000 且 成交值 < 1.5 億元) 或 vol_lots < 200
2. heavy_sell（法人近 5 日重賣超）：
   - 舊口徑（v6.1）：net5 <= -1,000 且 |net5| >= vol_lots * 0.5
   - 新雙軌口徑：(net5 <= -1,000 或 5 日賣超金額 >= 1 億元) 且 |net5| >= vol_lots * 0.5

用法：
  python research/dual_track_liquidity_audit.py
  python research/dual_track_liquidity_audit.py --max-commits 100 --json
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
TOP100_PATH = ROOT_DIR / "top100.json"
TZ_TW = timezone(timedelta(hours=8))

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

# 2027/4 候選雙軌常數
LOW_LIQ_LOT_FLOOR = 1000
LOW_LIQ_HARD_MIN_LOTS = 200
LOW_LIQ_VALUE_THRESHOLD_TWD = 150_000_000.0   # 1.5 億元
HEAVY_SELL_LOT_THRESHOLD = -1000
HEAVY_SELL_VALUE_THRESHOLD_TWD = 100_000_000.0  # 1 億元
HEAVY_SELL_VOL_RATIO = 0.5


def eval_low_liquidity_old(vol_lots: int) -> bool:
    return int(vol_lots) < LOW_LIQ_LOT_FLOOR


def eval_low_liquidity_new(vol_lots: int, price: float) -> bool:
    lots = int(vol_lots)
    if lots < LOW_LIQ_HARD_MIN_LOTS:
        return True
    turnover_twd = lots * 1000.0 * max(0.0, float(price or 0.0))
    return (lots < LOW_LIQ_LOT_FLOOR) and (turnover_twd < LOW_LIQ_VALUE_THRESHOLD_TWD)


def eval_heavy_sell_old(net5: int, vol_lots: int) -> bool:
    lots = max(1, int(vol_lots))
    n5 = int(net5)
    return (n5 <= HEAVY_SELL_LOT_THRESHOLD) and (abs(n5) >= lots * HEAVY_SELL_VOL_RATIO)


def eval_heavy_sell_new(net5: int, vol_lots: int, price: float) -> bool:
    lots = max(1, int(vol_lots))
    n5 = int(net5)
    if n5 >= 0:
        return False
    sell_amt_twd = abs(n5) * 1000.0 * max(0.0, float(price or 0.0))
    meets_size = (n5 <= HEAVY_SELL_LOT_THRESHOLD) or (sell_amt_twd >= HEAVY_SELL_VALUE_THRESHOLD_TWD)
    return meets_size and (abs(n5) >= lots * HEAVY_SELL_VOL_RATIO)


def extract_snapshot_date(snap: Dict[str, Any]) -> str:
    macro = snap.get("macro") or {}
    d = str(macro.get("latestMarketDate") or "").strip()[:10]
    if len(d) == 10:
        return d
    upd = str(snap.get("updatedAt") or "").strip()[:10]
    return upd if len(upd) == 10 else ""


def audit_snapshot(snap: Dict[str, Any], snap_date: str = "") -> Dict[str, Any]:
    d_str = snap_date or extract_snapshot_date(snap) or "unknown"
    items = snap.get("items") or []
    old_low_cnt = 0
    new_low_cnt = 0
    rescued_low: List[Dict[str, Any]] = []

    old_sell_cnt = 0
    new_sell_cnt = 0
    newly_caught_sell: List[Dict[str, Any]] = []

    for it in items:
        code = str(it.get("code") or "").strip()
        name = str(it.get("name") or "").strip()
        price = float(it.get("price") or 0.0)
        vol_lots = int(it.get("volumeLots") or 0)
        net5 = int(it.get("chipNet5") or 0)
        turnover_yi = round((vol_lots * 1000.0 * price) / 1e8, 2)
        sell_amt_yi = round((abs(net5) * 1000.0 * price) / 1e8, 2) if net5 < 0 else 0.0

        o_low = eval_low_liquidity_old(vol_lots)
        n_low = eval_low_liquidity_new(vol_lots, price)
        if o_low:
            old_low_cnt += 1
        if n_low:
            new_low_cnt += 1
        if o_low and not n_low:
            rescued_low.append(
                {
                    "date": d_str,
                    "code": code,
                    "name": name,
                    "price": round(price, 2),
                    "volumeLots": vol_lots,
                    "turnoverYi": turnover_yi,
                    "score": int(it.get("score") or 0),
                }
            )

        o_sell = eval_heavy_sell_old(net5, vol_lots)
        n_sell = eval_heavy_sell_new(net5, vol_lots, price)
        if o_sell:
            old_sell_cnt += 1
        if n_sell:
            new_sell_cnt += 1
        if (not o_sell) and n_sell:
            newly_caught_sell.append(
                {
                    "date": d_str,
                    "code": code,
                    "name": name,
                    "price": round(price, 2),
                    "volumeLots": vol_lots,
                    "chipNet5": net5,
                    "sellAmtYi": sell_amt_yi,
                    "isBreakout": bool(it.get("isBreakout")),
                }
            )

    return {
        "date": d_str,
        "itemCount": len(items),
        "oldLowLiqCount": old_low_cnt,
        "newLowLiqCount": new_low_cnt,
        "rescuedLowLiq": rescued_low,
        "oldHeavySellCount": old_sell_cnt,
        "newHeavySellCount": new_sell_cnt,
        "newlyCaughtHeavySell": newly_caught_sell,
    }


def audit_snapshots(snapshots: Sequence[Tuple[str, Dict[str, Any]]]) -> Dict[str, Any]:
    daily_rows: List[Dict[str, Any]] = []
    all_rescued: List[Dict[str, Any]] = []
    all_caught: List[Dict[str, Any]] = []
    rescued_freq: Counter = Counter()
    caught_freq: Counter = Counter()
    latest_info_rescued: Dict[str, Dict[str, Any]] = {}
    latest_info_caught: Dict[str, Dict[str, Any]] = {}

    total_stock_days = 0
    total_old_low = 0
    total_new_low = 0
    total_old_sell = 0
    total_new_sell = 0

    for d_str, snap in snapshots:
        row = audit_snapshot(snap, snap_date=d_str)
        daily_rows.append(row)
        total_stock_days += row["itemCount"]
        total_old_low += row["oldLowLiqCount"]
        total_new_low += row["newLowLiqCount"]
        total_old_sell += row["oldHeavySellCount"]
        total_new_sell += row["newHeavySellCount"]

        for r in row["rescuedLowLiq"]:
            all_rescued.append(r)
            k = f"{r['code']} {r['name']}"
            rescued_freq[k] += 1
            latest_info_rescued[k] = r

        for c in row["newlyCaughtHeavySell"]:
            all_caught.append(c)
            k = f"{c['code']} {c['name']}"
            caught_freq[k] += 1
            latest_info_caught[k] = c

    n_days = len(daily_rows)
    top_rescued = [
        {"stock": k, "days": cnt, **latest_info_rescued[k]}
        for k, cnt in rescued_freq.most_common(12)
    ]
    top_caught = [
        {"stock": k, "days": cnt, **latest_info_caught[k]}
        for k, cnt in caught_freq.most_common(12)
    ]

    return {
        "generatedAt": datetime.now(TZ_TW).strftime("%Y-%m-%d %H:%M"),
        "snapshotDays": n_days,
        "firstDate": daily_rows[0]["date"] if daily_rows else "",
        "lastDate": daily_rows[-1]["date"] if daily_rows else "",
        "totalStockDays": total_stock_days,
        "lowLiquidity": {
            "oldTotal": total_old_low,
            "newTotal": total_new_low,
            "rescuedTotal": len(all_rescued),
            "uniqueStocksRescued": len(rescued_freq),
            "avgOldPerDay": round(total_old_low / n_days, 2) if n_days else 0.0,
            "avgNewPerDay": round(total_new_low / n_days, 2) if n_days else 0.0,
            "avgRescuedPerDay": round(len(all_rescued) / n_days, 2) if n_days else 0.0,
            "topStocks": top_rescued,
        },
        "heavySell": {
            "oldTotal": total_old_sell,
            "newTotal": total_new_sell,
            "newlyCaughtTotal": len(all_caught),
            "uniqueStocksCaught": len(caught_freq),
            "avgOldPerDay": round(total_old_sell / n_days, 2) if n_days else 0.0,
            "avgNewPerDay": round(total_new_sell / n_days, 2) if n_days else 0.0,
            "avgCaughtPerDay": round(len(all_caught) / n_days, 2) if n_days else 0.0,
            "topStocks": top_caught,
        },
    }


def load_git_top100_snapshots(
    repo_dir: Path = ROOT_DIR,
    max_commits: int = 120,
) -> List[Tuple[str, Dict[str, Any]]]:
    """唯讀從 Git 歷史與現行 top100.json 載入不重複交易日之快照（每日保留最新一份）。"""
    by_date: Dict[str, Dict[str, Any]] = {}

    # 1. 先讀現行工作目錄 top100.json（優先作為該交易日最新快照）
    cur_file = repo_dir / "top100.json"
    if cur_file.exists():
        try:
            snap = json.loads(cur_file.read_text(encoding="utf-8"))
            d = extract_snapshot_date(snap)
            if d and snap.get("items"):
                by_date[d] = snap
        except Exception:
            pass

    # 2. 唯讀掃描 Git 歷史 top100.json
    try:
        proc = subprocess.run(
            ["git", "log", f"-n{max(1, int(max_commits))}", "--format=%H", "--", "top100.json"],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        hashes = [h.strip() for h in (proc.stdout or "").splitlines() if h.strip()]
    except Exception:
        hashes = []

    for h in hashes:
        try:
            show = subprocess.run(
                ["git", "show", f"{h}:top100.json"],
                cwd=str(repo_dir),
                capture_output=True,
                timeout=15,
            )
            if show.returncode != 0 or not show.stdout:
                continue
            snap = json.loads(show.stdout.decode("utf-8", errors="replace"))
            d = extract_snapshot_date(snap)
            if d and d not in by_date and snap.get("items"):
                by_date[d] = snap
        except Exception:
            continue

    return [(d, by_date[d]) for d in sorted(by_date.keys())]


def format_audit_markdown(report: Dict[str, Any]) -> str:
    ll = report["lowLiquidity"]
    hs = report["heavySell"]
    lines = [
        "# 🔎 Meridian 子午線 · 高價股張數＋金額雙軌制歷史唯讀試算報告",
        "",
        f"- **產出時間**：{report['generatedAt']}",
        f"- **掃描快照**：共 `{report['snapshotDays']}` 個不重複交易日（`{report['firstDate']} ~ {report['lastDate']}`，累計 `{report['totalStockDays']}` 檔次）",
        "- **備註**：100% 唯讀試算，完全不動線上 `v6.1`（`scan_top100.py`）規則；供 2027/4 滿 60 交易日後拍板參考。",
        "",
        "## 1. 新舊口徑觸發檔次總覽",
        "",
        "| 指標 | 舊口徑（現行 v6.1）累計 | 新雙軌口徑累計 | 淨差異（檔次） | 日均舊 → 新 | 涉及不重複個股數 |",
        "| :--- | :---: | :---: | :---: | :---: | :---: |",
        f"| **`low_liquidity`（低流動性）** | {ll['oldTotal']} | {ll['newTotal']} | **平反救回 -{ll['rescuedTotal']}** | {ll['avgOldPerDay']:.2f} → {ll['avgNewPerDay']:.2f} | {ll['uniqueStocksRescued']} 檔 |",
        f"| **`heavy_sell`（法人重賣超）** | {hs['oldTotal']} | {hs['newTotal']} | **補抓攔截 +{hs['newlyCaughtTotal']}** | {hs['avgOldPerDay']:.2f} → {hs['avgNewPerDay']:.2f} | {hs['uniqueStocksCaught']} 檔 |",
        "",
        "## 2. `low_liquidity` 被新雙軌口徑「平反救回」高價股明細（前 12 名）",
        "",
    ]
    if ll["topStocks"]:
        lines.append("| 股票 | 平反天數 | 最近快照日 | 收盤價 | 成交量（張） | 成交值（億） |")
        lines.append("| :--- | :---: | :---: | :---: | :---: | :---: |")
        for s in ll["topStocks"]:
            lines.append(
                f"| {s['stock']} | {s['days']} | {s['date']} | {s['price']:,.1f} | {s['volumeLots']:,} | {s['turnoverYi']:.2f} |"
            )
    else:
        lines.append("（歷史快照中無任何被新口徑平反的高價股）")

    lines.extend([
        "",
        "## 3. `heavy_sell` 被新雙軌口徑「補抓攔截」大額賣超明細（前 12 名）",
        "",
    ])
    if hs["topStocks"]:
        lines.append("| 股票 | 補抓天數 | 最近快照日 | 收盤價 | 當日量（張） | 近5日法人（張） | 5日賣超金額（億） |")
        lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: |")
        for s in hs["topStocks"]:
            lines.append(
                f"| {s['stock']} | {s['days']} | {s['date']} | {s['price']:,.1f} | {s['volumeLots']:,} | {s['chipNet5']:,} | {s['sellAmtYi']:.2f} |"
            )
    else:
        lines.append("（歷史快照中無任何被新口徑額外補抓的高價股重賣超）")

    lines.append("")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="高價股張數＋金額雙軌制歷史快照唯讀試算")
    parser.add_argument("--max-commits", type=int, default=120, help="最多往回掃描幾個 Git commit（預設 120）")
    parser.add_argument("--json", action="store_true", help="輸出 JSON 格式")
    args = parser.parse_args(argv)

    snaps = load_git_top100_snapshots(ROOT_DIR, max_commits=args.max_commits)
    if not snaps:
        print("找不到任何有效的 top100.json 快照", file=sys.stderr)
        return 1

    report = audit_snapshots(snaps)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_audit_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
