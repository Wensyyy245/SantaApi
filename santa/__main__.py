"""SantaApi long-polling entry point. Never store a token supplied with --prompt."""

import argparse
import asyncio
import getpass
import logging
import os
import re
from contextlib import suppress

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BotCommand
from aiogram.utils.token import TokenValidationError
from aiohttp import ClientSession
from cryptography.fernet import Fernet
from dotenv import dotenv_values

from .bot import Santa
from .store import Problem, Store
from .ui import ROOT

DEFAULT_ADMIN = "8675627034"
COMMANDS = [
    ("start", "Открыть SantaApi"),
    ("prizes", "Призы и условия"),
    ("invite", "Моя ссылка и приглашения"),
    ("keys", "Мои ключи"),
    ("rules", "Правила и поддержка"),
    ("id", "Мой Telegram ID"),
    ("cancel", "Закрыть текущий диалог"),
]


class SystemSession(AiohttpSession):
    """Use aiohttp's standard environment proxy discovery and system CA trust."""

    async def create_session(self):
        if self._session is None or self._session.closed:
            self._session = ClientSession(trust_env=True)
        return self._session


class RedactToken(logging.Filter):
    def __init__(self, token):
        super().__init__()
        self.token = token

    def filter(self, record):
        record.msg = record.getMessage().replace(self.token, "[private]")
        record.args = ()
        record.exc_info = None
        record.exc_text = None
        return True


def admins_from(raw):
    parts = [s.strip() for s in raw.split(",")]
    if not parts or any(not re.fullmatch(r"[1-9]\d{0,15}", v) for v in parts):
        raise Problem("В ADMIN_IDS укажите числовые ID администраторов через запятую.")
    return {int(v) for v in parts}


def open_store(path, key, bot_id):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not key:
        keyfile = path.with_suffix(path.suffix + ".key")
        if not keyfile.exists():
            if path.exists() and path.stat().st_size:
                raise Problem("Нет ключа к существующей базе. Восстановите файл .key или VAULT_KEY.")
            with keyfile.open("xb") as f:
                f.write(Fernet.generate_key())
        key = keyfile.read_bytes().strip()
    try:
        return Store(path, key, bot_id)
    except ValueError:
        raise Problem("Проверьте формат VAULT_KEY. Нужен ключ Fernet.") from None


async def run(prompt=False, check=False):
    env = {**dotenv_values(ROOT / ".env", interpolate=False), **os.environ}
    token = (
        getpass.getpass("Тестовый токен (не сохранится): ").strip()
        if prompt
        else (env.get("BOT_TOKEN") or "").strip()
    )
    if not token:
        raise Problem("Нет BOT_TOKEN. Запустите python configure.py или python -m santa --prompt.")
    admins = admins_from(env.get("ADMIN_IDS", DEFAULT_ADMIN))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for h in logging.getLogger().handlers:
        h.addFilter(RedactToken(token))
    props = DefaultBotProperties(parse_mode="HTML", link_preview_is_disabled=True)
    async with Bot(token, session=SystemSession(), default=props) as bot:
        me = await bot.get_me()
        info = await bot.get_webhook_info()
        print(
            f"@{me.username} · inline {'включён' if me.supports_inline_queries else 'выключен'} · webhook {'есть' if info.url else 'нет'}",
            flush=True,
        )
        if check:
            return
        if info.url:
            raise Problem(
                "Уже установлен webhook. Перед запуском polling отключите его на прежнем сервере."
            )
        path = ROOT / (env.get("DATABASE_PATH") or "data/santa.sqlite3")
        db = open_store(path, env.get("VAULT_KEY"), me.id)
        app = Santa(bot, db, me, admins)
        try:
            with suppress(TelegramAPIError):
                await bot.set_my_commands([BotCommand(command=c, description=d) for c, d in COMMANDS])
            dp = app.dispatcher()
            await dp.start_polling(
                bot,
                allowed_updates=dp.resolve_used_update_types(),
                close_bot_session=False,
                polling_timeout=15,
                tasks_concurrency_limit=64,
                handle_signals=True,
            )
        finally:
            if app.panel.campaign and not app.panel.campaign.done():
                app.panel.campaign.cancel()
                with suppress(asyncio.CancelledError):
                    await app.panel.campaign
            db.close()


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description="SantaApi")
    parser.add_argument("--prompt", action="store_true", help="Ввести токен на один запуск")
    parser.add_argument("--check", action="store_true", help="Проверить getMe и webhook без запуска")
    args = parser.parse_args()
    try:
        asyncio.run(run(args.prompt, args.check))
    except Problem as ex:
        raise SystemExit(str(ex)) from None
    except TokenValidationError:
        raise SystemExit("Неверный формат BOT_TOKEN.") from None
    except (TelegramAPIError, TimeoutError) as ex:
        raise SystemExit(f"Telegram недоступен ({type(ex).__name__}). Проверьте сеть и токен.") from None
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
