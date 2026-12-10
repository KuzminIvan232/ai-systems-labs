"""Крок 1: читання листів і перетворення на чистий текст.

Джерела:
  * .mbox — експорт Google Takeout (Пошта) або Thunderbird/Apple Mail;
  * тека з .eml — листи, збережені з Gmail через «Завантажити повідомлення»;
  * IMAP — напряму з поштової скриньки (для Gmail потрібен пароль застосунку), лише читання.
"""
from __future__ import annotations

import datetime as dt
import email
import email.policy
import hashlib
import html
import imaplib
import mailbox
import os
import re
from dataclasses import dataclass, field
from email.header import decode_header, make_header
from email.utils import getaddresses, parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterable, Iterator

MAX_BODY_CHARS = 6000  # ~2K токенів: довші листи (дайджести Moodle) обрізаємо


@dataclass
class Mail:
    msg_id: str
    date: dt.datetime
    sender_name: str
    sender_addr: str
    subject: str
    body: str
    attachments: list[str] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)
    owner: str = ""  # адреса власника скриньки (Delivered-To), щоб відрізняти мої власні листи

    @property
    def day(self) -> str:
        return self.date.date().isoformat()

    def to_dict(self) -> dict:
        return {"msg_id": self.msg_id, "date": self.date.isoformat(), "sender_name": self.sender_name,
                "sender_addr": self.sender_addr, "subject": self.subject, "body": self.body,
                "attachments": self.attachments, "labels": self.labels}


# ---------- HTML → текст ----------
class _Text(HTMLParser):
    BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "table", "section"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head"):
            self.skip = max(0, self.skip - 1)
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def html_to_text(s: str) -> str:
    p = _Text()
    p.feed(s)
    return html.unescape("".join(p.parts))


# Початок цитати попереднього листа у відповіді (Gmail/Outlook, укр/англ/рус).
_QUOTE_START = re.compile(
    r"^(On .{5,200} wrote:|\d{1,2} \S+ \d{4}, \d{1,2}:\d{2}(:\d{2})?, (Від|From) .{3,200}:|.{5,200} (пише|написав|написала|пишет|написал\(а\)):|-{2,} ?(Original Message|Пересланий лист|Forwarded message|Исходное сообщение) ?-{2,}|From: .+@.+)\s*$",
    re.M,
)


def clean_body(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\xa0", " ")
    m = _QUOTE_START.search(text)
    if m and text[:m.start()].strip():  # не ріжемо, якщо «цитата» з самого початку (пересланий лист — і є зміст)
        text = text[:m.start()]
    lines = [l.rstrip() for l in text.split("\n") if not l.lstrip().startswith(">")]
    text = "\n".join(lines)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    if len(text) > MAX_BODY_CHARS:
        text = text[:MAX_BODY_CHARS] + "\n[...лист обрізано...]"
    return text


def _decode(value) -> str:
    if value is None:
        return ""
    try:
        return str(make_header(decode_header(str(value))))
    except Exception:  # noqa: BLE001 — зламані заголовки трапляються
        return str(value)


def parse_message(msg: email.message.Message) -> Mail:
    subject = _decode(msg.get("Subject")).strip()
    name, addr = (getaddresses([_decode(msg.get("From"))]) or [("", "")])[0]
    try:
        date = parsedate_to_datetime(msg.get("Date"))
        if date.tzinfo is None:
            date = date.replace(tzinfo=dt.timezone.utc)
        date = date.astimezone()
    except Exception:  # noqa: BLE001
        date = dt.datetime.fromtimestamp(0).astimezone()
    plain, htm, attachments = [], [], []
    for part in msg.walk():
        if part.is_multipart():
            continue
        fname = part.get_filename()
        if fname or (part.get_content_disposition() == "attachment"):
            attachments.append(_decode(fname) or "без назви")
            continue
        ctype = part.get_content_type()
        if ctype not in ("text/plain", "text/html"):
            continue
        try:
            payload = part.get_payload(decode=True) or b""
            text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        except LookupError:
            text = (part.get_payload(decode=True) or b"").decode("utf-8", errors="replace")
        (plain if ctype == "text/plain" else htm).append(text)
    body = "\n".join(plain) if any(p.strip() for p in plain) else html_to_text("\n".join(htm))
    raw_id = (msg.get("Message-ID") or "").strip()
    msg_id = raw_id or hashlib.sha1(f"{date}|{addr}|{subject}".encode()).hexdigest()
    labels = [l.strip() for l in _decode(msg.get("X-Gmail-Labels")).split(",") if l.strip()]
    owner = (getaddresses([_decode(msg.get("Delivered-To"))]) or [("", "")])[0][1].lower().strip()
    return Mail(msg_id, date, name.strip(), addr.lower().strip(), subject, clean_body(body), attachments, labels, owner)


# ---------- джерела ----------
def read_mbox(path: Path) -> Iterator[Mail]:
    box = mailbox.mbox(str(path), factory=lambda f: email.message_from_binary_file(f, policy=email.policy.compat32))
    for msg in box:
        if msg is not None:
            yield parse_message(msg)


def read_eml_dir(path: Path) -> Iterator[Mail]:
    for p in sorted(path.rglob("*.eml")):
        with p.open("rb") as f:
            yield parse_message(email.message_from_binary_file(f, policy=email.policy.compat32))


def read_imap(since: dt.date, folder: str = "INBOX") -> Iterator[Mail]:
    host = os.environ.get("DEDLAINY_IMAP_HOST", "imap.gmail.com")
    user = os.environ.get("DEDLAINY_IMAP_USER")
    password = os.environ.get("DEDLAINY_IMAP_PASSWORD")
    if not (user and password):
        raise RuntimeError("Для IMAP задайте DEDLAINY_IMAP_USER і DEDLAINY_IMAP_PASSWORD (пароль застосунку Gmail).")
    try:
        conn = imaplib.IMAP4_SSL(host)
        conn.login(user, password)
    except (imaplib.IMAP4.error, OSError) as e:
        raise RuntimeError(f"Не вдалося увійти в IMAP {host}: {e}. Перевірте, що IMAP увімкнено, "
                           "а пароль — це пароль застосунку, а не звичайний.") from e
    try:
        conn.select(f'"{folder}"', readonly=True)  # лише читання: листи не позначаються прочитаними
        _, data = conn.search(None, "SINCE", since.strftime("%d-%b-%Y"))
        for num in data[0].split():
            _, parts = conn.fetch(num, "(BODY.PEEK[])")
            raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
            if raw:
                yield parse_message(email.message_from_bytes(raw, policy=email.policy.compat32))
    finally:
        try:
            conn.logout()
        except Exception:  # noqa: BLE001
            pass


def load_mails(source: str, since: dt.date | None = None, until: dt.date | None = None,
               label: str | None = None) -> list[Mail]:
    if source.startswith("imap"):
        folder = source.split(":", 1)[1] if ":" in source else "INBOX"
        it: Iterable[Mail] = read_imap(since or dt.date.today() - dt.timedelta(days=30), folder)
    else:
        p = Path(source).expanduser()
        if not p.exists():
            raise RuntimeError(f"Не знайдено {p}")
        if p.is_dir():
            it = read_eml_dir(p)
        elif p.suffix.lower() == ".eml":
            with p.open("rb") as f:
                it = [parse_message(email.message_from_binary_file(f, policy=email.policy.compat32))]
        else:
            it = read_mbox(p)
    out = []
    for m in it:
        if since and m.date.date() < since:
            continue
        if until and m.date.date() > until:
            continue
        if label and label not in m.labels:
            continue
        out.append(m)
    out.sort(key=lambda m: m.date)
    return out
