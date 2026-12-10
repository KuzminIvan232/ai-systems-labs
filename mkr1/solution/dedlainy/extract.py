"""Крок 2–3: відбір навчальних листів, витяг завдань моделлю, перевірка й злиття між листами."""
from __future__ import annotations

import datetime as dt
import difflib
import hashlib
import os
import re
from pathlib import Path

from .llm import LLMClient
from .mail import Mail

PROMPTS = Path(__file__).parent / "prompts"
WEEKDAYS = ["понеділок", "вівторок", "середа", "четвер", "пʼятниця", "субота", "неділя"]
KINDS = ["здача", "тест", "захист", "подія", "реєстрація", "інше"]

# ---------- попередній фільтр без LLM ----------
# Домени, з яких приходить навчальна пошта. Доповнюється змінною DEDLAINY_STUDY_DOMAINS (через кому).
STUDY_DOMAINS = ["ztu.edu.ua", "classroom.google.com", "moodle", "docs.google.com", "forms.gle"] + [
    d.strip().lower() for d in os.environ.get("DEDLAINY_STUDY_DOMAINS", "").split(",") if d.strip()
]
STUDY_WORDS = re.compile(
    r"лаб|практичн|здат|здач|дедлайн|deadline|due|assignment|завдан|контрольн|мкр|модул|екзамен|іспит|залік|"
    r"захист|пар[аиу]\b|розклад|курсов|реферат|тест|опитуванн|анкет|семестр|сесі|деканат|кафедр|викладач|"
    r"оцінк|moodle|мудл|classroom",
    re.I,
)


# Службові сповіщення, у яких за визначенням немає нової дії для студента (перевірено на прогоні 1).
NOISE_SUBJECTS = re.compile(
    r"^Ви здали роботу|дав(ла)? відгук на результати|^Ласкаво просимо до|Сповіщення системи безпеки|^Security alert",
    re.I,
)
# Мої власні адреси: мої ж відповіді в ланцюжках листів не є завданнями.
SELF_ADDRS = {a.strip().lower() for a in os.environ.get("DEDLAINY_SELF", "").split(",") if a.strip()}


def is_candidate(m: Mail) -> tuple[bool, str]:
    """Дешевий відбір: навчальний домен відправника або навчальні слова в темі/тексті.
    Мета — відсіяти рекламу й сповіщення сервісів, не витрачаючи на них виклики моделі."""
    if m.sender_addr in SELF_ADDRS or (m.owner and m.sender_addr == m.owner) or {"Sent", "Надіслані"} & set(m.labels):
        return False, ""
    if NOISE_SUBJECTS.search(m.subject):
        return False, ""
    if any(d in m.sender_addr for d in STUDY_DOMAINS):
        return True, "домен"
    if STUDY_WORDS.search(m.subject) or STUDY_WORDS.search(m.body[:3000]) or any(
            STUDY_WORDS.search(a) for a in m.attachments):
        return True, "ключові слова"
    return False, ""


# ---------- LLM ----------
def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


_S = {"type": "string"}
SCHEMA = _obj({
    "is_study": {"type": "boolean"},
    "course": _S,
    "items": {"type": "array", "items": _obj({
        "task": _S, "kind": {"type": "string", "enum": KINDS}, "due_date": _S, "due_time": _S, "quote": _S,
    })},
})


def build_user_prompt(m: Mail) -> str:
    att = f"Вкладення: {', '.join(m.attachments)}\n" if m.attachments else ""
    return (
        f"Дата листа: {m.day} ({WEEKDAYS[m.date.weekday()]}), {m.date:%H:%M}\n"
        f"Від: {m.sender_name} <{m.sender_addr}>\n"
        f"Тема: {m.subject}\n{att}\n"
        f"Текст листа:\n{m.body}"
    )


