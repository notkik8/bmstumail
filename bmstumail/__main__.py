import asyncio
import logging
import os
import re
import signal
from pathlib import Path

import aiohttp
from aiohttp import web

from .service import Service
from .state import Store, address_of, telegram_user
from .telegram import Bot, TelegramError

STATIC = Path(__file__).with_name("static")


@web.middleware
async def security(request, handler):
    try:
        response = await handler(request)
    except web.HTTPException as ex:
        response = web.Response(status=ex.status)
    except Exception as e:
        logging.error("Request failed (%s)", type(e).__name__)
        response = web.Response(status=500)
    response.headers.update(
        {
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; connect-src 'self'; style-src 'self'; script-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors https://web.telegram.org https://*.telegram.org",
        }
    )
    return response


def application(service, token):
    app = web.Application(middlewares=[security], client_max_size=16384)

    async def static(request):
        return web.FileResponse(STATIC / (request.path[1:] or "index.html"))

    async def connect(request):
        if (
            request.headers.get("Origin") != service.origin
            or request.content_type != "application/json"
        ):
            return web.Response(status=403)
        try:
            data = await request.json()
            if not isinstance(data, dict) or not all(
                isinstance(data[k], str) for k in ("init", "address", "password", "ticket")
            ):
                raise ValueError
            uid = telegram_user(data["init"], token)
            address = address_of(data["address"])
            password = data["password"]
            if not 1 <= len(password) <= 512 or "\0" in password:
                raise ValueError
        except KeyError, ValueError, RecursionError:
            return web.Response(status=400)
        return web.Response(status=await service.link(uid, data["ticket"], address, password))

    async def health(request):
        return web.Response(text="ok")

    for route in ("/", "/app.js", "/style.css"):
        app.router.add_get(route, static)
    app.router.add_post("/connect", connect)
    app.router.add_get("/health", health)
    return app


async def polling(service):
    bot = service.bot
    offset = None
    registered = False
    while True:
        try:
            if not registered:
                await bot.api(
                    "setMyCommands",
                    commands=[
                        {"command": k, "description": v}
                        for k, v in {
                            "start": "Как это работает",
                            "connect": "Подключить ящик",
                            "status": "Проверить связь",
                            "privacy": "Конфиденциальность",
                            "disconnect": "Удалить подключение",
                        }.items()
                    ],
                )
                registered = True
            params = {"timeout": 30, "allowed_updates": ["message"]}
            if offset is not None:
                params["offset"] = offset
            updates = await bot.api("getUpdates", **params)
            for update in updates:
                offset = update["update_id"] + 1
                try:
                    await service.command(update)
                except Exception as e:
                    logging.warning("Command failed (%s)", type(e).__name__)
        except Exception as e:
            if isinstance(e, TelegramError) and e.code in (401, 404, 409):
                logging.error(
                    "Telegram API %d. Check token, webhook and other polling instances.", e.code
                )
            else:
                logging.warning("Polling error (%s)", type(e).__name__)
            await asyncio.sleep(8)


async def main():
    os.umask(0o077)
    logging.basicConfig(format="%(levelname)s %(message)s", level=logging.INFO)
    logging.getLogger("aiohttp.server").disabled = True
    token = os.environ["BOT_TOKEN"]
    domain = os.environ["DOMAIN"].lower()
    ids = os.environ["ALLOWED_IDS"].strip()
    allowed = set() if ids == "none" else {int(x) for x in ids.split(",")}
    if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", domain) or not re.fullmatch(
        r"[0-9]+:[\w-]{20,}", token
    ):
        raise SystemExit("Check DOMAIN and BOT_TOKEN")
    if allowed and min(allowed) <= 0:
        raise SystemExit("Configure ALLOWED_IDS with positive Telegram IDs")
    data = Path(os.getenv("DATA_DIR", "data"))
    data.mkdir(parents=True, exist_ok=True)
    store = Store(data / "mail.sqlite3", os.environ["MAIL_KEY"])
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=150, sock_connect=15), trust_env=False
    ) as session:
        svc = Service(store, Bot(session, token), allowed, "https://" + domain)
        runner = web.AppRunner(application(svc, token), access_log=None)
        await runner.setup()
        await web.TCPSite(runner, os.getenv("BIND", "127.0.0.1"), 8080).start()
        stop = asyncio.Event()
        for sig in [signal.SIGINT, signal.SIGTERM]:
            asyncio.get_running_loop().add_signal_handler(sig, stop.set)
        svc.start()
        task = asyncio.create_task(polling(svc))
        logging.info("BMSTU Mail started")
        await stop.wait()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await runner.cleanup()
        await svc.shutdown()
        store.conn.close()


if __name__ == "__main__":
    asyncio.run(main())
