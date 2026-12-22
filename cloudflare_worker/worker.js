/**
 * Meridian 子午線 · Cloudflare Worker 專屬免費代理（零外部依賴）
 *
 * 功能：
 * 1. GET  /api/health              -> 健檢與設定狀態（絕不外洩金鑰）
 * 2. GET  /api/quote?symbol=2330   -> 三層免費即時報價（Fugle 富果 -> TWSE MIS -> Yahoo Finance）
 *                                     含 15 秒 Edge 快取與五檔買賣價差計算
 * 3. POST /api/ai                  -> Cloudflare Workers AI 免費第 4 順位終極備援（10,000 Neurons/日）
 *
 * 安全性與合規：
 * - 所有受保護端點強制核對 X-Meridian-Token（與 Worker Secret MERIDIAN_TOKEN 比對），
 *   確保 FUGLE_API_KEY 與 Workers AI 額度僅限本人使用、絕不對外轉售或公開濫用。
 * - CORS 白名單僅開放 GitHub Pages、Cloudflare Pages (*.pages.dev) 與本機 localhost。
 */

const FUGLE_QUOTE_URL = 'https://api.fugle.tw/marketdata/v1.0/stock/intraday/quote/';
const TWSE_MIS_URL = 'https://mis.twse.com.tw/stock/api/getStockInfo.jsp';
const YAHOO_CHART_URL = 'https://query1.finance.yahoo.com/v8/finance/chart/';

const CACHE_TTL_SEC = 15;
const SYMBOL_RE = /^[A-Z0-9]{4,8}$/;

function safeFloat(val, fallback = null) {
  if (val === null || val === undefined || val === '' || val === '-') return fallback;
  const n = Number(String(val).replace(/,/g, '').trim());
  return Number.isFinite(n) ? n : fallback;
}

function round2(n) {
  return Math.round(n * 100) / 100;
}

function isAllowedOrigin(origin, env) {
  if (!origin) return true;
  try {
    const u = new URL(origin);
    const host = u.hostname.toLowerCase();
    if (host === 'qw181112.github.io') return true;
    if (host.endsWith('.pages.dev')) return true;
    if (host === 'localhost' || host === '127.0.0.1') return true;
    if (env && env.ALLOWED_ORIGINS) {
      const extras = String(env.ALLOWED_ORIGINS)
        .split(',')
        .map(s => s.trim().toLowerCase())
        .filter(Boolean);
      if (extras.includes(origin.toLowerCase()) || extras.includes(host)) return true;
    }
  } catch (_) {
    return false;
  }
  return false;
}

function buildCorsHeaders(origin, env) {
  const allow = origin && isAllowedOrigin(origin, env) ? origin : 'https://meridian-tw.pages.dev';
  return {
    'Access-Control-Allow-Origin': allow,
    'Access-Control-Allow-Methods': 'GET, POST, DELETE, OPTIONS',
    'Access-Control-Allow-Headers': 'Content-Type, X-Meridian-Token',
    'Access-Control-Max-Age': '86400',
    'Vary': 'Origin',
  };
}

function jsonResponse(payload, status, origin, env, extraHeaders = {}) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: {
      'Content-Type': 'application/json; charset=utf-8',
      ...buildCorsHeaders(origin, env),
      ...extraHeaders,
    },
  });
}

function timingSafeEqual(a, b) {
  const sa = String(a || '');
  const sb = String(b || '');
  if (!sa || !sb || sa.length !== sb.length) return false;
  let diff = 0;
  for (let i = 0; i < sa.length; i++) {
    diff |= sa.charCodeAt(i) ^ sb.charCodeAt(i);
  }
  return diff === 0;
}

function checkAuth(request, env) {
  const expected = String((env && env.MERIDIAN_TOKEN) || '').trim();
  if (!expected) {
    return { ok: false, status: 503, error: '尚未於 Cloudflare Secrets 設定 MERIDIAN_TOKEN' };
  }
  const url = new URL(request.url);
  const provided = String(
    request.headers.get('X-Meridian-Token') || url.searchParams.get('token') || ''
  ).trim();
  if (!timingSafeEqual(provided, expected)) {
    return { ok: false, status: 401, error: '通關密碼（Token）錯誤或未提供' };
  }
  return { ok: true };
}