_MONTH_NUM = {
    "січ": 1, "лют": 2, "берез": 3, "квіт": 4, "трав": 5, "черв": 6, "лип": 7, "серп": 8, "верес": 9,
    "жовт": 10, "листоп": 11, "груд": 12, "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
QUIZ_CLOSE = re.compile(
    r"(closes|закінчення)\s*:\s*\w+,?\s+(\d{1,2})\s+(\w+)\s+(\d{4}),?\s+(\d{1,2}):(\d{2})\s*(am|pm)?", re.I)


def moodle_quiz_close(m: Mail) -> tuple[str, str, str] | None:
    """Сповіщення Moodle «тест відкривається» має рядок Closes/Закінчення з точним часом.
    Тут правило надійніше за модель, тому дату й час закриття беремо регулярним виразом."""
    mt = QUIZ_CLOSE.search(m.body)
    if not mt:
        return None
    mon = next((n for k, n in _MONTH_NUM.items() if mt[3].lower().startswith(k)), None)
    if mon is None:
        return None
    h, mi = int(mt[5]), int(mt[6])
    if mt[7] and mt[7].lower() == "pm" and h < 12:
        h += 12
    try:
        d = dt.date(int(mt[4]), mon, int(mt[2]))
    except ValueError:
        return None
    return d.isoformat(), f"{h:02d}:{mi:02d}", mt[0].strip()


def apply_quiz_rule(res: dict, m: Mail) -> dict:
    q = moodle_quiz_close(m)
    if not q:
        return res
    due_date, due_time, quote = q
    tests = [it for it in res["items"] if it["kind"] == "тест"] or res["items"][:1]
    if not tests:
        name = re.sub(r"^.*?(AM|PM|\d{2}:\d{2})\s*:\s*", "", m.subject).strip() or "тест"
        tests = [{"task": f"Пройти {name}", "kind": "тест", "quote": quote}]
        res["items"].append(tests[0])
        res["is_study"] = True
    for it in tests:
        it.update(kind="тест", due_date=due_date, due_time=due_time, quote=quote, verified=True, rule="moodle_quiz")
    return res


def extract_mail(llm: LLMClient, m: Mail) -> dict:
    data = llm.chat_json(
        [{"role": "system", "content": (PROMPTS / "extract_system.txt").read_text(encoding="utf-8")},
         {"role": "user", "content": build_user_prompt(m)}],
        SCHEMA,
    )
    items = [validate_item(dict(it), m) for it in data.get("items") or [] if isinstance(it, dict)]
    items = [it for it in items if it["task"]]
    res = {"is_study": bool(data.get("is_study")), "course": str(data.get("course") or "").strip(), "items": items}
    return apply_quiz_rule(res, m)


# ---------- перевірки (робить код, а не модель) ----------
def _norm(s: str) -> str:
    s = s.lower().replace("’", "'").replace("ʼ", "'")
    return re.sub(r"\s+", " ", re.sub(r"[^\w' ]+", " ", s)).strip()


def quote_found(quote: str, m: Mail) -> bool:
    """Чи є цитата в листі (з допуском на дрібні розбіжності): захист від вигаданих завдань."""
    if re.search(r"(пише|написав|написала|wrote)\s*:?\s*$", quote.strip(), re.I):
        return False  # «сб, 19 вер. … пише:» — службовий рядок цитування, а не зміст листа
    q, text = _norm(quote), _norm(m.subject + " " + m.body + " " + " ".join(m.attachments))
    if len(q) < 4:
        return False
    if q in text:
        return True
    # Шукаємо найсхожіше вікно слів тієї ж довжини (модель могла змінити відмінок чи розділовий знак).
    qw, tw = q.split(), text.split()
    n = len(qw)
    best = 0.0
    for i in range(max(1, len(tw) - n + 1)):
        window = " ".join(tw[i:i + n])
        sm = difflib.SequenceMatcher(None, window, q)
        if sm.real_quick_ratio() < 0.85 or sm.quick_ratio() < 0.85:
            continue
        best = max(best, sm.ratio())
        if best >= 0.85:
            return True
    return False


MONTHS = r"січ|лют|берез|квіт|трав|черв|лип|серп|верес|жовт|листоп|груд|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec"
DATE_WORDS = re.compile(
    rf"\b\d{{1,2}}[./]\d{{1,2}}\b|\b\d{{1,2}}\s*({MONTHS})|\b({MONTHS})\w*\s+\d{{1,2}}\b|\b\d{{1,2}}:\d{{2}}\b|"
    r"сьогодн|завтра|післязавтра|понеділ|вівтор|серед|четвер|п.ятниц|субот|неділ|тижн|тиждень|до кінця|"
    r"today|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday|week",
    re.I,
)


def has_date_words(text: str) -> bool:
    return bool(DATE_WORDS.search(text or ""))


def validate_item(it: dict, m: Mail) -> dict:
    it["task"] = str(it.get("task", "")).strip()
    it["kind"] = it.get("kind") if it.get("kind") in KINDS else "інше"
    d0 = m.date.date()
    try:
        d = dt.date.fromisoformat(str(it.get("due_date", "")).strip())
        # Строк не може бути раніше дати листа (з допуском на добу) і далі ніж за рік.
        it["due_date"] = d.isoformat() if d0 - dt.timedelta(days=1) <= d <= d0 + dt.timedelta(days=366) else ""
    except ValueError:
        it["due_date"] = ""
    # Модель любить підставляти дату листа, коли строку не названо. Дату приймаємо, лише якщо в листі
    # взагалі є згадка про дату/день/час, а дата «в день листа» — лише якщо про це є в цитаті.
    if it["due_date"] and (not has_date_words(m.subject + " " + m.body)
                           or (it["due_date"] == m.day and not has_date_words(str(it.get("quote", ""))))):
        it["due_date"] = ""
        it["date_dropped"] = True
    t = str(it.get("due_time", "")).strip()
    it["due_time"] = t if re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t) else ""
    it["quote"] = str(it.get("quote", "")).strip()
    it["verified"] = quote_found(it["quote"], m)
    return it


