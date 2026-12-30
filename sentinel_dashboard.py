#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Meridian 子午線｜白色極簡風本機盤中哨兵儀表板（sentinel_dashboard.py）
- 100% Python 標準庫（ThreadingHTTPServer），零額外套件
- 僅監聽本機 127.0.0.1（外網無法存取），金鑰與帳本完全留在本機
- 盤中（平日 09:15–13:25）背景每 2 分鐘自動巡檢，觸發硬條件彈 Windows 桌面通知
- 下方獨立顯示「今日觀察候選清單（穩健 Top 5 / 強勢 Top 5）」純供查閱、絕不彈窗催買
"""

import argparse
import json
import os
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import intraday_sentinel as sentinel
import sentinel_remote_auth as remote_auth
import sentinel_tunnel as remote_tunnel
try:
    import health_check as _health_check
except Exception:
    _health_check = None

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_CLOUD_PROXY_URL = "https://meridian-proxy.stillread.workers.dev"
NEWS_MUSEUM_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "local_lab", "news_tags.jsonl")


def load_system_health():
    """唯讀呼叫 0 AI 額度全系統健康檢查器，失敗時優雅降級不影響哨兵主畫面。"""
    if _health_check is None:
        return {"available": False}
    try:
        res = _health_check.run_health_check()
        res["available"] = True
        return res
    except Exception as exc:
        return {"available": False, "error": str(exc)}


def sync_tunnel_url_to_worker(tunnel_url, token, proxy_url=DEFAULT_CLOUD_PROXY_URL, timeout=6.0):
    """將免費 Quick Tunnel 網址自動同步（或清除）至專屬 Cloudflare Worker KV（固定入口用）。"""
    if not token or not proxy_url:
        return {"ok": False, "skipped": True}
    endpoint = proxy_url.rstrip("/") + "/api/sentinel-url"
    headers = {
        "X-Meridian-Token": str(token).strip(),
        "User-Agent": "Meridian-Sentinel/6.6",
    }
    if tunnel_url:
        data = json.dumps({"url": str(tunnel_url).strip()}).encode("utf-8")
        headers["Content-Type"] = "application/json"
        req = urllib.request.Request(endpoint, data=data, headers=headers, method="POST")
    else:
        req = urllib.request.Request(endpoint, headers=headers, method="DELETE")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return {"ok": 200 <= getattr(resp, "status", 200) < 300}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def load_news_museum(path=NEWS_MUSEUM_PATH, limit=20):
    """唯讀本機 local_lab/news_tags.jsonl 統計館藏與最新新聞標籤（無檔時優雅降級）。"""
    if not path or not os.path.exists(path):
        return {
            "available": False,
            "total": 0,
            "days": 0,
            "latestDate": "",
            "posCount": 0,
            "negCount": 0,
            "neuCount": 0,
            "recent": [],
        }
    rows = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        rows.append(obj)
                except Exception:
                    continue
    except Exception:
        return {
            "available": False,
            "total": 0,
            "days": 0,
            "latestDate": "",
            "posCount": 0,
            "negCount": 0,
            "neuCount": 0,
            "recent": [],
        }
    dates = sorted({str(r.get("date") or "").strip() for r in rows if r.get("date")})
    pos = sum(1 for r in rows if (r.get("polarity") or 0) > 0)
    neg = sum(1 for r in rows if (r.get("polarity") or 0) < 0)
    neu = len(rows) - pos - neg
    recent_src = list(reversed(rows[-max(1, int(limit)):]))
    recent = [
        {
            "date": str(r.get("date") or ""),
            "source": str(r.get("source") or ""),
            "topic": str(r.get("topic") or "其他"),
            "polarity": int(r.get("polarity") or 0),
            "horizon": str(r.get("horizon") or ""),
            "tickers": r.get("tickers") if isinstance(r.get("tickers"), list) else [],
            "title": str(r.get("title") or ""),
        }
        for r in recent_src
    ]
    return {
        "available": True,
        "total": len(rows),
        "days": len(dates),
        "latestDate": dates[-1] if dates else "",
        "posCount": pos,
        "negCount": neg,
        "neuCount": neu,
        "recent": recent,
    }


class ExclusiveThreadingHTTPServer(ThreadingHTTPServer):
    """關閉 SO_REUSEADDR，防止 Windows 多實例重複綁定同一本機埠號。"""

    allow_reuse_address = False


def is_existing_dashboard_running(host, port, timeout=1.2):
    """探測本機是否已有盤中哨兵儀表板正在運行（繞過系統代理）。"""
    probe_url = f"http://{host}:{port}/api/snapshot"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(probe_url, timeout=timeout) as resp:
            return getattr(resp, "status", 200) == 200
    except Exception:
        return False

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Meridian · 盤中即時哨兵</title>
<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E%3Crect width='64' height='64' rx='14' fill='%23111318'/%3E%3Cline x1='32' y1='10' x2='32' y2='54' stroke='%23ffffff' stroke-opacity='0.45' stroke-width='4.2' stroke-linecap='round'/%3E%3Cpath d='M16 48V18l16 16 16-16v30' fill='none' stroke='%23ffffff' stroke-width='4.6' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E" />
<style>
  :root {
    --bg: #F8FAFC;
    --card: #FFFFFF;
    --border: #E5E7EB;
    --border-soft: #F1F5F9;
    --text: #111827;
    --muted: #6B7280;
    --subtle: #9CA3AF;
    --up: #DC2626;
    --up-bg: #FEF2F2;
    --down: #16A34A;
    --down-bg: #F0FDF4;
    --warn: #B45309;
    --warn-bg: #FFFBEB;
    --warn-border: #FDE68A;
    --neutral-bg: #F3F4F6;
    --accent: #111827;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    background: var(--bg);
    color: var(--text);
    font-family: system-ui, -apple-system, "PingFang TC", "Noto Sans TC", "Microsoft JhengHei", sans-serif;
    -webkit-font-smoothing: antialiased;
    line-height: 1.5;
  }
  .num { font-variant-numeric: tabular-nums; font-feature-settings: "tnum"; }
  .wrap { max-width: 1240px; margin: 0 auto; padding: 20px 20px 44px; }

  /* 頂部狀態列 */
  .topbar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 14px 18px;
    margin-bottom: 16px;
  }
  .brand { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .brand-title { font-size: 16px; font-weight: 700; letter-spacing: -0.01em; }
  .dot {
    width: 9px; height: 9px; border-radius: 50%;
    background: #16A34A; display: inline-block;
    box-shadow: 0 0 0 3px rgba(22,163,74,0.16);
  }
  .dot.off { background: #9CA3AF; box-shadow: none; }
  .pill {
    display: inline-flex; align-items: center; gap: 5px;
    font-size: 12px; font-weight: 600;
    padding: 3px 10px; border-radius: 999px;
    background: var(--neutral-bg); color: var(--text);
  }
  .pill.live { background: #ECFDF5; color: #047857; }
  .pill.muted { color: var(--muted); }
  .controls { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .countdown { font-size: 12px; color: var(--muted); }
  .btn {
    border: 1px solid var(--border);
    background: var(--card);
    color: var(--text);
    font-size: 13px; font-weight: 600;
    padding: 6px 13px; border-radius: 9px;
    cursor: pointer; transition: background 0.15s, border-color 0.15s;
  }
  .btn:hover { background: #F3F4F6; border-color: #D1D5DB; }
  .btn:disabled { opacity: 0.55; cursor: wait; }
  .btn.primary { background: var(--accent); color: #FFF; border-color: var(--accent); }
  .btn.primary:hover { background: #1F2937; }
  .toggle-wrap {
    display: inline-flex; align-items: center; gap: 6px;
    font-size: 12px; color: var(--muted); cursor: pointer; user-select: none;
  }
  .toggle-wrap input { accent-color: #111827; cursor: pointer; }

  /* 洗盤日橫幅 */
  .banner {
    display: none;
    background: var(--warn-bg);
    border: 1px solid var(--warn-border);
    color: var(--warn);
    border-radius: 12px;
    padding: 12px 16px;
    margin-bottom: 16px;
    font-size: 13px;
    font-weight: 600;
  }
  .banner.show { display: block; }
  .tunnel-bar {
    display: none;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 10px;
    background: #FFFFFF;
    border: 1px solid #BFDBFE;
    border-left: 3px solid #2563EB;
    color: #1E3A8A;
    border-radius: 12px;
    padding: 10px 14px;
    margin-bottom: 16px;
    font-size: 12px;
  }
  .tunnel-bar.show { display: flex; }
  .tunnel-bar.err { border-color: #FECACA; border-left-color: #DC2626; color: #991B1B; background: #FEF2F2; }
  .tunnel-url { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-weight: 700; color: #1D4ED8; word-break: break-all; }

  /* 大盤 4 格卡片 */
  .market-grid {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 12px;
    margin-bottom: 16px;
  }
  @media (max-width: 900px) { .market-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
  @media (max-width: 520px) { .market-grid { grid-template-columns: 1fr; } }
  .mcard {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 14px 16px;
  }
  .mcard.warn { border-color: #F59E0B; background: #FFFDF7; }
  .mcard-head { display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 6px; }
  .mcard-name { font-size: 13px; font-weight: 600; color: var(--text); }
  .mcard-code { font-size: 11px; color: var(--subtle); }
  .mcard-price { font-size: 22px; font-weight: 700; letter-spacing: -0.02em; }
  .mcard-sub { display: flex; justify-content: space-between; align-items: center; margin-top: 6px; font-size: 12px; }
  .mcard-vol {
    display: flex; justify-content: space-between; align-items: center; gap: 6px;
    margin-top: 8px; padding-top: 7px;
    border-top: 1px solid var(--border-soft);
    font-size: 11px; color: var(--muted);
  }
  .up { color: var(--up); }
  .down { color: var(--down); }
  .flat { color: var(--muted); }

  /* 大盤盤中量能與委買賣明細條（可收合） */
  .depth-panel {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 12px 16px;
    margin-bottom: 16px;
    box-shadow: 0 1px 2px rgba(15, 23, 42, 0.03);
  }
  .depth-head {
    display: flex; align-items: center; justify-content: space-between;
    gap: 10px; flex-wrap: wrap;
  }
  .depth-head-left { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .depth-title { font-size: 13px; font-weight: 700; color: var(--text); }
  .depth-summary { font-size: 12px; color: var(--muted); }
  .depth-toggle {
    border: 1px solid var(--border); background: #FFFFFF; color: var(--muted);
    font-size: 11px; font-weight: 600; padding: 3px 10px; border-radius: 7px;
    cursor: pointer;
  }
  .depth-toggle:hover { background: #F3F4F6; color: var(--text); }
  .depth-grid {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 10px;
    margin-top: 12px;
    padding-top: 12px;
    border-top: 1px solid var(--border-soft);
  }
  @media (max-width: 960px) { .depth-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
  @media (max-width: 520px) { .depth-grid { grid-template-columns: 1fr; } }
  .depth-col {
    background: #F8FAFC;
    border: 1px solid var(--border-soft);
    border-radius: 10px;
    padding: 10px 12px;
  }
  .depth-col-title {
    font-size: 11px; font-weight: 700; color: var(--muted);
    margin-bottom: 6px; letter-spacing: 0.02em;
  }
  .depth-row {
    display: flex; justify-content: space-between; align-items: baseline;
    gap: 8px; font-size: 12px; padding: 2px 0;
  }
  .depth-k { color: var(--muted); }
  .depth-v { font-weight: 600; color: var(--text); }
  .depth-v.est { color: #0369A1; }

  /* 主雙欄 */
  .main-grid {
    display: grid;
    grid-template-columns: 8fr 4fr;
    gap: 16px;
    margin-bottom: 16px;
    align-items: stretch;
  }
  @media (max-width: 1024px) { .main-grid { grid-template-columns: 1fr; } }
  .panel {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 18px 20px;
    box-shadow: 0 1px 2px rgba(15, 23, 42, 0.03);
    display: flex;
    flex-direction: column;
    min-width: 0;
  }
  .panel-head {
    display: flex; align-items: center; justify-content: space-between;
    gap: 12px; flex-wrap: wrap;
    padding-bottom: 12px;
    margin-bottom: 12px;
    border-bottom: 1px solid var(--border-soft);
  }
  .panel-title { font-size: 15px; font-weight: 700; margin: 0; letter-spacing: -0.01em; }
  .panel-note { font-size: 12px; color: var(--muted); }

  /* 表格 */
  .table-wrap { overflow-x: auto; flex: 1; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  table.fixed-cols { table-layout: fixed; }
  th {
    text-align: left; font-size: 11px; font-weight: 600; color: var(--muted);
    padding: 8px 10px; border-bottom: 1px solid var(--border); white-space: nowrap;
  }
  th.r, td.r { text-align: right; }
  th.c, td.c { text-align: center; }
  td {
    padding: 11px 10px; border-bottom: 1px solid var(--border-soft);
    vertical-align: middle; white-space: nowrap;
  }
  tbody tr { height: 54px; }
  tbody tr:hover { background: #FAFBFD; }
  tr:last-child td { border-bottom: none; }
  .cell-main { font-weight: 600; color: var(--text); line-height: 1.3; }
  .cell-sub { font-size: 11px; color: var(--subtle); margin-top: 2px; line-height: 1.25; }
  .stk-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
  .stk-code { font-weight: 700; color: var(--text); }
  .stk-name { color: var(--muted); font-size: 12px; }
  .badge-inline { display: inline-flex; gap: 4px; flex-wrap: wrap; align-items: center; }
  .tag {
    display: inline-block; font-size: 11px; font-weight: 600;
    padding: 2px 8px; border-radius: 999px;
    background: var(--neutral-bg); color: #374151;
    line-height: 1.35;
  }
  .tag.xs { font-size: 10px; padding: 1px 6px; }
  .tag.danger { background: var(--up-bg); color: var(--up); }
  .tag.good { background: var(--down-bg); color: var(--down); }
  .tag.warn { background: var(--warn-bg); color: var(--warn); }
  .tag.mid { background: #EFF6FF; color: #1D4ED8; }
  .empty {
    text-align: center; color: var(--muted); font-size: 13px;
    padding: 28px 12px; background: #FAFAFA; border-radius: 10px;
  }

  /* 警報時間軸 */
  .alert-list { display: flex; flex-direction: column; gap: 10px; max-height: 360px; overflow-y: auto; }
  .alert-item {
    border: 1px solid var(--border);
    border-left: 3px solid #6B7280;
    border-radius: 10px;
    padding: 10px 12px;
    background: #FFFFFF;
  }
  .alert-item.CRITICAL { border-left-color: var(--up); background: #FFFBFB; }
  .alert-item.ACTION { border-left-color: var(--down); background: #FAFFFB; }
  .alert-item.WARN { border-left-color: #D97706; background: #FFFDF7; }
  .alert-top { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; margin-bottom: 4px; }
  .alert-title { font-size: 13px; font-weight: 700; }
  .alert-time { font-size: 11px; color: var(--subtle); }
  .alert-msg { font-size: 12px; color: #374151; line-height: 1.5; word-break: break-word; overflow-wrap: anywhere; }

  /* 候選頁籤 */
  .tabs { display: inline-flex; background: #F3F4F6; border-radius: 9px; padding: 3px; gap: 2px; max-width: 100%; overflow-x: auto; }
  .tab-btn {
    border: none; background: transparent; color: var(--muted); white-space: nowrap;
    font-size: 12px; font-weight: 600; padding: 5px 12px; border-radius: 7px; cursor: pointer;
  }
  .tab-btn.active { background: #FFFFFF; color: var(--text); box-shadow: 0 1px 2px rgba(0,0,0,0.06); }
  .footer {
    margin-top: 16px; text-align: center; font-size: 11px; color: var(--subtle);
  }

  /* 手機版專屬卡片排版（零切字、免左右滑動） */
  .m-cards { display: none; }
  @media (max-width: 640px) {
    .wrap { padding: 12px 12px 32px; }
    .topbar { padding: 12px 14px; }
    .panel { padding: 14px 14px; }
    .tabs { width: 100%; display: flex; }
    .tab-btn { flex: 1; text-align: center; padding: 6px 6px; font-size: 11px; }
    .desktop-table { display: none; }
    .m-cards { display: flex; flex-direction: column; gap: 10px; }
    .m-item {
      border: 1px solid var(--border);
      border-radius: 11px;
      padding: 12px;
      background: #FFFFFF;
    }
    .m-item-top {
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 8px;
      margin-bottom: 8px;
    }
    .m-item-grid {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 6px 10px;
      font-size: 12px;
      padding-top: 8px;
      border-top: 1px solid var(--border-soft);
    }
    .m-kv-label { font-size: 11px; color: var(--muted); }
    .m-kv-val { font-weight: 600; color: var(--text); }
  }
</style>
</head>
<body>
<div class="wrap">
  <div class="topbar">
    <div class="brand">
      <svg width="24" height="24" viewBox="0 0 64 64" aria-hidden="true" style="flex-shrink:0;border-radius:6px;">
        <rect width="64" height="64" rx="14" fill="#111318"/>
        <line x1="32" y1="10" x2="32" y2="54" stroke="#ffffff" stroke-opacity="0.45" stroke-width="4.2" stroke-linecap="round"/>
        <path d="M16 48V18l16 16 16-16v30" fill="none" stroke="#ffffff" stroke-width="4.6" stroke-linecap="round" stroke-linejoin="round"/>
      </svg>
      <span class="brand-title">Meridian · 盤中即時哨兵</span>
      <span id="status-dot" class="dot"></span>
      <span id="window-pill" class="pill muted">載入中</span>
      <span id="source-pill" class="pill">--</span>
    </div>
    <div class="controls">
      <label class="toggle-wrap" title="關閉後僅於畫面顯示，不彈 Windows 桌面通知">
        <input id="notify-toggle" type="checkbox" checked />
        桌面彈窗通知
      </label>
      <span id="updated-text" class="countdown num">更新：--</span>
      <span id="countdown-text" class="countdown num">下次巡檢：--s</span>
      <a href="https://meridian-tw.pages.dev/" target="_blank" rel="noopener noreferrer" class="btn" style="text-decoration:none;display:inline-flex;align-items:center;gap:4px;" title="開啟 Meridian 子午線線上盤後復盤看板">線上看板 ↗</a>
      <button id="tunnel-btn" class="btn" style="display:none" onclick="toggleTunnel()" title="啟動免費 Cloudflare Quick Tunnel 供手機遠端檢視（需密碼登入）">📱 手機遠端</button>
      <a id="logout-btn" href="/logout" class="btn" style="display:none;text-decoration:none;" title="登出遠端連線">登出</a>
      <button id="refresh-btn" class="btn primary" onclick="manualRefresh()">立即刷新</button>
    </div>
  </div>

  <div id="tunnel-bar" class="tunnel-bar"></div>

  <div id="washout-banner" class="banner">
    🌊 洗盤日警報已觸發：今日 11:10 只看不買，統一延後至 13:05 尾盤確認止穩再動作。
  </div>

  <div id="market-grid" class="market-grid"></div>

  <section id="market-depth-panel" class="depth-panel" style="display:none"></section>

  <div class="main-grid">
    <section class="panel">
      <div class="panel-head">
        <h2 class="panel-title">我的持股即時防線</h2>
        <span class="panel-note">原型 ETF 不設停損 · 破防 0–2% 靜音留尾盤 · 破逾 2% 或虧近 3,000 即響</span>
      </div>
      <div id="holdings-box" class="table-wrap"></div>
    </section>

    <section class="panel">
      <div class="panel-head">
        <h2 class="panel-title">今日風控與洗盤警報</h2>
        <span class="panel-note">同檔同類型每日最多 1 次</span>
      </div>
      <div id="alerts-box" class="alert-list"></div>
    </section>
  </div>

  <section class="panel">
    <div class="panel-head">
      <div>
        <h2 class="panel-title">今日觀察候選清單（純參考・不彈窗通知）</h2>
        <span id="cand-note" class="panel-note">依最新選股基準自動列出每日 Top 5，絕不觸發盤中買點推播</span>
      </div>
      <div class="tabs">
        <button id="tab-steady" class="tab-btn active" onclick="switchTab('steady')">穩健低接 Top 5</button>
        <button id="tab-breakout" class="tab-btn" onclick="switchTab('breakout')">強勢突破 Top 5</button>
        <button id="tab-museum" class="tab-btn" onclick="switchTab('museum')">消息博物館 (<span id="museum-count">--</span>)</button>
        <button id="tab-health" class="tab-btn" onclick="switchTab('health')">系統健檢 (<span id="health-badge">--</span>)</button>
      </div>
    </div>
    <div id="cand-box" class="table-wrap"></div>
  </section>

  <div class="footer">
    本機唯讀儀表板（127.0.0.1）· 0 AI 額度消耗 · 僅供盤中紀律監控參考，非投資建議
  </div>
</div>

<script>
  let latestData = null;
  let activeTab = 'steady';
  let pollInterval = 60;
  let nextTickAt = Date.now() + 60000;

  function fmtPrice(v) {
    if (v === null || v === undefined || isNaN(v)) return '--';
    return Number(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }
  function fmtPct(v) {
    if (v === null || v === undefined || isNaN(v)) return '--';
    const n = Number(v);
    return (n > 0 ? '+' : '') + n.toFixed(2) + '%';
  }
  function clsByNum(v) {
    const n = Number(v || 0);
    if (n > 0) return 'up';
    if (n < 0) return 'down';
    return 'flat';
  }
  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }

  function renderAll(data) {
    latestData = data;
    const meta = data.meta || {};
    const dot = document.getElementById('status-dot');
    const winPill = document.getElementById('window-pill');
    const srcPill = document.getElementById('source-pill');
    dot.className = meta.inWindow ? 'dot' : 'dot off';
    winPill.className = meta.inWindow ? 'pill live' : 'pill muted';
    winPill.textContent = meta.inWindow ? '盤中監控中（09:15–13:25）' : '非監控時窗（檢視模式）';
    srcPill.textContent = meta.primarySource || '尚未連線';
    document.getElementById('updated-text').textContent = '更新：' + (meta.updatedAt || '--').slice(11);
    document.getElementById('cand-note').textContent =
      '基準日 ' + (meta.top100Date || '--') + ' · 僅供盤中查閱，絕不發送買點彈窗通知';
    const banner = document.getElementById('washout-banner');
    banner.className = meta.washoutActive ? 'banner show' : 'banner';
    banner.textContent = meta.inWindow
      ? '🌊 洗盤日警報已觸發：今日 11:10 只看不買，統一延後至 13:05 尾盤確認止穩再動作。'
      : '🌊 洗盤日條件觸發（檢視模式模擬試算）：盤中遇此條件時 11:10 只看不買，延至 13:05 尾盤確認。';
    if (typeof data.notifyEnabled === 'boolean') {
      document.getElementById('notify-toggle').checked = data.notifyEnabled;
    }
    renderTunnelBar(data);

    // 1) 大盤與雙大哥卡片
    const mGrid = document.getElementById('market-grid');
    const cards = data.marketCards || [];
    if (!cards.length) {
      mGrid.innerHTML = '<div class="empty" style="grid-column:1/-1">尚無即時報價資料</div>';
    } else {
      mGrid.innerHTML = cards.map(c => `
        <div class="mcard ${c.warn ? 'warn' : ''}">
          <div class="mcard-head">
            <span class="mcard-name">${esc(c.name)}</span>
            <span class="mcard-code num">${esc(c.code)}</span>
          </div>
          <div class="mcard-price num ${clsByNum(c.chgPct)}">${fmtPrice(c.price)}</div>
          <div class="mcard-sub">
            <span class="num ${clsByNum(c.chgPct)}">${fmtPct(c.chgPct)}</span>
            <span style="color:var(--muted)">${esc(c.subInfo || '')}</span>
          </div>
          ${c.volLine ? `
            <div class="mcard-vol num">
              <span>${esc(c.volLine)}</span>
              ${c.volBadge ? `<span class="tag xs ${esc(c.volBadge.tone)}">${esc(c.volBadge.label)}</span>` : ''}
            </div>
          ` : ''}
        </div>
      `).join('');
    }

    renderMarketDepth(data.marketDepth || null);

    // 2) 持股即時防線
    const hBox = document.getElementById('holdings-box');
    const holdings = data.holdings || [];
    if (!holdings.length) {
      hBox.innerHTML = '<div class="empty">目前帳本尚無持倉（可透過 trade_assistant.py 記帳或空手觀察）</div>';
    } else {
      hBox.innerHTML = `
        <table class="desktop-table">
          <thead>
            <tr>
              <th>標的</th>
              <th>策略 / 乖離</th>
              <th class="r">現價 / 今日</th>
              <th class="r">預估損益</th>
              <th class="r">防守 / 目標</th>
              <th class="c">狀態</th>
            </tr>
          </thead>
          <tbody>
            ${holdings.map(h => `
              <tr>
                <td>
                  <div class="cell-main">${esc(h.code)}</div>
                  <div class="cell-sub">${esc(h.name)}</div>
                </td>
                <td>
                  <div class="cell-main" style="font-weight:500">${esc(h.strategy)}</div>
                  <div class="cell-sub">${h.bias10 != null ? `<span class="tag xs ${h.bias10Hot ? 'danger' : ''}">10MA ${h.bias10 > 0 ? '+' : ''}${Number(h.bias10).toFixed(1)}%</span>` : '原型長期配置'}</div>
                </td>
                <td class="r num">
                  <div class="cell-main">${fmtPrice(h.price)}</div>
                  <div class="cell-sub ${clsByNum(h.chgPct)}">${fmtPct(h.chgPct)}</div>
                </td>
                <td class="r num">
                  <div class="${clsByNum(h.netPnl)}" style="font-weight:600">${h.netPnl > 0 ? '+' : ''}${Number(h.netPnl).toLocaleString()}</div>
                  <div class="cell-sub ${clsByNum(h.roiPct)}">${fmtPct(h.roiPct)}</div>
                </td>
                <td class="r num">
                  <div>${h.stopLoss ? fmtPrice(h.stopLoss) : '--'}${h.isBreakeven ? ' <span class="tag xs good">保本</span>' : ''}</div>
                  <div class="cell-sub">標 ${h.targetSell ? fmtPrice(h.targetSell) : '--'}${h.atrStop ? ` · ATR ${fmtPrice(h.atrStop)}` : ''}</div>
                </td>
                <td class="c"><span class="tag ${esc(h.statusTone)}">${esc(h.statusLabel)}</span></td>
              </tr>
            `).join('')}
          </tbody>
        </table>
        <div class="m-cards">
          ${holdings.map(h => `
            <div class="m-item">
              <div class="m-item-top">
                <div>
                  <div class="stk-row"><span class="stk-code">${esc(h.code)}</span><span class="stk-name">${esc(h.name)}</span></div>
                  <div class="cell-sub">${esc(h.strategy)}${h.bias10 != null ? ` · 10MA ${h.bias10 > 0 ? '+' : ''}${Number(h.bias10).toFixed(1)}%` : ''}</div>
                </div>
                <span class="tag ${esc(h.statusTone)}">${esc(h.statusLabel)}</span>
              </div>
              <div class="m-item-grid num">
                <div><div class="m-kv-label">現價 / 今日</div><div class="m-kv-val">${fmtPrice(h.price)} <span class="${clsByNum(h.chgPct)}">${fmtPct(h.chgPct)}</span></div></div>
                <div><div class="m-kv-label">預估損益</div><div class="m-kv-val ${clsByNum(h.netPnl)}">${h.netPnl > 0 ? '+' : ''}${Number(h.netPnl).toLocaleString()} (${fmtPct(h.roiPct)})</div></div>
                <div><div class="m-kv-label">防守價</div><div class="m-kv-val">${h.stopLoss ? fmtPrice(h.stopLoss) : '--'}${h.isBreakeven ? ' 保本' : ''}</div></div>
                <div><div class="m-kv-label">目標 / ATR</div><div class="m-kv-val">${h.targetSell ? fmtPrice(h.targetSell) : '--'}${h.atrStop ? ` / ${fmtPrice(h.atrStop)}` : ''}</div></div>
              </div>
            </div>
          `).join('')}
        </div>
      `;
    }

    // 3) 今日警報時間軸
    const aBox = document.getElementById('alerts-box');
    const alerts = (data.alerts || []).slice().reverse();
    if (!alerts.length) {
      aBox.innerHTML = '<div class="empty">今日尚無觸發任何風控或洗盤警報（靜音守護中）</div>';
    } else {
      aBox.innerHTML = alerts.map(a => `
        <div class="alert-item ${esc(a.severity || '')}">
          <div class="alert-top">
            <span class="alert-title">${esc(a.title)}${a.isPreview ? ' <span class="tag" style="font-size:10px;padding:1px 6px;margin-left:4px">檢視模式模擬</span>' : ''}</span>
            <span class="alert-time num">${esc(a.time || '')}</span>
          </div>
          <div class="alert-msg">${esc(a.message)}</div>
        </div>
      `).join('');
    }

    renderCandidates();
  }

  function fmtWan(v) {
    if (v === null || v === undefined || isNaN(v)) return '--';
    const n = Number(v);
    if (n >= 10000) return (n / 10000).toFixed(0).replace(/\\B(?=(\\d{3})+(?!\\d))/g, ',') + '萬';
    return Math.round(n).toLocaleString('en-US');
  }
  function fmtBillion(v) {
    if (v === null || v === undefined || isNaN(v)) return '--';
    return Number(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + '億';
  }
  function clsVsRef(v, ref) {
    if (v === null || v === undefined || ref === null || ref === undefined) return '';
    if (Number(v) > Number(ref)) return 'up';
    if (Number(v) < Number(ref)) return 'down';
    return 'flat';
  }

  let depthCollapsed = false;
  try { depthCollapsed = localStorage.getItem('meridian_sentinel_depth_collapsed') === '1'; } catch (_) {}

  function toggleMarketDepth() {
    depthCollapsed = !depthCollapsed;
    try { localStorage.setItem('meridian_sentinel_depth_collapsed', depthCollapsed ? '1' : '0'); } catch (_) {}
    renderMarketDepth((latestData || {}).marketDepth || null);
  }

  function renderMarketDepth(d) {
    const panel = document.getElementById('market-depth-panel');
    if (!panel) return;
    if (!d) {
      panel.style.display = 'none';
      panel.innerHTML = '';
      return;
    }
    panel.style.display = 'block';
    const summaryParts = [];
    if (d.tradeBillion != null) summaryParts.push('總量 ' + fmtBillion(d.tradeBillion));
    if (d.isIntraday && d.estBillion != null) summaryParts.push('估量 ' + fmtBillion(d.estBillion));
    if (d.prevBillion != null) summaryParts.push('昨量 ' + fmtBillion(d.prevBillion));
    const diffText = d.avgDiff != null ? ((d.avgDiff > 0 ? '+' : '') + Number(d.avgDiff).toFixed(2)) : '--';
    const diffCls = d.avgDiff != null ? (d.avgDiff > 0 ? 'up' : (d.avgDiff < 0 ? 'down' : 'flat')) : '';

    panel.innerHTML = `
      <div class="depth-head">
        <div class="depth-head-left">
          <span class="depth-title">大盤量能與委買賣明細</span>
          ${d.volLabel ? `<span class="tag xs ${esc(d.volTone || 'neutral')}">${esc(d.volLabel)}</span>` : ''}
          ${d.forceLabel ? `<span class="tag xs ${esc(d.forceTone || 'neutral')}">${esc(d.forceLabel)}</span>` : ''}
          <span class="depth-summary num">${esc(summaryParts.join(' · '))}</span>
        </div>
        <button class="depth-toggle" onclick="toggleMarketDepth()">${depthCollapsed ? '展開明細 ▾' : '收合明細 ▴'}</button>
      </div>
      ${depthCollapsed ? '' : `
        <div class="depth-grid num">
          <div class="depth-col">
            <div class="depth-col-title">大盤量能</div>
            <div class="depth-row"><span class="depth-k">總量</span><span class="depth-v">${fmtBillion(d.tradeBillion)}</span></div>
            <div class="depth-row"><span class="depth-k">${d.isIntraday ? '估量（盤中）' : '全日總量'}</span><span class="depth-v est">${fmtBillion(d.estBillion)}</span></div>
            <div class="depth-row"><span class="depth-k">成張 / 成筆</span><span class="depth-v">${fmtWan(d.volLots)} / ${fmtWan(d.transaction)}</span></div>
            <div class="depth-row"><span class="depth-k">成均（張/筆）</span><span class="depth-v">${d.avgTradeLots != null ? Number(d.avgTradeLots).toFixed(2) : '--'}</span></div>
          </div>
          <div class="depth-col">
            <div class="depth-col-title">委買掛單</div>
            <div class="depth-row"><span class="depth-k">買張</span><span class="depth-v">${fmtWan(d.bidVolume)}</span></div>
            <div class="depth-row"><span class="depth-k">買筆</span><span class="depth-v">${fmtWan(d.bidOrders)}</span></div>
            <div class="depth-row"><span class="depth-k">買均（張/筆）</span><span class="depth-v">${d.avgBidLots != null ? Number(d.avgBidLots).toFixed(2) : '--'}</span></div>
            <div class="depth-row"><span class="depth-k">昨日總量</span><span class="depth-v">${fmtBillion(d.prevBillion)}</span></div>
          </div>
          <div class="depth-col">
            <div class="depth-col-title">委賣掛單</div>
            <div class="depth-row"><span class="depth-k">賣張</span><span class="depth-v">${fmtWan(d.askVolume)}</span></div>
            <div class="depth-row"><span class="depth-k">賣筆</span><span class="depth-v">${fmtWan(d.askOrders)}</span></div>
            <div class="depth-row"><span class="depth-k">賣均（張/筆）</span><span class="depth-v">${d.avgAskLots != null ? Number(d.avgAskLots).toFixed(2) : '--'}</span></div>
            <div class="depth-row"><span class="depth-k">買均 − 賣均</span><span class="depth-v ${diffCls}">${diffText}</span></div>
          </div>
          <div class="depth-col">
            <div class="depth-col-title">今日區間</div>
            <div class="depth-row"><span class="depth-k">開盤</span><span class="depth-v ${clsVsRef(d.open, d.prevClose)}">${fmtPrice(d.open)}</span></div>
            <div class="depth-row"><span class="depth-k">最高</span><span class="depth-v ${clsVsRef(d.high, d.prevClose)}">${fmtPrice(d.high)}</span></div>
            <div class="depth-row"><span class="depth-k">最低</span><span class="depth-v ${clsVsRef(d.low, d.prevClose)}">${fmtPrice(d.low)}</span></div>
            <div class="depth-row"><span class="depth-k">昨收</span><span class="depth-v">${fmtPrice(d.prevClose)}</span></div>
          </div>
        </div>
      `}
    `;
  }

  function switchTab(tab) {
    activeTab = tab;
    document.getElementById('tab-steady').className = tab === 'steady' ? 'tab-btn active' : 'tab-btn';
    document.getElementById('tab-breakout').className = tab === 'breakout' ? 'tab-btn active' : 'tab-btn';
    document.getElementById('tab-museum').className = tab === 'museum' ? 'tab-btn active' : 'tab-btn';
    document.getElementById('tab-health').className = tab === 'health' ? 'tab-btn active' : 'tab-btn';
    renderCandidates();
  }

  function renderMuseum(cBox) {
    const m = (latestData || {}).newsMuseum || {};
    if (!m.available) {
      cBox.innerHTML = '<div class="empty">尚未啟用本機消息博物館（local_lab/news_tags.jsonl 尚未建立）</div>';
      return;
    }
    const recent = m.recent || [];
    const summaryBar = `
      <div style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;padding:10px 14px;margin-bottom:12px;border:1px solid var(--border);border-radius:10px;background:#F8FAFC;font-size:12px;">
        <div style="display:flex;flex-wrap:wrap;align-items:center;gap:12px;">
          <span>總館藏 <strong class="num" style="font-size:14px;color:var(--text)">${esc(m.total)}</strong> 則</span>
          <span style="color:var(--border)">|</span>
          <span>涵蓋 <strong class="num">${esc(m.days)}</strong> 天</span>
          <span style="color:var(--border)">|</span>
          <span><span class="up" style="font-weight:700">利多 ${esc(m.posCount)}</span> · <span class="down" style="font-weight:700">利空 ${esc(m.negCount)}</span> · <span style="color:var(--muted)">中性 ${esc(m.neuCount)}</span></span>
        </div>
        <div style="color:var(--muted)">最新入庫：<span class="num">${esc(m.latestDate || '--')}</span>（僅顯示最新 ${recent.length} 筆）</div>
      </div>
    `;
    if (!recent.length) {
      cBox.innerHTML = summaryBar + '<div class="empty">尚無已入庫的新聞標籤</div>';
      return;
    }
    cBox.innerHTML = summaryBar + `
      <table class="desktop-table" style="min-width:680px">
        <thead>
          <tr>
            <th style="width:11%">日期</th>
            <th style="width:16%">主題 / 時效</th>
            <th class="c" style="width:9%">情緒</th>
            <th style="width:16%">關聯標的</th>
            <th>重大財經消息標題</th>
          </tr>
        </thead>
        <tbody>
          ${recent.map(r => {
            const pol = Number(r.polarity || 0);
            const polTag = pol > 0
              ? '<span class="tag xs danger">利多 +1</span>'
              : (pol < 0 ? '<span class="tag xs ok">利空 -1</span>' : '<span class="tag xs muted">中性 0</span>');
            const tkText = (r.tickers || []).length ? r.tickers.join(', ') : '--';
            return `
              <tr>
                <td class="num" style="color:var(--muted);font-size:12px">${esc(r.date)}</td>
                <td>
                  <div class="cell-main" style="font-size:12px">${esc(r.topic)}</div>
                  <div class="cell-sub">${esc(r.horizon || r.source)}</div>
                </td>
                <td class="c">${polTag}</td>
                <td class="num" style="font-size:12px;color:#374151">${esc(tkText)}</td>
                <td style="font-size:13px;line-height:1.45;color:var(--text)">${esc(r.title)}</td>
              </tr>
            `;
          }).join('')}
        </tbody>
      </table>
      <div class="m-cards">
        ${recent.map(r => {
          const pol = Number(r.polarity || 0);
          const polTag = pol > 0
            ? '<span class="tag xs danger">利多 +1</span>'
            : (pol < 0 ? '<span class="tag xs good">利空 -1</span>' : '<span class="tag xs">中性 0</span>');
          const tkText = (r.tickers || []).length ? r.tickers.join(', ') : '';
          return `
            <div class="m-item">
              <div class="m-item-top" style="margin-bottom:6px">
                <div style="font-size:11px;color:var(--muted)" class="num">${esc(r.date)} · ${esc(r.topic)}</div>
                ${polTag}
              </div>
              <div style="font-size:13px;font-weight:600;line-height:1.45;color:var(--text);word-break:break-word">${esc(r.title)}</div>
              ${tkText ? `<div class="cell-sub num" style="margin-top:4px">標的：${esc(tkText)}</div>` : ''}
            </div>
          `;
        }).join('')}
      </div>
    `;
  }

  function renderSystemHealth(cBox) {
    const h = (latestData || {}).systemHealth || {};
    if (!h.available) {
      cBox.innerHTML = '<div class="empty">系統健檢模組未啟用或暫時無法讀取</div>';
      return;
    }
    const items = h.items || [];
    const c = h.counts || {};
    const statusTag = (st) => {
      if (st === 'OK') return '<span class="tag xs good">🟢 正常</span>';
      if (st === 'WARN') return '<span class="tag xs warn">🟡 注意</span>';
      if (st === 'FAIL') return '<span class="tag xs danger">🔴 異常</span>';
      return '<span class="tag xs">⚪ 略過</span>';
    };
    const overallTag = statusTag(h.overall || 'OK');
    const summaryBar = `
      <div style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;padding:10px 14px;margin-bottom:12px;border:1px solid var(--border);border-radius:10px;background:#F8FAFC;font-size:12px;">
        <div style="display:flex;flex-wrap:wrap;align-items:center;gap:10px;">
          <span>總體狀態：${overallTag}</span>
          <span style="color:var(--border)">|</span>
          <span>正常 <strong class="num">${esc(c.OK || 0)}</strong> · 注意 <strong class="num">${esc(c.WARN || 0)}</strong> · 異常 <strong class="num">${esc(c.FAIL || 0)}</strong></span>
        </div>
        <div style="color:var(--muted)">檢查時間：<span class="num">${esc(h.checkedAt || '--')}</span>（0 AI 額度）</div>
      </div>
    `;
    cBox.innerHTML = summaryBar + `
      <table class="desktop-table" style="min-width:680px">
        <thead>
          <tr>
            <th style="width:14%">分類</th>
            <th style="width:24%">檢查項目</th>
            <th class="c" style="width:12%">狀態</th>
            <th>詳細資訊</th>
          </tr>
        </thead>
        <tbody>
          ${items.map(it => `
            <tr>
              <td style="font-size:12px;color:var(--muted)">${esc(it.category)}</td>
              <td class="cell-main" style="font-size:13px">${esc(it.name)}</td>
              <td class="c">${statusTag(it.status)}</td>
              <td style="font-size:13px;color:var(--text)">${esc(it.detail)}</td>
            </tr>
          `).join('')}
        </tbody>
      </table>
      <div class="m-cards">
        ${items.map(it => `
          <div class="m-item">
            <div class="m-item-top" style="margin-bottom:6px">
              <div style="font-size:12px;font-weight:700;color:var(--text)">${esc(it.name)} <span style="font-weight:400;color:var(--muted)">· ${esc(it.category)}</span></div>
              ${statusTag(it.status)}
            </div>
            <div style="font-size:12px;line-height:1.45;color:#374151;word-break:break-word">${esc(it.detail)}</div>
          </div>
        `).join('')}
      </div>
    `;
  }

  function renderCandidates() {
    const cBox = document.getElementById('cand-box');
    const mCount = document.getElementById('museum-count');
    if (mCount && latestData && latestData.newsMuseum) {
      mCount.textContent = latestData.newsMuseum.available ? latestData.newsMuseum.total : '0';
    }
    const hBadge = document.getElementById('health-badge');
    if (hBadge && latestData && latestData.systemHealth && latestData.systemHealth.available) {
      const sh = latestData.systemHealth;
      const cc = sh.counts || {};
      const total = (sh.items || []).length;
      if ((cc.FAIL || 0) > 0) hBadge.textContent = '異常 ' + cc.FAIL;
      else if ((cc.WARN || 0) > 0) hBadge.textContent = '注意 ' + cc.WARN;
      else hBadge.textContent = (cc.OK || 0) + '/' + total;
    }
    if (activeTab === 'museum') {
      renderMuseum(cBox);
      return;
    }
    if (activeTab === 'health') {
      renderSystemHealth(cBox);
      return;
    }
    const cands = ((latestData || {}).candidates || {})[activeTab] || [];
    if (!cands.length) {
      cBox.innerHTML = '<div class="empty">今日此策略無符合標的</div>';
      return;
    }
    const zoneHeader = activeTab === 'steady' ? '建議低接區間' : '層級 · 突破防守';
    cBox.innerHTML = `
      <table class="fixed-cols desktop-table" style="min-width:680px">
        <colgroup>
          <col style="width:28%">
          <col style="width:9%">
          <col style="width:17%">
          <col style="width:11%">
          <col style="width:19%">
          <col style="width:16%">
        </colgroup>
        <thead>
          <tr>
            <th>標的 / 防雷標記</th>
            <th class="r">評分</th>
            <th class="r">即時價 / 整股價差</th>
            <th class="r">漲跌幅</th>
            <th class="r">${zoneHeader}</th>
            <th class="c">目前位階（純參考）</th>
          </tr>
        </thead>
        <tbody>
          ${cands.map(c => {
            const spTitle = (c.bestBid && c.bestAsk) ? `整股買一 ${c.bestBid} / 賣一 ${c.bestAsk}（零股請對照投資先生）` : '';
            const spHtml = c.spreadPct != null
              ? (c.spreadPct > 0.5
                  ? `<span class="tag xs warn" title="${esc(spTitle)}">價差 ${Number(c.spreadPct).toFixed(2)}% 偏大</span>`
                  : `<span title="${esc(spTitle)}">價差 ${Number(c.spreadPct).toFixed(2)}%</span>`)
              : '<span>--</span>';
            return `
            <tr>
              <td>
                <div class="stk-row">
                  <span class="stk-code">${esc(c.code)}</span>
                  <span class="stk-name">${esc(c.name)}</span>
                  ${(c.badges || []).length ? `<span class="badge-inline">${c.badges.map(b => `<span class="tag xs ${esc(b.tone)}">${esc(b.label)}</span>`).join('')}</span>` : ''}
                </div>
              </td>
              <td class="r num cell-main">${c.score != null ? esc(c.score) : '--'}</td>
              <td class="r num">
                <div class="cell-main">${fmtPrice(c.price)}</div>
                <div class="cell-sub">${spHtml}</div>
              </td>
              <td class="r num ${clsByNum(c.chgPct)}" style="font-weight:600">${fmtPct(c.chgPct)}</td>
              <td class="r num">${esc(c.zone)}</td>
              <td class="c"><span class="tag ${esc(c.tone)}">${esc(c.hint)}</span></td>
            </tr>
          `;
          }).join('')}
        </tbody>
      </table>
      <div class="m-cards">
        ${cands.map(c => {
          const spHtml = c.spreadPct != null
            ? (c.spreadPct > 0.5
                ? `<span class="tag xs warn">價差 ${Number(c.spreadPct).toFixed(2)}%</span>`
                : `價差 ${Number(c.spreadPct).toFixed(2)}%`)
            : '--';
          return `
          <div class="m-item">
            <div class="m-item-top">
              <div>
                <div class="stk-row">
                  <span class="stk-code">${esc(c.code)}</span>
                  <span class="stk-name">${esc(c.name)}</span>
                  <span class="tag xs">評分 ${c.score != null ? esc(c.score) : '--'}</span>
                </div>
                ${(c.badges || []).length ? `<div class="badge-inline" style="margin-top:4px">${c.badges.map(b => `<span class="tag xs ${esc(b.tone)}">${esc(b.label)}</span>`).join('')}</div>` : ''}
              </div>
              <span class="tag ${esc(c.tone)}">${esc(c.hint)}</span>
            </div>
            <div class="m-item-grid num">
              <div><div class="m-kv-label">即時價 / 漲跌</div><div class="m-kv-val">${fmtPrice(c.price)} <span class="${clsByNum(c.chgPct)}">${fmtPct(c.chgPct)}</span></div></div>
              <div><div class="m-kv-label">整股價差</div><div class="m-kv-val">${spHtml}</div></div>
              <div style="grid-column:1/-1"><div class="m-kv-label">${zoneHeader}</div><div class="m-kv-val">${esc(c.zone)}</div></div>
            </div>
          </div>
        `;
        }).join('')}
      </div>
    `;
  }

  function renderTunnelBar(data) {
    const isLocal = data && data.isLocal !== false;
    const t = (data && data.remoteTunnel) || {};
    const tBtn = document.getElementById('tunnel-btn');
    const lBtn = document.getElementById('logout-btn');
    const bar = document.getElementById('tunnel-bar');
    if (tBtn) {
      tBtn.style.display = isLocal ? 'inline-flex' : 'none';
      tBtn.textContent = t.running ? '📱 關閉遠端' : '📱 手機遠端';
    }
    if (lBtn) {
      lBtn.style.display = isLocal ? 'none' : 'inline-flex';
    }
    if (!bar) return;
    if (!isLocal) {
      bar.className = 'tunnel-bar';
      bar.innerHTML = '';
      return;
    }
    if (t.running && t.url) {
      bar.className = 'tunnel-bar show';
      bar.innerHTML = `
        <div>
          <strong>📱 手機遠端通道已開啟：</strong>
          <a class="tunnel-url" href="${esc(t.url)}" target="_blank" rel="noopener noreferrer">${esc(t.url)}</a>
          <span style="color:var(--muted);margin-left:6px">（手機開啟後請輸入 .cf_proxy_token 通關密碼）</span>
        </div>
        <button class="btn" style="padding:4px 10px;font-size:12px" onclick="copyTunnelUrl('${esc(t.url)}')">複製網址</button>
      `;
    } else if (t.error) {
      bar.className = 'tunnel-bar show err';
      bar.innerHTML = `<div><strong>遠端通道狀態：</strong>${esc(t.error)}</div>`;
    } else {
      bar.className = 'tunnel-bar';
      bar.innerHTML = '';
    }
  }

  async function copyTunnelUrl(url) {
    try {
      await navigator.clipboard.writeText(url);
      alert('已複製手機遠端網址：\\n' + url);
    } catch (_) {
      prompt('請複製以下手機遠端網址：', url);
    }
  }

  async function toggleTunnel() {
    const btn = document.getElementById('tunnel-btn');
    if (btn) btn.disabled = true;
    try {
      const r = await fetch('/api/tunnel/toggle', { method: 'POST', cache: 'no-store' });
      const res = await r.json();
      if (latestData) {
        latestData.remoteTunnel = res.tunnel || res;
        renderTunnelBar(latestData);
      }
    } catch (e) {
      console.error(e);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function fetchSnapshot(forceRefresh) {
    const btn = document.getElementById('refresh-btn');
    if (forceRefresh) btn.disabled = true;
    try {
      const url = forceRefresh ? '/api/snapshot?refresh=1' : '/api/snapshot';
      const r = await fetch(url, { cache: 'no-store' });
      if (r.status === 401) {
        window.location.reload();
        return;
      }
      const data = await r.json();
      if (data.pollInterval) pollInterval = data.pollInterval;
      renderAll(data);
      nextTickAt = Date.now() + pollInterval * 1000;
    } catch (e) {
      console.error(e);
    } finally {
      if (forceRefresh) btn.disabled = false;
    }
  }

  function manualRefresh() { fetchSnapshot(true); }

  document.getElementById('notify-toggle').addEventListener('change', async (e) => {
    try {
      await fetch('/api/notify', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled: e.target.checked }),
      });
    } catch (_) {}
  });

  setInterval(() => {
    const left = Math.max(0, Math.ceil((nextTickAt - Date.now()) / 1000));
    document.getElementById('countdown-text').textContent = '下次巡檢：' + left + 's';
    if (left <= 0) {
      fetchSnapshot(false);
      nextTickAt = Date.now() + pollInterval * 1000;
    }
  }, 1000);

  fetchSnapshot(false);
</script>
</body>
</html>
"""