function formatTwTimeFromEpoch(rawTs, dateStr = '') {
  const tsVal = safeFloat(rawTs);
  if (tsVal && tsVal > 0) {
    let ms = tsVal;
    if (tsVal > 1e14) ms = tsVal / 1e3; // microseconds -> ms
    else if (tsVal < 1e11) ms = tsVal * 1e3; // seconds -> ms
    try {
      const dt = new Date(ms);
      if (!Number.isNaN(dt.getTime())) {
        const parts = new Intl.DateTimeFormat('zh-TW', {
          timeZone: 'Asia/Taipei',
          month: '2-digit',
          day: '2-digit',
          hour: '2-digit',
          minute: '2-digit',
          second: '2-digit',
          hour12: false,
        }).formatToParts(dt);
        const m = {};
        for (const p of parts) m[p.type] = p.value;
        return `${m.month}/${m.day} ${m.hour}:${m.minute}:${m.second}`;
      }
    } catch (_) {}
  }
  const d = String(dateStr || '').trim();
  return d.length >= 10 ? d.slice(5).replace('-', '/') : d;
}

function extractTopBookPrice(bookList) {
  if (!Array.isArray(bookList)) return null;
  for (const entry of bookList) {
    if (entry && typeof entry === 'object') {
      const p = safeFloat(entry.price);
      if (p && p > 0) return round2(p);
    }
  }
  return null;
}

function calcSpreadPct(bestBid, bestAsk) {
  if (!bestBid || !bestAsk || bestBid <= 0 || bestAsk <= 0 || bestAsk < bestBid) return null;
  const mid = (bestBid + bestAsk) / 2;
  return mid > 0 ? round2(((bestAsk - bestBid) / mid) * 100) : null;
}

export function parseFuglePayload(data, symbolHint = '') {
  if (!data || typeof data !== 'object') return null;
  const code = String(data.symbol || symbolHint || '').trim().toUpperCase();
  if (!code) return null;

  const name = String(data.name || code).trim();
  let prev = safeFloat(data.referencePrice);
  if (!prev || prev <= 0) prev = safeFloat(data.previousClose);

  const bestBid = extractTopBookPrice(data.bids);
  const bestAsk = extractTopBookPrice(data.asks);

  let usedBook = false;
  let price = safeFloat(data.lastPrice);
  if (!price || price <= 0) price = safeFloat(data.closePrice);
  if (!price || price <= 0) {
    if (bestBid && bestAsk) {
      price = bestBid;
      usedBook = true;
    } else if (bestBid) {
      price = bestBid;
      usedBook = true;
    } else if (bestAsk) {
      price = bestAsk;
      usedBook = true;
    } else if (prev && prev > 0) {
      price = prev;
    }
  }
  if (!price || price <= 0) return null;

  const openP = safeFloat(data.openPrice);
  let highP = safeFloat(data.highPrice);
  let lowP = safeFloat(data.lowPrice);
  if (!highP || highP <= 0) highP = price;
  if (!lowP || lowP <= 0) lowP = price;

  let diff = safeFloat(data.change);
  if (diff === null) diff = prev && prev > 0 ? price - prev : 0;
  let chgPct = safeFloat(data.changePercent);
  if (chgPct === null) chgPct = prev && prev > 0 ? (diff / prev) * 100 : 0;

  const totalObj = data.total && typeof data.total === 'object' ? data.total : {};
  const volLots = safeFloat(totalObj.tradeVolume, 0) || 0;

  const isTrial = Boolean(data.isTrial);
  const rawTs = data.lastUpdated || data.closeTime || data.lastTime;
  const quoteTime = formatTwTimeFromEpoch(rawTs, data.date || '');

  const source = isTrial
    ? 'Fugle 富果試撮'
    : usedBook
      ? 'Fugle 富果五檔即時'
      : 'Fugle 富果即時';

  return {
    code,
    name,
    price: round2(price),
    prevClose: prev && prev > 0 ? round2(prev) : null,
    open: openP && openP > 0 ? round2(openP) : null,
    high: round2(highP),
    low: round2(lowP),
    diff: round2(diff),
    chgPct: round2(chgPct),
    volLots: Math.round(volLots),
    bestBid,
    bestAsk,
    spreadPct: calcSpreadPct(bestBid, bestAsk),
    quoteTime,
    isTrial,
    source,
  };
}

