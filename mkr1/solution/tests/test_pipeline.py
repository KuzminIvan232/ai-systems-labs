"""Тести без справжньої моделі: підставний OpenAI-сумісний сервер на localhost і синтетична скринька.

Запуск з теки solution:  python -m unittest discover -s tests -v
"""
import email
import json
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dedlainy import cli, runlog  # noqa: E402
from dedlainy.anonymize import Anonymizer  # noqa: E402
from dedlainy.extract import is_candidate, quote_found  # noqa: E402
from dedlainy.llm import LLMClient, LLMConfig  # noqa: E402
from dedlainy.mail import clean_body, html_to_text, load_mails, parse_message  # noqa: E402

MBOX = ROOT / "examples" / "sample.mbox"
GOLD = ROOT / "examples" / "sample_gold.csv"


def item(task, date, quote, kind="здача", time=""):
    return {"task": task, "kind": kind, "due_date": date, "due_time": time, "quote": quote}


# Відповіді «моделі» за ключовим словом у темі листа.
ANSWERS = {
    "Лабораторна 6": {"is_study": True, "course": "Системи ШІ", "items": [
        item("Здати лабораторну 6 (RAG) у Moodle", "2026-12-12", "Кінцевий термін: субота, 12 грудня 2026, 23:59", time="23:59")]},
    "Re: Бази даних": {"is_study": True, "course": "Бази даних", "items": [
        item("Захист курсової з баз даних", "2026-12-22", "захист курсових переноситься на 22 грудня", "захист")]},
    "Бази даних": {"is_study": True, "course": "Бази даних", "items": [
        item("Надіслати чернетку курсової", "2026-12-04", "треба надіслати мені до наступної п'ятниці"),
        item("Захист курсової з баз даних", "2026-12-18", "Захист курсових буде 18 грудня о 10:00", "захист", "10:00")]},
    "Анкетування": {"is_study": True, "course": "Деканат", "items": [
        item("Пройти анкетування якості викладання", "2026-12-05", "до 5 грудня пройти анонімне анкетування", "інше")]},
    "Essay": {"is_study": True, "course": "Англійська мова", "items": [
        item("Написати essay «My future profession»", "2026-12-09", "Термін: 9 груд."),
        # вигадане завдання: цитати в листі немає → має бути позначене ⚠ і не потрапити в календар
        item("Здати презентацію на тему essay", "2026-12-11", "презентацію здати до 11 грудня")]},
    "Тест до лабораторної": {"is_study": True, "course": "МАПЗ", "items": [
        item("Пройти тест до лабораторної роботи №2", "2026-10-26", "Closes: понеділок 26 жовтня 2026 09:20 AM", "тест", "09:20")]},
    "Оцінки": {"is_study": True, "course": "Системи ШІ", "items": []},
    "тест у четвер": {"is_study": True, "course": "Англійська мова", "items": [
        item("Тест з лексики units 7–8", "2026-12-10", "we'll have a vocabulary test on units 7–8", "тест"),
        # неможлива дата (раніше листа) → має бути очищена
        item("Принести роздрукований essay", "2026-11-01", "Please also bring your essays printed")]},
}


