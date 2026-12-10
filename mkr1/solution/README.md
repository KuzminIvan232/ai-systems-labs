# dedlainy: навчальні дедлайни з пошти

МКР 1, «Системи штучного інтелекту». Виконав: **Кузьмін Іван Андрійович**, група **ВТ-23-2**.

Інструмент читає студентську пошту (листи викладачів, Moodle, Google Classroom, деканату), за допомогою локальної LLM знаходить у листах усе, що треба зробити, і зі строками, і без них, а тоді видає:

- `digest.md`: дайджест «найближчі 7 днів / пізніше / без дати / минулі» з посиланням на лист-джерело;
- `deadlines.ics`: календар з нагадуванням за добу. Повторний імпорт оновлює події, тому перенесений строк змінюється, а не дублюється;
- `deadlines.json`, `state.json`: усі завдання й уже оброблені листи. Наступний запуск бере лише нові листи;
- рядок у журналі `runs.jsonl` (час, токени, вартість) для звіту «до / після».

Модель Qwen3-4B працює локально через Ollama, тож листи нікуди не відправляються.

```
 пошта ──► читання (.mbox Takeout / .eml / IMAP лише читання) ──► чистий текст
           (HTML → текст, відрізання процитованих відповідей, обрізання до 6000 символів)
                     │
           фільтр без LLM: навчальний домен або навчальні слова? ── ні ──► пропустити (реклама, банки, сервіси)
                     │ так
           Qwen3-4B, JSON-схема: {is_study, course, items: [task, kind, due_date, due_time, quote]}
                     │
           перевірки в коді: цитата справді є в листі? дата не раніше листа? формат часу?
                     │
           злиття між листами: нагадування → одне завдання; нова дата → «строк перенесено»
                     ▼
             digest.md  +  deadlines.ics  +  runs.jsonl
```

## Встановлення

Перевірено на MacBook Air M4 16 GB. Потрібні Python 3.9+ (підходить системний python3 macOS) і Ollama, сторонніх Python-бібліотек немає.

```bash
brew install python@3.12 ollama
brew services start ollama                      # або: ollama serve
ollama pull qwen3:4b-instruct-2507-q4_K_M       # ~2.5 GB, та сама модель, що в лабораторній 4
cd mkr1/solution
ollama create dedlainy -f Modelfile
```

Перевірка на синтетичній скриньці (11 вигаданих листів, без справжньої пошти):

```bash
python3 -m dedlainy --out /tmp/dedlainy-demo run examples/sample.mbox
cat /tmp/dedlainy-demo/digest.md
```

## Звідки взяти листи

