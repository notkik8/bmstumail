"""Interactive setup for Docker Compose. Does not send anything over the network."""

import os
import re
import secrets
from getpass import getpass
from pathlib import Path


def main():
    if Path(".env").exists():
        raise SystemExit(
            "Файл .env уже существует. Для изменений отредактируй его, сохранив MAIL_KEY."
        )
    domain = input("Домен без https:// и пути: ").strip().lower()
    ids = input("Telegram ID через запятую: ").replace(" ", "")
    token = getpass("Токен BotFather (ввод скрыт): ").strip()
    if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", domain):
        raise SystemExit("Некорректный домен")
    if not re.fullmatch(r"[1-9]\d*(,[1-9]\d*)*", ids):
        raise SystemExit("Нужны числовые Telegram ID")
    if not re.fullmatch(r"[0-9]+:[\w-]{20,}", token):
        raise SystemExit("Некорректный токен")
    os.umask(0o077)
    with open(".env", "x", encoding="utf-8") as f:
        f.write(
            f"DOMAIN={domain}\nBOT_TOKEN={token}\nALLOWED_IDS={ids}\nMAIL_KEY={secrets.token_urlsafe(32)}=\n"
        )
    print("Готово. Запусти docker compose up -d --build")


if __name__ == "__main__":
    main()
