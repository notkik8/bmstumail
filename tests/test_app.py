import base64
import hmac
import json
import os
import time
import unittest
from email.message import EmailMessage
from unittest.mock import MagicMock, patch
from urllib.parse import urlencode

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestClient, TestServer
from cryptography.exceptions import InvalidTag

from bmstumail.__main__ import application
from bmstumail.mail import Document, Inbox, render
from bmstumail.service import Service
from bmstumail.state import Store, address_of, telegram_user
from bmstumail.telegram import Bot

ORIGIN = "https://bot.example.org"
TOKEN = "test-token"


def signed(uid=7, age=0):
    fields = {
        "user": json.dumps({"id": uid, "first_name": "Зоя"}),
        "auth_date": str(int(time.time()) - age),
        "query_id": "abc",
    }
    key = hmac.digest(b"WebAppData", TOKEN.encode(), "sha256")
    payload = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    fields["hash"] = hmac.digest(key, payload.encode(), "sha256").hex()
    return urlencode(fields)


def sample():
    msg = EmailMessage()
    msg["From"] = "Преподаватель <teacher@example.org>"
    msg["Subject"] = "Лекция"
    msg.set_content("План на завтра", charset="windows-1251")
    msg.add_alternative("<b>HTML</b>", subtype="html")
    msg.add_attachment(b"%PDF-1.5", maintype="application", subtype="pdf", filename="Лекция 1.pdf")
    return msg.as_bytes()


def command(text, uid=7, kind="private"):
    return {"message": {"from": {"id": uid}, "chat": {"type": kind, "id": uid}, "text": text}}


class MailTests(unittest.TestCase):
    def test_encoding_and_pdf(self):
        text, doc = render(sample())
        self.assertIn("План на завтра", text)
        self.assertNotIn("HTML", text)
        self.assertIn("Преподаватель", text)
        self.assertEqual(doc, Document("Лекция 1.pdf", b"%PDF-1.5"))

    def test_inline_and_link(self):
        msg = EmailMessage()
        msg.set_content(
            '<style>hide</style><div>Привет <a href="https://example.org/">сайт</a></div><script>bad()</script><img src="cid:x">',
            subtype="html",
        )
        msg.add_related(b"abc", maintype="image", subtype="png", cid="<x>")
        text, doc = render(msg.as_bytes())
        self.assertIn("https://example.org/", text)
        self.assertNotIn("bad()", text)
        self.assertNotIn("hide", text)
        self.assertEqual(doc.content, b"abc")

    def test_limits(self):
        msg = EmailMessage()
        msg.set_content("🙂" * 5000)
        text, doc = render(msg.as_bytes())
        self.assertLess(len(text.encode("utf-16-le")), 8192)
        self.assertIn("🙂" * 5000, doc.content.decode())
        with patch("bmstumail.mail.MAX_FILE", 5):
            self.assertIn("Лекция 1.pdf", render(sample())[0])
            self.assertEqual(len(render(sample())), 1)
        self.assertIn("72 МБ", render(sample(), True)[0])

    def test_imap(self):
        box = Inbox()
        c = MagicMock()
        c.select.return_value = ("OK", [b"350"])
        c.response.side_effect = [("UIDVALIDITY", [b"2"]), ("UIDNEXT", [b"351"])]
        with patch("bmstumail.mail.imaplib.IMAP4_SSL", return_value=c):
            self.assertEqual(box.open("user", "pass"), (2, 351))
        c.select.assert_called_once_with("INBOX", readonly=True)
        c.uid.side_effect = [
            ("OK", [b"350"]),
            ("OK", [b"350 352 355"]),
            ("OK", [b"1 (UID 352 RFC822.SIZE 10)"]),
            ("OK", [(b"1 (UID 352", b"mail"), b")"]),
        ]
        self.assertEqual(box.pending(351), [])
        self.assertEqual(box.pending(351), [352, 355])
        self.assertEqual(box.read(352), (b"mail", False))
        self.assertIn("BODY.PEEK[]", c.uid.call_args.args[2])

    def test_identity(self):
        self.assertEqual(telegram_user(signed(), TOKEN), 7)
        self.assertIsNone(telegram_user(signed(), TOKEN + "x"))
        self.assertIsNone(telegram_user(signed(age=600), TOKEN))
        self.assertIsNone(telegram_user(signed() + "&user=abc", TOKEN))
        self.assertEqual(address_of("USER"), "user@student.bmstu.ru")
        with self.assertRaises(ValueError):
            address_of("user@otherserver.example")


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send(self, *args):
        self.sent.append(args)
        return len(self.sent)

    mail = send


class ServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store = Store(":memory:", base64.urlsafe_b64encode(os.urandom(32)))
        self.addCleanup(self.store.conn.close)
        self.bot = FakeBot()
        self.check_imap = self.enterContext(patch("bmstumail.service.check_imap"))
        self.s = Service(self.store, self.bot, ORIGIN)
        self.addAsyncCleanup(self.s.shutdown)

    async def test_storage(self):
        self.store.add(7, "alice", "secret", 1, 22)
        blob = self.store.conn.execute("SELECT secret FROM accounts").fetchone()[0]
        self.assertNotIn(b"secret", blob)
        self.assertEqual(self.store.credentials(7), ["alice", "secret"])
        self.store.conn.execute("UPDATE accounts SET uid=8")
        with self.assertRaises(InvalidTag):
            self.store.credentials(8)

    async def test_private_only(self):
        await self.s.command(command("/connect", kind="group"))
        await self.s.command(command("/connect", kind="supergroup"))
        forged = command("/connect", uid=10)
        forged["message"]["chat"]["id"] = 11
        await self.s.command(forged)
        self.assertFalse(self.s.tickets)
        self.assertFalse(self.bot.sent)

    async def test_form_and_disconnect(self):
        client = TestClient(TestServer(application(self.s, TOKEN)))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        response = await client.get("/")
        self.assertIn("Почта в Telegram", await response.text())
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        await self.s.command(command("/connect"))
        body = dict(
            ticket=self.s.tickets[7][0], address="student", password="local-test", init=signed(8)
        )

        async def post(origin=ORIGIN):
            r = await client.post("/connect", json=body, headers={"Origin": origin})
            return r.status

        with (
            patch("bmstumail.service.probe", return_value=(11, 349)) as probe,
            patch.object(self.s, "launch"),
        ):
            self.assertEqual(await post(), 403)
            body["init"] = signed()
            self.assertEqual(await post("https://other.example"), 403)
            probe.assert_not_called()
            self.assertEqual(await post(), 200)
            self.assertEqual(await post(), 403)
            probe.assert_called_once()
        self.assertEqual(self.store.progress(7).next_uid, 349)
        self.assertEqual(self.store.users(), {7: 0})
        await self.s.command(command("/disconnect"))
        self.assertTrue(self.store.users())
        await self.s.command(command("/confirm_delete"))
        self.assertFalse(self.store.users())

    async def test_retry_from_attachment(self):
        self.store.add(7, "alice", "test", 1, 100)
        self.store.add(8, "bob", "test", 1, 98)
        box = MagicMock()
        box.pending.return_value = [101]
        box.read.return_value = (sample(), False)

        async def fail_file(uid, item, parent):
            if isinstance(item, Document):
                raise TimeoutError
            return 55

        with patch.object(self.bot, "mail", fail_file):
            with self.assertRaises(TimeoutError):
                await self.s.deliver(7, box, self.store.progress(7))
        self.assertEqual(self.store.progress(7).part, 1)
        await self.s.deliver(7, box, self.store.progress(7))
        self.assertEqual(self.bot.sent, [(7, Document("Лекция 1.pdf", b"%PDF-1.5"), 55)])
        self.assertEqual(self.store.progress(7).next_uid, 102)
        self.assertEqual(self.store.progress(8).next_uid, 98)

    async def test_api_document(self):
        async def receive(req):
            fields = await req.post()
            self.assertEqual(fields["chat_id"], "7")
            self.assertEqual(fields["document"].filename, "Лекция 1.pdf")
            self.assertEqual(fields["document"].file.read(), b"PDF")
            self.assertEqual(json.loads(fields["reply_parameters"])["message_id"], 11)
            return web.json_response({"ok": True, "result": {"message_id": 12}})

        app = web.Application()
        app.router.add_post("/sendDocument", receive)
        async with TestServer(app) as server, ClientSession() as session:
            bot = Bot(session, TOKEN)
            bot.url = str(server.make_url("/"))
            self.assertEqual(await bot.mail(7, Document("Лекция 1.pdf", b"PDF"), 11), 12)

    async def test_public_signup(self):
        uid = 1456007
        await self.s.command(command("/start", uid=uid))
        self.assertIn("/connect", self.bot.sent[0][1])
        self.assertNotIn("по приглашению", self.bot.sent[0][1])
        await self.s.command(command("/connect", uid=uid))
        ticket = self.s.tickets[uid][0]
        self.assertIn(ticket, self.bot.sent[-1][2][0][0]["web_app"]["url"])
        with (
            patch("bmstumail.service.probe", return_value=(1, 45)),
            patch.object(self.s, "launch") as launch,
        ):
            self.assertEqual(await self.s.link(uid, ticket, "demo@student.bmstu.ru", "test"), 200)
            launch.assert_called_once_with(uid)
        self.assertEqual(self.store.users(), {uid: 0})

    async def test_restore_active_accounts(self):
        self.store.add(22, "demo", "test", 1, 10)
        self.store.add(23, "another", "test", 1, 43)
        self.store.stop(23)
        with patch.object(self.s, "launch") as launch:
            self.s.start()
            launch.assert_called_once_with(22)

    async def test_public_links_isolated_and_rate_limited(self):
        for uid in (30, 31):
            await self.s.command(command("/connect", uid=uid))
        ticket1, ticket2 = (self.s.tickets[i][0] for i in (30, 31))
        with (
            patch("bmstumail.service.probe", return_value=(1, 10)) as probe,
            patch.object(self.s, "launch"),
        ):
            self.assertEqual(await self.s.link(31, ticket1, "one@student.bmstu.ru", "test"), 403)
            probe.assert_not_called()
            self.assertEqual(await self.s.link(30, ticket1, "one@student.bmstu.ru", "test"), 200)
            self.assertEqual(await self.s.link(31, ticket2, "one@student.bmstu.ru", "test"), 429)
            self.assertEqual(await self.s.link(31, ticket2, "two@student.bmstu.ru", "test"), 200)
            self.assertEqual(probe.call_count, 2)
        await self.s.command(command("/disconnect", uid=30))
        await self.s.command(command("/confirm_delete", uid=30))
        self.assertEqual(self.store.users(), {31: 0})

    async def test_no_account_on_failed_or_expired_attempt(self):
        await self.s.command(command("/connect"))
        ticket = self.s.tickets[7][0]
        from bmstumail.mail import LoginDenied

        with patch("bmstumail.service.probe", side_effect=LoginDenied) as probe:
            args = (7, ticket, "test@student.bmstu.ru", "test")
            self.assertEqual(await self.s.link(*args), 401)
            self.assertEqual(await self.s.link(*args), 429)
            self.s.tickets[7] = (ticket, 0)
            self.assertEqual(await self.s.link(*args), 403)
            probe.assert_called_once()
        self.assertFalse(self.store.users())

    async def test_imap_unavailable_no_ticket(self):
        self.check_imap.side_effect = TimeoutError
        with self.assertLogs(level="WARNING"):
            await self.s.command(command("/connect"))
        self.assertFalse(self.s.tickets)
        self.assertIn("Пароль не нужен", self.bot.sent[0][1])
