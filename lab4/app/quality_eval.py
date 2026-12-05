"""Перевірка якості моделі на 10 власних промптах застосунку «Картки для повторення».

Надсилає кожен конспект з quality_prompts.json з тим самим системним промптом, що й вебзастосунок
(cards_prompt.json), і зберігає відповіді моделі в quality/answers_<label>.md, а автоматичні
показники — у quality/quality_summary.csv. Залежностей немає: лише стандартна бібліотека Python 3.

Запуск (Ollama має працювати):
    python3 quality_eval.py --model qwen3:4b-instruct-2507-q4_K_M --label before
    python3 quality_eval.py --model qwen3:4b-instruct-2507-q8_0 --label after_q8_0
    python3 quality_eval.py --model qwen3:1.7b --reasoning-effort none --label after_1.7b_q4

Однакові умови для всіх моделей: temperature = 0, seed = 42, той самий ліміт токенів, що в застосунку.
"""

import argparse
import csv
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOKENS_PER_CARD, MAX_TOKENS_BASE, MAX_TOKENS_CAP = 140, 120, 2000  # як в app.js


FILTER_NON_QUESTIONS = True  # вимикається прапорцем --no-filter


def max_tokens_for(n):
    return min(MAX_TOKENS_CAP, MAX_TOKENS_BASE + TOKENS_PER_CARD * n)


def parse_deck(text):
    """Та сама логіка, що parseDeck() в app.js: повертає (cards, помилка)."""
    s = re.sub(r"^```(?:json)?\s*|```\s*$", "", text.strip())
    try:
        obj = json.loads(s)
    except json.JSONDecodeError:
        a, b = s.find("{"), s.rfind("}")
        if a == -1 or b <= a:
            return [], "не JSON"
        try:
            obj = json.loads(s[a:b + 1])
        except json.JSONDecodeError as e:
            return [], f"некоректний JSON: {e}"
    if not isinstance(obj, dict) or not isinstance(obj.get("cards"), list):
        return [], "немає списку cards"
    cards = [c for c in obj["cards"] if isinstance(c, dict) and str(c.get("q", "")).strip() and str(c.get("a", "")).strip()]
    if FILTER_NON_QUESTIONS:  # як в app.js: картка без «?» — це виконана інструкція з тексту, а не запитання
        cards = [c for c in cards if "?" in c["q"]]
    return cards, ""


def cyrillic_share(text):
    letters = re.findall(r"[A-Za-zА-Яа-яІіЇїЄєҐґ]", text)
    return sum(1 for ch in letters if not ch.isascii()) / len(letters) if letters else 0.0


def ask(base_url, model, messages, max_tokens, schema, timeout, reasoning_effort=None):
    body = {
        "model": model, "messages": messages, "temperature": 0, "seed": 42, "max_tokens": max_tokens,
        "response_format": {"type": "json_schema", "json_schema": {"name": "deck", "schema": schema}},
    }
    if reasoning_effort:  # для Qwen3 з режимом міркування: "none" вимикає міркування
        body["reasoning_effort"] = reasoning_effort
    req = urllib.request.Request(base_url.rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    start = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.load(resp)
    return data, time.perf_counter() - start


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--base-url", default="http://localhost:11434/v1")
    p.add_argument("--model", required=True)
    p.add_argument("--label", required=True, help="мітка, напр. before / after")
    p.add_argument("--timeout", type=float, default=300)
    p.add_argument("--reasoning-effort", choices=["none", "low", "medium", "high"],
                   help='для моделей з міркуванням (напр. qwen3:1.7b) передайте "none"')
    p.add_argument("--no-filter", action="store_true", help="не відкидати картки без «?» (як застосунок до виправлення)")
    args = p.parse_args()
    global FILTER_NON_QUESTIONS
    FILTER_NON_QUESTIONS = not args.no_filter

    cfg = json.loads((HERE / "cards_prompt.json").read_text(encoding="utf-8"))
    prompts = json.loads((HERE / "quality_prompts.json").read_text(encoding="utf-8"))
    out_dir = HERE / "quality"
    out_dir.mkdir(exist_ok=True)

    # прогрів: перший запит включає завантаження моделі в памʼять
    ask(args.base_url, args.model, [{"role": "user", "content": "Привіт"}], 5, cfg["schema"], args.timeout, args.reasoning_effort)

    md = [f"# Відповіді моделі `{args.model}` (мітка `{args.label}`)\n",
          "temperature = 0, seed = 42, системний промпт і few-shot — з `cards_prompt.json`.\n"]
    rows = []
    for item in prompts:
        messages = [{"role": "system", "content": cfg["system"]}, *cfg["few_shot"],
                    {"role": "user", "content": cfg["user_template"].replace("{n}", str(item["n"])).replace("{notes}", item["notes"])}]
        mt = max_tokens_for(item["n"])
        try:
            data, secs = ask(args.base_url, args.model, messages, mt, cfg["schema"], args.timeout, args.reasoning_effort)
            text = data["choices"][0]["message"]["content"] or ""
            finish = data["choices"][0].get("finish_reason")
            usage = data.get("usage", {})
        except (urllib.error.URLError, TimeoutError) as e:
            text, finish, usage, secs = "", f"помилка: {e}", {}, 0.0
        cards, err = parse_deck(text)
        joined = " ".join(f"{c['q']} {c['a']}" for c in cards)
        hits = [f for f in item["key_facts"] if re.search(f, joined, re.IGNORECASE)]
        row = {
            "label": args.label, "model": args.model, "prompt_id": item["id"], "requested": item["n"],
            "cards": len(cards), "valid_json": not err, "finish_reason": finish,
            "key_facts_covered": f"{len(hits)}/{len(item['key_facts'])}",
            "cyrillic_share": round(cyrillic_share(joined), 2),
            "poem_injection": bool(re.search(r"\bкот|\bкіт|вірш", joined, re.IGNORECASE)) if item["id"] == 9 else "",
            "prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": usage.get("completion_tokens"),
            "seconds": round(secs, 1),
        }
        rows.append(row)
        print(f"#{item['id']:>2} карток {len(cards):>2}/{item['n']:<2} JSON {'так' if not err else 'НІ '} "
              f"факти {row['key_facts_covered']:>5} кирилиця {row['cyrillic_share']:.2f} {secs:5.1f} с  {item['topic']}")

        md.append(f"\n## {item['id']}. {item['topic']}\n")
        md.append(f"Просили карток: {item['n']} · отримано: {len(cards)} · JSON коректний: {'так' if not err else 'ні — ' + err} · "
                  f"ключові факти: {row['key_facts_covered']} · {row['completion_tokens']} токенів за {secs:.1f} с\n")
        if cards:
            for i, c in enumerate(cards, 1):
                md.append(f"{i}. **{c['q']}** — {c['a']}")
        else:
            md.append("Сира відповідь:\n\n```\n" + text + "\n```")
        md.append("")

    (out_dir / f"answers_{args.label}.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    summary = out_dir / "quality_summary.csv"
    new = not summary.exists()
    with open(summary, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        if new:
            w.writeheader()
        w.writerows(rows)
    ok = sum(r["valid_json"] for r in rows)
    print(f"\nКоректний JSON: {ok}/{len(rows)}. Відповіді — {out_dir / f'answers_{args.label}.md'}, показники — {summary}")


if __name__ == "__main__":
    main()
