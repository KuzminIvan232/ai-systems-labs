"""Зведення журналу запусків у таблиці «до / після» для звіту."""
from __future__ import annotations

import os
from statistics import mean, median

PAIRS_PER_WEEK = float(os.environ.get("KONSPEKT_PAIRS_PER_WEEK", "6"))


def _m(xs):
    return mean(xs) if xs else None


def _f(x, nd=1, unit=""):
    return "—" if x is None else f"{x:.{nd}f}{unit}"


def render_stats(records: list[dict], usd_uah: float = 42.0) -> str:
    manual = [r for r in records if r.get("kind") == "manual"]
    ai = [r for r in records if r.get("kind") == "ai"]
    reviews = {}
    for r in records:
        if r.get("kind") == "review":
            reviews[r["run_id"]] = r  # остання перевірка для запуску
    reviewed = [(r, reviews[r["id"]]) for r in ai if r["id"] in reviews]

    out = ["## Журнал", "",
           f"Ручних конспектів (до): {len(manual)} · AI-запусків (після): {len(ai)} · з них перевірено: {len(reviewed)}", ""]

    # Людський час нормуємо на 90 хв пари, бо записи різної тривалості.
    man_per90 = [r["minutes"] / r["audio_min"] * 90 for r in manual if r.get("audio_min")]
    rev_per90 = [rv["minutes"] / r["audio_min"] * 90 for r, rv in reviewed if r.get("audio_min")]
    proc_per90 = [r["total_sec"] / 60 / r["audio_min"] * 90 for r in ai if r.get("audio_min")]
    rtf = [r["asr_sec"] / (r["audio_min"] * 60) for r in ai if r.get("asr_sec") and r.get("audio_min")]
    cost_uah = [r.get("energy_cost_uah", 0) + r.get("api_cost_usd", 0) * usd_uah for r in ai]
    tokens = [r.get("prompt_tokens", 0) + r.get("completion_tokens", 0) for r in ai]
    missed = sum(rv.get("missed_tasks", 0) for _, rv in reviewed)
    found = sum(r.get("tasks", 0) for r, _ in reviewed)
    fixes = [rv.get("fixes", 0) for _, rv in reviewed]

    man, rev = _m(man_per90), _m(rev_per90)
    change = "—" if man is None or rev is None else f"−{(1 - rev / man) * 100:.0f}%"
    out += ["## До / після (на одну пару 90 хв)", "",
            "| Метрика | До (вручну) | Після (AI) | Зміна |", "|---|---|---|---|",
            f"| Час людини на конспект, хв | {_f(man)} | {_f(rev)} (перевірка) | {change} |",
            f"| Машинний час обробки, хв (без участі людини) | — | {_f(_m(proc_per90))} | |",
            f"| Швидкість розпізнавання (RTF, менше = швидше) | — | {_f(_m(rtf), 3)} | |",
            f"| Знайдено завдань / пропущено AI | — | {found} / {missed} | |",
            f"| Фактичних помилок, виправлених на перевірці (медіана) | — | {_f(median(fixes) if fixes else None, 0)} | |",
            f"| Токенів LLM на пару (середнє) | — | {_f(_m(tokens), 0)} | |",
            f"| Вартість одного прогону, грн | 0 (але час людини) | {_f(_m(cost_uah), 3)} | |",
            ""]
    if man is not None and rev is not None:
        saved_week = (man - rev) * PAIRS_PER_WEEK
        out += [f"Економія: {man - rev:.0f} хв на пару, ≈ {saved_week / 60:.1f} год на тиждень "
                f"при {PAIRS_PER_WEEK:.0f} парах, ≈ {saved_week * 16 / 60:.0f} год за семестр (16 тижнів).", ""]

    if ai:
        out += ["## Усі AI-запуски", "",
                "| id | дата пари | дисципліна | аудіо, хв | ASR, с | LLM, с | разом, хв | токени | терміни | завдання | низька впевн. | перевірка, хв |",
                "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for r in ai:
            rv = reviews.get(r["id"])
            out.append(f"| {r['id']} | {r['date']} | {r['course']} | {r['audio_min']} | {r['asr_sec']} | {r['llm_sec']} | "
                       f"{r['total_sec'] / 60:.1f} | {r['prompt_tokens'] + r['completion_tokens']} | {r['terms']} | "
                       f"{r['tasks']} | {r['low_conf_segments']} | {rv['minutes'] if rv else '—'} |")
        out.append("")
    if manual:
        out += ["## Ручні конспекти (базова лінія)", "", "| дата | дисципліна | запис, хв | конспект, хв | примітка |",
                "|---|---|---|---|---|"]
        out += [f"| {r['date']} | {r['course']} | {r['audio_min']} | {r['minutes']} | {r.get('note', '')} |" for r in manual]
        out.append("")
    return "\n".join(out)