class DashboardController:
    """管理哨兵快照快取、背景定時巡檢、桌面通知與免費遠端通道開關"""

    def __init__(
        self,
        interval=60,
        notify_enabled=True,
        state_store=None,
        local_url=None,
        remote_token=None,
        tunnel_manager=None,
    ):
        self.interval = max(30, int(interval))
        self.notify_enabled = bool(notify_enabled)
        self.state_store = state_store or sentinel.SentinelStateStore()
        self.local_url = local_url or f"http://{DEFAULT_HOST}:{DEFAULT_PORT}"
        self._explicit_remote_token = remote_token
        self.tunnel_manager = tunnel_manager or remote_tunnel.QuickTunnelManager(local_url=self.local_url)
        self._lock = threading.Lock()
        self._snapshot = None
        self._stop_event = threading.Event()

    def get_remote_token(self):
        return remote_auth.load_proxy_token(explicit_token=self._explicit_remote_token)

    def get_tunnel_public_status(self):
        st = self.tunnel_manager.status()
        return {
            "ok": bool(st.get("ok")),
            "installed": bool(st.get("installed", True)),
            "running": bool(st.get("running")),
            "url": st.get("url"),
            "error": st.get("error"),
        }

    def start_tunnel(self, timeout=20.0):
        self.tunnel_manager.start(timeout=timeout)
        st = self.get_tunnel_public_status()
        if st.get("ok") and st.get("url"):
            sync_tunnel_url_to_worker(st["url"], self.get_remote_token())
        return st

    def stop_tunnel(self):
        self.tunnel_manager.stop()
        sync_tunnel_url_to_worker(None, self.get_remote_token())
        return self.get_tunnel_public_status()

    def toggle_tunnel(self):
        st = self.tunnel_manager.status()
        if st.get("running"):
            return self.stop_tunnel()
        return self.start_tunnel()

    def refresh_once(self, trigger_alerts=True):
        snap = sentinel.build_dashboard_snapshot(
            now_tw=datetime.now(sentinel.TZ_TW),
            state_store=self.state_store,
            notify=self.notify_enabled,
            trigger_alerts=trigger_alerts,
            include_candidates=True,
        )
        snap["notifyEnabled"] = self.notify_enabled
        snap["pollInterval"] = self.interval
        snap["newsMuseum"] = load_news_museum()
        snap["systemHealth"] = load_system_health()
        snap["remoteTunnel"] = self.get_tunnel_public_status()
        with self._lock:
            self._snapshot = snap
        return snap

    def get_snapshot(self, force_refresh=False):
        with self._lock:
            cached = self._snapshot
        if force_refresh or cached is None:
            return self.refresh_once(trigger_alerts=True)
        out = dict(cached)
        out["notifyEnabled"] = self.notify_enabled
        out["pollInterval"] = self.interval
        out["newsMuseum"] = load_news_museum()
        out["systemHealth"] = load_system_health()
        out["remoteTunnel"] = self.get_tunnel_public_status()
        return out

    def set_notify(self, enabled):
        self.notify_enabled = bool(enabled)

    def start_background_loop(self, auto_exit=False, on_auto_exit=None):
        def _worker():
            while not self._stop_event.is_set():
                now_tw = datetime.now(sentinel.TZ_TW)
                if auto_exit and not sentinel.is_within_sentinel_window(now_tw):
                    print("🛑 已離開平日 09:15–13:25 盤中安全監控窗，背景哨兵自動收工。")
                    self._stop_event.set()
                    if callable(on_auto_exit):
                        on_auto_exit()
                    break
                try:
                    self.refresh_once(trigger_alerts=True)
                except Exception as e:
                    print(f"[哨兵巡檢異常] {e}")
                self._stop_event.wait(self.interval)

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        return t

    def stop(self):
        self._stop_event.set()
        try:
            was_running = bool(self.tunnel_manager.status().get("running"))
            self.tunnel_manager.stop()
            if was_running:
                sync_tunnel_url_to_worker(None, self.get_remote_token())
        except Exception:
            pass


