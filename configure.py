"""Interactive first run. Only write a new .env, never overwrite a configured vault."""

import getpass
import os

from aiogram.utils.token import TokenValidationError, validate_token

from santa.__main__ import DEFAULT_ADMIN, admins_from
from santa.store import Problem
from santa.ui import ROOT


def main():
    os.umask(0o077)
    env = ROOT / ".env"
    if env.exists():
        raise SystemExit("Файл .env уже есть. Чтобы сменить токен, замените в нём только BOT_TOKEN.")
    token = getpass.getpass("Вставьте токен от @BotFather (ввод скрыт): ").strip()
    try:
        validate_token(token)
    except TokenValidationError:
        raise SystemExit("Неверный формат токена.") from None
    if not all(c.isalnum() or c in ":-_" for c in token):
        raise SystemExit("Проверьте токен.")
    admins = (
        input(f"Telegram ID администраторов через запятую [{DEFAULT_ADMIN}]: ").strip() or DEFAULT_ADMIN
    )
    try:
        admins_from(admins)
    except Problem as ex:
        raise SystemExit(str(ex)) from None
    with env.open("x", encoding="utf-8") as f:
        f.write(f"BOT_TOKEN={token}\nADMIN_IDS={admins}\nDATABASE_PATH=data/santa.sqlite3\n")
    print("Настройки сохранены. Запустите python -m santa")


if __name__ == "__main__":
    main()
