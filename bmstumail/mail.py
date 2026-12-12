"""Read-only IMAP and MIME handling. No remote content is downloaded."""

import imaplib
import os
import re
import socket
import ssl
from contextlib import suppress
from dataclasses import dataclass
from email import policy
from email.parser import BytesParser
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

HOST = "student.bmstu.ru"
WEBMAIL = "https://student.bmstu.ru/?Skin=hPronto-"
MAX_RAW = 72_000_000
MAX_FILE = 50_000_000
MAX_TEXT = 1_500_000
MAX_PARTS = 60


class LoginDenied(Exception):
    pass


class MailError(Exception):
    pass


def ok(result):
    status, data = result
    if status != "OK":
        raise MailError
    return data


class SocketIMAP(imaplib.IMAP4_SSL):
    """Use a locally mounted stream, keeping TLS verification in this process."""

    def _create_socket(self, timeout):
        stream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            stream.settimeout(timeout)
            stream.connect(os.environ["IMAP_SOCKET"])
            return self.ssl_context.wrap_socket(stream, server_hostname=HOST)
        except BaseException:
            stream.close()
            raise


def imap_client(timeout):
    cls = SocketIMAP if os.getenv("IMAP_SOCKET") else imaplib.IMAP4_SSL
    return cls(HOST, 993, ssl_context=ssl.create_default_context(), timeout=timeout)


def check_imap():
    """Check TLS and advertised login support before showing a password form."""
    with imap_client(8) as client:
        if "AUTH=PLAIN" not in client.capabilities:
            raise MailError


class Inbox:
    def __init__(self):
        self.client = None

    def open(self, address, password):
        c = self.client = imap_client(25)
        try:
            c.authenticate("PLAIN", lambda _: f"\0{address}\0{password}".encode())
        except imaplib.IMAP4.abort:
            raise
        except imaplib.IMAP4.error:
            raise LoginDenied from None
        ok(c.select("INBOX", readonly=True))
        validity, first_new = (int(c.response(k)[1][0]) for k in ("UIDVALIDITY", "UIDNEXT"))
        if min(validity, first_new) < 1:
            raise MailError
        return validity, first_new

    def close(self):
        if self.client:
            with suppress(Exception):
                self.client.logout()

    def wait(self):
        if "IDLE" in self.client.capabilities:
            with self.client.idle(duration=25) as events:
                for kind, _ in events:
                    if kind in ("EXISTS", "EXPUNGE", "BYE"):
                        break
        else:
            import time

            time.sleep(25)
            ok(self.client.noop())

    def pending(self, start):
        data = ok(self.client.uid("search", None, "UID", f"{start}:*"))
        # IMAP ranges are bidirectional. N:* can include the previous last UID.
        return sorted(i for i in map(int, data[0].split()) if i >= start)

    def read(self, uid):
        data = ok(self.client.uid("fetch", str(uid), "(UID RFC822.SIZE)"))
        match = next(
            (
                m
                for line in data
                if isinstance(line, bytes)
                if (m := re.search(rb"RFC822\.SIZE (\d+)", line))
            ),
            None,
        )
        if not match:
            if not any(data):
                return None  # Expunged between SEARCH and FETCH
            raise MailError
        big = int(match[1]) > MAX_RAW
        query = (
            "BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)]<0.16384>"
            if big
            else f"BODY.PEEK[]<0.{MAX_RAW}>"
        )
        rows = ok(self.client.uid("fetch", str(uid), f"(UID {query})"))
        for row in rows:
            if isinstance(row, tuple) and isinstance(row[1], bytes):
                return row[1], big
        if any(rows):
            raise MailError
        return None


def probe(address, password):
    box = Inbox()
    try:
        return box.open(address, password)
    finally:
        box.close()


@dataclass
class Document:
    name: str
    content: bytes


def clean(value):
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f\u202a-\u202e\u2066-\u2069]", "", str(value)).strip()


def plain_html(content):
    soup = BeautifulSoup(content, "html.parser")
    for hidden in soup.select("script,style,head,template,noscript"):
        hidden.decompose()
    for link in soup.find_all("a", href=True):
        dest = link["href"].strip()
        with suppress(ValueError):
            if urlsplit(dest).scheme in ("http", "https") and dest != link.get_text(strip=True):
                link.insert_after(f" ({dest})")
    for element in soup.find_all(["p", "div", "br", "li", "tr", "h1", "h2", "h3"]):
        element.insert_after("\n")
    return "\n".join(line.strip() for line in soup.get_text().splitlines() if line.strip())


def decode(part):
    raw = part.get_payload(decode=True) or b""
    for charset in (part.get_content_charset(), "utf-8", "cp1251"):
        if charset:
            try:
                return raw.decode(charset)
            except LookupError, UnicodeError, ValueError:
                pass
    return raw.decode("utf-8", errors="replace")


def files(part, body):
    if part is body:
        return
    if part.get_content_type() == "message/rfc822":
        yield part.get_filename() or "Письмо.eml", part.get_payload(0).as_bytes()
    elif part.is_multipart():
        for child in part.iter_parts():
            yield from files(child, body)
    elif (
        part.is_attachment()
        or part.get_filename()
        or part.get_content_type() not in ("text/plain", "text/html")
    ):
        ext = {
            "image/png": "png",
            "image/jpeg": "jpg",
            "image/gif": "gif",
            "application/pdf": "pdf",
            "text/calendar": "ics",
        }.get(part.get_content_type(), "bin")
        yield part.get_filename() or f"Файл.{ext}", part.get_payload(decode=True) or b""


def render(raw, big=False):
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    sender = clean(msg.get("From") or "Отправитель не указан")[:320]
    subject = clean(msg.get("Subject") or "Без темы")[:512]
    title = f"✉️ {subject}\nОт кого · {sender}"
    if big:
        return [f"{title}\n\nПисьмо больше 72 МБ. Открой его в почте МГТУ."]
    body = msg.get_body(preferencelist=("plain", "html"))
    content = ""
    if body is not None and not body.get_filename():
        content = decode(body)
        if len(content) > MAX_TEXT:
            content = "Очень длинное письмо. Полный текст доступен в почте МГТУ."
        elif body.get_content_type() == "text/html":
            content = plain_html(content)
    else:
        body = None
    docs = []
    notes = []
    for index, (name, data) in enumerate(files(msg, body)):
        if index >= MAX_PARTS:
            notes.append("Остальные вложения доступны в почте.")
            break
        name = re.sub(r'[/\\\n"]', "_", clean(name))[-170:] or "Файл"
        if not data or len(data) > MAX_FILE:
            notes.append(f"В почте · {name} (пустой файл или больше 50 МБ)")
        else:
            docs.append(Document(name, data))
    content = clean(content)
    if len(content.encode("utf-16-le")) > 5600:
        docs.insert(0, Document("Текст письма.txt", content.encode()))
        content = content[:1100] + "…\n\nПолный текст в файле."
    if docs:
        title += f"\n📎 Файлов · {len(docs)}"
    text = title + "\n\n" + (content or "(Без текста)")
    if notes:
        text += "\n\n" + "\n".join(notes)
    # Telegram counts UTF-16 units. Preserve an overlong summary as a document.
    if len(text.encode("utf-16-le")) > 8000:
        docs.insert(0, Document("Письмо.txt", text.encode()))
        text = title + "\n\nТекст и список вложений в файле."
    return [text, *docs]


def safe_render(*args):
    try:
        return render(*args)
    except Exception:
        return ["✉️ Получено письмо нестандартного формата. Открой его в почте МГТУ."]