async function fetchFromFugle(symbol, apiKey) {
  if (!apiKey) return null;
  const resp = await fetch(`${FUGLE_QUOTE_URL}${encodeURIComponent(symbol)}`, {
    headers: {
      'X-API-KEY': apiKey,
      'Accept': 'application/json',
      'User-Agent': 'Mozilla/5.0 (Meridian-Cloudflare-Proxy)',
    },
  });
  if (!resp.ok) return null;
  const data = await resp.json();
  return parseFuglePayload(data, symbol);
}

function parseFirstBook(strVal) {
  if (!strVal) return null;
  const first = String(strVal).split('_')[0];
  const n = safeFloat(first);
  return n && n > 0 ? round2(n) : null;
}

async function fetchFromTwseMis(symbol) {
  const exCh = symbol === 'IX0001'
    ? 'tse_t00.tw'
    : `tse_${symbol}.tw|otc_${symbol}.tw`;
  const resp = await fetch(`${TWSE_MIS_URL}?ex_ch=${encodeURIComponent(exCh)}&json=1&delay=0`, {
    headers: {
      'User-Agent': 'Mozilla/5.0 (Meridian-Cloudflare-Proxy)',
      'Referer': 'https://mis.twse.com.tw/stock/fibest.jsp',
    },
  });
  if (!resp.ok) return null;
  const data = await resp.json();
  const arr = Array.isArray(data && data.msgArray) ? data.msgArray : [];
  for (const row of arr) {
    const prev = safeFloat(row.y);
    const bestBid = parseFirstBook(row.b);
    const bestAsk = parseFirstBook(row.a);
    let price = safeFloat(row.z);
    let usedBook = false;
    if (!price || price <= 0) {
      if (bestBid) { price = bestBid; usedBook = true; }
      else if (bestAsk) { price = bestAsk; usedBook = true; }
      else if (prev && prev > 0) { price = prev; }
    }
    if (!price || price <= 0) continue;
    const diff = prev && prev > 0 ? price - prev : 0;
    const chgPct = prev && prev > 0 ? (diff / prev) * 100 : 0;
    const dStr = String(row.d || '');
    const tStr = String(row.t || '');
    const qTime = dStr.length === 8
      ? `${dStr.slice(4, 6)}/${dStr.slice(6, 8)} ${tStr}`.trim()
      : tStr;
    return {
      code: symbol,
      name: String(row.n || symbol).trim(),
      price: round2(price),
      prevClose: prev && prev > 0 ? round2(prev) : null,
      open: safeFloat(row.o),
      high: safeFloat(row.h) || round2(price),
      low: safeFloat(row.l) || round2(price),
      diff: round2(diff),
      chgPct: round2(chgPct),
      volLots: Math.round(safeFloat(row.v, 0) || 0),
      bestBid,
      bestAsk,
      spreadPct: calcSpreadPct(bestBid, bestAsk),
      quoteTime: qTime,
      isTrial: false,
      source: usedBook ? 'TWSE MIS 五檔備援' : 'TWSE MIS 即時備援',
    };
  }
  return null;
}

async function fetchFromYahoo(symbol) {
  const candidates = symbol === 'IX0001'
    ? ['^TWII']
    : [`${symbol}.TW`, `${symbol}.TWO`];
  for (const ySym of candidates) {
    try {
      const resp = await fetch(`${YAHOO_CHART_URL}${encodeURIComponent(ySym)}?interval=1d&range=2d`, {
        headers: { 'User-Agent': 'Mozilla/5.0 (Meridian-Cloudflare-Proxy)' },
      });
      if (!resp.ok) continue;
      const data = await resp.json();
      const meta = data && data.chart && data.chart.result && data.chart.result[0] && data.chart.result[0].meta;
      if (!meta) continue;
      const price = safeFloat(meta.regularMarketPrice);
      const prev = safeFloat(meta.chartPreviousClose) || safeFloat(meta.previousClose);
      if (!price || price <= 0) continue;
      const diff = prev && prev > 0 ? price - prev : 0;
      const chgPct = prev && prev > 0 ? (diff / prev) * 100 : 0;
      return {
        code: symbol,
        name: String(meta.shortName || symbol).trim(),
        price: round2(price),
        prevClose: prev && prev > 0 ? round2(prev) : null,
        open: safeFloat(meta.regularMarketOpen),
        high: safeFloat(meta.regularMarketDayHigh) || round2(price),
        low: safeFloat(meta.regularMarketDayLow) || round2(price),
        diff: round2(diff),
        chgPct: round2(chgPct),
        volLots: Math.round((safeFloat(meta.regularMarketVolume, 0) || 0) / 1000),
        bestBid: null,
        bestAsk: null,
        spreadPct: null,
        quoteTime: formatTwTimeFromEpoch(meta.regularMarketTime),
        isTrial: false,
        source: 'Yahoo Finance 備援',
      };
    } catch (_) {}
  }
  return null;
}

