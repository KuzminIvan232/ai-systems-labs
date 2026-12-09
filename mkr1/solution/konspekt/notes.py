"""Крок 2: розшифровка → структурований конспект (map по фрагментах → злиття в Python → огляд від LLM)."""
from __future__ import annotations

import datetime as dt
import difflib
import re
from dataclasses import dataclass, field
from pathlib import Path

from .llm import LLMClient
from .transcribe import Segment, Transcript, fmt_ts

PROMPTS = Path(__file__).parent / "prompts"
WEEKDAYS = ["понеділок", "вівторок", "середа", "четвер", "пʼятниця", "субота", "неділя"]

# ~1100 слів української ≈ 3–4 тис. токенів Qwen3 разом із таймкодами: фрагмент + промпт + відповідь
# вміщаються в контекст 10K (див. Modelfile). Межу ставимо між сегментами, щоб не різати речення.
CHUNK_WORDS = 1100
# Таймкод ставимо не перед кожним сегментом Whisper (~5 с), а раз на ~30 с — це економить токени.
LINE_SECONDS = 30


def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


_S = {"type": "string"}
_ITEMS = lambda props: {"type": "array", "items": _obj(props)}  # noqa: E731

MAP_SCHEMA = _obj({
    "title": _S,
    "key_points": _ITEMS({"text": _S, "t": _S}),
    "terms": _ITEMS({"term": _S, "definition": _S, "t": _S}),
    "formulas": _ITEMS({"text": _S, "explanation": _S, "t": _S}),
    "examples": _ITEMS({"text": _S, "t": _S}),
    "tasks": _ITEMS({"task": _S, "due_text": _S, "due_date": _S, "t": _S}),
})

OVERVIEW_SCHEMA = _obj({
    "topic": _S,
    "summary": {"type": "array", "items": _S},
    "questions": {"type": "array", "items": _S},
})


@dataclass
class Chunk:
    index: int
    start: float
    end: float
    lines: list[str]

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


@dataclass
class Notes:
    course: str
    date: str
    topic: str = ""
    summary: list[str] = field(default_factory=list)
    questions: list[str] = field(default_factory=list)
    parts: list[dict] = field(default_factory=list)      # [{title, start, end, key_points}]
    terms: list[dict] = field(default_factory=list)
    formulas: list[dict] = field(default_factory=list)
    examples: list[dict] = field(default_factory=list)
    tasks: list[dict] = field(default_factory=list)
    low_conf: list[dict] = field(default_factory=list)   # фрагменти, які варто переслухати


def make_chunks(segments: list[Segment], chunk_words: int = CHUNK_WORDS) -> list[Chunk]:
    # 1) зливаємо сегменти в рядки по ~30 с з одним таймкодом
    lines: list[tuple[float, float, str]] = []
    cur_start, cur_end, cur_text = None, 0.0, []
    for s in segments:
        if cur_start is None:
            cur_start = s.start
        cur_text.append(s.text)
        cur_end = s.end
        if s.end - cur_start >= LINE_SECONDS:
            lines.append((cur_start, cur_end, " ".join(cur_text)))
            cur_start, cur_text = None, []
    if cur_text:
        lines.append((cur_start, cur_end, " ".join(cur_text)))
    # 2) групуємо рядки у фрагменти до chunk_words слів
    chunks: list[Chunk] = []
    buf: list[tuple[float, float, str]] = []
    words = 0
    for ln in lines:
        n = len(ln[2].split())
        if buf and words + n > chunk_words:
            chunks.append(_chunk(len(chunks), buf))
            buf, words = [], 0
        buf.append(ln)
        words += n
    if buf:
        chunks.append(_chunk(len(chunks), buf))
    return chunks


def _chunk(i: int, buf) -> Chunk:
    return Chunk(i, buf[0][0], buf[-1][1], [f"[{fmt_ts(a)}] {t}" for a, _, t in buf])


def _date_context(date: str) -> str:
    d = dt.date.fromisoformat(date)
    return f"Дата пари: {date} ({WEEKDAYS[d.weekday()]})."


def extract_chunk(llm: LLMClient, chunk: Chunk, total: int, course: str, date: str) -> dict:
    user = (
        f"Дисципліна: {course}. {_date_context(date)}\n"
        f"Фрагмент {chunk.index + 1} з {total} ({fmt_ts(chunk.start)}–{fmt_ts(chunk.end)}).\n\n"
        f"Розшифровка:\n{chunk.text}"
    )
    data = llm.chat_json(
        [{"role": "system", "content": (PROMPTS / "map_system.txt").read_text(encoding="utf-8")},
         {"role": "user", "content": user}],
        MAP_SCHEMA,
    )
    for key in ("key_points", "terms", "formulas", "examples", "tasks"):
        data[key] = [x for x in data.get(key) or [] if isinstance(x, dict)]
        for x in data[key]:
            x["t"] = _clamp_ts(x.get("t", ""), chunk)
    data.setdefault("title", "")
    return data


