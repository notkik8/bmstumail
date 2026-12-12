import asyncio
import logging
import secrets
import time
from concurrent.futures import ThreadPoolExecutor

from cryptography.exceptions import InvalidTag

from .mail import Inbox, LoginDenied, check_imap, probe, safe_render
from .state import Progress
from .telegram import TelegramError


class Service:
    def __init__(self, store, bot, origin):
        self.store = store
        self.bot = bot
        self.origin = origin
        self.jobs = {}
        self.status = {}
        self.tickets = {}
        self.last_attempt = {}
        self.removal = {}
        self.recent_addresses = {}
        self.next_cleanup = 0.0
        self.checked_until = 0.0
        self.probes = asyncio.Semaphore(4)
        self.delivery = asyncio.Semaphore(1)

    def start(self):
        for uid, stopped in self.store.users().items():
            if not stopped:
                self.launch(uid)

    def launch(self, uid):
        self.status[uid] = "Подключаюсь к почте…"
        self.jobs[uid] = asyncio.create_task(self.worker(uid))

    async def shutdown(self):
        for job in self.jobs.values():
            job.cancel()
        await asyncio.gather(*self.jobs.values(), return_exceptions=True)

    def cleanup(self):
        now = time.monotonic()
        if now < self.next_cleanup:
            return
        self.next_cleanup = now + 60
        self.tickets = {k: v for k, v in self.tickets.items() if v[1] > now}
        self.removal = {k: v for k, v in self.removal.items() if v > now}
        for cache in (self.last_attempt, self.recent_addresses):
            for k, t in list(cache.items()):
                if now - t >= 30:
                    del cache[k]

    async def link(self, uid, ticket, address, password):
        if not uid or not ticket or not isinstance(ticket, str) or not ticket.isascii():
            return 403
        expected, expiry = self.tickets.get(uid, ("", 0))
        if time.monotonic() > expiry or not secrets.compare_digest(ticket, expected):
            return 403
        if self.store.has_account(uid):
            return 409
        now = time.monotonic()
        # Limit attempts by both Telegram account and normalized mailbox.
        address_key = hash(address)
        if (
            now - self.last_attempt.get(uid, -100) < 30
            or now - self.recent_addresses.get(address_key, -100) < 30
            or self.probes.locked()
        ):
            return 429
        self.last_attempt[uid] = self.recent_addresses[address_key] = now
        try:
            async with self.probes:
                validity, first = await asyncio.to_thread(probe, address, password)
        except LoginDenied:
            return 401
        except Exception:
            return 503
        # A newer /connect or /disconnect invalidates even an in-flight request.
        if self.tickets.get(uid) != (ticket, expiry) or time.monotonic() > expiry:
            return 403
        self.tickets.pop(uid, None)
        self.store.add(uid, address, password, validity, first)
        self.launch(uid)
        await self.notify(
            uid,
            "✅ Почта подключена. Пришлю новые письма и файлы сюда. Старые письма останутся в ящике.",
        )
        return 200

    async def notify(self, uid, message):
        try:
            await self.bot.send(uid, message)
        except Exception as e:
            logging.warning("Notification unavailable (%s)", type(e).__name__)

    async def deliver(self, uid, box, pos, run=asyncio.to_thread):
        for number in await run(box.pending, pos.next_uid):
            if number != pos.next_uid:
                pos = Progress(pos.validity, number)
            async with self.delivery:
                raw = await run(box.read, number)
                if raw is not None:
                    items = await asyncio.to_thread(safe_render, *raw)
                    del raw
                    for index in range(pos.part, len(items)):
                        mid = await self.bot.mail(uid, items[index], pos.parent)
                        if index == 0:
                            pos.parent = mid
                        pos.part = index + 1
                        self.store.advance(uid, pos)
                    del items
                pos = Progress(pos.validity, number + 1)
                self.store.advance(uid, pos)
        return pos

    async def worker(self, uid):
        # Serialize CLOSE with an in-flight IDLE/FETCH even during cancellation.
        pool = ThreadPoolExecutor(max_workers=1)
        try:

            async def run(func, *args):
                return await asyncio.get_running_loop().run_in_executor(pool, func, *args)

            await self.watch(uid, run)
        finally:
            pool.shutdown(wait=False)

    async def watch(self, uid, run):
        delay = 5
        while True:
            box = Inbox()
            try:
                validity, first = await run(box.open, *self.store.credentials(uid))
                pos = self.store.progress(uid)
                if pos.validity != validity:
                    pos = Progress(validity, first)
                    self.store.advance(uid, pos)
                    await self.notify(
                        uid,
                        "Сервер изменил нумерацию писем. Проверь входящие за время перерыва в почте МГТУ.",
                    )
                while True:
                    pos = await self.deliver(uid, box, pos, run)
                    self.status[uid] = "🟢 Подключено. Жду новые письма."
                    delay = 5
                    await run(box.wait)
            except (LoginDenied, InvalidTag) as e:
                if isinstance(e, LoginDenied):
                    self.store.stop(uid)
                self.status[uid] = (
                    "Вход отклонён. Проверь доступ к почте и переподключись через /disconnect и /connect."
                    if isinstance(e, LoginDenied)
                    else "Ошибка ключа шифрования. Обратись к владельцу сервера."
                )
                await self.notify(uid, self.status[uid])
                return
            except Exception as e:
                if isinstance(e, TelegramError) and e.code == 403:
                    self.store.stop(uid)
                    self.status[uid] = (
                        "Доставка остановлена. Для подключения заново используй /disconnect и /connect."
                    )
                    return
                self.status[uid] = "🟡 Связь прервана. Повторю подключение автоматически."
                logging.warning("Retry after %s", type(e).__name__)
            finally:
                await run(box.close)
            await asyncio.sleep(delay)
            delay = min(300, delay * 2)

    async def command(self, update):
        msg = update.get("message", {})
        uid = msg.get("from", {}).get("id")
        chat = msg.get("chat", {})
        if chat.get("type") != "private" or uid != chat.get("id") or not uid:
            return
        command = msg.get("text", "").strip().split(" ", 1)[0]
        self.cleanup()
        linked = self.store.has_account(uid)
        keyboard = None
        if command == "/connect" and not linked:
            self.tickets.pop(uid, None)
            try:
                if time.monotonic() >= self.checked_until:
                    await asyncio.wait_for(asyncio.to_thread(check_imap), timeout=10)
                    self.checked_until = time.monotonic() + 15
            except Exception as e:
                logging.warning("Mail server unavailable before login (%s)", type(e).__name__)
                await self.bot.send(
                    uid,
                    "Сейчас нет защищённого соединения с почтой МГТУ. Пароль не нужен. "
                    "Попробуй /connect позже или сообщи владельцу сервера.",
                )
                return
            ticket = secrets.token_urlsafe(24)
            self.tickets[uid] = (ticket, time.monotonic() + 300)
            keyboard = [
                [
                    {
                        "text": "Открыть форму подключения",
                        "web_app": {"url": f"{self.origin}/?ticket={ticket}"},
                    }
                ]
            ]
            text = (
                "Открой форму в Telegram в течение 5 минут. Не отправляй пароль сообщением.\n\n"
                "Сервис независимый. Владелец сервера технически может получить доступ к паролю и переписке. "
                "Подключай только свой ящик на доверенном сервере. Подробнее /privacy."
            )
        elif command == "/disconnect":
            self.tickets.pop(uid, None)
            if linked:
                self.removal[uid] = time.monotonic() + 90
                text = "Удалить доступ к почте? В течение 90 секунд нажми /confirm_delete. Письма в ящике и уже доставленные сообщения останутся."
            else:
                text = "Подключение отменено."
        elif command == "/confirm_delete" and self.removal.pop(uid, 0) > time.monotonic():
            self.tickets.pop(uid, None)
            job = self.jobs.pop(uid, None)
            if job:
                job.cancel()
            self.store.delete(uid)
            self.status.pop(uid, None)
            text = "Доставка отключена. Данные подключения удалены из базы."
        elif command == "/privacy":
            text = (
                "Пароль и адрес хранятся на сервере в зашифрованном виде. Сервер расшифровывает их при подключении к IMAP. "
                "Владелец сервера при наличии ключа может их прочитать. Сервер обрабатывает письма в памяти. "
                "Копии писем и вложений, включая личные данные, попадут в облачный чат Telegram. "
                "Команда /disconnect удаляет подключение после подтверждения."
            )
        elif command in ("/status", "/connect"):
            text = self.status.get(
                uid,
                "Доставка остановлена. Используй /disconnect и /connect."
                if linked
                else "Почта не подключена. Нажми /connect.",
            )
        else:
            text = (
                "Почта МГТУ · независимый бот\n\nНовые письма и файлы из входящих в этом чате. "
                "Подключи свой ящик @student.bmstu.ru через /connect. Подтверждение администратора не требуется. "
                "Письма в ящике остаются непрочитанными.\n\n/connect — подключить почту\n/status — проверить связь\n"
                "/privacy — как используются данные\n/disconnect — удалить подключение\n\nНе отправляй пароль в чат."
            )
        await self.bot.send(uid, text, keyboard)
