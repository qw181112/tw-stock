# Meridian 子午線 (`tw-stock`) 自動化測試策略與品質保證架構

> **受測系統**：Meridian 子午線 · 台股盤後復盤與紀律系統（v6.5）  
> **系統架構**：Python 盤後掃盤與回測 ETL ＋ GitHub Actions 雙時段排程 ＋ 靜態 JSON 資料層 ＋ 單檔前端 SPA (`index.html`)  
> **核心工程原則**：**零第三方測試框架依賴**（純 Python 標準庫 `unittest` ＋ Node.js 標準庫靜態檢查），本機與雲端 CI 皆可在 **0.1 秒內離線完成驗證**，以最低維護成本守住「選股防雷、資金試算、每日排程上線、前端語法完整性」四大防線。

---

## 1. 測試金字塔與四大防線

| 防線層級 | 測試檔案 | 驗證目標與設計方法 | 執行時機 |
| :--- | :--- | :--- | :--- |
| **L1｜策略核心邏輯層** | `tests/test_strategy_rules.py` | 透過 `unittest.mock` 完全隔離 FinMind 網路請求，鎖定 **9 大核心投資規則**：RS 相對強弱不突破低量 59 分上限、近 15 日除息含息價假破線豁免、融資接刀高低價雙軌純標記、無 PE 虧損股與 ETF 區隔、策略 A/B 移動停利保本階梯、大盤溫度計匯率/價差 10%–85% 邊界、策略 B 3,000 萬＋1.5% 雙條件、前波壓力扣 8 分與 `pressureWarning` 獨立歸類、原型 ETF vs 槓反 ETF 停損分流。 | 每次 Push / PR ＋ 每日 16:17 掃盤前 |
| **L2｜底層算式與帳本層** | `tests/test_indicators_and_fees.py` | 採用**等價類劃分（EP）**與**邊界值分析（BVA）**，驗證 `calc_ma`、`calc_rsi`（平盤防除以零、單邊極值）、`calc_kd`（一字線防呆）、`calc_atr`，以及券商手續費折數與低消保底、證交稅（個股 `0.3%` vs ETF `0.1%`）、`-5.00% WARN` / `-10.00% HALT` 本金保護熔斷臨界點。 | 每次 Push / PR ＋ 每日 16:17 掃盤前 |
| **L3｜資料契約閘門（Data Quality Gate）** | `tests/test_data_contracts.py` | 直接對產出的 `top100.json`、`pick_summary.json`、`global_brief.json` 進行 Schema、型別、有限數值（阻絕 `NaN`/`Infinity`）、股號唯一性、匯率合理區間（`20–45`）、檔案輕量上限（`< 50 KB`）與**最低安全掃出檔數（`>= 60` 檔，防範外部 API 限流洗版）**檢查。 | 每次 Push / PR ＋ **每日 08:15 / 16:17 `git commit` 前強制把關** |
| **L4｜前端靜態完整性層** | `tests/verify_frontend.js` | 解析 `index.html` 內所有內嵌 `<script>` 執行 `new Function()` 語法編譯檢查、驗證全站 220+ 個 DOM `id` 唯一零重複、檢查三處版號同步一致，並阻擋已淘汰的舊版 AI 模型字串。 | 每次 Push / PR |
| **L5｜研究層（回測一致性與筆記本契約）** | `tests/test_backtest_engine.py`<br>`tests/test_research_notebook.py` | 1. 以 30 組合成日線情境 mock `scan_top100.requests.get`，逐欄位驗證回測引擎 `build_daily_signals()` 與線上 `analyze_stock()` 100% 一致；驗證增量 KD、無未來函數、防追高／漲跌停成交、整股／零股低消稅費、10 日去重、**0050 2025 年 1 拆 4** 與異常跳空排除、下載分批續傳與 A/B 輪流取。<br>2. 驗證 `research/meridian_backtest_colab.ipynb` 為合法 `nbformat 4`、所有程式碼 Cell 可 `ast.parse` 通過，且**零個人本機路徑、API Key、`.sync_url` 或帳本私密字串洩漏**。 | 每次 Push / PR（含 `research/**` 變更） |

---

## 2. 外部依賴隔離與零不穩定性（Zero Flakiness）

1. **單元測試 100% 離線可重現**：所有演算法與策略測試皆使用確定性數列與固定 Mock Fixture，不對 FinMind、TWSE、TPEx 或 Yahoo Finance 發起任何真實網路請求，即使在無網路或未安裝 `requests` 的環境亦能秒級通過。
2. **排程上線前強制閘門（Pre-Deploy Quality Gate）**：
   - **08:15 盤前排程（`morning_global_brief.yml`）**：產出 `global_brief.json` 後，必須通過 `TestGlobalBriefContract` 才允許提交推送。
   - **16:17 盤後排程（`daily_scan.yml`）**：掃盤前先通過 L1＋L2 邏輯測試；產出新資料後必須通過完整 `test_data_contracts.py` 閘門，**一旦外部資料源異常或限流導致檔數不足，立即中止部署以保護線上既有正常資料**。
3. **職責分離的 CI 觸發（`ci_tests.yml`）**：僅於程式碼（`**.py`、`index.html`、`tests/**`、Workflows）變更或 Pull Request 時觸發，避免與每日自動資料排程重複啟動runner。

---

## 3. 本機快速執行指令

無須安裝任何第三方測試套件，於專案根目錄直接執行：

```bash
# 1. 執行全套 Python 單元測試與 JSON 資料契約檢查
python -m unittest discover -s tests -v

# 2. 執行前端單檔 SPA 語法、DOM ID 唯一性與版號一致性檢查
node tests/verify_frontend.js
```

---

## 4. 線上真實缺陷轉回歸保護紀錄（Defect-to-Regression Log）

| 版本 | 真實痛點 / 潛在風險 | 根因分析（Root Cause） | 對應自動化回歸測試 |
| :--- | :--- | :--- | :--- |
| **v6.1** | 低流動性冷門股因大盤重挫觸發逆勢抗跌加分，恐誤闖觀察名單 | 新增 `RS` 加減分時若置於流動性封頂之後，會突破 59 分上限 | `TestRsBonusAndLowLiquidityCap.test_low_liquidity_cap_59_not_broken_by_rs_bonus` |
| **v6.3** | 個股除息日價格自然蒸發跌破均線／防守價，觸發假破線停損警報 | 技術面採未還原收盤價，未扣除近 15 日除息缺口 `gap` | `TestRecentExDivExemption` 雙策略含息價豁免與真破線對照測試 |
| **v6.3** | 高價股（千元級）融資接刀張數未達 400 張但實質散戶套牢金額龐大 | 單純以張數設門檻會產生高低價股偏差 | `TestMarginKnifeDualTrack` 驗證 `400 張` 或 `2,500 萬元` 雙軌門檻且純標記不扣分 |
| **v6.5** | 外部 API 尖峰限流若僅掃出極少數標的，直接推送將洗空線上策略總表 | 僅檢查非空陣列（`len > 0`）不足以防禦部分失敗（Partial Failure） | `TestTop100Contract.test_top100_items_volume_guard_and_field_types` 強制 `>= 60` 檔門檻 |
