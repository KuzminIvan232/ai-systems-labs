"""Дедлайни → файл .ics (імпортується в Apple Calendar, Google Calendar, Outlook)."""
from __future__ import annotations

import datetime as dt
import hashlib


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


def build_ics(tasks: list[dict], course: str, lecture_date: str, source: str) -> str | None:
    dated = [t for t in tasks if t.get("due_date")]
    if not dated:
        return None
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//konspekt//UK", "CALSCALE:GREGORIAN"]
    for t in dated:
        d = dt.date.fromisoformat(t["due_date"])
        uid = hashlib.sha1(f"{course}|{t['task']}|{t['due_date']}".encode()).hexdigest()[:16]
        desc = f"Сказано на парі {lecture_date} о {t['t']} ({source}). Строк: {t.get('due_text') or '—'}"
        lines += [
            "BEGIN:VEVENT",
            f"UID:{uid}@konspekt",
            f"DTSTAMP:{stamp}",
            f"DTSTART;VALUE=DATE:{d:%Y%m%d}",
            f"DTEND;VALUE=DATE:{d + dt.timedelta(days=1):%Y%m%d}",
            _fold(f"SUMMARY:{_esc(course + ': ' + t['task'])}"),
            _fold(f"DESCRIPTION:{_esc(desc)}"),
            "BEGIN:VALARM", "ACTION:DISPLAY", "TRIGGER:-P1D", _fold(f"DESCRIPTION:{_esc(t['task'])}"), "END:VALARM",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"
