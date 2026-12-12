import asyncio
import json
import time

import aiohttp

from .mail import WEBMAIL, Document


class TelegramError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(str(code))


class Bot:
    def __init__(self, session, token):
        self.session = session
        self.url = f"https://api.telegram.org/bot{token}/"
        self.last = {}
        self.next_cleanup = 0.0

    async def api(self, method, doc=None, **fields):
        for _ in range(3):
            kwargs = {"json": fields}
            if doc is not None:
                data = aiohttp.FormData(quote_fields=False)
                for k, v in fields.items():
                    data.add_field(k, json.dumps(v) if not isinstance(v, str) else v)
                data.add_field(
                    "document",
                    doc.content,
                    filename=doc.name,
                    content_type="application/octet-stream",
                )
                kwargs = {"data": data}
            async with self.session.post(
                self.url + method, allow_redirects=False, **kwargs
            ) as response:
                result = await response.json()
            if result.get("ok"):
                return result["result"]
            code = result.get("error_code", response.status)
            if code != 429:
                raise TelegramError(code)
            await asyncio.sleep(min(120, result.get("parameters", {}).get("retry_after", 3)))
        raise TelegramError(429)

    async def send(self, uid, item, keyboard=None, parent=0):
        now = time.monotonic()
        if now >= self.next_cleanup:
            self.last = {k: t for k, t in self.last.items() if now - t < 2}
            self.next_cleanup = now + 60
        await asyncio.sleep(max(0, self.last.get(uid, -2) + 1.05 - now))
        self.last[uid] = time.monotonic()
        opts = {"chat_id": uid}
        if parent:
            opts["reply_parameters"] = {"message_id": parent, "allow_sending_without_reply": True}
        if keyboard:
            opts["reply_markup"] = {"inline_keyboard": keyboard}
        if isinstance(item, Document):
            result = await self.api("sendDocument", doc=item, disable_notification=True, **opts)
        else:
            result = await self.api(
                "sendMessage", text=item, link_preview_options={"is_disabled": True}, **opts
            )
        return result["message_id"]

    async def mail(self, uid, item, parent):
        keyboard = None if parent else [[{"text": "Открыть почту МГТУ ↗", "url": WEBMAIL}]]
        try:
            return await self.send(uid, item, keyboard, parent)
        except TelegramError as err:
            if err.code not in (400, 413):
                raise
            note = (
                f"Файл «{item.name}» доступен"
                if isinstance(item, Document)
                else "Новое письмо доступно"
            )
            return await self.send(
                uid, f"{note} в почте МГТУ. Telegram отклонил отправку.", keyboard, parent
            )
