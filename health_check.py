#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Meridian 子午線 · 0 AI 額度一鍵全系統健康檢查器（純 Python 標準庫）

用途：
  不消耗任何 AI 額度、不需連網，1 秒內檢查：
  1. 線上核心資料（top100.json / global_brief.json / pick_summary.json 與 v6.1 鎖定狀態）
  2. 20 萬實盤帳本結構完好度（唯讀脫敏，僅檢查格式與日期）
  3. 本機盤中哨兵與憑證檔就位狀態（絕不輸出任何金鑰內容）
  4. 本機 Ollama 新聞情緒庫累積筆數
  5. 隔離區 AI 雷達與 YouTube 自動化短片管線最新狀態

用法：
  python health_check.py
  python health_check.py --json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

TZ_TW = timezone(timedelta(hours=8))
ROOT_DIR = Path(__file__).resolve().parent
CLOUD_BASE_URL = "https://qw181112.github.io/tw-stock"
REMOTE_CACHE_TTL_SEC = 300.0
_REMOTE_JSON_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass


@dataclass
class CheckItem:
    category: str
    name: str
    status: str  # "OK" | "WARN" | "FAIL" | "SKIP"
    detail: str


def _parse_iso_date(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    m = re.search(r"(\d{4}-\d{2}-\d{2})", str(raw))
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y-%m-%d").replace(tzinfo=TZ_TW)
    except ValueError:
        return None


def _days_old(raw_date: Optional[str], now: datetime) -> Optional[int]:
    dt = _parse_iso_date(raw_date)
    if dt is None:
        return None
    return (now.date() - dt.date()).days


def _read_json_safe(path: Path) -> Optional[Dict[str, Any]]:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _fetch_remote_json(filename: str, timeout: float = 5.0) -> Optional[Dict[str, Any]]:
    now_mono = time.monotonic()
    cached = _REMOTE_JSON_CACHE.get(filename)
    if cached and (now_mono - cached[0]) < REMOTE_CACHE_TTL_SEC:
        return cached[1]
    url = f"{CLOUD_BASE_URL}/{filename}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Meridian-HealthCheck/6.6",
            "Accept": "application/json",
            "Cache-Control": "no-cache",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) != 200:
                return None
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            if isinstance(data, dict):
                _REMOTE_JSON_CACHE[filename] = (now_mono, data)
                return data
    except Exception:
        return None
    return None


