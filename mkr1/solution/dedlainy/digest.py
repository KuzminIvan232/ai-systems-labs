"""Дайджест дедлайнів у markdown: що горить, що попереду, що без дати, що перевірити."""
from __future__ import annotations

import datetime as dt

WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "нд"]


def _cell(s) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ")


def _row(d: dict, today: dt.date) -> str:
    if d.get("due_date"):
        day = dt.date.fromisoformat(d["due_date"])
        left = (day - today).days
        when = f"{d['due_date']} ({WEEKDAYS[day.weekday()]}){' ' + d['due_time'] if d.get('due_time') else ''}"
        left_s = "сьогодні" if left == 0 else (f"{left} дн." if left > 0 else f"{-left} дн. тому")
    else:
        when, left_s = "—", ""
    flags = ("" if d.get("verified") else "⚠ ") + ("🔁 " if d.get("history") else "")
    src = d["sources"][0]
    return (f"| {flags}{_cell(d['task'])} | {_cell(d.get('course', ''))} | {when} | {left_s} | "
            f"{src['date']}: {_cell(src['subject'][:60] or '(без теми)')} | {len(d['sources'])} |")


HEADER = ["| Завдання | Дисципліна | Строк | Залишилось | Лист | Листів |", "|---|---|---|---|---|---|"]


def render_digest(deadlines: list[dict], today: dt.date | None = None, stats: dict | None = None) -> str:
    today = today or dt.date.today()
    dated = sorted([d for d in deadlines if d.get("due_date")], key=lambda d: (d["due_date"], d.get("due_time") or ""))
    week = [d for d in dated if 0 <= (dt.date.fromisoformat(d["due_date"]) - today).days <= 7]
    later = [d for d in dated if (dt.date.fromisoformat(d["due_date"]) - today).days > 7]
    past = [d for d in dated if (dt.date.fromisoformat(d["due_date"]) - today).days < 0]
    nodate = [d for d in deadlines if not d.get("due_date")]
    out = [f"# Навчальні дедлайни станом на {today.isoformat()}", ""]
    if stats:
        out += [f"Опрацьовано листів: {stats.get('mails', 0)}; пройшли фільтр до моделі: {stats.get('candidates', '—')}; "
                f"модель визнала навчальними: {stats.get('study', 0)}. Знайдено завдань: {len(deadlines)}.", ""]
    out += ["⚠ — цитату з листа не знайдено дослівно, перевірте вручну (у календар такі не потрапляють). "
            "🔁 — строк переносили.", ""]
    for title, rows in (("## Найближчі 7 днів", week), ("## Пізніше", later), ("## Без дати (уточнити)", nodate),
                        ("## Минулі", list(reversed(past)))):
        if rows:
            out += [title, "", *HEADER, *(_row(d, today) for d in rows), ""]
    return "\n".join(out)