# ---------- злиття між листами ----------
def _similar(a: str, b: str) -> float:
    a, b = _norm(a), _norm(b)
    seq = difflib.SequenceMatcher(None, a, b).ratio()
    wa, wb = set(a.split()), set(b.split())
    return max(seq, len(wa & wb) / len(wa | wb) if wa | wb else 0)


def _numbers(s: str) -> set[str]:
    s = re.sub(r"\b\d{1,2}:\d{2}\b|\b\d{1,2}[./]\d{1,2}([./]\d{2,4})?\b", " ", s)  # час і дати — не номери завдань
    return set(re.findall(r"\d+", s))


def merge_items(per_mail: list[tuple[dict, dict]]) -> list[dict]:
    """Нагадування й повтори зливаються в одне завдання; якщо в пізнішому листі інша дата — строк перенесено.

    per_mail: пари (метадані листа {msg_id, date, subject}, результат extract_mail)."""
    deadlines: list[dict] = []
    for m, res in sorted(per_mail, key=lambda x: x[0]["date"]):
        day = m["date"][:10]
        for it in res["items"]:
            src = {"msg_id": m["msg_id"], "date": day, "subject": m["subject"]}
            same = next((d for d in deadlines
                         if d["sources"][-1]["msg_id"] != m["msg_id"]  # завдання з одного листа не зливаємо
                         and _numbers(d["task"]) == _numbers(it["task"])  # «лаб. 5» і «лаб. 6» — різні завдання
                         and _similar(d["task"], it["task"]) >= 0.6
                         and (not d["course"] or not res["course"] or _similar(d["course"], res["course"]) >= 0.5)), None)
            if same is None:
                deadlines.append({
                    "id": hashlib.sha1(f"{m['msg_id']}|{it['task']}".encode()).hexdigest()[:10],
                    "task": it["task"], "course": res["course"], "kind": it["kind"],
                    "due_date": it["due_date"], "due_time": it["due_time"], "verified": it["verified"],
                    "quote": it["quote"], "sources": [src], "history": [],
                })
                continue
            same["sources"].append(src)
            same["verified"] = same["verified"] or it["verified"]
            if it["due_date"] and it["due_date"] != same["due_date"]:
                if same["due_date"]:
                    same["history"].append({"from": same["due_date"], "to": it["due_date"], "date": day})
                same["due_date"], same["due_time"] = it["due_date"], it["due_time"] or same["due_time"]
                same["quote"] = it["quote"] or same["quote"]
    return deadlines