def _load_core_json(
    root: Path,
    filename: str,
    use_remote: bool = False,
    remote_fetcher: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """優先讀取雲端 GitHub Pages 最新核心 JSON，離線或失敗時自動退回本機檔案。"""
    if use_remote:
        fetcher = remote_fetcher or _fetch_remote_json
        remote_data = fetcher(filename)
        if isinstance(remote_data, dict):
            return remote_data, "雲端"
    local_data = _read_json_safe(root / filename)
    return local_data, "本機"


def _read_first_date_in_md(path: Path) -> Optional[str]:
    if not path.exists():
        return None
    try:
        head = path.read_text(encoding="utf-8", errors="replace")[:600]
        m = re.search(r"(\d{4}-\d{2}-\d{2})", head)
        return m.group(1) if m else None
    except Exception:
        return None


def check_core_data(
    root: Path,
    now: datetime,
    use_remote: bool = False,
    remote_fetcher: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
) -> List[CheckItem]:
    items: List[CheckItem] = []

    top100, top100_src = _load_core_json(root, "top100.json", use_remote=use_remote, remote_fetcher=remote_fetcher)
    if top100 is None:
        items.append(CheckItem("線上核心", "top100.json", "FAIL", "檔案缺失或 JSON 毀損"))
    else:
        updated = str(top100.get("updatedAt") or "")
        ver = str(top100.get("strategyVersion") or "unknown")
        age = _days_old(updated, now)
        # 考量週末與連假，<= 4 天視為正常
        status = "OK" if (age is not None and age <= 4 and ver == "v6.1") else "WARN"
        items.append(
            CheckItem(
                "線上核心",
                "top100.json",
                status,
                f"更新：{updated or '未知'}（{top100_src}）｜策略版號：{ver}",
            )
        )

    brief, brief_src = _load_core_json(root, "global_brief.json", use_remote=use_remote, remote_fetcher=remote_fetcher)
    if brief is None:
        items.append(CheckItem("線上核心", "global_brief.json", "FAIL", "檔案缺失或 JSON 毀損"))
    else:
        updated = str(brief.get("updatedAt") or brief.get("date") or "")
        age = _days_old(updated, now)
        status = "OK" if (age is not None and age <= 4) else "WARN"
        items.append(CheckItem("線上核心", "global_brief.json", status, f"更新：{updated or '未知'}（{brief_src}）"))

    pick, pick_src = _load_core_json(root, "pick_summary.json", use_remote=use_remote, remote_fetcher=remote_fetcher)
    if pick is None:
        items.append(CheckItem("線上核心", "pick_summary.json", "FAIL", "檔案缺失或 JSON 毀損"))
    else:
        v61 = (pick.get("scopes") or {}).get("v61") or {}
        days_cnt = v61.get("daysCount", 0)
        latest_mkt = str(pick.get("latestMarketDate") or "").strip()[:10]
        top100_mkt = str(((top100 or {}).get("macro") or {}).get("latestMarketDate") or "").strip()[:10]
        pick_age = _days_old(latest_mkt, now) if latest_mkt else None
        is_behind_top100 = bool(top100_mkt and latest_mkt and latest_mkt < top100_mkt)
        if not latest_mkt or (pick_age is not None and pick_age > 4) or is_behind_top100:
            lag_note = f"（落後 top100 {top100_mkt}）" if is_behind_top100 else "（資料過期或缺少交易日）"
            pick_status = "WARN"
            pick_detail = f"最新交易日：{latest_mkt or '未知'}{lag_note}（{pick_src}）｜v6.1 累積 {days_cnt}/60 交易日"
        else:
            pick_status = "OK"
            pick_detail = f"最新交易日：{latest_mkt}（{pick_src}）｜v6.1 累積 {days_cnt}/60 交易日"
        items.append(CheckItem("線上核心", "pick_summary.json", pick_status, pick_detail))

    return items


def check_local_trading(root: Path, now: datetime) -> List[CheckItem]:
    items: List[CheckItem] = []

    journal_path = root / "trade_journal.json"
    if not journal_path.exists():
        items.append(CheckItem("本機風控", "trade_journal.json", "SKIP", "本機未建立實盤帳本"))
    else:
        j = _read_json_safe(journal_path)
        if j is None:
            items.append(CheckItem("本機風控", "trade_journal.json", "FAIL", "JSON 解析失敗，請從備份還原"))
        else:
            pos_cnt = len(j.get("positions") or {})
            trades = j.get("trades") or []
            last_time = trades[-1].get("time") if trades and isinstance(trades[-1], dict) else "無紀錄"
            items.append(
                CheckItem(
                    "本機風控",
                    "trade_journal.json",
                    "OK",
                    f"格式正常｜持股 {pos_cnt} 檔｜最近交易：{last_time}",
                )
            )

    # 憑證存在檢查（絕不讀取或印出金鑰內容）
    for key_file, label in (
        (".fugle_key", "富果報價金鑰"),
        (".cf_proxy_token", "Cloudflare 代理密碼"),
    ):
        p = root / key_file
        if p.exists() and p.stat().st_size > 0:
            items.append(CheckItem("本機風控", label, "OK", f"{key_file} 已就位（未顯示內容）"))
        else:
            items.append(CheckItem("本機風控", label, "WARN", f"{key_file} 缺失或為空"))

    sentinel_state = root / "sentinel_state.json"
    if sentinel_state.exists():
        st = _read_json_safe(sentinel_state)
        status = "OK" if st is not None else "FAIL"
        items.append(
            CheckItem(
                "本機風控",
                "盤中哨兵狀態檔",
                status,
                "sentinel_state.json 正常" if st is not None else "sentinel_state.json 毀損",
            )
        )
    else:
        items.append(CheckItem("本機風控", "盤中哨兵狀態檔", "SKIP", "尚未產生 sentinel_state.json"))

    return items


def check_ollama_news_lab(root: Path, now: datetime) -> List[CheckItem]:
    jsonl_path = root / "local_lab" / "news_tags.jsonl"
    if not jsonl_path.exists():
        return [CheckItem("離線研究", "Ollama 新聞標籤庫", "SKIP", "尚未建立 local_lab/news_tags.jsonl")]
    try:
        lines = [ln for ln in jsonl_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        count = len(lines)
        last_date = "未知"
        if lines:
            last_rec = json.loads(lines[-1])
            last_date = str(last_rec.get("date") or last_rec.get("tagged_at") or "未知")[:10]
        age = _days_old(last_date, now)
        status = "OK" if (count > 0 and (age is None or age <= 5)) else "WARN"
        return [
            CheckItem(
                "離線研究",
                "Ollama 新聞標籤庫",
                status,
                f"已累積 {count} 則｜最新日期：{last_date}",
            )
        ]
    except Exception as exc:
        return [CheckItem("離線研究", "Ollama 新聞標籤庫", "FAIL", f"讀取異常：{exc}")]


def check_desktop_dev_pipelines(root: Path, now: datetime) -> List[CheckItem]:
    items: List[CheckItem] = []

    radar_md = root / "desktop_dev" / "ai_radar" / "latest_ai_radar.md"
    radar_date = _read_first_date_in_md(radar_md)
    if radar_date:
        age = _days_old(radar_date, now)
        status = "OK" if (age is not None and age <= 2) else "WARN"
        items.append(CheckItem("隔離區媒體", "AI 科技情報官日報", status, f"最新日報日期：{radar_date}"))
    else:
        items.append(CheckItem("隔離區媒體", "AI 科技情報官日報", "WARN", "找不到最新日報或無日期"))

    review_md = root / "desktop_dev" / "ai_shorts_mvp" / "output" / "TODAY_REVIEW.md"
    review_date = _read_first_date_in_md(review_md)
    if review_date:
        age = _days_old(review_date, now)
        status = "OK" if (age is not None and age <= 2) else "WARN"
        items.append(CheckItem("隔離區媒體", "短片把關清單 TODAY_REVIEW", status, f"最新日期：{review_date}"))
    else:
        items.append(CheckItem("隔離區媒體", "短片把關清單 TODAY_REVIEW", "SKIP", "尚未產出 TODAY_REVIEW.md"))

    pk_md = root / "desktop_dev" / "ai_shorts_mvp" / "output" / "latest_youtube_pk_report.md"
    pk_date = _read_first_date_in_md(pk_md)
    if pk_date:
        age = _days_old(pk_date, now)
        status = "OK" if (age is not None and age <= 3) else "WARN"
        items.append(CheckItem("隔離區媒體", "YouTube 雙題材 PK 戰報", status, f"最新統計日：{pk_date}"))
    else:
        items.append(CheckItem("隔離區媒體", "YouTube 雙題材 PK 戰報", "SKIP", "尚未產出 PK 戰報"))

    return items


def run_health_check(
    root: Path = ROOT_DIR,
    now: Optional[datetime] = None,
    use_remote: Optional[bool] = None,
    remote_fetcher: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    now_dt = now or datetime.now(TZ_TW)
    # 真實工作區預設優先檢查雲端最新 JSON（離線自動降級本機）；測試暫存目錄預設純離線
    resolved_remote = (root.resolve() == ROOT_DIR.resolve()) if use_remote is None else bool(use_remote)
    checks: List[CheckItem] = []
    checks.extend(check_core_data(root, now_dt, use_remote=resolved_remote, remote_fetcher=remote_fetcher))
    checks.extend(check_local_trading(root, now_dt))
    checks.extend(check_ollama_news_lab(root, now_dt))
    checks.extend(check_desktop_dev_pipelines(root, now_dt))

    counts = {
        "OK": sum(1 for c in checks if c.status == "OK"),
        "WARN": sum(1 for c in checks if c.status == "WARN"),
        "FAIL": sum(1 for c in checks if c.status == "FAIL"),
        "SKIP": sum(1 for c in checks if c.status == "SKIP"),
    }
    overall = "FAIL" if counts["FAIL"] > 0 else ("WARN" if counts["WARN"] > 0 else "OK")
    return {
        "checkedAt": now_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "overall": overall,
        "counts": counts,
        "items": [asdict(c) for c in checks],
    }


def format_report(result: Dict[str, Any]) -> str:
    icons = {"OK": "🟢", "WARN": "🟡", "FAIL": "🔴", "SKIP": "⚪"}
    lines = [
        "=" * 64,
        f"Meridian 子午線 · 全系統 0 AI 額度健康檢查（{result['checkedAt']}）",
        "=" * 64,
    ]
    for item in result["items"]:
        icon = icons.get(item["status"], "⚪")
        lines.append(f"{icon} [{item['category']}] {item['name']}：{item['detail']}")
    c = result["counts"]
    lines.append("-" * 64)
    lines.append(
        f"總結：{icons.get(result['overall'], '')} {result['overall']} "
        f"（🟢 {c['OK']}｜🟡 {c['WARN']}｜🔴 {c['FAIL']}｜⚪ {c['SKIP']}）"
    )
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Meridian 子午線 0 AI 額度一鍵全系統健康檢查器")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式輸出檢查結果")
    parser.add_argument("--local-only", action="store_true", help="僅檢查本機檔案，不連網查詢雲端核心 JSON")
    args = parser.parse_args(argv)

    result = run_health_check(ROOT_DIR, use_remote=not args.local_only)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(format_report(result))
    return 1 if result["overall"] == "FAIL" else 0


if __name__ == "__main__":
    raise SystemExit(main())
