"""Генерує examples/sample.mbox — СИНТЕТИЧНІ листи (вигадані люди й адреси) для перевірки без справжньої пошти."""
import mailbox
from email.message import EmailMessage
from email.utils import format_datetime
import datetime as dt
from pathlib import Path

TZ = dt.timezone(dt.timedelta(hours=2))
MAILS = [
    ("m1", "2026-11-23 09:12", "Moodle ЖДУ <noreply@learn.ztu.edu.ua>", "Системи ШІ: нове завдання «Лабораторна 6. RAG»",
     "Викладач додав нове завдання до курсу «Системи штучного інтелекту».\n\nЛабораторна 6. RAG\nКінцевий термін: субота, 12 грудня 2026, 23:59\n\nПерейти до завдання: https://learn.ztu.edu.ua/mod/assign/view.php?id=1", None, None),
    ("m2", "2026-11-25 18:40", "Олена Петренко <o.petrenko@ztu.edu.ua>", "Бази даних — курсова",
     "Добрий вечір!\n\nНагадую, що чернетку курсової роботи (ER-діаграма + опис предметної області) треба надіслати мені до наступної п'ятниці. Захист курсових буде 18 грудня о 10:00 в ауд. 214.\n\nЗ повагою,\nОлена Петренко\nтел. 067 123 45 67", None, None),
    ("m3", "2026-11-26 11:05", "Rozetka <news@rozetka.com.ua>", "Чорна п'ятниця: знижки до -70%",
     "Тільки до неділі! Ноутбуки, смартфони та навушники зі знижками.", None, None),
    ("m4", "2026-11-30 08:30", "Деканат ФІКТ <dekanat.fikt@ztu.edu.ua>", "Анкетування «Викладач очима студентів»",
     "Шановні студенти!\nПросимо до 5 грудня пройти анонімне анкетування якості викладання: https://forms.gle/abc123\nЦе займе 10 хвилин.", None, None),
    ("m5", "2026-12-01 14:20", "Олена Петренко <o.petrenko@ztu.edu.ua>", "Re: Бази даних — курсова",
     "Колеги, у зв'язку з графіком відключень захист курсових переноситься на 22 грудня, час той самий.\n\nOn Wed, 25 Nov 2026 at 18:40 Олена Петренко <o.petrenko@ztu.edu.ua> wrote:\n> Добрий вечір!\n> Нагадую, що чернетку курсової роботи треба надіслати мені до наступної п'ятниці. Захист курсових буде 18 грудня о 10:00.", None, None),
    ("m6", "2026-12-02 19:00", "Google Classroom <no-reply@classroom.google.com>", "Нове завдання: Англійська мова — Essay «My future profession»",
     "Андрій Коваль опублікував нове завдання в класі «Англійська мова ВТ-23».\nEssay «My future profession» (250–300 words)\nТермін: 9 груд.\n", None, None),
    ("m7", "2026-12-04 10:15", "Moodle ЖДУ <noreply@learn.ztu.edu.ua>", "Оцінки: Системи ШІ",
     "Ваша робота «Лабораторна 4» оцінена. Оцінка: 9/10.", None, None),
    ("m8", "2026-12-07 16:45", "Андрій Коваль <a.koval@ztu.edu.ua>", "Англійська: тест у четвер",
     "Hi everyone! Reminder: in Thursday's class we'll have a vocabulary test on units 7–8. Please also bring your essays printed.", ["Units_7-8_wordlist.pdf"], None),
    ("m10", "2026-10-26 08:50", "Не відповідайте на цей лист (через Освітній портал) <noreply@ztu.edu.ua>",
     "Opens on понеділок 26 жовтня 2026 09:02 AM: Тест до лабораторної роботи №2",
     "Hi Студент,\n\nThe quiz Тест до лабораторної роботи №2 in course Моделювання та аналіз програмного забезпечення is opening soon.\n\nOpens: понеділок 26 жовтня 2026 09:02 AM\n\nCloses: понеділок 26 жовтня 2026 09:20 AM\n\nGo to quiz", None, None),
    ("m11", "2026-12-10 10:08", "GitLab <gitlab@mg.gitlab.com>", "mapz-kursova | Failed pipeline for coursework | 674e64a3",
     "Pipeline #3179027069 has failed!\nProject: mapz-kursova\nBranch: coursework\nCommit: 674e64a3 Update README.md", None, None),
    ("m9", "2026-12-08 07:55", "Monobank <noreply@monobank.ua>", "Виписка за листопад",
     "Ваша виписка за листопад у вкладенні.", ["statement_11_2026.pdf"], None),
]
box = mailbox.mbox(str(Path(__file__).resolve().parents[1] / "examples" / "sample.mbox"))
box.clear()
for mid, when, frm, subj, body, att, _ in MAILS:
    msg = EmailMessage()
    msg["Message-ID"] = f"<{mid}@example.test>"
    msg["Date"] = format_datetime(dt.datetime.strptime(when, "%Y-%m-%d %H:%M").replace(tzinfo=TZ))
    msg["From"] = frm
    msg["To"] = "Студент <student@student.ztu.edu.ua>"
    msg["Subject"] = subj
    msg.set_content(body)
    for a in att or []:
        msg.add_attachment(b"%PDF-1.4 fake", maintype="application", subtype="pdf", filename=a)
    box.add(msg)
box.flush()
print(len(box), "листів")
