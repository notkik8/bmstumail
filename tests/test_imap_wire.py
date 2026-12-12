"""Exercise Python's actual IMAP client against a local scripted mailbox."""

import asyncio
import imaplib
import unittest
from unittest.mock import patch

from bmstumail.mail import Inbox


class ProtocolTest(unittest.IsolatedAsyncioTestCase):
    async def test_read_only_idle_and_fetch(self):
        raw = b"Subject: Test\r\n\r\nHello"
        commands = []

        async def handle(reader, writer):
            def send(line):
                writer.write(line + b"\r\n")

            try:
                send(b"* OK local test")
                while line := await reader.readline():
                    tag, cmd = line.rstrip().split(b" ", 1)
                    commands.append(cmd)
                    if cmd == b"CAPABILITY":
                        send(b"* CAPABILITY IMAP4rev1 AUTH=PLAIN IDLE")
                    elif cmd == b"AUTHENTICATE PLAIN":
                        send(b"+ ")
                        await reader.readline()
                    elif cmd.startswith(b"EXAMINE"):
                        send(b"* 2 EXISTS")
                        send(b"* OK [UIDVALIDITY 6] test")
                        send(b"* OK [UIDNEXT 3] test")
                    elif cmd == b"IDLE":
                        send(b"+ waiting")
                        send(b"* 3 EXISTS")
                        if await reader.readline() != b"DONE\r\n":
                            return
                    elif cmd == b"UID SEARCH UID 3:*":
                        send(b"* SEARCH 3")
                    elif cmd == b"UID FETCH 3 (UID RFC822.SIZE)":
                        send(b"* 3 FETCH (UID 3 RFC822.SIZE %d)" % len(raw))
                    elif cmd.startswith(b"UID FETCH 3 (UID BODY.PEEK[]"):
                        send(b"* 3 FETCH (UID 3 BODY[]<0> {%d}" % len(raw))
                        send(raw + b")")
                    elif cmd == b"LOGOUT":
                        send(b"* BYE logout")
                        return
                    else:
                        send(tag + b" BAD unknown")
                        continue
                    send(tag + b" OK done")
            finally:
                writer.close()
                await writer.wait_closed()

        async with await asyncio.start_server(handle, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]

            def local(*args, **kwargs):
                return imaplib.IMAP4("127.0.0.1", port, timeout=3)

            box = Inbox()
            with patch("bmstumail.mail.imaplib.IMAP4_SSL", local):
                try:
                    self.assertEqual(await asyncio.to_thread(box.open, "demo", "test"), (6, 3))
                    await asyncio.wait_for(asyncio.to_thread(box.wait), 4)
                    self.assertEqual(await asyncio.to_thread(box.pending, 3), [3])
                    self.assertEqual(await asyncio.to_thread(box.read, 3), (raw, False))
                finally:
                    await asyncio.to_thread(box.close)
        self.assertIn(b"EXAMINE INBOX", commands)
        self.assertIn(b"IDLE", commands)
