"""Оцінка якості на власноруч розміченій вибірці листів.

1. `gold-template` створює CSV з усіма листами за період (без підказок моделі, щоб розмітка була «сліпою»).
2. Я заповнюю для кожного листа колонки task / due_date (по рядку на завдання; порожній task = завдань немає)
   і was_tracked: 1, якщо я тоді вчасно вніс це завдання в календар/нотатки сам, 0 — якщо пропустив або дізнався пізно.
3. `eval` порівнює розмітку з тим, що витягла модель для кожного листа.
"""
from __future__ import annotations

import csv
import difflib
import json
import re
from collections import defaultdict
from pathlib import Path

FIELDS = ["msg_id", "date", "from", "subject", "task", "due_date", "was_tracked"]


def write_template(state: dict, path: Path, since: str | None = None, until: str | None = None) -> int:
    rows = []
    for m in sorted(state["mails"].values(), key=lambda m: m["date"]):
        day = m["date"][:10]
        if (since and day < since) or (until and day > until):
            continue
        rows.append({"msg_id": m["msg_id"], "date": day, "from": m.get("sender_addr", ""),
                     "subject": m["subject"], "task": "", "due_date": "", "was_tracked": ""})
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    return len(rows)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w ]+", " ", s.lower())).strip()


def _sim(a: str, b: str) -> float:
    a, b = _norm(a), _norm(b)
    wa, wb = set(a.split()), set(b.split())
    return max(difflib.SequenceMatcher(None, a, b).ratio(), len(wa & wb) / len(wa | wb) if wa | wb else 0)


def _prf(tp, fp, fn):
    p = tp / (tp + fp) if tp + fp else None
    r = tp / (tp + fn) if tp + fn else None
    f = 2 * p * r / (p + r) if p and r else None
    return p, r, f


def evaluate(state: dict, gold_path: Path) -> dict:
    with gold_path.open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    gold: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        gold[r["msg_id"]]  # лист у вибірці, навіть якщо завдань немає
        if r.get("task", "").strip():
            gold[r["msg_id"]].append(r)
    mails = state["mails"]
    tp = fp = fn = 0
    m_tp = m_fp = m_fn = 0
    date_ok = date_total = 0
    prefilter_lost = 0
    tracked = tracked_total = 0
    unverified_fp = 0
    errors = []
    for mid, g_items in gold.items():
        m = mails.get(mid)
        if m is None:
            continue
        p_items = (m.get("result") or {}).get("items", [])
        if g_items and not m.get("candidate"):
            prefilter_lost += len(g_items)
        # рівень листа: чи є в ньому хоч одне завдання
        if g_items and p_items:
            m_tp += 1
        elif p_items:
            m_fp += 1
        elif g_items:
            m_fn += 1
        used = set()
        for g in g_items:
            if g.get("was_tracked", "").strip() in ("0", "1"):
                tracked_total += 1
                tracked += g["was_tracked"].strip() == "1"
            best = max(((i, _sim(g["task"], p["task"])) for i, p in enumerate(p_items) if i not in used),
                       key=lambda x: x[1], default=(None, 0.0))
            if best[0] is not None and best[1] >= 0.35:
                used.add(best[0])
                tp += 1
                p = p_items[best[0]]
                if g.get("due_date", "").strip():
                    date_total += 1
                    date_ok += p.get("due_date") == g["due_date"].strip()
                    if p.get("due_date") != g["due_date"].strip():
                        errors.append(f"дата: «{g['task']}» еталон {g['due_date']}, модель {p.get('due_date') or '—'} ({m['subject'][:50]})")
            else:
                fn += 1
                errors.append(f"пропущено: «{g['task']}» ({m['subject'][:50]})")
        for i, p in enumerate(p_items):
            if i not in used:
                fp += 1
                unverified_fp += not p.get("verified")
                errors.append(f"зайве: «{p['task']}»{'' if p.get('verified') else ' (⚠ без цитати)'} ({m['subject'][:50]})")
    P, R, F = _prf(tp, fp, fn)
    mP, mR, mF = _prf(m_tp, m_fp, m_fn)
    return {
        "mails": len(gold), "gold_items": tp + fn, "pred_items": tp + fp,
        "item_precision": P, "item_recall": R, "item_f1": F,
        "mail_precision": mP, "mail_recall": mR, "mail_f1": mF,
        "date_accuracy": date_ok / date_total if date_total else None, "dated_matched": date_total,
        "prefilter_lost": prefilter_lost, "unverified_false_positives": unverified_fp,
        "manual_tracked_rate": tracked / tracked_total if tracked_total else None, "tracked_total": tracked_total,
        "errors": errors,
    }


def render(r: dict) -> str:
    pct = lambda x: "—" if x is None else f"{x:.0%}"  # noqa: E731
    out = [f"Розмічено листів: {r['mails']}, завдань в еталоні: {r['gold_items']}, модель знайшла: {r['pred_items']}", "",
           "| Метрика | Значення |", "|---|---|",
           f"| Завдання: precision / recall / F1 | {pct(r['item_precision'])} / {pct(r['item_recall'])} / {pct(r['item_f1'])} |",
           f"| Листи з завданнями: precision / recall | {pct(r['mail_precision'])} / {pct(r['mail_recall'])} |",
           f"| Точність дати (серед знайдених, {r['dated_matched']} шт.) | {pct(r['date_accuracy'])} |",
           f"| Завдань загублено попереднім фільтром | {r['prefilter_lost']} |",
           f"| Зайві завдання без цитати в листі (галюцинації) | {r['unverified_false_positives']} |",
           f"| До: частка завдань, які я сам вчасно зафіксував | {pct(r['manual_tracked_rate'])} ({r['tracked_total']} розмічено) |",
           "", "Помилки:"] + [f"- {e}" for e in r["errors"][:40]]
    return "\n".join(out)
