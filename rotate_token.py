"""Replace only the Telegram token, without exposing it in command history."""

import json
import os
import re
import tempfile
import urllib.request
from getpass import getpass
from pathlib import Path


def replace_token(config, token, check):
    old = re.findall(r"^BOT_TOKEN=([0-9]+):[^\n]+$", config, re.MULTILINE)
    if len(old) != 1 or not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]{20,}", token):
        raise ValueError
    if token.split(":", 1)[0] != old[0] or str(check(token)) != old[0]:
        raise ValueError
    return re.sub(r"^BOT_TOKEN=[^\n]+$", "BOT_TOKEN=" + token, config, flags=re.MULTILINE)


def check_bot(token):
    with urllib.request.urlopen("https://api.telegram.org/bot" + token + "/getMe", timeout=12) as r:
        return json.load(r)["result"]["id"]


def main():
    path = Path(".env")
    if not os.isatty(0) or not path.is_file() or path.is_symlink():
        raise SystemExit("Запусти в терминале в каталоге бота с файлом .env.")
    token = getpass("Новый токен этого же бота (ввод скрыт): ").strip()
    try:
        updated = replace_token(path.read_text(), token, check_bot)
    except Exception:
        raise SystemExit("Проверка Telegram не пройдена. Файл .env не изменён.") from None
    with tempfile.NamedTemporaryFile(mode="w", prefix=".env.", dir=".", delete=False) as f:
        f.write(updated)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)
    print("Токен проверен и обновлён. Теперь выполни docker compose up -d --no-build mail")


if __name__ == "__main__":
    main()