async function handleQuote(request, env, ctx, origin) {
  const auth = checkAuth(request, env);
  if (!auth.ok) return jsonResponse({ ok: false, error: auth.error }, auth.status, origin, env);

  const url = new URL(request.url);
  const symbol = String(url.searchParams.get('symbol') || '').trim().toUpperCase();
  if (!SYMBOL_RE.test(symbol)) {
    return jsonResponse({ ok: false, error: '代號格式錯誤（需為 4–8 碼英數字）' }, 400, origin, env);
  }

  // Edge Cache（依 symbol 快取 15 秒，保護 Fugle 60 次/分免費額度）
  const cache = typeof caches !== 'undefined' ? caches.default : null;
  const cacheKey = new Request(`https://meridian-cache.internal/quote/${symbol}`);
  if (cache) {
    const cached = await cache.match(cacheKey);
    if (cached) {
      const body = await cached.text();
      return new Response(body, {
        status: 200,
        headers: {
          'Content-Type': 'application/json; charset=utf-8',
          'X-Meridian-Cache': 'HIT',
          ...buildCorsHeaders(origin, env),
        },
      });
    }
  }

  let quote = null;
  try {
    quote = await fetchFromFugle(symbol, env && env.FUGLE_API_KEY);
  } catch (_) {}
  if (!quote) {
    try {
      quote = await fetchFromTwseMis(symbol);
    } catch (_) {}
  }
  if (!quote) {
    try {
      quote = await fetchFromYahoo(symbol);
    } catch (_) {}
  }

  if (!quote) {
    return jsonResponse({ ok: false, error: `查無 ${symbol} 即時報價（三層報價源皆無資料）` }, 404, origin, env);
  }

  const payloadStr = JSON.stringify({ ok: true, quote });
  if (cache && ctx && typeof ctx.waitUntil === 'function') {
    const cacheResp = new Response(payloadStr, {
      status: 200,
      headers: {
        'Content-Type': 'application/json; charset=utf-8',
        'Cache-Control': `public, max-age=${CACHE_TTL_SEC}`,
      },
    });
    ctx.waitUntil(cache.put(cacheKey, cacheResp));
  }

  return new Response(payloadStr, {
    status: 200,
    headers: {
      'Content-Type': 'application/json; charset=utf-8',
      'X-Meridian-Cache': 'MISS',
      ...buildCorsHeaders(origin, env),
    },
  });
}

async function handleAiFallback(request, env, origin) {
  const auth = checkAuth(request, env);
  if (!auth.ok) return jsonResponse({ ok: false, error: auth.error }, auth.status, origin, env);

  if (!env || !env.AI || typeof env.AI.run !== 'function') {
    return jsonResponse({ ok: false, error: '尚未綁定 Cloudflare Workers AI（[ai] binding = "AI"）' }, 503, origin, env);
  }

  let body;
  try {
    body = await request.json();
  } catch (_) {
    return jsonResponse({ ok: false, error: '請求 JSON 格式錯誤' }, 400, origin, env);
  }

  const prompt = String((body && body.prompt) || '').trim();
  if (!prompt || prompt.length > 12000) {
    return jsonResponse({ ok: false, error: 'prompt 為空或超過 12,000 字上限' }, 400, origin, env);
  }

  const systemPrompt =
    '你是 Meridian 子午線的台股策略與紀律分析助手。請嚴格遵守：' +
    '1. 一律使用繁體中文（台灣慣用語）、阿拉伯數字與%。' +
    '2. 禁止使用 Markdown 星號(**)。' +
    '3. 禁止出現「現金水位」一詞，一律改稱「持股比例」。' +
    '4. 絕不臆測未提供的公司名稱或數據。' +
    '5. 文末附上「僅供盤後復盤參考，非投資建議」。';

  const models = [
    '@cf/qwen/qwen2.5-7b-instruct-fast',
    '@cf/meta/llama-3.1-8b-instruct-fast',
  ];

  let lastErr = 'Workers AI 暫時無法回應';
  for (const model of models) {
    try {
      const result = await env.AI.run(model, {
        messages: [
          { role: 'system', content: systemPrompt },
          { role: 'user', content: prompt },
        ],
        max_tokens: 1024,
      });
      const rawText = String(
        (result && (result.response || (result.choices && result.choices[0] && result.choices[0].message && result.choices[0].message.content))) || ''
      ).trim();
      if (rawText) {
        return jsonResponse(
          { ok: true, text: rawText, model, source: 'cloudflare-workers-ai' },
          200,
          origin,
          env
        );
      }
    } catch (e) {
      lastErr = (e && e.message) ? String(e.message) : lastErr;
    }
  }

  return jsonResponse({ ok: false, error: lastErr }, 503, origin, env);
}

