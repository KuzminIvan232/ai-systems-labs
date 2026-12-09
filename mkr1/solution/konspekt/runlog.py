"""Журнал запусків (runs.jsonl): докази реального використання й дані для таблиці «до / після».

Типи записів:
  ai      — автоматичний конспект (пише команда process);
  review  — скільки хвилин пішло на перевірку й правки AI-конспекту (команда log-review);
  manual  — конспект вручну без AI, базова лінія «до» (команда log-manual).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import uuid
from pathlib import Path

DEFAULT_LOG = Path(os.environ.get("KONSPEKT_LOG", Path.home() / "konspekty" / "runs.jsonl"))


def now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def append(record: dict, log: Path = DEFAULT_LOG) -> dict:
    log.parent.mkdir(parents=True, exist_ok=True)
    record = {"id": uuid.uuid4().hex[:8], "ts": now(), **record}
    with log.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def read(log: Path = DEFAULT_LOG) -> list[dict]:
    if not log.exists():
        return []
    return [json.loads(l) for l in log.read_text(encoding="utf-8").splitlines() if l.strip()]


def find_run(run_id: str, log: Path = DEFAULT_LOG) -> dict:
    ai = [r for r in read(log) if r.get("kind") == "ai"]
    if not ai:
        raise SystemExit("У журналі ще немає жодного AI-запуску.")
    if run_id == "last":
        return ai[-1]
    for r in ai:
        if r["id"] == run_id:
            return r
    raise SystemExit(f"Запуск {run_id} не знайдено в {log}")
