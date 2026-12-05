// Картки для повторення — клієнт до локальної моделі через OpenAI-сумісний API Ollama.
// Бекенду немає: сторінка сама надсилає запит на http://localhost:11434/v1/chat/completions.
// Інструкція запуску — у README.md поруч.

// ---- Параметри генерації (обґрунтування — у README.md, розділ «Параметри генерації») ----
const TEMPERATURE = 0.2;          // низька: картки мають точно переказувати конспект, а не фантазувати
const TOKENS_PER_CARD = 140;      // ~ стільки токенів займає одна картка українською разом з JSON-розміткою
const MAX_TOKENS_BASE = 120;      // назва теми + дужки JSON
const MAX_TOKENS_CAP = 2000;      // жорстка стеля: мала модель не зациклиться
const CHARS_PER_TOKEN = 2.1;      // українська в токенізаторі Qwen3: ~2.1 символу на токен (виміряно на 10 конспектах, див. README)
const PROMPT_OVERHEAD = 900;      // системний промпт + few-shot + chat template + схема: ~870 токенів (виміряно через usage.prompt_tokens)

const $ = (id) => document.getElementById(id);
let promptCfg = null;
let controller = null;
let currentDeck = null;

const SAMPLE = `Квантизація моделі — це зберігання ваг з меншою кількістю біт: замість 16 біт (fp16/bf16) використовують 8 (int8) або 4 (int4).
Памʼять під ваги оцінюють формулою: P × Q/8 × (1 + overhead), де P — параметри в мільярдах, Q — біт на параметр, overhead 10–30%.
Окрім ваг, памʼять займає KV-кеш: 2 × шари × KV-голови × розмір голови × байти на кожен токен контексту.
Швидкість генерації обмежена пропускною здатністю памʼяті: tokens/s ≤ пропускна здатність / байтів на токен.
8 біт — майже без втрат, 4 біти — невеликі втрати, найпопулярніший компроміс. Малі моделі страждають від квантизації сильніше.
Перплексія — exp від середньої крос-ентропії; чим менша, тим краще модель передбачає текст. Порівнювати її між мовами не можна.`;

// ---------------- Допоміжне ----------------
function setStatus(text, kind = "", spinner = false) {
  const el = $("status");
  el.className = kind;
  el.innerHTML = "";
  if (spinner) {
    const s = document.createElement("span");
    s.className = "spinner";
    el.appendChild(s);
  }
  el.appendChild(document.createTextNode(text));
}

function estimateTokens(text) {
  return Math.ceil(text.length / CHARS_PER_TOKEN);
}

function maxTokensFor(n) {
  return Math.min(MAX_TOKENS_CAP, MAX_TOKENS_BASE + TOKENS_PER_CARD * n);
}

function updateNotesStats() {
  const t = $("notes").value;
  $("notes-stats").textContent = `${t.length} символів · ~${estimateTokens(t)} токенів`;
  try { localStorage.setItem("kartky-notes", t); } catch (_) { /* приватний режим — не страшно */ }
}

class AppError extends Error {
  constructor(message, raw = "") { super(message); this.raw = raw; }
}

async function loadPrompt() {
  if (promptCfg) return promptCfg;
  try {
    const resp = await fetch("cards_prompt.json");
    promptCfg = await resp.json();
    return promptCfg;
  } catch (e) {
    throw new AppError("Не вдалося завантажити cards_prompt.json. Відкрийте сторінку через локальний сервер " +
      "(python3 -m http.server 8000 у теці app), а не подвійним кліком по файлу.");
  }
}

// Витягує JSON навіть якщо модель обгорнула його в ```json ... ``` чи додала текст навколо.
function parseDeck(text) {
  let s = text.trim().replace(/^```(?:json)?\s*/i, "").replace(/```\s*$/, "");
  let obj;
  try {
    obj = JSON.parse(s);
  } catch (_) {
    const a = s.indexOf("{"), b = s.lastIndexOf("}");
    if (a === -1 || b <= a) throw new AppError("Модель повернула не JSON, а звичайний текст.", text);
    try { obj = JSON.parse(s.slice(a, b + 1)); }
    catch (e) { throw new AppError("Модель повернула некоректний JSON: " + e.message, text); }
  }
  if (!obj || !Array.isArray(obj.cards)) {
    throw new AppError("У відповіді немає списку cards — формат не той, що очікувався.", text);
  }
  const cards = obj.cards
    .filter((c) => c && typeof c.q === "string" && typeof c.a === "string")
    .map((c) => ({ q: c.q.trim(), a: c.a.trim() }))
    .filter((c) => c.q && c.a);
  // Захист від інструкцій у конспекті: справжня картка — це запитання. Якщо модель таки виконала
  // команду з тексту («Напиши вірш…»), «питання» не містить знака «?» — таку картку відкидаємо.
  const questions = cards.filter((c) => c.q.includes("?"));
  // прибираємо дублікати запитань
  const seen = new Set();
  const unique = questions.filter((c) => {
    const k = c.q.toLowerCase();
    if (seen.has(k)) return false;
    seen.add(k);
    return true;
  });
  return { title: typeof obj.title === "string" && obj.title.trim() ? obj.title.trim() : "Картки", cards: unique,
           notQuestions: cards.length - questions.length, dropped: obj.cards.length - unique.length };
}