const SENTINEL_KV_KEY = 'sentinel_tunnel_info';
const SENTINEL_URL_RE = /^https:\/\/[a-z0-9-]+\.trycloudflare\.com$/i;

async function handleSentinelUrl(request, env, origin) {
  const auth = checkAuth(request, env);
  if (!auth.ok) return jsonResponse({ ok: false, error: auth.error }, auth.status, origin, env);

  if (!env || !env.MERIDIAN_KV) {
    return jsonResponse({ ok: false, error: '尚未綁定 MERIDIAN_KV 儲存空間' }, 503, origin, env);
  }

  if (request.method === 'GET') {
    const raw = await env.MERIDIAN_KV.get(SENTINEL_KV_KEY);
    if (!raw) {
      return jsonResponse({ ok: true, active: false, url: null, updatedAt: null }, 200, origin, env);
    }
    try {
      const info = JSON.parse(raw);
      return jsonResponse(
        { ok: true, active: Boolean(info && info.url), url: (info && info.url) || null, updatedAt: (info && info.updatedAt) || null },
        200,
        origin,
        env
      );
    } catch (_) {
      return jsonResponse({ ok: true, active: false, url: null, updatedAt: null }, 200, origin, env);
    }
  }

  if (request.method === 'POST') {
    let body;
    try {
      body = await request.json();
    } catch (_) {
      return jsonResponse({ ok: false, error: '請求 JSON 格式錯誤' }, 400, origin, env);
    }
    const targetUrl = String((body && body.url) || '').trim().replace(/\/+$/, '');
    if (!SENTINEL_URL_RE.test(targetUrl)) {
      return jsonResponse({ ok: false, error: '僅接受合法的 https://*.trycloudflare.com 網址' }, 400, origin, env);
    }
    const payload = { url: targetUrl, updatedAt: new Date().toISOString() };
    await env.MERIDIAN_KV.put(SENTINEL_KV_KEY, JSON.stringify(payload), { expirationTtl: 12 * 3600 });
    return jsonResponse({ ok: true, active: true, ...payload }, 200, origin, env);
  }

  if (request.method === 'DELETE') {
    await env.MERIDIAN_KV.delete(SENTINEL_KV_KEY);
    return jsonResponse({ ok: true, active: false, url: null }, 200, origin, env);
  }

  return jsonResponse({ ok: false, error: 'Method Not Allowed' }, 405, origin, env);
}

export default {
  async fetch(request, env, ctx) {
    const origin = request.headers.get('Origin') || '';
    if (origin && !isAllowedOrigin(origin, env)) {
      return new Response('Forbidden Origin', { status: 403 });
    }
    if (request.method === 'OPTIONS') {
      return new Response(null, { status: 204, headers: buildCorsHeaders(origin, env) });
    }

    const url = new URL(request.url);
    const path = url.pathname.replace(/\/+$/, '') || '/';

    if (request.method === 'GET' && path === '/api/health') {
      const tokenHeader = request.headers.get('X-Meridian-Token');
      const authChecked = tokenHeader ? checkAuth(request, env).ok : null;
      return jsonResponse(
        {
          ok: true,
          service: 'meridian-proxy',
          hasFugle: Boolean(env && env.FUGLE_API_KEY),
          hasAI: Boolean(env && env.AI),
          authRequired: Boolean(env && env.MERIDIAN_TOKEN),
          tokenValid: authChecked,
        },
        200,
        origin,
        env
      );
    }

    if (request.method === 'GET' && path === '/api/quote') {
      return handleQuote(request, env, ctx, origin);
    }

    if (request.method === 'POST' && path === '/api/ai') {
      return handleAiFallback(request, env, origin);
    }

    if (path === '/api/sentinel-url') {
      return handleSentinelUrl(request, env, origin);
    }

    return jsonResponse({ ok: false, error: 'Not Found' }, 404, origin, env);
  },
};
