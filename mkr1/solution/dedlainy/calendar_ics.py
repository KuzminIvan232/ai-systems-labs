"""Дедлайни → файл .ics (Apple Calendar, Google Calendar, Outlook).

UID кожної події стабільний (id завдання), тому повторний імпорт оновлює події, а не дублює їх.
"""
from __future__ import annotations

import datetime as dt


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _fold(line: str) -> str:
    """RFC 5545: рядки довші за 75 октетів переносимо (рахуємо байти UTF-8, не ріжемо символ)."""
    out, cur = [], b""
    for ch in line:
        b = ch.encode("utf-8")
        if len(cur) + len(b) > 74:
            out.append(cur.decode("utf-8"))
            cur = b" " + b
        else:
            cur += b
    out.append(cur.decode("utf-8"))
    return "\r\n".join(out)


def build_ics(deadlines: list[dict], include_unverified: bool = False) -> str | None:
    rows = [d for d in deadlines if d.get("due_date") and (d.get("verified") or include_unverified)]
    if not rows:
        return None
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//dedlainy//UK", "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
             "X-WR-CALNAME:Навчальні дедлайни"]
    for d in rows:
        day = dt.date.fromisoformat(d["due_date"])
        if d.get("due_time"):
            h, m = map(int, d["due_time"].split(":"))
            start = dt.datetime.combine(day, dt.time(h, m))
            # Дедлайн «до 23:59» показуємо як 30-хвилинну подію, що закінчується в момент дедлайну.
            when = [f"DTSTART:{start - dt.timedelta(minutes=30):%Y%m%dT%H%M%S}", f"DTEND:{start:%Y%m%dT%H%M%S}"]
        else:
            when = [f"DTSTART;VALUE=DATE:{day:%Y%m%d}", f"DTEND;VALUE=DATE:{day + dt.timedelta(days=1):%Y%m%d}"]
        src = d["sources"][0]
        desc = (f"З листа від {src['date']}: «{src['subject']}». Цитата: «{d.get('quote', '')}»."
                + (f" Нагадувань: {len(d['sources']) - 1}." if len(d["sources"]) > 1 else "")
                + ("".join(f" Строк перенесено {h['from']} → {h['to']} (лист від {h['date']})." for h in d.get("history", []))))
        title = (f"{d['course']}: " if d.get("course") else "") + d["task"]
        lines += ["BEGIN:VEVENT", f"UID:{d['id']}@dedlainy", f"DTSTAMP:{stamp}", *when,
                  _fold(f"SUMMARY:{_esc(title)}"), _fold(f"DESCRIPTION:{_esc(desc)}"),
                  "BEGIN:VALARM", "ACTION:DISPLAY", "TRIGGER:-P1D", _fold(f"DESCRIPTION:{_esc(title)}"), "END:VALARM",
                  "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"
