# konspekt: конспект пари з аудіозапису

МКР 1, «Системи штучного інтелекту». Виконав: **Кузьмін Іван Андрійович**, група **ВТ-23-2**.

Записуєте пару на телефон або ноутбук → одна команда → отримуєте:

- `konspekt.md`: структурований конспект (головне за пару, план з таймкодами, терміни, формули, приклади, питання для самоперевірки, місця з поганим розпізнаванням);
- `deadlines.ics`: усі оголошені завдання з датами для імпорту в календар (з нагадуванням за добу);
- `transcript.txt` / `transcript.json`: повна розшифровка;
- рядок у журналі `runs.jsonl` (час, токени, вартість) для звіту «до / після».

Усе працює **локально**: Whisper розпізнає мовлення, Qwen3-4B через Ollama пише конспект. Записи пар нікуди не відправляються.

```
аудіо ──► Whisper large-v3-turbo ──► сегменти з таймкодами ──► фрагменти по ~1100 слів
         (mlx / faster-whisper,       + позначки низької        │
          підказка-глосарій)          впевненості               ▼
                                                     Qwen3-4B: JSON по кожному фрагменту
                                                     (терміни, завдання, таймкоди)
                                                                │
                                         злиття в Python (дедуплікація, перевірка дат і таймкодів)
                                                                │
                                                     Qwen3-4B: тема, «головне», питання
                                                                ▼
                                          konspekt.md + deadlines.ics + runs.jsonl
```

## Встановлення

Перевірено на MacBook Air M4 16 GB (macOS). На Windows/Linux працює так само, але Whisper рахує на CPU (`faster-whisper`), тому повільніше.

1. Python 3.10+ і ffmpeg (потрібен mlx-whisper для декодування аудіо):
   ```bash
   brew install python@3.12 ffmpeg ollama
   ```
2. Віртуальне середовище й залежності (з теки `mkr1/solution`):
   ```bash
   python3.12 -m venv .venv && source .venv/bin/activate
   pip install -r requirements.txt
   ```
3. Модель для конспектів (та сама Qwen3-4B, що в лабораторній 4, але з контекстом 10K):
   ```bash
   brew services start ollama            # або: ollama serve
   ollama pull qwen3:4b-instruct-2507-q4_K_M
   ollama create konspekt -f Modelfile
   ```
   Модель Whisper (~1.6 GB) завантажиться з Hugging Face сама під час першого запуску.

## Використання

```bash
# конспект пари
python -m konspekt process ~/Downloads/lecture.m4a --course "Системи ШІ" --date 2026-12-08 \
    --glossary examples/glossary_ai.txt

# швидка перевірка без аудіо: готові субтитри (.vtt/.srt/.txt, наприклад з Google Meet)
python -m konspekt process examples/sample_lecture.vtt --course "Системи ШІ" --date 2026-12-08
```

Результат лежить у `~/konspekty/<дата>_<дисципліна>/`. Відкрийте `konspekt.md`, перевірте, виправте, двічі клацніть `deadlines.ics`, щоб додати дедлайни в календар.

Журнал для звіту:

```bash
python -m konspekt log-manual --course "Мат. аналіз" --audio-min 80 --minutes 70   # як було без AI
python -m konspekt log-review last --minutes 9 --fixes 2 --missed-tasks 0           # скільки пішло на перевірку
python -m konspekt stats                                                            # таблиця «до / після»
```

Оцінка якості на розмічених вручну прикладах:

```bash
# WER: ручна розшифровка 2–3 хв запису (перший рядок файлу: "#range 600 780" — секунди уривка)
python -m konspekt eval --hyp ~/konspekty/<папка>/transcript.json --ref my_ref.txt
# терміни й дедлайни проти еталону (формат як examples/sample_gold.json)
python -m konspekt eval --notes ~/konspekty/<папка>/notes.json --gold my_gold.json
```

### Налаштування

| Змінна середовища / прапорець | За замовчуванням | Що це |
|---|---|---|
| `KONSPEKT_LLM_BASE_URL` / `--base-url` | `http://localhost:11434/v1` | будь-який OpenAI-сумісний сервер (Ollama, LM Studio, llama.cpp, хмарний API) |
| `KONSPEKT_LLM_MODEL` / `--model` | `konspekt` | назва моделі |
| `KONSPEKT_LLM_API_KEY` | `ollama` | ключ для хмарного API |
| `KONSPEKT_PRICE_IN`, `KONSPEKT_PRICE_OUT` | `0` | ціна $ за 1 млн вхідних/вихідних токенів (для хмарного API) |
| `KONSPEKT_POWER_W`, `KONSPEKT_TARIFF_UAH` | `20`, `4.32` | споживання ноутбука під навантаженням і тариф, для собівартості локального прогону |
| `--asr`, `--asr-model` | `mlx` на Apple Silicon, інакше `faster-whisper`; `large-v3-turbo` | розпізнавання |
| `KONSPEKT_LOG` / `--log` | `~/konspekty/runs.jsonl` | журнал запусків |

## Тести

```bash
python -m unittest discover -s tests -v
```

9 тестів проганяють увесь конвеєр на `examples/sample_lecture.vtt` з підставним OpenAI-сумісним сервером (без моделі й мережі): розбір субтитрів, розбиття на фрагменти без втрати тексту, злиття дублів, відкидання неможливих дат і таймкодів, повтор при зламаному JSON, зрозуміле повідомлення, коли сервер не запущено, .ics, WER, оцінка.

## Файли

| Файл | Що робить |
|---|---|
| `konspekt/transcribe.py` | Whisper (mlx / faster-whisper) або імпорт .vtt/.srt/.txt; позначає сегменти з низькою впевненістю |
| `konspekt/notes.py` | розбиття на фрагменти, промпт і JSON-схема для кожного фрагмента, злиття, огляд, markdown |
| `konspekt/prompts/` | системні промпти |
| `konspekt/llm.py` | клієнт OpenAI-сумісного API: structured output, повтор, облік токенів і часу, зрозумілі помилки |
| `konspekt/calendar_ics.py` | дедлайни → `.ics` |
| `konspekt/runlog.py`, `konspekt/stats.py` | журнал запусків і таблиця «до / після» |
| `konspekt/evaluate.py` | WER, покриття термінів, precision/recall завдань і точність дат |
| `examples/` | синтетичний приклад розшифровки, еталон до нього, глосарій курсу |
| `Modelfile` | модель `konspekt` для Ollama |