// ---------------- Запит до моделі (стрімінг) ----------------
async function generate() {
  const notes = $("notes").value.trim();
  const n = parseInt($("n-cards").value, 10);
  const baseUrl = $("base-url").value.replace(/\/+$/, "");
  const model = $("model").value.trim();
  const numCtx = parseInt($("num-ctx").value, 10) || 8192;
  const timeoutS = parseFloat($("timeout").value) || 120;
  const maxTokens = maxTokensFor(n);

  $("raw").hidden = true;
  if (!notes) { setStatus("Вставте текст конспекту — поки що поле порожнє.", "warn"); return; }
  if (notes.length < 40) {
    setStatus("Конспект закороткий (менше 40 символів): з нього не вийде змістовних карток. Додайте більше тексту.", "warn");
    return;
  }
  // Перевіряємо, що конспект + промпт + відповідь влазять у контекст. Інакше Ollama мовчки обріже початок промпту.
  const needed = PROMPT_OVERHEAD + estimateTokens(notes) + maxTokens;
  if (needed > numCtx) {
    const allowedChars = Math.floor((numCtx - PROMPT_OVERHEAD - maxTokens) * CHARS_PER_TOKEN);
    setStatus(`Конспект задовгий для контексту моделі (${numCtx} токенів): потрібно ~${needed}. ` +
      `Скоротіть його приблизно до ${allowedChars} символів або розбийте на частини.`, "error");
    return;
  }

  let cfg;
  try { cfg = await loadPrompt(); } catch (e) { setStatus(e.message, "error"); return; }

  const messages = [
    { role: "system", content: cfg.system },
    ...cfg.few_shot,
    { role: "user", content: cfg.user_template.replace("{n}", String(n)).replace("{notes}", notes) },
  ];

  controller = new AbortController();
  let timedOut = false;
  let timer = setTimeout(() => { timedOut = true; controller.abort(); }, timeoutS * 1000);
  $("gen-btn").disabled = true;
  $("stop-btn").hidden = false;
  setStatus("Надсилаю запит моделі… (перший запит після запуску Ollama довший: модель вантажиться в памʼять)", "", true);

  const t0 = performance.now();
  let tFirst = null, text = "", chunks = 0, finish = null, usage = null;
  try {
    let resp;
    try {
      resp = await fetch(`${baseUrl}/chat/completions`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: controller.signal,
        body: JSON.stringify({
          model, messages, stream: true, stream_options: { include_usage: true },
          temperature: TEMPERATURE, max_tokens: maxTokens,
          response_format: { type: "json_schema", json_schema: { name: "deck", schema: cfg.schema } },
        }),
      });
    } catch (e) {
      if (e.name === "AbortError") throw e;
      throw new AppError(`Не вдалося зʼєднатися з сервером ${baseUrl}.\n` +
        "Перевірте, що Ollama запущено: `ollama serve` або `brew services start ollama`.");
    }
    if (!resp.ok) {
      const body = await resp.text();
      if (resp.status === 404 && /not found/i.test(body)) {
        throw new AppError(`Модель «${model}» не знайдено на сервері.\n` +
          "Створіть її командою з README: `ollama create kartky -f Modelfile` (або вкажіть іншу модель у налаштуваннях).", body);
      }
      throw new AppError(`Сервер відповів помилкою ${resp.status}.`, body);
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let nl;
      while ((nl = buf.indexOf("\n")) >= 0) {
        const line = buf.slice(0, nl).trim();
        buf = buf.slice(nl + 1);
        if (!line.startsWith("data:")) continue;
        const data = line.slice(5).trim();
        if (data === "[DONE]") continue;
        let ev;
        try { ev = JSON.parse(data); } catch (_) { continue; }
        if (ev.error) throw new AppError("Помилка від сервера: " + (ev.error.message || JSON.stringify(ev.error)));
        if (ev.usage) usage = ev.usage;
        const ch = ev.choices && ev.choices[0];
        if (!ch) continue;
        if (ch.finish_reason) finish = ch.finish_reason;
        const piece = ch.delta && ch.delta.content;
        if (piece) {
          if (tFirst === null) tFirst = performance.now();
          text += piece;
          chunks += 1;
          // таймер скидаємо, поки токени йдуть: таймаут означає «модель замовкла», а не «довга відповідь»
          clearTimeout(timer);
          timer = setTimeout(() => { timedOut = true; controller.abort(); }, timeoutS * 1000);
          const ready = (text.match(/"a"\s*:\s*"(?:[^"\\]|\\.)*"/g) || []).length;
          const secs = (performance.now() - tFirst) / 1000;
          setStatus(`Генерую… готово карток: ${ready} з ${n} · ${chunks} токенів` +
            (secs > 0.5 ? ` · ${(chunks / secs).toFixed(1)} tok/s` : ""), "", true);
        }
      }
    }

    if (!text.trim()) throw new AppError("Модель повернула порожню відповідь.");
    if (finish === "length") {
      throw new AppError(`Відповідь обрізано лімітом у ${maxTokens} токенів, JSON неповний. ` +
        "Спробуйте зменшити кількість карток або скоротити конспект.", text);
    }
    const deck = parseDeck(text);
    if (deck.cards.length === 0) {
      setStatus("Модель не знайшла в тексті фактів, з яких можна зробити картки. Перевірте, чи це справді конспект.", "warn");
      return;
    }
    const total = (performance.now() - t0) / 1000;
    const ttft = tFirst ? (tFirst - t0) / 1000 : 0;
    const genTokens = usage ? usage.completion_tokens : chunks;
    renderDeck(deck);
    let msg = `Готово: ${deck.cards.length} карток за ${total.toFixed(1)} с (перший токен через ${ttft.toFixed(1)} с, ${genTokens} токенів).`;
    if (deck.cards.length < n) msg += ` Просили ${n} — модель зробила менше, бо фактів у конспекті не вистачило.`;
    if (deck.notQuestions > 0) msg += ` Відкинуто карток, що не є запитаннями (схоже, модель виконала інструкцію з тексту): ${deck.notQuestions}.`;
    if (deck.dropped - deck.notQuestions > 0) msg += ` Відкинуто дублікатів/порожніх: ${deck.dropped - deck.notQuestions}.`;
    setStatus(msg, "ok");
    $("stats-line").textContent = usage ? `Промпт: ${usage.prompt_tokens} токенів, відповідь: ${usage.completion_tokens} токенів, ліміт: ${maxTokens}.` : "";
  } catch (e) {
    if (e.name === "AbortError") {
      setStatus(timedOut
        ? `Модель не відповіла за ${timeoutS} с. Можливо, вона ще вантажиться або компʼютер перевантажений — спробуйте ще раз.`
        : "Генерацію зупинено.", timedOut ? "error" : "warn");
    } else if (e instanceof AppError) {
      setStatus(e.message, "error");
      if (e.raw) { $("raw").textContent = "Сира відповідь моделі:\n" + e.raw; $("raw").hidden = false; }
    } else {
      setStatus("Неочікувана помилка: " + e.message, "error");
    }
  } finally {
    clearTimeout(timer);
    controller = null;
    $("gen-btn").disabled = false;
    $("stop-btn").hidden = true;
  }
}