def _clamp_ts(t: str, chunk: Chunk) -> str:
    """Таймкод від моделі має бути в межах фрагмента, інакше ставимо початок фрагмента."""
    m = re.fullmatch(r"\[?(\d{1,2}):(\d{2}):(\d{2})\]?", (t or "").strip())
    if m:
        sec = int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])
        if chunk.start - 1 <= sec <= chunk.end + 1:
            return fmt_ts(sec)
    return fmt_ts(chunk.start)


def _similar(a: str, b: str, thr: float = 0.8) -> bool:
    a, b = a.lower().strip(), b.lower().strip()
    return a == b or difflib.SequenceMatcher(None, a, b).ratio() >= thr


def _dedupe(items: list[dict], key: str, longer: str | None = None) -> list[dict]:
    out: list[dict] = []
    for it in items:
        if not str(it.get(key, "")).strip():
            continue
        dup = next((o for o in out if _similar(o[key], it[key])), None)
        if dup is None:
            out.append(dict(it))
        elif longer and len(it.get(longer, "")) > len(dup.get(longer, "")):
            dup[longer] = it[longer]
    return out


def validate_due(task: dict, lecture_date: str) -> dict:
    """Дата від моделі приймається лише якщо вона коректна і не раніше дати пари (та не далі ніж за рік)."""
    d0 = dt.date.fromisoformat(lecture_date)
    due = (task.get("due_date") or "").strip()
    try:
        d = dt.date.fromisoformat(due)
        if not (d0 <= d <= d0 + dt.timedelta(days=366)):
            raise ValueError
        task["due_date"] = d.isoformat()
    except ValueError:
        task["due_date"] = ""
    return task


def merge(course: str, date: str, chunk_results: list[tuple[Chunk, dict]], transcript: Transcript) -> Notes:
    n = Notes(course=course, date=date)
    for ch, r in chunk_results:
        n.parts.append({"title": r.get("title", ""), "start": fmt_ts(ch.start), "end": fmt_ts(ch.end),
                        "key_points": r["key_points"]})
        n.terms += r["terms"]
        n.formulas += r["formulas"]
        n.examples += r["examples"]
        n.tasks += r["tasks"]
    n.terms = _dedupe(n.terms, "term", longer="definition")
    n.formulas = _dedupe(n.formulas, "text")
    n.examples = _dedupe(n.examples, "text")
    n.tasks = [validate_due(t, date) for t in _dedupe(n.tasks, "task")]
    n.low_conf = [{"t": fmt_ts(s.start), "text": s.text} for s in transcript.segments if s.low_conf]
    return n


def add_overview(llm: LLMClient, notes: Notes) -> None:
    lines = []
    for p in notes.parts:
        lines.append(f"## {p['title']} ({p['start']})")
        lines += [f"- {k['text']}" for k in p["key_points"]]
    if notes.terms:
        lines.append("Терміни: " + ", ".join(t["term"] for t in notes.terms))
    data = llm.chat_json(
        [{"role": "system", "content": (PROMPTS / "overview_system.txt").read_text(encoding="utf-8")},
         {"role": "user", "content": f"Дисципліна: {notes.course}. Дата: {notes.date}.\n\n" + "\n".join(lines)}],
        OVERVIEW_SCHEMA,
    )
    notes.topic = str(data.get("topic", "")).strip()
    notes.summary = [str(x) for x in data.get("summary", []) if str(x).strip()]
    notes.questions = [str(x) for x in data.get("questions", []) if str(x).strip()]


def render_markdown(n: Notes, source_name: str) -> str:
    out = [f"# {n.course}: {n.topic or 'конспект пари'}", "",
           f"**Дата:** {n.date} · **Джерело:** `{source_name}` · *конспект згенеровано автоматично, перевірте таймкоди*", ""]
    if n.summary:
        out += ["## Головне за пару", ""] + [f"- {s}" for s in n.summary] + [""]
    if n.tasks:
        out += ["## Завдання й дедлайни", "", "| Що зробити | Строк (як сказано) | Дата | Час у записі |",
                "|---|---|---|---|"]
        for t in n.tasks:
            out.append(f"| {_cell(t['task'])} | {_cell(t.get('due_text', ''))} | {t.get('due_date') or '—'} | {t['t']} |")
        out.append("")
    out += ["## План пари", ""]
    for p in n.parts:
        out.append(f"### [{p['start']}–{p['end']}] {p['title']}")
        out += [f"- {k['text']} *({k['t']})*" for k in p["key_points"]] + [""]
    if n.terms:
        out += ["## Терміни", ""] + [f"- **{t['term']}** — {t['definition']} *({t['t']})*" for t in n.terms] + [""]
    if n.formulas:
        out += ["## Формули й алгоритми", ""] + [f"- {f['text']} — {f['explanation']} *({f['t']})*" for f in n.formulas] + [""]
    if n.examples:
        out += ["## Приклади", ""] + [f"- {e['text']} *({e['t']})*" for e in n.examples] + [""]
    if n.questions:
        out += ["## Питання для самоперевірки", ""] + [f"{i}. {q}" for i, q in enumerate(n.questions, 1)] + [""]
    if n.low_conf:
        out += ["## Варто переслухати (низька впевненість розпізнавання)", ""]
        out += [f"- {x['t']}: «{x['text'][:120]}»" for x in n.low_conf[:15]] + [""]
    return "\n".join(out)


def _cell(s: str) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ")