class FakeLLM(BaseHTTPRequestHandler):
    calls = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        user = body["messages"][1]["content"]
        subject = next(l for l in user.splitlines() if l.startswith("Тема:"))
        FakeLLM.calls.append(subject)
        ans = next((v for k, v in ANSWERS.items() if k in subject), {"is_study": False, "course": "", "items": []})
        data = json.dumps({"choices": [{"message": {"content": json.dumps(ans, ensure_ascii=False)},
                                        "finish_reason": "stop"}],
                           "usage": {"prompt_tokens": 700, "completion_tokens": 120}}).encode()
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
        FakeLLM.calls = []
        self.tmp = Path(tempfile.mkdtemp())
        self.log = self.tmp / "runs.jsonl"
        self.base = ["--log", str(self.log), "--out", str(self.tmp / "out")]

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def run_cli(self, *args):
        cli.main(self.base + list(args))

    def test_full_run(self):
        self.run_cli("run", str(MBOX), "--base-url", self.url, "--model", "fake")
        out = self.tmp / "out"
        # реклама Rozetka, виписка банку й сповіщення GitLab відсіяні фільтром без виклику моделі
        self.assertEqual(len(FakeLLM.calls), 8)
        self.assertFalse(any(w in c for c in FakeLLM.calls for w in ("Rozetka", "Виписка", "pipeline")))
        deadlines = json.loads((out / "deadlines.json").read_text(encoding="utf-8"))
        defense = [d for d in deadlines if "Захист" in d["task"]]
        self.assertEqual(len(defense), 1, "захист з двох листів має злитися")
        self.assertEqual(defense[0]["due_date"], "2026-12-22")
        self.assertEqual(defense[0]["history"][0]["from"], "2026-12-18")
        fake = next(d for d in deadlines if "презентацію" in d["task"])
        self.assertFalse(fake["verified"])
        printed = next(d for d in deadlines if "роздрукований" in d["task"])
        self.assertEqual(printed["due_date"], "")
        ics = (out / "deadlines.ics").read_text(encoding="utf-8")
        self.assertIn("DTEND:20261212T235900", ics)
        self.assertNotIn("презентацію", ics)
        digest = (out / "digest.md").read_text(encoding="utf-8")
        self.assertIn("⚠ Здати презентацію", digest)
        rec = runlog.read(self.log)[-1]
        self.assertEqual((rec["mails"], rec["candidates"], rec["llm_calls"]), (11, 8, 8))

        # повторний прогін нічого не переобробляє
        FakeLLM.calls = []
        self.run_cli("run", str(MBOX), "--base-url", self.url, "--model", "fake")
        self.assertEqual(FakeLLM.calls, [])

        # оцінка проти розмітки
        self.run_cli("eval", "--gold", str(GOLD))
        ev = json.loads((out / "eval.json").read_text(encoding="utf-8"))
        self.assertEqual(ev["gold_items"], 9)
        self.assertEqual(ev["item_recall"], 1.0)
        self.assertEqual(ev["unverified_false_positives"], 1)
        self.assertAlmostEqual(ev["manual_tracked_rate"], 4 / 9)

        # журнал до/після
        self.run_cli("log-manual", "--mails", "120", "--minutes", "40")
        self.run_cli("log-review", "last", "--minutes", "3")
        from dedlainy.stats import render_stats
        st = render_stats(runlog.read(self.log), ev)
        self.assertIn("| Час людини на 100 листів, хв | 33.3 |", st)

        # анонімізація доказів
        names = self.tmp / "names.txt"
        names.write_text("Кузьмін Іван Андрійович\n", encoding="utf-8")
        self.run_cli("anonymize", "--to", str(self.tmp / "evidence"), "--names", str(names))
        dump = "".join(p.read_text(encoding="utf-8") for p in (self.tmp / "evidence").rglob("*.*"))
        for secret in ("o.petrenko@", "067 123 45 67", "Петренко", "Коваль", "abc123"):
            self.assertNotIn(secret, dump)
        self.assertIn("Відправник", dump)

    def test_gold_template(self):
        self.run_cli("run", str(MBOX), "--base-url", self.url, "--model", "fake", "--limit", "3")
        self.run_cli("gold-template", str(self.tmp / "g.csv"))
        lines = (self.tmp / "g.csv").read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual(len(lines), 4)
        self.assertTrue(lines[0].startswith("msg_id,date,from,subject,task"))

    def test_server_down(self):
        with self.assertRaises(SystemExit) as cm:
            self.run_cli("run", str(MBOX), "--base-url", "http://127.0.0.1:9/v1")
        self.assertIn("Чи запущено сервер моделі", str(cm.exception.code))


