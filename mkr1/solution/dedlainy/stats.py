"""Зведення журналу запусків і останньої оцінки в таблиці «до / після» для звіту."""
from __future__ import annotations

from statistics import mean



def _m(xs):
    return mean(xs) if xs else None


def _f(x, nd=1):
    return "—" if x is None else f"{x:.{nd}f}"


def _pct(x):
    return "—" if x is None else f"{x:.0%}"


def render_stats(records: list[dict], ev: dict | None = None, usd_uah: float = 42.0) -> str:
    manual = [r for r in records if r.get("kind") == "manual"]
    ai = [r for r in records if r.get("kind") == "ai"]
    reviews = {r["run_id"]: r for r in records if r.get("kind") == "review"}
    reviewed = [(r, reviews[r["id"]]) for r in ai if r["id"] in reviews]

    # Людський час нормуємо на 100 листів, бо періоди різні.
    man_per100 = [r["minutes"] / r["mails"] * 100 for r in manual if r.get("mails")]
    rev_per100 = [rv["minutes"] / r["mails"] * 100 for r, rv in reviewed if r.get("mails")]
    proc_per100 = [r["total_sec"] / 60 / r["mails"] * 100 for r in ai if r.get("mails")]
    sec_per_llm = [r["llm_sec"] / r["llm_calls"] for r in ai if r.get("llm_calls")]
    cost_uah = [r.get("energy_cost_uah", 0) + r.get("api_cost_usd", 0) * usd_uah for r in ai]
    tok_per_mail = [(r["prompt_tokens"] + r["completion_tokens"]) / r["llm_calls"] for r in ai if r.get("llm_calls")]
    skipped = [1 - r["candidates"] / r["mails"] for r in ai if r.get("mails")]

    man, rev = _m(man_per100), _m(rev_per100)
    change = "—" if man is None or rev is None else f"−{(1 - rev / man) * 100:.0f}%"
    out = ["## Журнал", "",
           f"Ручних розборів (до): {len(manual)} · AI-прогонів (після): {len(ai)} · з них перевірено: {len(reviewed)} · "
           f"листів опрацьовано всього: {sum(r.get('new_mails', 0) for r in ai)}", "",
           "## До / після", "",
           "| Метрика | До (вручну) | Після (AI) | Зміна |", "|---|---|---|---|",
           f"| Час людини на 100 листів, хв | {_f(man)} | {_f(rev)} (перевірка дайджесту) | {change} |",
           f"| Машинний час на 100 листів, хв (без участі людини) | — | {_f(_m(proc_per100))} | |",
           f"| Листів відсіяно фільтром без LLM | — | {_pct(_m(skipped))} | |",
           f"| Секунд на один виклик LLM | — | {_f(_m(sec_per_llm))} | |",
           f"| Токенів на навчальний лист | — | {_f(_m(tok_per_mail), 0)} | |",
           f"| Вартість одного прогону, грн | 0 (але мій час) | {_f(_m(cost_uah), 3)} | |"]
    if ev:
        out += [f"| Завдань зафіксовано вчасно (recall) | {_pct(ev.get('manual_tracked_rate'))} | {_pct(ev.get('item_recall'))} | |",
                f"| Precision завдань | — | {_pct(ev.get('item_precision'))} | |",
                f"| Точність дат | — | {_pct(ev.get('date_accuracy'))} | |"]
    out.append("")
    if ai:
        out += ["## Усі AI-прогони", "",
                "| id | коли | період листів | листів (нових) | навчальних кандидатів | викликів LLM | LLM, с | разом, с | токени | завдань всього | перевірка, хв |",
                "|---|---|---|---|---|---|---|---|---|---|---|"]
        for r in ai:
            rv = reviews.get(r["id"])
            out.append(f"| {r['id']} | {r['ts'][:16].replace('T', ' ')} | {r.get('period', '')} | {r['mails']} ({r.get('new_mails', 0)}) | "
                       f"{r['candidates']} | {r['llm_calls']} | {r['llm_sec']} | {r['total_sec']} | "
                       f"{r['prompt_tokens'] + r['completion_tokens']} | {r['deadlines']} | {rv['minutes'] if rv else '—'} |")
        out.append("")
    if manual:
        out += ["## Ручний розбір (базова лінія)", "", "| коли | листів | хвилин | примітка |", "|---|---|---|---|"]
        out += [f"| {r['ts'][:10]} | {r['mails']} | {r['minutes']} | {r.get('note', '')} |" for r in manual]
        out.append("")
    return "\n".join(out)
