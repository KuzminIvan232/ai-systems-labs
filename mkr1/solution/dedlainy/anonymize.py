"""Анонімізація для публікації доказів у публічному репозиторії.

Замінює: адреси пошти, телефони, посилання (лишається тільки домен), імена відправників
(«Відправник 1», «Відправник 2» — стабільно для однієї людини), імена зі списку --names
(власне ПІБ, одногрупники, викладачі) з урахуванням відмінків.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE = re.compile(r"(?<!\d)(\+?38)?[\s(-]*0\d{2}[\s)-]*\d{3}[\s-]*\d{2}[\s-]*\d{2}(?!\d)")
URL = re.compile(r"https?://([^/\s]+)[^\s)>\]]*")


NOT_PERSON = re.compile(r"google|moodle|classroom|forms|team|support|noreply|no-reply|notif|ждту|жду|політехн|"
                        r"деканат|кафедр|університет|university|admin|info|news|бот|bot", re.I)


def _strip_via(name: str) -> str:
    """«Олег Петренко (via Google Chat)», «Ім'я Прізвище (через Освітній портал)» → лише ім'я."""
    return re.sub(r"\s*\((via|через)[^)]*\)?", "", name, flags=re.I).strip()


# Прізвища в тексті листів (наприклад, «Ігошев Кирило дав відгук», «з І.О. Рафальським»), яких немає серед
# відправників: ініціали + прізвище, або пара слів з великої літери, де одне має типовий суфікс прізвища.
INITIALS = re.compile(r"\b[А-ЯІЇЄҐ]\.\s?[А-ЯІЇЄҐ]\.\s?[А-ЯІЇЄҐ][а-яіїєґ'’]+")
_CAP = r"[А-ЯІЇЄҐ][а-яіїєґ'’]+"
_SURNAME = r"[А-ЯІЇЄҐ][а-яіїєґ'’]+(?:енк|ов|ев|єв|ськ|цьк|ук|юк|ич|ін|ко|чук|ян)[а-яіїєґ]{0,4}"
NAME_PAIR = re.compile(rf"\b(?:{_SURNAME}\s+{_CAP}|{_CAP}\s+{_SURNAME})\b")
NOT_NAME = re.compile(r"Житомир|Київ|Україн|Політехн|Освітн|Моделюван|Комп|Програм|Систем|Сучасн|Проєкт|Проект|"
                      r"Лаборатор|Тест|Ласкаво|Користувач|Журнал|Google|Moodle|Microsoft|Windows|Linux", re.I)


def _looks_like_person(name: str, addr: str) -> bool:
    """Ім'я людини (2–3 слова з великої літери), а не назва сервісу — інакше затремо «Google» чи «Moodle» в тексті.
    Для пересланих повідомлень («… (via Google Chat)») адресу не перевіряємо: вона службова, а ім'я — людини."""
    via = _strip_via(name) != name.strip()
    name = _strip_via(name)
    words = name.split()
    return (2 <= len(words) <= 3 and all(w[:1].isupper() and w.replace("-", "").replace("'", "").isalpha() for w in words)
            and not NOT_PERSON.search(name if via else name + " " + addr))


class Anonymizer:
    def __init__(self, names: list[str] | None = None):
        self.sender_map: dict[str, str] = {}
        self.name_res: list[re.Pattern] = []
        for n in names or []:
            self.add_name(n)

    def add_name(self, name: str) -> None:
        for part in re.split(r"\s+", name.strip()):
            if len(part) < 3:
                continue
            # основа слова без закінчення, щоб ловити відмінки: Кузьмін → Кузьмін(а|у|ом...), Іван → Іван(а|ові...)
            stem = re.sub(r"[аяоеєиіїйуюь]$", "", part, flags=re.I) if len(part) > 4 else part
            self.name_res.append(re.compile(rf"\b{re.escape(stem)}\w{{0,4}}\b", re.I))

    def sender(self, name: str, addr: str) -> str:
        key = (addr or name).lower()
        if key not in self.sender_map:
            dom = addr.split("@")[-1] if "@" in addr else ""
            self.sender_map[key] = f"Відправник {len(self.sender_map) + 1}" + (f" (@{dom})" if dom else "")
            if name and _looks_like_person(name, addr):
                self.add_name(_strip_via(name))
        return self.sender_map[key]

    def text(self, s: str) -> str:
        if not s:
            return s
        s = URL.sub(lambda m: f"<посилання {m.group(1)}>", s)
        s = EMAIL.sub("<пошта>", s)
        s = PHONE.sub("<телефон>", s)
        for r in self.name_res:
            s = r.sub("<ім'я>", s)
        s = INITIALS.sub("<ім'я>", s)
        s = NAME_PAIR.sub(lambda m: m.group(0) if NOT_NAME.search(m.group(0)) else "<ім'я>", s)
        return s

    def deep(self, obj):
        if isinstance(obj, str):
            return self.text(obj)
        if isinstance(obj, list):
            return [self.deep(x) for x in obj]
        if isinstance(obj, dict):
            return {k: (v if k in ("msg_id", "id", "date", "due_date", "due_time", "kind", "verified", "ts")
                        else self.deep(v)) for k, v in obj.items()}
        return obj


def export_evidence(out_dir: Path, evidence_dir: Path, names: list[str], samples: int = 10) -> list[Path]:
    state = json.loads((out_dir / "state.json").read_text(encoding="utf-8"))
    deadlines = json.loads((out_dir / "deadlines.json").read_text(encoding="utf-8"))
    an = Anonymizer(names)
    # спершу реєструємо всіх відправників, щоб їхні імена ловилися в тексті будь-якого листа
    for m in state["mails"].values():
        an.sender(m.get("sender_name", ""), m.get("sender_addr", ""))
    evidence_dir.mkdir(parents=True, exist_ok=True)
    (evidence_dir / "samples").mkdir(exist_ok=True)
    written = []

    p = evidence_dir / "deadlines_anon.json"
    p.write_text(json.dumps(an.deep(deadlines), ensure_ascii=False, indent=1), encoding="utf-8")
    written.append(p)

    from .digest import render_digest
    p = evidence_dir / "digest_anon.md"
    p.write_text(render_digest(an.deep(deadlines), stats=state.get("stats")), encoding="utf-8")
    written.append(p)

    with_items = [m for m in state["mails"].values() if m.get("result") and m["result"]["items"]]
    without = [m for m in state["mails"].values() if m.get("result") and not m["result"]["items"]]
    chosen = with_items[: max(1, samples - 2)] + without[:2]
    for i, m in enumerate(chosen, 1):
        lines = [f"# Приклад {i}", "",
                 f"**Дата:** {m['date'][:16].replace('T', ' ')} · **Від:** {an.sender(m.get('sender_name', ''), m.get('sender_addr', ''))}",
                 f"**Тема:** {an.text(m['subject'])}", "", "## Текст листа (анонімізовано)", "", "```",
                 an.text(m.get("body", ""))[:3000], "```", "", "## Що витягла модель", "", "```json",
                 json.dumps(an.deep(m["result"]), ensure_ascii=False, indent=1), "```"]
        p = evidence_dir / "samples" / f"sample_{i:02d}.md"
        p.write_text("\n".join(lines), encoding="utf-8")
        written.append(p)
    return written
