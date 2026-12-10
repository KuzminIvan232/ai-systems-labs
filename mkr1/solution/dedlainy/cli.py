"""Командний рядок: python -m dedlainy <команда> ...

  run            прочитати листи (mbox / .eml / IMAP), витягти завдання, оновити дайджест і календар
  log-review     скільки хвилин пішло на перевірку дайджесту
  log-manual     ручний розбір пошти без AI (базова лінія «до»)
  stats          таблиця «до / після»
  gold-template  CSV для ручної розмітки листів
  eval           якість проти розмітки
  anonymize      анонімізовані докази для публічного репозиторію
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path

from . import runlog
from .calendar_ics import build_ics
from .digest import render_digest
from .extract import extract_mail, is_candidate, merge_items
from .llm import LLMClient, LLMConfig, LLMError
from .mail import load_mails

# Собівартість локального прогону: MacBook Air M4 під навантаженням ~20 Вт (своє можна виміряти:
# sudo powermetrics), тариф для населення 4.32 грн/кВт·год (діє в опалювальний сезон 2026/27).
POWER_W = float(os.environ.get("DEDLAINY_POWER_W", "20"))
TARIFF = float(os.environ.get("DEDLAINY_TARIFF_UAH", "4.32"))
USD_UAH = float(os.environ.get("DEDLAINY_USD_UAH", "42"))
DEFAULT_OUT = Path(os.environ.get("DEDLAINY_OUT", Path.home() / "dedlainy"))


def _date(s):
    return dt.date.fromisoformat(s) if s else None


def _load_state(out: Path) -> dict:
    p = out / "state.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return {"mails": {}, "stats": {}}


def _save_outputs(out: Path, state: dict, include_unverified: bool = False) -> list[dict]:
    per_mail = [(m, m["result"]) for m in state["mails"].values() if m.get("result")]
    deadlines = merge_items(per_mail)
    state["stats"] = {"mails": len(state["mails"]),
                      "candidates": sum(bool(m.get("candidate")) for m in state["mails"].values()),
                      "study": sum(bool(m.get("result") and m["result"]["is_study"]) for m in state["mails"].values())}
    (out / "state.json").write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "deadlines.json").write_text(json.dumps(deadlines, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "digest.md").write_text(render_digest(deadlines, stats=state["stats"]), encoding="utf-8")
    ics = build_ics(deadlines, include_unverified)
    if ics:
        with open(out / "deadlines.ics", "w", encoding="utf-8", newline="") as f:  # CRLF за RFC 5545
            f.write(ics)
    return deadlines


def cmd_run(a):
    out = Path(a.out).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    try:
        mails = load_mails(a.source, since=_date(a.since), until=_date(a.until), label=a.label)
    except RuntimeError as e:
        sys.exit(f"Помилка читання пошти: {e}")
    state = _load_state(out)
    new = [m for m in mails if m.msg_id not in state["mails"] or a.force]
    if a.limit:
        new = new[: a.limit]
    print(f"Листів у джерелі: {len(mails)}, нових для обробки: {len(new)}")

    llm = LLMClient(LLMConfig(base_url=a.base_url or LLMConfig().base_url, model=a.model or LLMConfig().model,
                              max_tokens=1200))
    candidates = 0
    failed = 0
    for i, m in enumerate(new, 1):
        cand, reason = (True, "без фільтра") if a.no_prefilter else is_candidate(m)
        rec = {**m.to_dict(), "candidate": cand, "reason": reason, "result": None}
        if not cand:
            rec["body"] = ""  # тіло нецікавих листів не зберігаємо
        else:
            candidates += 1
            print(f"[{i}/{len(new)}] {m.day} {m.subject[:70]}", flush=True)
            try:
                rec["result"] = extract_mail(llm, m)
            except LLMError as e:
                if "підключитися" in str(e) or "не знайдена" in str(e):
                    _save_outputs(out, state, a.include_unverified)
                    sys.exit(f"Помилка моделі: {e}")
                failed += 1
                print(f"      пропущено: {e}")
                continue  # лист не позначаємо обробленим — спробуємо наступного разу
            n = len(rec["result"]["items"])
            if n:
                print(f"      → {n} завд.: " + "; ".join(f"{it['task']} [{it['due_date'] or 'без дати'}]"
                                                      + ("" if it["verified"] else " ⚠") for it in rec["result"]["items"]))
        state["mails"][m.msg_id] = rec
        if i % 10 == 0:
            _save_outputs(out, state, a.include_unverified)  # проміжне збереження: перерваний прогін не губить роботу
    deadlines = _save_outputs(out, state, a.include_unverified)

    total = time.perf_counter() - t0
    kwh = POWER_W * total / 3600 / 1000
    days = [m.day for m in new]
    rec = runlog.append({
        "kind": "ai", "source": Path(a.source).name if not a.source.startswith("imap") else a.source,
        "period": f"{min(days)}…{max(days)}" if days else "", "mails": len(new), "new_mails": len(new),
        "candidates": candidates, "failed": failed, "llm_model": llm.config.model, "llm_calls": llm.usage.calls,
        "llm_retries": llm.usage.retries, "prompt_tokens": llm.usage.prompt_tokens,
        "completion_tokens": llm.usage.completion_tokens, "llm_sec": round(llm.usage.seconds, 1),
        "total_sec": round(total, 1), "deadlines": len(deadlines),
        "deadlines_verified": sum(d["verified"] for d in deadlines),
        "api_cost_usd": round(llm.cost_usd(), 5), "energy_kwh": round(kwh, 5),
        "energy_cost_uah": round(kwh * TARIFF, 4),
    }, Path(a.log))
    print(f"\nГотово за {total:.0f} с: {candidates} навчальних кандидатів, {len(deadlines)} завдань загалом.")
    print(f"Дайджест → {out / 'digest.md'}")
    if (out / "deadlines.ics").exists():
        print(f"Календар → {out / 'deadlines.ics'} (повторний імпорт оновлює події)")
    print(f"Прогін {rec['id']} у журналі. Після перевірки: python -m dedlainy log-review {rec['id']} --minutes N")


def cmd_log_review(a):
    run = runlog.find_run(a.run_id, Path(a.log))
    rec = runlog.append({"kind": "review", "run_id": run["id"], "minutes": a.minutes, "wrong": a.wrong,
                         "missed": a.missed, "note": a.note}, Path(a.log))
    print(f"Записано перевірку {rec['id']} для прогону {run['id']}: {a.minutes} хв.")


def cmd_log_manual(a):
    rec = runlog.append({"kind": "manual", "mails": a.mails, "minutes": a.minutes, "period": a.period,
                         "note": a.note}, Path(a.log))
    print(f"Записано ручний розбір {rec['id']}: {a.minutes} хв на {a.mails} листів.")


def cmd_stats(a):
    from .stats import render_stats
    ev_path = Path(a.out).expanduser() / "eval.json"
    ev = json.loads(ev_path.read_text(encoding="utf-8")) if ev_path.exists() else None
    print(render_stats(runlog.read(Path(a.log)), ev, usd_uah=USD_UAH))


def cmd_gold_template(a):
    from .evaluate import write_template
    n = write_template(_load_state(Path(a.out).expanduser()), Path(a.path), a.since, a.until)
    print(f"Шаблон розмітки на {n} листів → {a.path}. Заповніть task / due_date / was_tracked.")


def cmd_eval(a):
    from .evaluate import evaluate, render
    out = Path(a.out).expanduser()
    r = evaluate(_load_state(out), Path(a.gold))
    (out / "eval.json").write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    print(render(r))


def cmd_anonymize(a):
    from .anonymize import export_evidence
    names = []
    if a.names:
        names = [l.strip() for l in Path(a.names).read_text(encoding="utf-8").splitlines() if l.strip()]
    files = export_evidence(Path(a.out).expanduser(), Path(a.to), names, a.samples)
    print("Записано (ПЕРЕГЛЯНЬТЕ перед комітом!):\n" + "\n".join(f"  {p}" for p in files))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m dedlainy", description="Дедлайни з навчальної пошти")
    p.add_argument("--log", default=str(runlog.DEFAULT_LOG), help="журнал запусків")
    p.add_argument("--out", default=str(DEFAULT_OUT), help="тека зі станом, дайджестом і календарем")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("run", help="обробити нові листи")
    s.add_argument("source", help="файл .mbox, файл/тека .eml або imap[:ПАПКА]")
    s.add_argument("--since", help="лише листи від дати РРРР-ММ-ДД")
    s.add_argument("--until", help="лише листи до дати РРРР-ММ-ДД")
    s.add_argument("--label", help="лише листи з цією міткою Gmail (з експорту Takeout)")
    s.add_argument("--limit", type=int, help="обробити не більше N нових листів")
    s.add_argument("--no-prefilter", action="store_true", help="відправляти в модель усі листи")
    s.add_argument("--include-unverified", action="store_true", help="класти в календар і завдання без цитати")
    s.add_argument("--force", action="store_true", help="переобробити вже оброблені листи")
    s.add_argument("--model", help="модель LLM (env DEDLAINY_LLM_MODEL)")
    s.add_argument("--base-url", help="OpenAI-сумісний API (env DEDLAINY_LLM_BASE_URL)")
    s.set_defaults(func=cmd_run)

    s = sub.add_parser("log-review", help="час перевірки дайджесту")
    s.add_argument("run_id", help="id прогону або last")
    s.add_argument("--minutes", type=float, required=True)
    s.add_argument("--wrong", type=int, default=0, help="скільки завдань у дайджесті виявились хибними")
    s.add_argument("--missed", type=int, default=0, help="скільки завдань AI пропустив (помічено вручну)")
    s.add_argument("--note", default="")
    s.set_defaults(func=cmd_log_review)

    s = sub.add_parser("log-manual", help="ручний розбір пошти без AI")
    s.add_argument("--mails", type=int, required=True, help="скільки листів переглянуто")
    s.add_argument("--minutes", type=float, required=True, help="скільки хвилин це зайняло")
    s.add_argument("--period", default="", help="за який період листи")
    s.add_argument("--note", default="")
    s.set_defaults(func=cmd_log_manual)

    sub.add_parser("stats", help="таблиця до/після").set_defaults(func=cmd_stats)

    s = sub.add_parser("gold-template", help="CSV для ручної розмітки")
    s.add_argument("path")
    s.add_argument("--since")
    s.add_argument("--until")
    s.set_defaults(func=cmd_gold_template)

    s = sub.add_parser("eval", help="якість проти розмітки")
    s.add_argument("--gold", required=True)
    s.set_defaults(func=cmd_eval)

    s = sub.add_parser("anonymize", help="анонімізовані докази")
    s.add_argument("--to", required=True, help="куди писати (наприклад ../evidence)")
    s.add_argument("--names", help="файл з іменами для приховування (по одному на рядок)")
    s.add_argument("--samples", type=int, default=10)
    s.set_defaults(func=cmd_anonymize)
    return p


def main(argv=None) -> None:
    a = build_parser().parse_args(argv)
    a.func(a)
