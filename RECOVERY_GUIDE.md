# 《台股智能策略助手》新電腦 5 分鐘完整復原指南

> 本指南不含任何密碼、API Key 或私密網址，安全存放於 GitHub，換新電腦或硬碟故障時照著做即可 100% 滿血復活。

---

## 一、先放心：電腦壞了哪些東西「完全沒事」？
以下資料全部在雲端，電腦壞掉期間系統依然每天照常運作、照常寄日報信：
- **所有程式碼與網頁版**：GitHub（`https://github.com/qw181112/tw-stock`）
- **網頁版正式持股 & 自選清單**：你的私人 Google Sheets（`SyncData` 分頁）
- **20 萬實測帳戶交易帳本**：每次記帳已自動備份在同一個 Google Sheets（`TradeJournal` 分頁）
- **盤前快訊、盤後掃描、日報寄信**：GitHub Actions ＋ Google Apps Script 全自動雲端執行

---

## 二、新電腦 5 分鐘復原步驟

### 步驟 1：安裝基本工具
在新電腦裝好：
1. **Git**（https://git-scm.com/）
2. **Python 3.11+**（https://www.python.org/，安裝時勾選「Add Python to PATH」）
3. **Node.js LTS**（https://nodejs.org/，若要使用 `clasp` 自動推送 `.gs`）
4. **Antigravity**（用你的 Google 帳號登入）

### 步驟 2：把專案抓回本機
打開 PowerShell，選好要放專案的資料夾後執行：
```powershell
git clone https://github.com/qw181112/tw-stock.git 股票追蹤
cd 股票追蹤
```

### 步驟 3：找回你的 Google Sheets 同步網址並存成 `.sync_url`
1. 打開你的 Google Drive → 開啟你原本存持股的那份 Google 試算表。
2. 上方選單點 **擴充功能 → Apps Script** → 右上角 **部署 → 管理部署作業** → 複製「**網頁應用程式網址**」（`https://script.google.com/macros/s/.../exec`）。
3. 在專案根目錄建立一個純文字檔 `.sync_url`，把剛剛複製的網址貼進去存檔（只貼這一行網址即可）。

### 步驟 4：一行指令救回 20 萬實測帳本！
在專案資料夾的 PowerShell 執行：
```powershell
python trade_assistant.py restore
```
看到 `✅ 還原成功！` 就代表 `trade_journal.json`（所有持股、歷史成交、可動用資金）已 100% 救回！
接著跑一行驗證：
```powershell
python trade_assistant.py summary
```

### 步驟 5：恢復網頁版設定（10 秒）
1. 用瀏覽器打開 https://qw181112.github.io/tw-stock/
2. 點右上角 **「雲端同步」**：
   - 貼上步驟 3 複製的 Google Apps Script 網頁應用程式網址 → 按 **「從雲端拉取」**，正式持股與自選瞬間回來！
   - 登入 [Google AI Studio](https://aistudio.google.com/apikey) 複製你的 Gemini API Key 貼上存檔，AI 總教練與個股 AI 立刻恢復！

---

## 三、選配：在新電腦重建 Antigravity 專屬環境（5 分鐘）

### 1. 重新接上 Gmail 外掛（供專屬分析師唯讀盤前／盤後日報信）
- 在 Antigravity 左側 **Customizations → Marketplace** 點 **Gmail** 右邊的 **`+`** 安裝並登入帳號。
- 確認 `GEMINI.md` 內已包含「Gmail 外掛僅限唯讀」規範。

### 2. 重新登入 `clasp`（之後自動推 `.gs` 用）
```powershell
npm.cmd install -g @google/clasp
clasp.cmd login
```
授權畫面只需勾選最下面 1 項：**「建立及更新 Google Apps Script 專案」**。
接著從 Apps Script 編輯器左側齒輪「專案設定」複製你的 **指令碼 ID**，在專案資料夾執行：
```powershell
mkdir gas_clasp -Force
Set-Location gas_clasp
clasp.cmd clone <你的指令碼ID>
```

### 3. 重建 4 支本機自動化排程（用 Antigravity 一句話重建）
打開 Antigravity 指向 `股票追蹤` 資料夾，直接跟它說：
> 「請幫我依序建立 4 支台北時間（Asia/Taipei）平日排程：
> 1. 週一至週五 10:00：跑 `python macro_news_brief.py` 產出 1 分鐘懶人包
> 2. 週一至週五 11:00：跑 `python intraday_check.py` 與 `python trade_assistant.py summary`，並將戰報存成 `latest_intraday_brief.md`
> 3. 週一至週五 13:00：跑 `python intraday_check.py` 與 `python trade_assistant.py summary`，並將戰報存成 `latest_close_brief.md`
> 4. 每週五 17:30：跑 `python trade_assistant.py weekly` 產出 20 萬實測週報」

### 4. 重建「台股 20 萬盤中專屬分析師」對話
在 Antigravity 開一個新對話、釘選並改名為「台股 20 萬盤中專屬分析師」，第一句跟它說：
> 「請先讀取根目錄的 `GEMINI.md` 與 `PROJECT_MEMORY.md`，你是我的台股 20 萬實測盤中專屬分析師，請執行 `python trade_assistant.py summary` 確認我目前的帳本狀態。」

---

## 四、平時安心小檢查
- 每次執行 `trade_assistant.py buy / sell / dividend / undo / config` 後，只要看到 **`☁️ 已自動同步備份帳本至雲端 Google Sheets（TradeJournal 分頁）`** 就代表雲端已是最新狀態。
- 想隨時手動備份一次，執行：`python trade_assistant.py backup`。
