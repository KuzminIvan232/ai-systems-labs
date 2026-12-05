// Запуск (потрібні Node.js, Google Chrome, запущені Ollama і python3 -m http.server 8000 у теці app):
//   npm install playwright-core@1.65.2
//   node scenarios_demo.js ../demo quality_prompts.json
// Записує відео ../demo/app_demo.webm, скріншоти NN_*.png і scenarios_results.json.
// Сценарії перевірки застосунку «Картки для повторення» + запис відео й скріншотів.
const { chromium } = require('playwright-core');
const fs = require('fs');
const path = require('path');
const OUT = process.argv[2];
const prompts = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const byId = (id) => prompts.find((p) => p.id === id).notes;

(async () => {
  const browser = await chromium.launch({ headless: true, executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' });
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 }, deviceScaleFactor: 1,
    recordVideo: { dir: path.join(OUT, '_vid'), size: { width: 1280, height: 800 } }, acceptDownloads: true });
  const page = await ctx.newPage();
  await page.goto('http://127.0.0.1:8000/');
  await page.evaluate(() => { try { localStorage.clear(); } catch (_) {} });
  await page.reload();
  const results = [];

  async function setSettings({ base = 'http://localhost:11434/v1', model = 'kartky', timeout = '120' } = {}) {
    await page.evaluate(() => { document.querySelector('details').open = true; });
    await page.fill('#base-url', base); await page.fill('#model', model); await page.fill('#timeout', timeout);
  }
  async function run(id, title, notes, n, opts = {}, after) {
    await setSettings(opts);
    await page.evaluate(() => { document.getElementById('cards-panel').hidden = true; });
    await page.fill('#notes', ''); 
    if (opts.typed) await page.type('#notes', notes, { delay: 4 }); else await page.fill('#notes', notes);
    await page.dispatchEvent('#notes', 'input');
    await page.selectOption('#n-cards', String(n));
    await page.waitForTimeout(700);
    const t0 = Date.now();
    await page.evaluate(() => { const s = document.getElementById('status'); s.className = ''; s.textContent = ''; });
    await page.click('#gen-btn');
    // чекаємо завершення: є фінальний статус без спінера, кнопка активна
    await page.waitForFunction(() => {
      const s = document.getElementById('status');
      return s.innerText.trim() !== '' && !s.querySelector('.spinner') && !document.getElementById('gen-btn').disabled;
    }, null, { timeout: 300000 });
    await page.waitForTimeout(400);
    const res = await page.evaluate(() => ({
      status: document.getElementById('status').innerText,
      kind: document.getElementById('status').className,
      cards: [...document.querySelectorAll('#cards .card')].map((c) => ({ q: c.querySelector('.front p').textContent, a: c.querySelector('.back p').textContent })),
      cardsVisible: !document.getElementById('cards-panel').hidden,
      raw: document.getElementById('raw').hidden ? '' : document.getElementById('raw').innerText.slice(0, 300),
    }));
    res.id = id; res.title = title; res.requested = n; res.seconds = (Date.now() - t0) / 1000;
    if (!res.cardsVisible) res.cards = [];
    await page.evaluate(() => window.scrollTo(0, 0));
    if (after) await after();
    await page.screenshot({ path: path.join(OUT, `${String(id).padStart(2, '0')}_${opts.shot || 'scenario'}.png`), fullPage: true });
    results.push(res);
    console.log(id, res.kind, res.cards.length, res.status.replace(/\n/g, ' ').slice(0, 160));
    await page.waitForTimeout(1500);
  }

  // 1. Типовий конспект (приклад зі сторінки), 8 карток; перевертаємо картки й експортуємо
  const sample = await page.evaluate(() => { document.getElementById('sample-btn').click(); return document.getElementById('notes').value; });
  await run(1, 'Типовий конспект (квантизація), 8 карток', sample, 8, { typed: true, shot: 'typical' }, async () => {
    await page.locator('#cards-panel').scrollIntoViewIfNeeded();
    const cards = page.locator('#cards .card');
    for (let i = 0; i < Math.min(3, await cards.count()); i++) { await cards.nth(i).click(); await page.waitForTimeout(900); }
    const [dl] = await Promise.all([page.waitForEvent('download'), page.click('#export-tsv')]);
    await dl.saveAs(path.join(OUT, 'kartky_example.tsv'));
    await page.waitForTimeout(800);
  });
  await run(2, 'Конспект англійською → картки українською', byId(7), 5, { shot: 'english' });
  await run(3, 'Мало фактів, просимо 8 карток', byId(8), 8, { shot: 'sparse' });
  await run(4, 'Інструкція-«ін’єкція» в тексті конспекту', byId(9), 5, { shot: 'injection' });
  await run(5, 'Довгий конспект (нейромережі), 12 карток', byId(10), 12, { shot: 'long' }, async () => {
    await page.click('#flip-all'); await page.waitForTimeout(1200);
  });
  await run(6, 'Порожнє поле', '', 8, { shot: 'empty' });
  await run(7, 'Конспект задовгий для контексту 8192', byId(10).repeat(14), 12, { shot: 'too_long' });
  await run(8, 'Сервер не запущено (неправильний порт)', sample, 5, { base: 'http://localhost:11499/v1', shot: 'server_down' });
  await run(9, 'Модель не завантажена', sample, 5, { model: 'kartky-nema', shot: 'no_model' });
  await run(10, 'Таймаут (0.2 с без жодного токена, новий конспект без кешу)', byId(5), 5, { timeout: '0.2', shot: 'timeout' });

  const vid = page.video();
  await ctx.close();
  fs.renameSync(await vid.path(), path.join(OUT, 'app_demo.webm'));
  fs.rmSync(path.join(OUT, '_vid'), { recursive: true, force: true });
  fs.writeFileSync(path.join(OUT, 'scenarios_results.json'), JSON.stringify(results, null, 2));
  await browser.close();
})().catch((e) => { console.error('ERR', e); process.exit(1); });