| Спосіб | Як | Коли зручно |
|---|---|---|
| **Google Takeout** (.mbox) | [takeout.google.com](https://takeout.google.com) → «Скасувати вибір» → лише «Пошта» → за бажанням вибрати мітки → експорт → розпакувати `.mbox` | перший прогін за весь семестр |
| **IMAP** | у Gmail має бути ввімкнена двоетапна перевірка, тоді створіть [пароль застосунку](https://myaccount.google.com/apppasswords) і задайте змінні нижче. Скринька відкривається лише для читання, листи не позначаються прочитаними | щоденні запуски |
| **.eml** | у Gmail відкрити лист → ⋮ → «Завантажити повідомлення»; скласти файли в теку | якщо Takeout і IMAP закриті адміністратором |

```bash
export DEDLAINY_IMAP_USER="ваш@student.ztu.edu.ua"
export DEDLAINY_IMAP_PASSWORD="пароль застосунку з 16 літер"
python3 -m dedlainy run imap --since 2026-09-01           # або imap:"[Gmail]/All Mail"
```

## Використання

```bash
python3 -m dedlainy run ~/Downloads/Takeout/Mail/Inbox.mbox --since 2026-09-01   # перший прогін за семестр
python3 -m dedlainy run imap --since 2026-12-01                                 # далі: лише нові листи
open ~/dedlainy/digest.md ~/dedlainy/deadlines.ics                              # дайджест і імпорт у календар
```

Журнал для звіту «до / після»:

```bash
python3 -m dedlainy log-manual --mails 85 --minutes 35 --period "1–7 грудня"   # як я розбирав пошту без AI (засікти таймер)
python3 -m dedlainy log-review last --minutes 4 --wrong 1 --missed 0           # скільки пішло на перевірку дайджесту
python3 -m dedlainy stats                                                      # таблиця «до / після»
```

Оцінка якості на розмічених вручну листах:

```bash
python3 -m dedlainy gold-template gold.csv --since 2026-11-01   # CSV з усіма листами за період, без підказок моделі
# заповнити task / due_date (по рядку на завдання, порожній task = завдань немає)
# і was_tracked: 1 — я тоді сам вчасно це зафіксував, 0 — пропустив або дізнався пізно
python3 -m dedlainy eval --gold gold.csv                        # precision / recall / точність дат / «до» vs «після»
```

Докази для публічного репозиторію, без адрес, телефонів, посилань та імен:

```bash
python3 -m dedlainy anonymize --to ../evidence --names my_names.txt   # формат як examples/names.example.txt
```

Перед комітом обов'язково перегляньте файли очима: автоматична анонімізація ловить не все, наприклад імена, яких немає у відправниках і в списку.

### Налаштування

| Змінна / прапорець | За замовчуванням | Що це |
|---|---|---|
| `DEDLAINY_LLM_BASE_URL` / `--base-url` | `http://localhost:11434/v1` | будь-який OpenAI-сумісний сервер (Ollama, LM Studio, llama.cpp, хмарний API) |
| `DEDLAINY_LLM_MODEL` / `--model` | `dedlainy` | назва моделі |
| `DEDLAINY_LLM_API_KEY` | `ollama` | ключ для хмарного API |
| `DEDLAINY_PRICE_IN`, `DEDLAINY_PRICE_OUT` | `0` | ціна $ за 1 млн вхідних/вихідних токенів (для хмарного API) |
| `DEDLAINY_POWER_W`, `DEDLAINY_TARIFF_UAH` | `20`, `4.32` | споживання ноутбука й тариф, для собівартості локального прогону |
| `DEDLAINY_STUDY_DOMAINS` | — | додаткові «навчальні» домени для фільтра, через кому |
| `DEDLAINY_OUT` / `--out` | `~/dedlainy` | тека зі станом, дайджестом, календарем і журналом |
| `--no-prefilter` | вимкнено | віддавати в модель усі листи (повільніше, але без втрат через фільтр) |
| `--include-unverified` | вимкнено | класти в календар і завдання, цитату яких не знайдено в листі |

## Тести

```bash
python3 -m unittest discover -s tests -v
```

10 тестів проганяють увесь конвеєр на `examples/sample.mbox` з підставним OpenAI-сумісним сервером, без моделі й мережі. Вони перевіряють:
- фільтр (реклама, банк і GitLab до моделі не потрапляють);
- злиття листа й відповіді з перенесенням строку;
- позначку вигаданого завдання, якого немає в листі, і те, що воно не йде в календар;
- очищення неможливої дати;
- інкрементальний повторний прогін;
- оцінку проти розмітки, журнал «до / після» й анонімізацію;
- розбір HTML-листів і відрізання цитат;
- зрозумілі помилки, коли сервер не запущено або IMAP без пароля.

## Файли

| Файл | Що робить |
|---|---|
| `dedlainy/mail.py` | читання .mbox / .eml / IMAP, HTML → текст, відрізання цитат |
| `dedlainy/extract.py` | фільтр без LLM, промпт і JSON-схема, перевірка цитат і дат, злиття між листами |
| `dedlainy/prompts/extract_system.txt` | системний промпт |
| `dedlainy/llm.py` | клієнт OpenAI-сумісного API: structured output, повтор при зламаному JSON, облік токенів і часу, зрозумілі помилки |
| `dedlainy/digest.py`, `dedlainy/calendar_ics.py` | дайджест і календар |
| `dedlainy/runlog.py`, `dedlainy/stats.py` | журнал запусків і таблиця «до / після» |
| `dedlainy/evaluate.py` | шаблон розмітки, precision / recall, точність дат, частка вчасно зафіксованих вручну |
| `dedlainy/anonymize.py` | анонімізовані докази для `evidence/` |
| `examples/` | синтетична скринька (`tools/make_sample_mbox.py`), розмітка до неї, приклад списку імен |
| `Modelfile` | модель `dedlainy` для Ollama |
