# Meridian 子午線 · Cloudflare Pages & Worker 免費部署指南

本目錄提供 **100% 免費、免綁卡** 的 Cloudflare 雙組件設定：
1. **Cloudflare Pages**：幫你的看板換上商用感新網址（例如 `https://meridian-tw.pages.dev`），GitHub 一推送就自動更新。
2. **Cloudflare Worker（`meridian-proxy`）**：安全保管你的 `FUGLE_API_KEY`，讓手機網頁版也能即時抓取富果報價與五檔價差（內建 15 秒邊緣快取＋`TWSE MIS → Yahoo` 三層備援），並提供 Cloudflare Workers AI 作為第 4 順位終極備援。

---

## 步驟一｜啟用商用感新網址（Cloudflare Pages，約 2 分鐘）

1. 登入 [Cloudflare Dashboard](https://dash.cloudflare.com/) → 左側選單 **Workers & Pages** → 點 **Create（建立）** → 切換至 **Pages** 分頁 → **Connect to Git**。
2. 選擇你的 GitHub 儲存庫 **`qw181112/tw-stock`**。
3. 專案設定填寫如下：
   - **Project name**：`meridian-tw`（網址即為 `https://meridian-tw.pages.dev`；若已被佔用可改 `meridian-desk`）
   - **Production branch**：`main`
   - **Framework preset**：`None`
   - **Build command**：留空
   - **Build output directory**：`/`（或留空）
4. 點 **Save and Deploy**，約 30 秒即可用新網址開啟 Meridian 子午線！

---

## 步驟二｜部署富果即時報價＋AI 備援 Worker（約 3 分鐘）

### 方法 A：使用指令一鍵部署（推薦，免手動貼碼）
於專案根目錄的 PowerShell 依序執行：

```powershell
cd cloudflare_worker
npx wrangler login
npx wrangler secret put FUGLE_API_KEY
npx wrangler secret put MERIDIAN_TOKEN
npx wrangler deploy
```

- `FUGLE_API_KEY`：貼上你原本的富果免費 API Key（即專案根目錄 `.fugle_key` 內容）。
- `MERIDIAN_TOKEN`：自己取一組好記的個人通關密碼（例如 `meridian2026xxxx`，防止外人盜用你的額度）。
- 部署完成後會印出專屬網址，例如：`https://meridian-proxy.<你的子網域>.workers.dev`。

### 方法 B：直接在 Cloudflare 網頁後台貼上
1. **Workers & Pages** → **Create** → **Workers** → 命名 `meridian-proxy` → **Deploy**。
2. 點 **Edit code**，將本目錄 `worker.js` 全文貼上並 **Save and Deploy**。
3. 回到該 Worker 的 **Settings → Variables and Secrets**，新增兩個 **Secret**：
   - `FUGLE_API_KEY`
   - `MERIDIAN_TOKEN`
4. 同頁 **Bindings → Add binding → Workers AI**，Variable name 填 `AI` 並儲存。

---

## 步驟三｜回到 Meridian 網頁綁定（10 秒完成）

1. 打開你的新網址 `https://meridian-tw.pages.dev`（或原 GitHub Pages）。
2. 點右上角 **雲端同步（設定）** → 捲到 **Cloudflare 即時報價與 AI 備援代理**：
   - 貼上 Worker 網址（例：`https://meridian-proxy.<你的子網域>.workers.dev`）
   - 填入剛才設定的個人通關密碼（`MERIDIAN_TOKEN`）
   - 點 **儲存並測試連線**，看到綠燈即大功告成！
3. 切到 **Tab 3 盤中助手**，輸入代號（如 `2330`）點「**即時價**」，手機就能立刻吃到跟電腦一樣的富果即時報價與五檔價差！

---

## 免費額度提醒
- **Cloudflare Pages**：不限流量、免費 SSL、免綁卡。
- **Cloudflare Workers**：每日 **100,000 次請求**（個人看盤遠遠用不完）。
- **Cloudflare Workers AI**：每日 **10,000 Neurons**（僅於 Gemini 3.5/3.8/4 全部忙碌或未設 Key 時才會自動啟用備援）。
