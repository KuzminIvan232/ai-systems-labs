"""Тести конвеєра без справжньої моделі: підставний OpenAI-сумісний сервер на localhost.

Запуск з теки solution:  python -m unittest discover -s tests -v
"""
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from konspekt import cli, runlog  # noqa: E402
from konspekt.calendar_ics import build_ics  # noqa: E402
from konspekt.evaluate import eval_notes, wer  # noqa: E402
from konspekt.llm import LLMClient, LLMConfig, LLMError, parse_json  # noqa: E402
from konspekt.notes import make_chunks, validate_due  # noqa: E402
from konspekt.transcribe import load_subtitles  # noqa: E402

EX = ROOT / "examples"

MAP_ANSWER = {
    "title": "Вступ до RAG",
    "key_points": [{"text": "RAG додає до промпту знайдені фрагменти документів.", "t": "00:00:20"}],
    "terms": [{"term": "RAG", "definition": "генерація з доповненням через пошук", "t": "00:00:00"},
              {"term": "BM25", "definition": "лексичний пошук за збігами слів", "t": "00:01:05"}],
    "formulas": [{"text": "cos(a,b) = a·b / (|a||b|)", "explanation": "косинусна подібність", "t": "00:00:50"}],
    "examples": [],
    "tasks": [{"task": "Здати шосту лабораторну з RAG", "due_text": "до суботи, дванадцятого грудня",
               "due_date": "2026-12-12", "t": "00:00:07"},
              {"task": "Підготуватися до опитування з ембедингів", "due_text": "на наступній парі, у вівторок",
               "due_date": "2026-12-15", "t": "99:00:00"},
              {"task": "Здати шосту лабораторну з RAG.", "due_text": "", "due_date": "2025-01-01", "t": "00:00:07"}],
}
OVERVIEW_ANSWER = {"topic": "RAG: пошук + генерація", "summary": ["RAG поєднує пошук і LLM."],
                   "questions": ["Що таке MRR?"]}


class FakeLLM(BaseHTTPRequestHandler):
    mode = "ok"
    calls = 0

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeLLM.calls += 1
        system = body["messages"][0]["content"]
        ans = OVERVIEW_ANSWER if "оформити конспект" in system else MAP_ANSWER
        content = json.dumps(ans, ensure_ascii=False)
        if FakeLLM.mode == "bad_once" and len(body["messages"]) == 2:
            content = "Ось конспект: {не json"
        resp = {"choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 300}}
        data = json.dumps(resp).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class PipelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), FakeLLM)
        cls.url = f"http://127.0.0.1:{cls.server.server_port}/v1"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        FakeLLM.mode, FakeLLM.calls = "ok", 0
        self.tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_subtitles_and_chunks(self):
        tr = load_subtitles(EX / "sample_lecture.vtt")
        self.assertEqual(len(tr.segments), 18)
        self.assertGreater(tr.duration_sec, 120)
        chunks = make_chunks(tr.segments, chunk_words=120)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(c.lines[0].startswith("[00:") for c in chunks))
        # жоден текст не загубився
        joined = " ".join(" ".join(l.split("] ", 1)[1] for l in c.lines) for c in chunks)
        self.assertEqual(joined.split(), tr.text.split())

    def test_process_end_to_end(self):
        log = self.tmpdir / "runs.jsonl"
        cli.main(["--log", str(log), "process", str(EX / "sample_lecture.vtt"), "--course", "Системи ШІ",
                  "--date", "2026-12-08", "--out", str(self.tmpdir), "--base-url", self.url, "--model", "fake"])
        out = next(self.tmpdir.glob("2026-12-08_*"))
        md = (out / "konspekt.md").read_text(encoding="utf-8")
        self.assertIn("RAG: пошук + генерація", md)
        self.assertIn("## Завдання й дедлайни", md)
        notes = json.loads((out / "notes.json").read_text(encoding="utf-8"))
        # дубль завдання злитий, дата 2025 відкинута, таймкод поза фрагментом виправлено
        self.assertEqual(len(notes["tasks"]), 2)
        self.assertNotIn("99:00:00", md)
        ics = (out / "deadlines.ics").read_text(encoding="utf-8")
        self.assertIn("DTSTART;VALUE=DATE:20261212", ics)
        rec = runlog.read(log)[-1]
        self.assertEqual(rec["kind"], "ai")
        self.assertEqual(rec["llm_calls"], FakeLLM.calls)
        self.assertEqual(rec["prompt_tokens"], 1000 * FakeLLM.calls)
        # журнал перевірки й статистика
        cli.main(["--log", str(log), "log-manual", "--course", "Системи ШІ", "--audio-min", "90", "--minutes", "75"])
        cli.main(["--log", str(log), "log-review", "last", "--minutes", "1"])
        from konspekt.stats import render_stats
        st = render_stats(runlog.read(log))
        self.assertIn("| Час людини на конспект, хв | 75.0 |", st)

    def test_bad_json_is_retried(self):
        FakeLLM.mode = "bad_once"
        llm = LLMClient(LLMConfig(base_url=self.url, model="fake"))
        data = llm.chat_json([{"role": "system", "content": "x"}, {"role": "user", "content": "y"}], {"type": "object"})
        self.assertEqual(data["title"], "Вступ до RAG")
        self.assertEqual(llm.usage.retries, 1)

    def test_server_down_message(self):
        llm = LLMClient(LLMConfig(base_url="http://127.0.0.1:9/v1", model="fake", timeout=2))
        with self.assertRaises(LLMError) as cm:
            llm.chat([{"role": "user", "content": "hi"}])
        self.assertIn("Чи запущено сервер моделі", str(cm.exception))


class UnitTest(unittest.TestCase):
    def test_parse_json(self):
        self.assertEqual(parse_json('```json\n{"a": 1}\n```'), {"a": 1})
        self.assertEqual(parse_json('Ось: {"a": 2} готово'), {"a": 2})
        with self.assertRaises(ValueError):
            parse_json('{"a": 1' + "\u0000TRUNCATED")

    def test_validate_due(self):
        self.assertEqual(validate_due({"due_date": "2026-12-12"}, "2026-12-08")["due_date"], "2026-12-12")
        self.assertEqual(validate_due({"due_date": "2026-12-01"}, "2026-12-08")["due_date"], "")
        self.assertEqual(validate_due({"due_date": "завтра"}, "2026-12-08")["due_date"], "")

    def test_wer(self):
        self.assertEqual(wer("Привіт, світ!", "привіт світ")[0], 0.0)
        self.assertAlmostEqual(wer("а б в г", "а х в")[0], 0.5)

    def test_eval_notes(self):
        gold = json.loads((EX / "sample_gold.json").read_text(encoding="utf-8"))
        notes = {"terms": [{"term": "RAG", "definition": ""}, {"term": "BM25", "definition": ""}],
                 "tasks": [{"task": "Здати шосту лабораторну з RAG", "due_date": "2026-12-12"}]}
        r = eval_notes(notes, gold)
        self.assertEqual(r["tasks_matched"], 1)
        self.assertEqual(r["due_date_acc"], 1.0)
        self.assertGreaterEqual(r["terms_hit"], 2)

    def test_ics_fold_utf8(self):
        ics = build_ics([{"task": "Дуже довга назва завдання " * 5, "due_date": "2026-12-12", "t": "00:00:01"}],
                        "Системи ШІ", "2026-12-08", "a.m4a")
        for line in ics.split("\r\n"):
            self.assertLessEqual(len(line.encode("utf-8")), 75)


if __name__ == "__main__":
    unittest.main()
