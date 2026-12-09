"""Оцінка якості на власноруч розмічених прикладах.

* WER (word error rate) розпізнавання: еталонна ручна розшифровка уривка 2–3 хв проти Whisper.
  Перший рядок еталона може задавати уривок: `#range 600 780` (секунди) — тоді з transcript.json
  береться лише цей проміжок.
* Покриття термінів: які терміни з еталонного списку (наприклад, з слайдів лекції) є в конспекті.
* Завдання й дедлайни: precision / recall і точність дат відносно того, що реально оголосив викладач.
"""
from __future__ import annotations

import difflib
import json
import re
from pathlib import Path

from .transcribe import Transcript


def normalize(text: str) -> list[str]:
    text = text.lower().replace("’", "'").replace("ʼ", "'").replace("`", "'").replace("ё", "е")
    text = re.sub(r"[^\w' ]+", " ", text)
    return [w.strip("'") for w in text.split() if w.strip("'")]


def wer(ref: str, hyp: str) -> tuple[float, int]:
    r, h = normalize(ref), normalize(hyp)
    prev = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        cur = [i] + [0] * len(h)
        for j in range(1, len(h) + 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r[i - 1] != h[j - 1]))
        prev = cur
    return (prev[-1] / len(r) if r else 0.0), len(r)


def _hyp_text(path: Path, rng: tuple[float, float] | None) -> str:
    if path.suffix == ".json":
        tr = Transcript.load(path)
        segs = tr.segments
        if rng:
            segs = [s for s in segs if s.end > rng[0] and s.start < rng[1]]
        return " ".join(s.text for s in segs)
    return re.sub(r"^\[\s*[\d.]+\]\s*", "", path.read_text(encoding="utf-8"), flags=re.M)


def _sim(a: str, b: str) -> float:
    a, b = " ".join(normalize(a)), " ".join(normalize(b))
    seq = difflib.SequenceMatcher(None, a, b).ratio()
    wa, wb = set(a.split()), set(b.split())
    jac = len(wa & wb) / len(wa | wb) if wa | wb else 0
    return max(seq, jac)


def eval_notes(notes: dict, gold: dict) -> dict:
    text = json.dumps(notes, ensure_ascii=False).lower()
    note_terms = [t["term"] for t in notes.get("terms", [])]
    gt = gold.get("terms", [])
    hit_terms = [t for t in gt
                 if t.lower() in text or any(_sim(t, n) >= 0.75 for n in note_terms)]
    g_tasks, p_tasks = gold.get("tasks", []), notes.get("tasks", [])
    matched, used = [], set()
    for g in g_tasks:
        best = max(((i, _sim(g["task"], p["task"])) for i, p in enumerate(p_tasks) if i not in used),
                   key=lambda x: x[1], default=(None, 0))
        if best[0] is not None and best[1] >= 0.35:
            used.add(best[0])
            matched.append((g, p_tasks[best[0]]))
    dated = [(g, p) for g, p in matched if g.get("due_date")]
    return {
        "terms_gold": len(gt), "terms_hit": len(hit_terms),
        "terms_missed": [t for t in gt if t not in hit_terms],
        "tasks_gold": len(g_tasks), "tasks_pred": len(p_tasks), "tasks_matched": len(matched),
        "task_recall": len(matched) / len(g_tasks) if g_tasks else None,
        "task_precision": len(matched) / len(p_tasks) if p_tasks else None,
        "due_date_acc": (sum(g["due_date"] == p.get("due_date") for g, p in dated) / len(dated)) if dated else None,
        "pairs": [(g["task"], p["task"], g.get("due_date", ""), p.get("due_date", "")) for g, p in matched],
    }


def run_eval(a) -> str:
    out = []
    if a.hyp and a.ref:
        ref_raw = Path(a.ref).read_text(encoding="utf-8")
        rng = None
        m = re.match(r"#range\s+([\d.]+)\s+([\d.]+)\s*\n", ref_raw)
        if m:
            rng = (float(m[1]), float(m[2]))
            ref_raw = ref_raw[m.end():]
        w, n = wer(ref_raw, _hyp_text(Path(a.hyp), rng))
        out.append(f"WER розпізнавання: {w:.1%} (еталон {n} слів{', уривок %.0f–%.0f с' % rng if rng else ''})")
    if a.notes and a.gold:
        r = eval_notes(json.loads(Path(a.notes).read_text(encoding="utf-8")),
                       json.loads(Path(a.gold).read_text(encoding="utf-8")))
        pct = lambda x: "—" if x is None else f"{x:.0%}"  # noqa: E731
        out.append(f"Покриття термінів: {r['terms_hit']}/{r['terms_gold']}"
                   + (f" (пропущено: {', '.join(r['terms_missed'])})" if r["terms_missed"] else ""))
        out.append(f"Завдання: recall {pct(r['task_recall'])}, precision {pct(r['task_precision'])} "
                   f"({r['tasks_matched']} збігів, еталон {r['tasks_gold']}, знайдено {r['tasks_pred']}); "
                   f"точність дат {pct(r['due_date_acc'])}")
        for g, p, gd, pd in r["pairs"]:
            out.append(f"  ✓ «{g}» ↔ «{p}»  дата: еталон {gd or '—'}, AI {pd or '—'}")
    if not out:
        out.append("Нічого оцінювати: передайте --hyp і --ref та/або --notes і --gold.")
    return "\n".join(out)
