/**
 * Meridian 子午線 · Cloudflare Worker 單元測試（純 Node 標準庫）
 * 驗證：
 * 1. Fugle 報價解析（含五檔價差、試撮標記、漲跌幅補算）
 * 2. CORS 白名單（允許 GitHub Pages / *.pages.dev / localhost，拒絕外部惡意來源）
 * 3. Token 驗證（未設 MERIDIAN_TOKEN 回 503、錯 Token 回 401、正確 Token 放行）
 * 4. /api/health 不外洩金鑰且回報真實能力旗標
 * 5. /api/quote 代號格式防呆與 /api/ai Workers AI 備援回應
 */

const assert = require('assert');
const path = require('path');
const { pathToFileURL } = require('url');

async function runTests() {
  const workerPath = path.resolve(__dirname, '..', 'cloudflare_worker', 'worker.js');
  const mod = await import(pathToFileURL(workerPath).href);
  const worker = mod.default;
  const { parseFuglePayload } = mod;

  let passed = 0;
  async function test(name, fn) {
    await fn();
    passed += 1;
    console.log(`  PASS: ${name}`);
  }

  console.log('執行 Cloudflare Worker 單元測試...');

  await test('1. parseFuglePayload 正確解析即時價、五檔與價差百分比', () => {
    const q = parseFuglePayload({
      symbol: '2330',
      name: '台積電',
      referencePrice: 1000,
      lastPrice: 1020,
      openPrice: 1010,
      highPrice: 1025,
      lowPrice: 1005,
      change: 20,
      changePercent: 2.0,
      total: { tradeVolume: 25321 },
      bids: [{ price: 1015, size: 120 }],
      asks: [{ price: 1020, size: 95 }],
      lastUpdated: 1766370000000000,
      isTrial: false,
    });
    assert.strictEqual(q.code, '2330');
    assert.strictEqual(q.name, '台積電');
    assert.strictEqual(q.price, 1020);
    assert.strictEqual(q.bestBid, 1015);
    assert.strictEqual(q.bestAsk, 1020);
    assert.strictEqual(q.spreadPct, 0.49);
    assert.strictEqual(q.volLots, 25321);
    assert.strictEqual(q.source, 'Fugle 富果即時');
  });

  await test('2. parseFuglePayload 無成交價時回退五檔並標記試撮', () => {
    const q = parseFuglePayload({
      symbol: '0050',
      name: '元大台灣50',
      previousClose: 195.0,
      bids: [{ price: 196.0 }],
      asks: [{ price: 197.5 }],
      isTrial: true,
      date: '2026-12-22',
    });
    assert.strictEqual(q.price, 196);
    assert.strictEqual(q.diff, 1);
    assert.strictEqual(q.source, 'Fugle 富果試撮');
    assert.ok(q.spreadPct > 0.5);
  });

  await test('3. CORS 白名單阻擋未授權網域並放行 *.pages.dev', async () => {
    const env = { MERIDIAN_TOKEN: 'sec123', FUGLE_API_KEY: 'fk' };
    const badReq = new Request('https://proxy.example/api/health', {
      headers: { Origin: 'https://evil-site.com' },
    });
    const badRes = await worker.fetch(badReq, env, {});
    assert.strictEqual(badRes.status, 403);

    const goodReq = new Request('https://proxy.example/api/health', {
      headers: { Origin: 'https://meridian-tw.pages.dev' },
    });
    const goodRes = await worker.fetch(goodReq, env, {});
    assert.strictEqual(goodRes.status, 200);
    assert.strictEqual(
      goodRes.headers.get('Access-Control-Allow-Origin'),
      'https://meridian-tw.pages.dev'
    );
    const data = await goodRes.json();
    assert.strictEqual(data.ok, true);
    assert.strictEqual(data.hasFugle, true);
    assert.strictEqual(data.authRequired, true);
    assert.strictEqual(JSON.stringify(data).includes('fk'), false);
    assert.strictEqual(JSON.stringify(data).includes('sec123'), false);
  });

  await test('4. /api/quote 嚴格驗證 Token 與代號格式', async () => {
    const noSecretRes = await worker.fetch(
      new Request('https://proxy.example/api/quote?symbol=2330'),
      {},
      {}
    );
    assert.strictEqual(noSecretRes.status, 503);

    const env = { MERIDIAN_TOKEN: 'my-secret-pass' };
    const wrongTokRes = await worker.fetch(
      new Request('https://proxy.example/api/quote?symbol=2330', {
        headers: { 'X-Meridian-Token': 'wrong' },
      }),
      env,
      {}
    );
    assert.strictEqual(wrongTokRes.status, 401);

    const badSymRes = await worker.fetch(
      new Request('https://proxy.example/api/quote?symbol=../../etc'),
      { MERIDIAN_TOKEN: 'my-secret-pass' },
      {}
    );
    assert.strictEqual(badSymRes.status, 401);

    const badSymAuthedRes = await worker.fetch(
      new Request('https://proxy.example/api/quote?symbol=INVALID_SYM!', {
        headers: { 'X-Meridian-Token': 'my-secret-pass' },
      }),
      env,
      {}
    );
    assert.strictEqual(badSymAuthedRes.status, 400);
  });

  await test('5. /api/ai 正確呼叫 Workers AI 綁定並回傳結果', async () => {
    const env = {
      MERIDIAN_TOKEN: 'my-secret-pass',
      AI: {
        async run(model, opts) {
          assert.ok(model.includes('qwen2.5'));
          assert.ok(Array.isArray(opts.messages));
          return { response: '台積電目前偏多整理，僅供盤後復盤參考，非投資建議。' };
        },
      },
    };
    const req = new Request('https://proxy.example/api/ai', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-Meridian-Token': 'my-secret-pass',
        Origin: 'https://meridian-tw.pages.dev',
      },
      body: JSON.stringify({ prompt: '請簡評 2330' }),
    });
    const res = await worker.fetch(req, env, {});
    assert.strictEqual(res.status, 200);
    const data = await res.json();
    assert.strictEqual(data.ok, true);
    assert.strictEqual(data.source, 'cloudflare-workers-ai');
    assert.ok(data.text.includes('僅供盤後復盤參考'));
  });

  console.log(`[CF_WORKER_OK] ${passed}/${passed} 項 Cloudflare Worker 測試全數通過`);
}

runTests().catch(err => {
  console.error('[CF_WORKER_FAIL]', err);
  process.exit(1);
});
