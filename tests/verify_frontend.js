/**
 * Meridian 子午線 · 前端單檔 SPA (index.html) 靜態完整性檢查（純 Node 標準庫・零套件依賴）
 *
 * 驗證項目：
 * 1. 所有內嵌 <script> 區塊 JavaScript 語法 100% 合法（無漏括號或語法錯誤）
 * 2. 全站 HTML DOM ID 唯一無重複（避免 getElementById 綁定錯位）
 * 3. 三處顯示版號（Splash / 說明彈窗 / 設定彈窗）一致無殘留舊版號
 * 4. 關鍵容器與雙風格／雙分頁結構存在
 * 5. 嚴格禁止已淘汰的舊版 Gemini 模型名稱（1.5 / 2.0 / 2.5）
 * 6. 關鍵持股健檢函式 (isPrototypeEtf / evaluateHoldingHealthWeb) 執行期回歸測試
 */

const fs = require('fs');
const path = require('path');
const vm = require('vm');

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

// 6. 關鍵持股健檢函式執行期回歸測試（防 ReferenceError 如 holding is not defined）
function extractFunctionSource(source, fnName) {
  const start = source.indexOf(`function ${fnName}(`);
  if (start === -1) throw new Error(`找不到函式定義: ${fnName}`);
  const bodyOpen = source.indexOf('{', start);
  let depth = 0;
  for (let i = bodyOpen; i < source.length; i++) {
    const ch = source[i];
    if (ch === '{') depth++;
    else if (ch === '}') {
      depth--;
      if (depth === 0) return source.slice(start, i + 1);
    }
  }
  throw new Error(`函式大括號未閉合: ${fnName}`);
}

const mainScript = inlineScripts.reduce((a, b) => (b.length > a.length ? b : a), '');
const healthSandbox = { STOCK_META: {} };
vm.runInNewContext(
  `${extractFunctionSource(mainScript, 'isPrototypeEtf')}\n${extractFunctionSource(mainScript, 'evaluateHoldingHealthWeb')}`,
  healthSandbox
);
if (typeof healthSandbox.evaluateHoldingHealthWeb !== 'function') {
  throw new Error('evaluateHoldingHealthWeb 載入失敗');
}
// 6a. 原型 ETF vs 槓反 ETF
const etfRes = healthSandbox.evaluateHoldingHealthWeb(
  { code: '0050', avgCost: 180 },
  { name: '元大台灣50', sector: 'ETF' },
  { safeBuyLow: 175, safeBuyHigh: 185, maLong: 170, trendLabel: '多頭', maSummary: '站上季線', reasonText: '回測支撐' },
  null,
  182
);
if (etfRes.mode !== 'ETF') throw new Error(`0050 應判定為 ETF，實得 ${etfRes.mode}`);
if (healthSandbox.isPrototypeEtf('00631L', '元大台灣50正2', 'ETF')) {
  throw new Error('00631L 不應判定為原型 ETF');
}
// 6b. 非 ETF 個股：除息日前買進 → 應正常豁免除息貼息且無 ReferenceError
const exBeforeRes = healthSandbox.evaluateHoldingHealthWeb(
  { code: '2330', avgCost: 1000, strategy: 'STEADY', entryDate: '2026-12-10' },
  { name: '台積電', sector: '科技電子' },
  { stopLoss: 960, targetSell: 1120, ma10: 980 },
  { recentExDiv: { date: '2026-12-18', gap: 15 }, stopLoss: 960, targetSell: 1120 },
  950
);
if (exBeforeRes.label !== '除息貼息觀察中') {
  throw new Error(`除息前買進應豁免除息假破線，實得 ${exBeforeRes.label}`);
}
// 6c. 非 ETF 個股：除息日當天或之後買進 → 不可豁免除息假破線
const exAfterRes = healthSandbox.evaluateHoldingHealthWeb(
  { code: '2330', avgCost: 1000, strategy: 'STEADY', entryDate: '2026-12-18' },
  { name: '台積電', sector: '科技電子' },
  { stopLoss: 960, targetSell: 1120, ma10: 980 },
  { recentExDiv: { date: '2026-12-18', gap: 15 }, stopLoss: 960, targetSell: 1120 },
  950
);
if (exAfterRes.label === '除息貼息觀察中') {
  throw new Error('除息日當天買進不應豁免除息假破線');
}

console.log(
  `[FRONTEND_OK] version=${currentVer} | inlineScripts=${inlineScripts.length} | uniqueDomIds=${seen.size} | runtimeChecks=3`
);
