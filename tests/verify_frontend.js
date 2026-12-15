/**
 * Meridian 子午線 · 前端單檔 SPA (index.html) 靜態完整性檢查（純 Node 標準庫・零套件依賴）
 *
 * 驗證項目：
 * 1. 所有內嵌 <script> 區塊 JavaScript 語法 100% 合法（無漏括號或語法錯誤）
 * 2. 全站 HTML DOM ID 唯一無重複（避免 getElementById 綁定錯位）
 * 3. 三處顯示版號（Splash / 說明彈窗 / 設定彈窗）一致無殘留舊版號
 * 4. 關鍵容器與雙風格／雙分頁結構存在
 * 5. 嚴格禁止已淘汰的舊版 Gemini 模型名稱（1.5 / 2.0 / 2.5）
 */

const fs = require('fs');
const path = require('path');

const htmlPath = path.resolve(__dirname, '..', 'index.html');
const html = fs.readFileSync(htmlPath, 'utf8');

// 1. 內嵌 JavaScript 語法編譯檢查
const inlineScripts = [...html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/gi)]
  .filter(m => !/\bsrc\s*=/i.test(m[0]))
  .map(m => m[1]);

if (inlineScripts.length === 0) {
  throw new Error('找不到任何內嵌 <script> 區塊');
}
inlineScripts.forEach((code, idx) => {
  try {
    new Function(code);
  } catch (err) {
    throw new Error(`內嵌 <script> #${idx + 1} 語法錯誤: ${err.message}`);
  }
});

// 2. HTML 主體 DOM ID 唯一性檢查
const htmlWithoutScripts = html.replace(/<script[\s\S]*?<\/script>/gi, '');
const ids = [...htmlWithoutScripts.matchAll(/\bid="([^"]+)"/g)].map(m => m[1]);
const seen = new Set();
const duplicates = new Set();
for (const id of ids) {
  if (seen.has(id)) duplicates.add(id);
  seen.add(id);
}
if (duplicates.size > 0) {
  throw new Error(`發現重複的 DOM ID: ${[...duplicates].join(', ')}`);
}

// 3. 版號一致性檢查（Splash "MERIDIAN · vX.Y" 與彈窗兩處 "<span>vX.Y</span>" 必須一致）
const splashMatch = html.match(/MERIDIAN\s*·\s*(v\d+\.\d+(?:\.\d+)?)/);
if (!splashMatch) {
  throw new Error('找不到 Splash 畫面版號 (MERIDIAN · vX.Y)');
}
const currentVer = splashMatch[1];
const spanVerMatches = [...html.matchAll(/<span>(v\d+\.\d+(?:\.\d+)?)<\/span>/g)].map(m => m[1]);
if (spanVerMatches.length < 2 || spanVerMatches.some(v => v !== currentVer)) {
  throw new Error(`版號不一致: Splash=${currentVer}, 彈窗版號=${JSON.stringify(spanVerMatches)}`);
}

// 4. 核心功能區塊存在性檢查
const requiredIds = [
  'panel-strategy',
  'panel-portfolio',
  'panel-search',
  'panel-indicators',
  'panel-watchlist',
  'pick-tracker-card',
  'strategy-brief-content',
  'ind-subtab-bar',
  'ind-macro-pane',
  'ind-stock-section',
  'indPriceChart',
  'indOscChart',
];
for (const reqId of requiredIds) {
  if (!seen.has(reqId)) {
    throw new Error(`缺少關鍵 DOM 容器 #${reqId}`);
  }
}

// 5. 禁用舊版 Gemini 模型防護
if (/gemini-(?:1\.5|2\.0|2\.5)/i.test(html)) {
  throw new Error('偵測到已禁用的舊版 Gemini 模型字串 (1.5 / 2.0 / 2.5)');
}

console.log(
  `[FRONTEND_OK] version=${currentVer} | inlineScripts=${inlineScripts.length} | uniqueDomIds=${seen.size}`
);