def make_handler(controller):
    class SentinelRequestHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _send_bytes(self, body, content_type, status=200, extra_headers=None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _read_body(self, max_bytes=4096):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return b""
            if length <= 0:
                return b""
            return self.rfile.read(min(length, max_bytes))

        def _remote_token(self):
            getter = getattr(controller, "get_remote_token", None)
            if callable(getter):
                return getter()
            return remote_auth.load_proxy_token()

        def _handle_logout(self):
            clear_cookie = remote_auth.build_clear_cookie_header(
                secure=remote_auth.is_https_request(self.headers)
            )
            self._send_bytes(
                b"",
                "text/plain; charset=utf-8",
                status=303,
                extra_headers={"Set-Cookie": clear_cookie, "Location": "/"},
            )

        def _require_auth(self, parsed_path):
            token = self._remote_token()
            if remote_auth.is_authorized_request(self.headers, self.client_address, token):
                return True
            if remote_auth.is_api_path(parsed_path):
                self._send_bytes(
                    remote_auth.build_unauthorized_json_bytes(),
                    "application/json; charset=utf-8",
                    status=401,
                )
                return False
            page = remote_auth.build_login_page_html(
                next_path=self.path,
                token_configured=bool(token),
            )
            self._send_bytes(page.encode("utf-8"), "text/html; charset=utf-8", status=401)
            return False

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/logout":
                self._handle_logout()
                return
            if not self._require_auth(parsed.path):
                return

            if parsed.path in ("/", "/index.html"):
                self._send_bytes(DASHBOARD_HTML.encode("utf-8"), "text/html; charset=utf-8")
                return
            if parsed.path == "/api/snapshot":
                qs = urllib.parse.parse_qs(parsed.query)
                force_refresh = qs.get("refresh", ["0"])[0] == "1"
                snap = dict(controller.get_snapshot(force_refresh=force_refresh))
                is_local = remote_auth.is_local_request(self.headers, self.client_address)
                snap["isLocal"] = is_local
                if not is_local:
                    snap.pop("remoteTunnel", None)
                body = json.dumps(snap, ensure_ascii=False).encode("utf-8")
                self._send_bytes(body, "application/json; charset=utf-8")
                return
            if parsed.path == "/api/tunnel/status":
                if not remote_auth.is_local_request(self.headers, self.client_address):
                    body = json.dumps({"ok": False, "error": "local_only"}, ensure_ascii=False).encode("utf-8")
                    self._send_bytes(body, "application/json; charset=utf-8", status=403)
                    return
                body = json.dumps(controller.get_tunnel_public_status(), ensure_ascii=False).encode("utf-8")
                self._send_bytes(body, "application/json; charset=utf-8")
                return
            self._send_bytes(b"Not Found", "text/plain; charset=utf-8", status=404)

        def do_POST(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/logout":
                self._handle_logout()
                return
            if parsed.path == "/login":
                token = self._remote_token()
                raw = self._read_body(max_bytes=4096)
                pwd, nxt = remote_auth.parse_login_body(raw, self.headers.get("Content-Type", ""))
                if not remote_auth.verify_password(pwd, token):
                    page = remote_auth.build_login_page_html(
                        error_msg="通關密碼錯誤，請重新輸入。",
                        next_path=nxt,
                        token_configured=bool(token),
                    )
                    self._send_bytes(page.encode("utf-8"), "text/html; charset=utf-8", status=401)
                    return
                cookie_hdr = remote_auth.build_set_cookie_header(
                    token,
                    secure=remote_auth.is_https_request(self.headers),
                )
                self._send_bytes(
                    b"",
                    "text/plain; charset=utf-8",
                    status=303,
                    extra_headers={"Set-Cookie": cookie_hdr, "Location": nxt},
                )
                return

            if not self._require_auth(parsed.path):
                return

            if parsed.path == "/api/notify":
                raw = self._read_body(max_bytes=2048) or b"{}"
                try:
                    payload = json.loads(raw.decode("utf-8"))
                    controller.set_notify(bool(payload.get("enabled", True)))
                except Exception:
                    pass
                body = json.dumps({"ok": True, "enabled": controller.notify_enabled}).encode("utf-8")
                self._send_bytes(body, "application/json; charset=utf-8")
                return
            if parsed.path == "/api/tunnel/toggle":
                if not remote_auth.is_local_request(self.headers, self.client_address):
                    body = json.dumps({"ok": False, "error": "local_only"}, ensure_ascii=False).encode("utf-8")
                    self._send_bytes(body, "application/json; charset=utf-8", status=403)
                    return
                st = controller.toggle_tunnel()
                body = json.dumps({"ok": st.get("ok", False), "tunnel": st}, ensure_ascii=False).encode("utf-8")
                self._send_bytes(body, "application/json; charset=utf-8")
                return
            self._send_bytes(b"Not Found", "text/plain; charset=utf-8", status=404)

    return SentinelRequestHandler


def should_exit_before_start(auto_exit, now_tw=None):
    """排程模式下（--auto-exit），若啟動當下非平日 09:15–13:25 監控窗，立即靜默結束不佔資源"""
    if not auto_exit:
        return False
    return not sentinel.is_within_sentinel_window(now_tw or datetime.now(sentinel.TZ_TW))


def main():
    parser = argparse.ArgumentParser(description="Meridian 白色極簡風本機盤中哨兵儀表板")
    parser.add_argument("--host", default=DEFAULT_HOST, help="監聽位址（預設 127.0.0.1）")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="監聽埠號（預設 8765）")
    parser.add_argument("--interval", type=int, default=60, help="自動巡檢間隔秒數（預設 60）")
    parser.add_argument("--no-browser", action="store_true", help="啟動時不自動開啟瀏覽器")
    parser.add_argument("--no-notify", action="store_true", help="預設關閉 Windows 桌面彈窗")
    parser.add_argument("--auto-exit", action="store_true", help="排程專用：非平日 09:15–13:25 自動靜默結束，13:25 後自動收工")
    parser.add_argument("--tunnel", action="store_true", help="啟動免費 Cloudflare Quick Tunnel 供手機遠端密碼登入檢視")
    args = parser.parse_args()

    if should_exit_before_start(args.auto_exit):
        return

    url = f"http://{args.host}:{args.port}/"
    if is_existing_dashboard_running(args.host, args.port):
        # 已有背景哨兵實例正在運作：手動啟動直接開瀏覽器並退出，排程啟動靜默退出
        if not args.no_browser:
            webbrowser.open(url)
        return

    controller = DashboardController(
        interval=args.interval,
        notify_enabled=not args.no_notify,
        local_url=f"http://{args.host}:{args.port}",
    )
    try:
        server = ExclusiveThreadingHTTPServer((args.host, args.port), make_handler(controller))
    except OSError:
        if not args.no_browser:
            webbrowser.open(url)
        return

    print("🛡️ 正在初始化 Meridian 盤中哨兵儀表板...")
    try:
        controller.refresh_once(trigger_alerts=True)
    except Exception as e:
        print(f"⚠️ 首次抓價異常（將由背景繼續重試）：{e}")
    controller.start_background_loop(
        auto_exit=args.auto_exit,
        on_auto_exit=lambda: threading.Thread(target=server.shutdown, daemon=True).start(),
    )

    print(f"✅ 白色極簡風儀表板已啟動：{url}")
    if args.tunnel:
        st = controller.start_tunnel()
        if st.get("ok") and st.get("url"):
            print(f"📱 手機遠端網址：{st['url']}（開啟後請輸入 .cf_proxy_token 通關密碼）")
        elif st.get("error"):
            print(f"⚠️ 遠端通道未啟用：{st['error']}")
    print("   關閉此視窗即可停止盤中哨兵（按 Ctrl+C 結束）。")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n🛑 已停止 Meridian 盤中哨兵儀表板。")
    finally:
        controller.stop()
        server.server_close()


if __name__ == "__main__":
    main()
