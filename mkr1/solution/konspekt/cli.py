"""Командний рядок: python -m konspekt <команда> ...

  process     аудіо/субтитри → конспект .md + дедлайни .ics + запис у журнал
  log-review  записати, скільки хвилин пішло на перевірку конспекту
  log-manual  записати ручний конспект без AI (базова лінія «до»)
  stats       таблиця «до / після» з журналу
  eval        якість: WER розпізнавання, покриття термінів, точність дедлайнів
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from dataclasses import asdict
from pathlib import Path

from . import runlog
from .calendar_ics import build_ics
from .llm import LLMClient, LLMConfig, LLMError
from .notes import add_overview, extract_chunk, make_chunks, merge, render_markdown
from .transcribe import Transcript, transcribe

# Оцінка енергії для собівартості локального прогону: MacBook Air M4 під навантаженням ~20 Вт
# (вимірюйте своє: sudo powermetrics). Тариф для населення 4.32 грн/кВт·год (діє в опалювальний сезон 2026/27).
DEFAULT_POWER_W = float(os.environ.get("KONSPEKT_POWER_W", "20"))
DEFAULT_TARIFF = float(os.environ.get("KONSPEKT_TARIFF_UAH", "4.32"))
USD_UAH = float(os.environ.get("KONSPEKT_USD_UAH", "42"))


def _slug(s: str) -> str:
    keep = "".join(c if c.isalnum() else "_" for c in s.lower())
    return "_".join(filter(None, keep.split("_")))[:40]


def cmd_process(a: argparse.Namespace) -> None:
    src = Path(a.input).expanduser()
    if not src.exists():
        sys.exit(f"Файл не знайдено: {src}")
    date = a.date or dt.date.today().isoformat()
    out_dir = Path(a.out).expanduser() / f"{date}_{_slug(a.course)}"
    out_dir.mkdir(parents=True, exist_ok=True)
    t_all = time.perf_counter()

    # 1. Розпізнавання (або завантаження готової розшифровки з кешу)
    cache = out_dir / "transcript.json"
    glossary = Path(a.glossary).read_text(encoding="utf-8").replace("\n", ", ") if a.glossary else None
    if cache.exists() and not a.force:
        tr = Transcript.load(cache)
        print(f"[1/3] Розшифровка з кешу: {cache} ({len(tr.segments)} сегментів)")
        asr_sec_this_run = 0.0
    else:
        print(f"[1/3] Розпізнавання {src.name} ...", flush=True)
        try:
            tr = transcribe(src, backend=a.asr, model=a.asr_model, initial_prompt=glossary)
        except (RuntimeError, ValueError) as e:
            sys.exit(f"Помилка розпізнавання: {e}")
        tr.save(cache)
        (out_dir / "transcript.txt").write_text(
            "\n".join(f"[{s.start:7.1f}] {s.text}" for s in tr.segments), encoding="utf-8")
        asr_sec_this_run = tr.seconds
        print(f"      {tr.duration_sec / 60:.1f} хв аудіо за {tr.seconds:.0f} с, "
              f"{tr.low_conf_count} сегментів з низькою впевненістю")

    # 2. Конспект по фрагментах
    cfg = LLMConfig(base_url=a.base_url or LLMConfig().base_url, model=a.model or LLMConfig().model)
    llm = LLMClient(cfg)
    chunks = make_chunks(tr.segments)
    results = []
    try:
        for ch in chunks:
            print(f"[2/3] Фрагмент {ch.index + 1}/{len(chunks)} ...", flush=True)
            results.append((ch, extract_chunk(llm, ch, len(chunks), a.course, date)))
        notes = merge(a.course, date, results, tr)
        print("[3/3] Огляд і питання для самоперевірки ...", flush=True)
        add_overview(llm, notes)
    except LLMError as e:
        sys.exit(f"Помилка моделі: {e}")

    md = render_markdown(notes, src.name)
    (out_dir / "konspekt.md").write_text(md, encoding="utf-8")
    (out_dir / "notes.json").write_text(json.dumps(asdict(notes), ensure_ascii=False, indent=1), encoding="utf-8")
    ics = build_ics(notes.tasks, a.course, date, src.name)
    if ics:
        (out_dir / "deadlines.ics").write_text(ics, encoding="utf-8", newline="")

    total = time.perf_counter() - t_all
    energy_kwh = DEFAULT_POWER_W * total / 3600 / 1000
    rec = runlog.append({
        "kind": "ai", "course": a.course, "date": date, "source": src.name, "out": str(out_dir),
        "audio_min": round(tr.duration_sec / 60, 2), "asr_backend": tr.backend, "asr_model": tr.model,
        "asr_sec": round(asr_sec_this_run, 1), "llm_model": cfg.model, "llm_base_url": cfg.base_url,
        "llm_calls": llm.usage.calls, "llm_retries": llm.usage.retries,
        "prompt_tokens": llm.usage.prompt_tokens, "completion_tokens": llm.usage.completion_tokens,
        "llm_sec": round(llm.usage.seconds, 1), "total_sec": round(total, 1),
        "chunks": len(chunks), "terms": len(notes.terms), "tasks": len(notes.tasks),
        "tasks_dated": sum(bool(t.get("due_date")) for t in notes.tasks),
        "low_conf_segments": tr.low_conf_count,
        "api_cost_usd": round(llm.cost_usd(), 5), "energy_kwh": round(energy_kwh, 5),
        "energy_cost_uah": round(energy_kwh * DEFAULT_TARIFF, 4),
    }, Path(a.log))
    print(f"\nГотово за {total / 60:.1f} хв → {out_dir / 'konspekt.md'}")
    if ics:
        print(f"Дедлайни для календаря → {out_dir / 'deadlines.ics'}")
    print(f"Запуск {rec['id']} записано в журнал. Після перевірки конспекту:\n"
          f"  python -m konspekt log-review {rec['id']} --minutes <скільки хвилин правили>")


def cmd_log_review(a):
    run = runlog.find_run(a.run_id, Path(a.log))
    rec = runlog.append({"kind": "review", "run_id": run["id"], "course": run["course"], "date": run["date"],
                         "minutes": a.minutes, "fixes": a.fixes, "missed_tasks": a.missed_tasks,
                         "note": a.note}, Path(a.log))
    print(f"Записано перевірку {rec['id']} для запуску {run['id']}: {a.minutes} хв.")


def cmd_log_manual(a):
    rec = runlog.append({"kind": "manual", "course": a.course, "date": a.date or dt.date.today().isoformat(),
                         "audio_min": a.audio_min, "minutes": a.minutes, "note": a.note}, Path(a.log))
    print(f"Записано ручний конспект {rec['id']}: {a.minutes} хв на {a.audio_min} хв запису.")


def cmd_stats(a):
    from .stats import render_stats
    print(render_stats(runlog.read(Path(a.log)), usd_uah=USD_UAH))


def cmd_eval(a):
    from .evaluate import run_eval
    print(run_eval(a))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m konspekt", description="Конспекти пар з аудіозаписів")
    p.add_argument("--log", default=str(runlog.DEFAULT_LOG), help="журнал запусків (runs.jsonl)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("process", help="аудіо або субтитри → конспект")
    s.add_argument("input", help="аудіо (.m4a/.mp3/.wav/...) або розшифровка (.vtt/.srt/.txt)")
    s.add_argument("--course", required=True, help="назва дисципліни")
    s.add_argument("--date", help="дата пари РРРР-ММ-ДД (потрібна для дедлайнів), за замовчуванням сьогодні")
    s.add_argument("--glossary", help="файл з термінами дисципліни, підказка для Whisper")
    s.add_argument("--out", default=str(Path.home() / "konspekty"), help="куди складати конспекти")
    s.add_argument("--asr", choices=["mlx", "faster-whisper"], help="бекенд розпізнавання")
    s.add_argument("--asr-model", help="модель Whisper")
    s.add_argument("--model", help="модель LLM (env KONSPEKT_LLM_MODEL, за замовчуванням konspekt)")
    s.add_argument("--base-url", help="OpenAI-сумісний API (env KONSPEKT_LLM_BASE_URL)")
    s.add_argument("--force", action="store_true", help="розпізнати аудіо заново, ігноруючи кеш")
    s.set_defaults(func=cmd_process)

    s = sub.add_parser("log-review", help="час перевірки AI-конспекту")
    s.add_argument("run_id", help="id запуску або last")
    s.add_argument("--minutes", type=float, required=True)
    s.add_argument("--fixes", type=int, default=0, help="скільки фактичних помилок виправили")
    s.add_argument("--missed-tasks", type=int, default=0, help="скільки завдань/дедлайнів AI пропустив")
    s.add_argument("--note", default="")
    s.set_defaults(func=cmd_log_review)

    s = sub.add_parser("log-manual", help="ручний конспект без AI (базова лінія)")
    s.add_argument("--course", required=True)
    s.add_argument("--date")
    s.add_argument("--audio-min", type=float, required=True, help="тривалість запису/пари, хв")
    s.add_argument("--minutes", type=float, required=True, help="скільки хвилин пішло на конспект")
    s.add_argument("--note", default="")
    s.set_defaults(func=cmd_log_manual)

    s = sub.add_parser("stats", help="таблиця до/після з журналу")
    s.set_defaults(func=cmd_stats)

    s = sub.add_parser("eval", help="оцінка якості на розмічених прикладах")
    s.add_argument("--hyp", help="розшифровка Whisper (transcript.json або .txt)")
    s.add_argument("--ref", help="еталонна ручна розшифровка уривка (.txt)")
    s.add_argument("--notes", help="notes.json конспекту")
    s.add_argument("--gold", help="еталон: JSON {terms: [...], tasks: [{task, due_date}]}")
    s.set_defaults(func=cmd_eval)
    return p


def main(argv=None) -> None:
    a = build_parser().parse_args(argv)
    a.func(a)
