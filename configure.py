"""Interactive setup for Docker Compose. Does not send anything over the network."""

import argparse
import os
import re
import secrets
from getpass import getpass
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nginx", action="store_true", help="Use host Nginx on Linux")
    parser.add_argument("--domain", help="Public hostname of the bot")
    args = parser.parse_args()
    if Path(".env").exists():
        raise SystemExit(
            "Файл .env уже существует. Для изменений отредактируй его, сохранив MAIL_KEY."
        )
    domain = (args.domain or input("Домен без https:// и пути: ")).strip().lower()
    ids = input("Telegram ID через запятую (Enter, если пока неизвестны): ").replace(" ", "")
    token = getpass("Токен BotFather (ввод скрыт): ").strip()
    if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", domain):
        raise SystemExit("Некорректный домен")
    if ids and not re.fullmatch(r"[1-9]\d*(,[1-9]\d*)*", ids):
        raise SystemExit("Нужны числовые Telegram ID")
    if not re.fullmatch(r"[0-9]+:[\w-]{20,}", token):
        raise SystemExit("Некорректный токен")
    os.umask(0o077)
    with open(".env", "x", encoding="utf-8") as f:
        if args.nginx:
            f.write("COMPOSE_FILE=compose.yaml:compose.nginx.yaml\n")
        f.write(
            f"DOMAIN={domain}\nBOT_TOKEN={token}\nALLOWED_IDS={ids or 'none'}\nMAIL_KEY={secrets.token_urlsafe(32)}=\n"
        )
    print("Готово. Запусти docker compose up -d --build")


if __name__ == "__main__":
    main()