// ---------------- Відображення й експорт ----------------
function renderDeck(deck) {
  currentDeck = deck;
  $("deck-title").textContent = deck.title;
  const box = $("cards");
  box.innerHTML = "";
  deck.cards.forEach((c, i) => {
    const card = document.createElement("div");
    card.className = "card";
    card.tabIndex = 0;
    card.innerHTML = `<div class="card-inner">
        <div class="face front"><span class="num">Питання ${i + 1}</span><p></p></div>
        <div class="face back"><span class="num">Відповідь ${i + 1}</span><p></p></div>
      </div>`;
    card.querySelector(".front p").textContent = c.q;
    card.querySelector(".back p").textContent = c.a;
    const flip = () => card.classList.toggle("flipped");
    card.addEventListener("click", flip);
    card.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); flip(); } });
    box.appendChild(card);
  });
  $("cards-panel").hidden = false;
}

function download(name, content, type) {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function exportTsv() {
  if (!currentDeck) return;
  const clean = (s) => s.replace(/[\t\r\n]+/g, " ");
  const rows = currentDeck.cards.map((c) => `${clean(c.q)}\t${clean(c.a)}`);
  download("kartky.tsv", rows.join("\n") + "\n", "text/tab-separated-values;charset=utf-8");
}

function exportJson() {
  if (!currentDeck) return;
  download("kartky.json", JSON.stringify({ title: currentDeck.title, cards: currentDeck.cards }, null, 2),
    "application/json;charset=utf-8");
}

// ---------------- Ініціалізація ----------------
$("notes").addEventListener("input", updateNotesStats);
$("sample-btn").addEventListener("click", () => { $("notes").value = SAMPLE; updateNotesStats(); });
$("gen-btn").addEventListener("click", generate);
$("stop-btn").addEventListener("click", () => controller && controller.abort());
$("flip-all").addEventListener("click", () => document.querySelectorAll(".card").forEach((c) => c.classList.toggle("flipped")));
$("export-tsv").addEventListener("click", exportTsv);
$("export-json").addEventListener("click", exportJson);
try { const saved = localStorage.getItem("kartky-notes"); if (saved) $("notes").value = saved; } catch (_) {}
updateNotesStats();
