"""Meridian 子午線 · 家庭總曝險穿透速算模組（純 Python 標準庫）。

功能說明：
合併使用者「每月 3 萬台股定期定額（0050 1.8 萬＋0056/00878/00919 各 4 千）」
與「20 萬主動帳戶（可設為 70/30 台美配置或 80/20 核心衛星配置）」，
依公開成分股約略權重估算穿透後之：
1. 台積電（2330）總占比
2. 台灣半導體族群總占比
3. 單一台幣資產總占比（與美元／美股分散占比）

預設輸出 3 組規模情境對照表（起跑期 0 元／滿 1 年 36 萬／滿 3 年 108 萬），
亦支援傳入自訂庫存金額重算。文案嚴格避免使用「現金水位」一詞。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

__all__ = [
    "DEFAULT_ETF_EXPOSURE_WEIGHTS",
    "DEFAULT_DCA_MONTHLY_PLAN",
    "DEFAULT_SCENARIOS",
    "calc_household_exposure",
    "build_household_exposure_scenarios",
    "format_household_exposure_markdown",
]

# 依 2026 年各 ETF 公開前十大與產業配置之保守代表性權重（可於呼叫端覆寫更新）
DEFAULT_ETF_EXPOSURE_WEIGHTS: Dict[str, Dict[str, float]] = {
    "0050": {"tsmc": 0.56, "semi": 0.65, "twd": 1.00},
    "0056": {"tsmc": 0.00, "semi": 0.24, "twd": 1.00},
    "00878": {"tsmc": 0.00, "semi": 0.22, "twd": 1.00},
    "00919": {"tsmc": 0.00, "semi": 0.36, "twd": 1.00},
    # 美股代理（00646 / SPY 或 00662 / QQQ）：非台幣資產（美元曝險），含少量美股半導體（NVDA/AVGO/AMD 等）
    "US_SPY": {"tsmc": 0.00, "semi": 0.11, "twd": 0.00},
    "US_QQQ": {"tsmc": 0.00, "semi": 0.20, "twd": 0.00},
    # 台股月營收個股衛星（保守估計其中約 30% 落於半導體供應鏈，100% 台幣資產）
    "TW_SAT": {"tsmc": 0.05, "semi": 0.30, "twd": 1.00},
}

# 每月 30,000 元定期定額配置比例
DEFAULT_DCA_MONTHLY_PLAN: Dict[str, float] = {
    "0050": 18_000.0,
    "0056": 4_000.0,
    "00878": 4_000.0,
    "00919": 4_000.0,
}

# 分析師核定 3 組標準規模情境（定期定額累計庫存金額）
DEFAULT_SCENARIOS: Tuple[Tuple[str, float], ...] = (
    ("情境 1｜起跑期（定額 0 萬＋主動 20 萬）", 0.0),
    ("情境 2｜滿 1 年（定額 36 萬＋主動 20 萬）", 360_000.0),
    ("情境 3｜滿 3 年（定額 108 萬＋主動 20 萬）", 1_080_000.0),
)


def calc_household_exposure(
    dca_total_twd: float,
    active_capital_twd: float = 200_000.0,
    active_tw_core_weight: float = 0.70,
    active_us_weight: float = 0.30,
    active_sat_weight: float = 0.00,
    us_proxy: str = "US_QQQ",
    dca_monthly_plan: Optional[Dict[str, float]] = None,
    etf_weights: Optional[Dict[str, Dict[str, float]]] = None,
    custom_dca_holdings: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """計算單一情境下家庭總投資部位之穿透曝險（台積電／半導體／單一台幣資產占比）。"""
    weights = etf_weights or DEFAULT_ETF_EXPOSURE_WEIGHTS
    plan = dca_monthly_plan or DEFAULT_DCA_MONTHLY_PLAN

    # 1) 定期定額庫存拆解
    if custom_dca_holdings is not None:
        dca_alloc = {k: max(0.0, float(v)) for k, v in custom_dca_holdings.items()}
        dca_sum = sum(dca_alloc.values())
    else:
        dca_sum = max(0.0, float(dca_total_twd))
        plan_sum = sum(max(0.0, float(v)) for v in plan.values())
        dca_alloc = {
            k: (dca_sum * (max(0.0, float(v)) / plan_sum) if plan_sum > 0 else 0.0)
            for k, v in plan.items()
        }

    # 2) 主動帳戶拆解（正規化權重）
    act_cap = max(0.0, float(active_capital_twd))
    w_sum = max(0.0, float(active_tw_core_weight)) + max(0.0, float(active_us_weight)) + max(0.0, float(active_sat_weight))
    if w_sum > 0:
        w_tw = max(0.0, float(active_tw_core_weight)) / w_sum
        w_us = max(0.0, float(active_us_weight)) / w_sum
        w_sat = max(0.0, float(active_sat_weight)) / w_sum
    else:
        w_tw, w_us, w_sat = 1.0, 0.0, 0.0

    us_key = us_proxy if us_proxy in weights else "US_QQQ"
    holdings_twd: Dict[str, float] = dict(dca_alloc)
    holdings_twd["0050"] = holdings_twd.get("0050", 0.0) + act_cap * w_tw
    holdings_twd[us_key] = holdings_twd.get(us_key, 0.0) + act_cap * w_us
    if w_sat > 0:
        holdings_twd["TW_SAT"] = holdings_twd.get("TW_SAT", 0.0) + act_cap * w_sat

    total_assets = dca_sum + act_cap
    if total_assets <= 0:
        return {
            "total_assets_twd": 0.0,
            "dca_total_twd": 0.0,
            "active_capital_twd": 0.0,
            "tsmc_twd": 0.0,
            "tsmc_pct": 0.0,
            "semi_twd": 0.0,
            "semi_pct": 0.0,
            "twd_asset_twd": 0.0,
            "twd_asset_pct": 0.0,
            "usd_asset_pct": 0.0,
        }

    tsmc_twd = 0.0
    semi_twd = 0.0
    twd_twd = 0.0
    for code, amt in holdings_twd.items():
        w = weights.get(code, {"tsmc": 0.0, "semi": 0.0, "twd": 1.0})
        tsmc_twd += amt * float(w.get("tsmc", 0.0))
        semi_twd += amt * float(w.get("semi", 0.0))
        twd_twd += amt * float(w.get("twd", 1.0))

    twd_pct = round((twd_twd / total_assets) * 100.0, 2)
    return {
        "total_assets_twd": round(total_assets, 2),
        "dca_total_twd": round(dca_sum, 2),
        "active_capital_twd": round(act_cap, 2),
        "tsmc_twd": round(tsmc_twd, 2),
        "tsmc_pct": round((tsmc_twd / total_assets) * 100.0, 2),
        "semi_twd": round(semi_twd, 2),
        "semi_pct": round((semi_twd / total_assets) * 100.0, 2),
        "twd_asset_twd": round(twd_twd, 2),
        "twd_asset_pct": twd_pct,
        "usd_asset_pct": round(max(0.0, 100.0 - twd_pct), 2),
    }


def build_household_exposure_scenarios(
    active_capital_twd: float = 200_000.0,
    scenarios: Sequence[Tuple[str, float]] = DEFAULT_SCENARIOS,
) -> List[Dict[str, Any]]:
    """輸出 3 組規模情境下，主動帳戶採「70/30 (0050/QQQ)」與「56/24/20 (核心+衛星)」之對照。"""
    rows: List[Dict[str, Any]] = []
    for label, dca_amt in scenarios:
        res_core = calc_household_exposure(
            dca_total_twd=dca_amt,
            active_capital_twd=active_capital_twd,
            active_tw_core_weight=0.70,
            active_us_weight=0.30,
            active_sat_weight=0.00,
            us_proxy="US_QQQ",
        )
        res_blend = calc_household_exposure(
            dca_total_twd=dca_amt,
            active_capital_twd=active_capital_twd,
            active_tw_core_weight=0.56,
            active_us_weight=0.24,
            active_sat_weight=0.20,
            us_proxy="US_QQQ",
        )
        rows.append({
            "scenario": label,
            "core_70_30": res_core,
            "blend_80_20": res_blend,
        })
    return rows


def format_household_exposure_markdown(
    scenario_rows: Sequence[Dict[str, Any]],
) -> str:
    """將家庭總曝險 3 組規模對照表輸出為繁體中文 Markdown。"""
    lines = [
        "### 家庭總曝險穿透速算（合併每月 3 萬台股定額＋20 萬主動帳戶）",
        "- **定期定額結構**：每月 30,000 元（`0050` 1.8 萬 60% ＋ `0056`/`00878`/`00919` 各 4 千 13.3%）。",
        "- **穿透權重假設**：`0050`（台積電 56% / 半導體 65%）、`0056`（半導體 24%）、`00878`（半導體 22%）、`00919`（半導體 36%）、美股代理（非台幣美元資產）。",
        "",
        "| 規模情境 | 主動帳戶配置 | 總資產(萬) | 台積電穿透占比 | 半導體族群占比 | 單一台幣資產占比 | 美元分散占比 |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in scenario_rows:
        sc = row["scenario"]
        for cfg_label, key in (("70/30 台美核心", "core_70_30"), ("80/20 核心+衛星", "blend_80_20")):
            d = row[key]
            lines.append(
                f"| {sc} | {cfg_label} | {d['total_assets_twd']/10000.0:.1f} 萬 | "
                f"{d['tsmc_pct']:.1f}% | {d['semi_pct']:.1f}% | "
                f"{d['twd_asset_pct']:.1f}% | {d['usd_asset_pct']:.1f}% |"
            )
    return "\n".join(lines)