class UnitTest(unittest.TestCase):
    def test_parse_and_clean(self):
        mails = load_mails(str(MBOX))
        self.assertEqual(len(mails), 11)
        reply = next(m for m in mails if m.subject.startswith("Re:"))
        self.assertNotIn("Нагадую", reply.body)  # процитований попередній лист відрізано
        att = next(m for m in mails if m.attachments == ["Units_7-8_wordlist.pdf"])
        self.assertIn("vocabulary test", att.body)

    def test_html_body(self):
        raw = ("From: a@b.c\nSubject: =?utf-8?b?0KLQtdGB0YI=?=\nContent-Type: text/html; charset=utf-8\n\n"
               "<html><style>p{}</style><p>Здати&nbsp;до <b>5 грудня</b></p></html>")
        m = parse_message(email.message_from_bytes(raw.encode()))
        self.assertEqual(m.subject, "Тест")
        self.assertEqual(m.body, "Здати до 5 грудня")

    def test_clean_body_quote(self):
        self.assertEqual(clean_body("Ок, буду.\n\nOn Mon, 1 Dec 2026 Петро <p@x.ua> wrote:\n> текст"), "Ок, буду.")

    def test_prefilter(self):
        mails = load_mails(str(MBOX))
        pick = lambda prefix: next(m for m in mails if m.subject.startswith(prefix))  # noqa: E731
        self.assertTrue(is_candidate(pick("Анкетування"))[0])
        self.assertFalse(is_candidate(pick("Чорна"))[0])
        self.assertFalse(is_candidate(pick("Виписка"))[0])
        self.assertFalse(is_candidate(pick("mapz-kursova"))[0])
        self.assertTrue(is_candidate(pick("Opens on"))[0])

    def test_quote_found(self):
        m = load_mails(str(MBOX))[0]
        m = next(x for x in load_mails(str(MBOX)) if "Лабораторна 6" in x.subject)
        self.assertTrue(quote_found("Кінцевий термін: субота, 12 грудня 2026", m))
        self.assertTrue(quote_found("кінцевий термін субота 12 грудня 2026 року", m))  # дрібна розбіжність
        self.assertFalse(quote_found("здати до 20 грудня", m))

    def test_anonymizer(self):
        an = Anonymizer(["Кузьмін Іван Андрійович"])
        an.sender("Олена Петренко", "o.petrenko@ztu.edu.ua")
        an.sender("Moodle ЖДУ", "noreply@learn.ztu.edu.ua")
        s = an.text("Івану Кузьміну від Олени Петренко (o.petrenko@ztu.edu.ua, +380671234567), див. Moodle https://x.ua/a?b=1")
        for secret in ("Іван", "Кузьмін", "Олен", "Петренко", "o.petrenko", "671234567", "a?b=1"):
            self.assertNotIn(secret, s)
        self.assertIn("Moodle", s)  # назву сервісу не чіпаємо

    def test_anonymizer_real_patterns(self):
        an = Anonymizer([])
        an.sender("Олег Власенко (via Google Chat)", "chat-noreply@google.com")
        s = an.text("Користувач Олег Власенко надіслав повідомлення. Ігошев Кирило дав відгук. "
                    "Пар з І.О. Рафальським не буде. Житомирська Політехніка, Комп'ютерні мережі.")
        for secret in ("Олег", "Власенко", "Ігошев", "Кирило", "Рафальськ"):
            self.assertNotIn(secret, s)
        self.assertIn("Житомирська Політехніка", s)
        an2 = Anonymizer(["Надія Кушнір"])
        self.assertEqual(an2.text("Користувач <ім'я> надіслав повідомлення"), "Користувач <ім'я> надіслав повідомлення")

    def test_date_without_basis_dropped(self):
        from dedlainy.extract import validate_item
        from dedlainy.mail import Mail
        import datetime as dt
        d = dt.datetime(2026, 12, 10, 1, 33).astimezone()
        m = Mail("x", d, "", "", "Повідомлення", "Лаб. 2: розмістіть роботу в репозиторії й подайте повторно.")
        it = validate_item({"task": "Подати лаб. 2", "due_date": "2026-12-10", "quote": "подайте повторно"}, m)
        self.assertEqual(it["due_date"], "")
        m2 = Mail("y", d, "", "", "Тест", "Тест закривається сьогодні о 18:00.")
        it2 = validate_item({"task": "Пройти тест", "due_date": "2026-12-10", "quote": "закривається сьогодні о 18:00"}, m2)
        self.assertEqual(it2["due_date"], "2026-12-10")

    def test_merge_keeps_numbered_tasks_apart(self):
        from dedlainy.extract import merge_items
        res = {"is_study": True, "course": "МАПЗ", "items": [
            {"task": f"Надіслати відеозахист лабораторної роботи №{n}", "kind": "захист", "due_date": "",
             "due_time": "", "quote": "", "verified": True} for n in (5, 6, 7, 8)]}
        out = merge_items([({"msg_id": "a", "date": "2026-12-10T01:33", "subject": "s"}, res)])
        self.assertEqual(len(out), 4)

    def test_imap_needs_credentials(self):
        import os
        os.environ.pop("DEDLAINY_IMAP_USER", None)
        with self.assertRaises(RuntimeError):
            load_mails("imap")


if __name__ == "__main__":
    unittest.main()
