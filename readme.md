# Meridian 子午線 · 台股策略與紀律看板（v6.6.2）

[![CI Quality Gate](https://github.com/qw181112/tw-stock/actions/workflows/ci_tests.yml/badge.svg)](https://github.com/qw181112/tw-stock/actions/workflows/ci_tests.yml)
[![Daily TWSE Top 100 Scan](https://github.com/qw181112/tw-stock/actions/workflows/daily_scan.yml/badge.svg)](https://github.com/qw181112/tw-stock/actions/workflows/daily_scan.yml)
[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/qw181112/tw-stock/blob/main/research/meridian_backtest_colab.ipynb)

> **100% 免費、零月租、零主機費的台股個人投資助理。**  
> 每天自動幫你做完 **「盤前看風向 → 盤中算風險與盯盤 → 盤後自動選股與勝率追蹤」**，用客觀數據與交易紀律取代盤中憑感覺追高殺低。

🔗 **線上直接使用（Cloudflare Pages 主站）**：[https://meridian-tw.pages.dev/](https://meridian-tw.pages.dev/)（備援鏡像：[GitHub Pages](https://qw181112.github.io/tw-stock/)）

---

## 一眼看懂：這套系統每天幫你做什麼？

| 時段 | 幫你解決什麼問題 | 系統自動完成的事 |
| :--- | :--- | :--- |
| **盤前（07:50–08:35）** | 昨晚美股大漲大跌，今天開盤該積極還是保守？ | 自動抓取費半、台積電 ADR、輝達、匯率與國際財經快訊，給出**大盤風險溫度計**與建議持股區間。 |
| **盤中（09:00–13:30）** | 想買一檔股票，但不知道買幾股、最多會賠多少、有沒有踩雷？怕上班沒盯盤破線？ | **盤中檢查哨**輸入預算秒算可買股數、手續費、最大虧損與防雷紅綠燈；**本機盤中哨兵**每 60 秒巡檢持股防線，破線時電腦彈窗＋手機遠端即時查看。 |
| **盤後（16:15–18:00）** | 沒時間一檔一檔翻台股，也不知道這套選股到底準不準？ | 自動掃描上市前 100＋上櫃熱門 20 檔，篩出**穩健低接（策略 A）**與**強勢突破（策略 B）**名單、寄送彩色 Email 戰報，並**公開對照 0050 追蹤真實勝率**。 |

## 線上看板實機畫面（深色看盤風）

<table>
  <tr>
    <th width="50%" align="center">明日策略總表（溫度計＋雙策略選股卡）</th>
    <th width="50%" align="center">個股指標分析（真 K 線＋KD/RSI＋法人籌碼）</th>
  </tr>
  <tr>
    <td width="50%" align="center">
      <a href="./docs/screenshots/dashboard_overview.png">
        <img src="./docs/screenshots/dashboard_overview.png" alt="明日策略總表" width="100%" />
      </a>
    </td>
    <td width="50%" align="center">
      <a href="./docs/screenshots/stock_kline.png">
        <img src="./docs/screenshots/stock_kline.png" alt="個股真 K 線與法人籌碼" width="100%" />
      </a>
    </td>
  </tr>
</table>

---

## 五大功能分頁

### 1. 明日策略總表 — *一眼決定「明天要看哪幾檔、手上持股該留還是減碼」*
* **大盤風險溫度計（v5.0 廣度為底＋匯率扣分制）**：依 Top 120 站上 20MA 比例決定基準建議持股比例（`<20%` 15%–30%、`20–39%` 35%–50%、`40–59%` 55%–70%、`>=60%` 70%–85%），若 `USD/TWD >= 32.9` 下調 10%（最低鎖在 `10%–20%`），若匯率穩定且台指正價差 `> +30` 上調 5%，採 4 段離散軌道與垂直細指針呈現。
* **選股實測成績單（Pick Tracker 輕量摘要・v6.4–v6.5）**：由每日盤後 `pick_tracker.py` 自動產出超輕量 `pick_summary.json`（約 4 KB，手機秒開零額外 API），直接對照 `0050` 呈現 **策略 A 無警示 BUY 勝率／超額**、**策略 B（T+1 進場）勝率／超額** 與 **警示濾網避雷差距** 三組核心指標，支援一鍵切換 `v6.1 新制`／`全歷史` 與收合記憶，並內建「20 交易日養成期鎖定門檻」防呆提醒；**v6.5** 起與「盤後戰報摘要（三則速覽）＋ AI 總教練」一併預設收合（標題列保留養成進度與最新戰報時間），讓首屏聚焦於大盤溫度計、觀察清單與持股健檢。
* **AI 盤後總教練**：每天自動統整加權指數、近 3 日外資／投信動向、`BFI82U` 買賣明細、夜盤、市場廣度與國際美股／費半快訊，給出白話盤勢解讀與雙路線操作節奏。
* **雙策略觀察清單 + 一鍵匯入自選 + 持股健檢分流與移動停利（v6.2）**：自由切換「穩健低接」與「強勢突破」，一鍵將當日全分類前 10 檔同步至自選組合；持股健檢自動區分 **原型 ETF（永不停損）**、**穩健單 A（並列 ATR 防洗盤參考、破防逾 2% 急殺安全閥、觸及目標／60 日大量壓力／10MA 乖離 ≥+8% 減碼半倉、獲利 ≥+8% 或減半後防守上移成本保本）** 與 **突破單 B（跌破 5MA 減碼半倉拉保本、10MA 乖離 ≥+15% 過熱停利、跌破 10MA／關鍵紅 K 低點全出）**。

### 2. 我的持股 — *掌握真實資產損益與部位集中度*
* **資產儀表板**：顯示總投入成本、目前總市值、帳面未實現損益與報酬率，搭配 360° 空心配置圓餅圖（與左側持股卡色點／占比條同步，滑過卡片高亮對應切片，支援手續費折數與證交稅試算）。
* **直覺管理**：支援中文股名／代號搜尋加入、行內編輯股數與均價、拖曳排序與刪除（手機直向獨立舒展排版）；極小零股與主力部位分開解讀。
* **AI 持股組合體檢師**：一鍵分析整包持股的配置、重疊性、極小零股與再平衡方向。

### 3. 盤中助手 — *買前防衝動計算機＋一鍵直連盤中哨兵*
* **盤中檢查哨 ＆ 今日帶我走**：免設定 AI Key 即可當作盤中資金與風險計算機——支援全市場 1,800+ 檔代號／中文股名即時候選、自由填寫本金與預計投入金額，設定個人 Cloudflare 代理後可一鍵點「**即時價**」自動帶入富果三層即時報價與五檔價差提醒（`> 0.5%` 亮黃燈），秒算可買股數、手續費、防守價最大虧損、單檔／同族群佔比、處置／除息／60 日大量壓力提醒與紅綠燈判定；標題列另提供 **`盤中哨兵 ↗`**，電腦版直開本機儀表板（`127.0.0.1:8765`）、手機／遠端透過免費 KV 固定入口隱藏 POST 自動登入一鍵直達。
* **快速查價與 60 日走勢**：支援中文股名搜尋並連動上方檢查哨，提供 TradingView 風格十字準線、底部懸停日期膠囊、右側現價標籤與零股分批試算。

### 4. 大盤・匯率・指標（頁內雙模式切換・v6.5）— *看國際總經、查個股真 K 線與法人籌碼*
* **頁內雙模式切換（維持 5 主分頁）**：頂部提供 **`[ 總經與大盤 ]`** 與 **`[ 個股線圖與籌碼 ]`** 即時切換與目前檢視標的膠囊；從首頁、持股或自選點「看線圖」跳轉時，自動切至個股模式並捲回頁頂置頂顯示。
* **國際總經・美股半導體與財經快訊**：整合 6 大國際指標（費城半導體、台積電 ADR、輝達、那指期貨、美 10 年債殖利率、美元指數），並提供繁體中文近 48 小時精選財經快訊、外資借券（證交所 `TWT93U`）切換與一鍵「AI 1 分鐘懶人包」。
* **大盤與全市場籌碼圖表**：TradingView 風格加權指數（右側主軸＋底部 30% 融資柱）、近 15 日全市場三大法人買賣超圖表（強化 0 軸基準線）與證交所 `BFI82U` 今日買賣金額明細表。
* **個股真 K 線與動能圖（v6.0.1）**：支援中文股名即時候選、Enter 快速切換、`lightweight-charts` 真 K 線＋成交量＋可點擊均線開關＋雙圖同步縮放／平移／十字準線（含手機一鍵「查價」模式）。
* **個股三大法人籌碼 + AI 雙路線白話解讀**：預設自動載入近 5 日三大法人買賣超柱狀圖（可手動補抓 15 日明細），並依系統突破分級同時給出「穩健低接派」與「強勢追強派」白話建議。

### 5. 自選追蹤 — *分組追蹤口袋名單，一鍵匯入當日強股*
* **多投資組合管理**：支援新增、改名與刪除組合（行內二次確認＋至少保留 1 個組合防呆），並可一鍵同步今日「穩健低接」與「強勢飆股」前 10 檔。
* **一鍵跳轉個股指標 / AI 解讀**：每張自選卡片皆附帶 15 日迷你走勢圖、處置／除息小徽章與「個股指標 / AI」跳轉鈕。

---

## 選股邏輯與前端設計特色

* **雙策略選股架構（v5.0–v6.3 核心・上市 100 ＋ 上櫃 20）**：
  * **策略 A｜穩健低接（買黑不買紅）**：依支撐、均線（跌破 60MA 季線加重扣分防接刀）、KD/RSI、官方月營收年增率、流動性、近 5 日三大法人籌碼，以及 **v5.0 止跌承接濾網**（收紅 K 或長下影線 `>= 0.4` 加 5 分）綜合評分；單日急漲或 5 日累計大漲 `> +15%` 標記警示排後。
  * **策略 B｜強勢突破（正統突破 / 轉強候補分級）**：涵蓋上市前 100 與上櫃成交值前 20 熱門股，依多頭排列、量比、月營收成長、20 日高點位置與 **v5.0 金額制籌碼門檻**（近 5 日外資＋投信買超金額 `>= 3,000 萬元` 且達當日量 `1.5%` 占比）分級，消除高低價股偏差，嚴守 10 日線短線防守價。
  * **震盪市勝率強化（v6.1 零新 API 四端同步）**：新增 **大盤高波動震盪警戒**（近 5 日平均日振幅 `>= 1.8%`、單日 `>= 2.5%` 或大波動達 3 日時亮燈提醒 13:05 尾盤確認，不動原溫度計公式）、**相對大盤強弱度（`RS5` / `RS20`）** 溫和加減分（非 ETF 雙期領先／逆勢抗跌 `+6`、單期領先 `+3`、雙期弱勢 `-5`，不突破低量 59 分上限）、**策略 B 前波 60 日大量壓力過濾**（上方 `+0.5%–5%` 緊鄰蓋頭扣 8 分並標示 `⚠️ 緊鄰前波壓力` 排後）與 **ATR(14) 防洗盤參考防守價**（`現價 - 1.5×ATR` 與原防守價並列對照，`ATR% >= 5.5%` 提示高洗盤風險）。
  * **客觀補充指標與輕量防雷（v4.8–v6.3 零扣分獨立標記）**：全市場免費查表補齊上市櫃本益比 (`pe`)／殖利率 (`dy`)／股淨比 (`pb`)、今日除息 (`isExDivToday`)、**近 15 個交易日除息缺口追蹤 (`recentExDiv`，於持股健檢自動豁免除息貼息假破線警報)**、處置股 (`isDisposition`)、**無 PE／虧損股 (`isNoPe`)**、**個股融資接刀 (`isMarginKnife`，近 5 日法人賣超且融資逆勢大增)**、**當日強勢前 3 次族群風向 (`topSubSectors`)**、近 60 日大量壓力價 (`volPeak60`)、近 20 日關鍵長紅 K 低點 (`keyBullLow20`) 與證交所 `BFI82U` 三大法人買進／賣出／差額明細。
* **Meridian 精密極簡前端（v5.1–v6.0.1 全面換新）**：
  * **雙風格 × 深淺雙主題（共 4 種視覺組合）**：支援「**看盤風（TradingView / 富途桌面端）**」與「**極簡風（護眼曜石炭黑 / 純白）**」即時切換，搭配 `Geist` + `PingFang TC / Noto Sans TC` + `Geist Mono` 精品排印、全站單色線條 SVG 與 Vercel / Geist 32px 超薄行情列＋56px 滿高導覽列。
  * **TradingView `lightweight-charts` 真 K 線＋成交量（v6.0.1）**：個股技術圖升級為可滾輪縮放、左右拖曳的台股紅漲綠跌真 K 線＋底部 20% 成交量柱，搭配 `20MA / 60MA / 240MA` 左上角點擊開關、與 `KD/RSI` 副圖 100% 同步縮放／平移／十字準線；手機端支援單點釘選查價與一鍵「查價」單指滑動十字準線，遇 FinMind 限流時自動無痛降級為 90 天收盤折線圖。
  * **日夜護眼 + 隱私保護 + 台股配色**：一鍵隱私遮蔽金額與股數；全面採用台股「紅漲綠跌」規範，ETF（`00` 開頭）採長期配置與逢低加碼區間邏輯（永不設短線停損）。

---

## 零成本技術架構、自動化與品質把關

* **完全免費、無伺服器混合架構**：
  * 整合 **Cloudflare Pages / Workers / KV + GitHub Pages（備援）+ GitHub Actions + Google Sheets + Apps Script + Google AI Studio + TradingView Lightweight Charts**。
  * 前端主站託管於 Cloudflare Pages（GitHub Pages 同步備援），每日盤前／盤後自動掃描由 GitHub Actions 執行，個人持股與交易帳本雲端備份使用 Google Sheets / Apps Script；AI 解析採 BYOK 模式串接個人 Google AI Studio 免費層級金鑰，並可選配個人專屬免費 **Cloudflare Worker + KV 代理**（提供富果三層即時報價、Workers AI 第 4 順位免費備援與本機盤中哨兵固定入口）。
* **Google Sheets 跨裝置同步與自動帳本備份**：
  * 透過個人專屬 Apps Script 網址雙向同步網頁正式持股與自選組合（`SyncData` 分頁，內建 `A2:A4` 最近 3 版自動滾動備份防誤覆蓋），支援一鍵複製手機專屬同步連結；API Key 與本機快取絕不上傳雲端。
  * **個人交易帳本自動雲端備份（`TradeJournal` 分頁）**：每次記帳（`buy`/`sell`/`dividend`/`undo`/`config`）自動安全備份至獨立 `TradeJournal` 分頁（先 `journal_ping` 驗證，絕不影響 `SyncData`），搭配 `python trade_assistant.py backup / restore` 與 [RECOVERY_GUIDE.md](RECOVERY_GUIDE.md) 換機 5 分鐘即可完整復原。
* **每日雙時段彩色 Email 戰報與雙保險排程（Apps Script ＋ GitHub Actions）**：
  * **07:50 / 08:15 / 08:35 盤前國際總經刷新（`morning_global_brief.yml` ＋ GAS `triggerGithubMorningBrief` 多重備援）**：開盤前更新輕量 `global_brief.json`（約 6 KB），並於部署前通過契約閘門檢查。
  * **11:00 盤中戰情速報（`sendIntradayStockAlert`）**：透過證交所 MIS ＋ Yahoo Finance 並行即時報價比對持股與雙策略前 10。
  * **16:15 自動觸發掃盤（`triggerGithubDailyScan` ＋ `daily_scan.yml`）**：盤後先跑策略邏輯與指標費率單元測試，掃盤完成後再通過 **JSON 資料契約 Quality Gate**（檢查 Schema、數值有效性與最低安全檔數 `>= 60` 檔防限流洗版），全數綠燈才自動提交部署至 GitHub Pages。
  * **17:00–18:00 盤後戰報日報（`sendDailyStockReport`）**：內建 150 秒總時間安全上限與雲端選股延遲舊檔紅字警告，寄送含大盤摘要、`BFI82U` 拆分明細、分流持股健檢與集中度警示、雙策略精選與 AI 盤後點評的彩色 HTML 日報。
* **電腦端旗艦三維自動化（Python 標準庫，免安裝套件）**：
  * **`macro_news_brief.py`（平日 10:00）**：彙整國際財經快訊、美股半導體報價與 `TWT93U` 借券餘額並存為 `latest_macro_brief.md`。
  * **`intraday_check.py`（平日 11:00／13:00）**：盤中即時報價整合近 5 日法人、10MA 正乖離率過熱提醒與近 20 日關鍵長紅 K 低點，並自動存檔 `latest_intraday_brief.md` / `latest_close_brief.md`。
  * **`trade_assistant.py`（盤中帶你走／檢查哨與週報）**：提供 `guide`（含權值雙大哥 `2330`/`2454`、10MA 乖離與關鍵紅 K 低點）、`check <代號> <預算> [--price]`（0 延遲手動價、整股五檔價差防滑價提示、零股試算與 `-5%` 降速／`-10%` 熔斷紅綠燈檢核）、私密記帳與自動雲端備份（`backup`/`restore`）及每週五對比 `0050` 大盤之策略勝率週報。
  * **本機盤中即時哨兵與白色極簡儀表板（`fugle_quote.py` / `intraday_sentinel.py` / `sentinel_dashboard.py` / `sentinel_remote_auth.py` / `sentinel_tunnel.py`）**：雙擊 `啟動盤中哨兵.bat` 或執行 `python sentinel_dashboard.py` 即可於 `http://127.0.0.1:8765/` 開啟（免 Key 自動降級 TWSE MIS / Yahoo；放妥免費富果 `.fugle_key` 即升級真即時報價），支援 **手機直向卡片 RWD** 與 **HMAC-SHA256 `HttpOnly` Cookie 安全登入**；平日 `09:15–13:25` 無黑窗排程自動加上 `--tunnel` 開啟免費 Cloudflare Quick Tunnel 並同步至 `MERIDIAN_KV` 固定入口（13:25 收盤自動斷開清除），每 60 秒背景巡檢持股防線與大盤洗盤日，觸發時彈出 Windows High-DPI 置頂提醒卡（未點擊不消失），並內建「線上看板 ↗」雙向互跳與本機唯讀「消息博物館」頁籤。
  * **0 AI 額度一鍵全系統健康檢查器（`health_check.py` ＋ 哨兵內建「系統健檢」頁籤）**：執行 `python health_check.py` 或直接於本機／手機遠端盤中哨兵切換至「系統健檢」頁籤，免連網、零 AI 額度 1 秒內巡檢線上 JSON 新鮮度、`v6.1` 鎖定進度、本機帳本與憑證就位、Ollama 新聞庫及排程日誌健康狀態。
* **Gemini AI 模型與省額度機制**：
  * 預設優先順序為 **`gemini-3.5-flash-lite`（免費 500 次/天、約 4 秒快速回覆） → `gemini-3.8-flash` → `gemini-4-hydrogen`（備援）**，若三組皆忙碌且已設定個人 Cloudflare 代理，自動切換 **第 4 順位 Cloudflare Workers AI 免費備援（每日 10,000 Neurons）**，嚴禁退回舊世代（`1.5/2.0/2.5`）；同交易日、同標的與同持股組合自動讀取本機快取（0 重複呼叫）。
* **🛡️ 四層自動化測試與品質閘門（零外部框架依賴・`ci_tests.yml`，共 165 項：160 Python ＋ 5 Cloudflare Worker ＋ 前端靜態檢查）**：
  * 涵蓋 **策略核心邏輯層**（`tests/test_strategy_rules.py`）、**技術指標與稅費熔斷邊界層**（`tests/test_indicators_and_fees.py`）、**盤中哨兵、三層即時報價與遠端安全認證層**（`tests/test_intraday_sentinel.py`、`tests/test_sentinel_remote.py`）、**Cloudflare Worker 免費即時報價與 AI 備援代理層**（`tests/test_cloudflare_worker.js`，詳見 [cloudflare_worker/README.md](./cloudflare_worker/README.md)）、**靜態 JSON 資料契約閘門**（`tests/test_data_contracts.py`）與 **前端 SPA 語法／DOM ID 唯一性檢查**（`tests/verify_frontend.js`），完整測試設計見 [tests/TEST_STRATEGY.md](./tests/TEST_STRATEGY.md)。
* **📊 五年量價版量化回測（Google Colab 免費 CPU）**：
  * 點擊頁首 `Open in Colab` 徽章即可開啟 [meridian_backtest_colab.ipynb](./research/meridian_backtest_colab.ipynb)，完全獨立於線上系統與 `v6.1` 門檻。**已知限制**：免費歷史資料不含 5 年每日 T86 法人籌碼、月營收 YoY、融資接刀／處置股與台指期正價差，因此本回測正名為「量價版回測」（策略 B 主結論以「正統突破」為主、策略 A 附 75/80/85 分敏感度，並以每日動態 120 檔股池與等權基準緩解存活者偏差）。

> 詳細設定教學請見 [user_guide.md](user_guide.md)；換新電腦災難復原步驟請見 [RECOVERY_GUIDE.md](RECOVERY_GUIDE.md)。

## 免責聲明

本工具所提供之技術指標計算、數據整理與 AI 白話解讀僅供個人盤後復盤、盤中觀察與投資學習參考，**不構成任何買賣邀約或投資建議**；投資決策與風險請自行評估與承擔。

---

## License

This project is licensed under the [MIT License](LICENSE).
