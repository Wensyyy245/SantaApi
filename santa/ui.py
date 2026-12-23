from datetime import UTC, datetime
from html import escape
from pathlib import Path

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    CallbackQuery,
    CopyTextButton,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)

from .store import Problem

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
PAGE = 8


def e(val):
    return escape(str(val), quote=False)


def stamp(ts):
    return datetime.fromtimestamp(ts, UTC).strftime("%d.%m.%y %H:%M") if ts else "—"


def points(n):
    v = abs(n)
    word = (
        "баллов"
        if 11 <= v % 100 <= 14
        else {1: "балл", 2: "балла", 3: "балла", 4: "балла"}.get(v % 10, "баллов")
    )
    return f"{n} {word}"


def num(s):
    try:
        v = int(s)
        if -(2**63) < v < 2**63:
            return v
    except (ValueError, TypeError):
        pass
    raise Problem("Укажите целое число.")


def btn(text, data=None, **kw):
    return InlineKeyboardButton(text=text, callback_data=data, **kw)


def copy_btn(text, value):
    return btn(text, copy_text=CopyTextButton(text=value))


def kb(rows):
    return InlineKeyboardMarkup(inline_keyboard=[row for row in rows if row])


def pager(page, more, prefix):
    row = []
    if page > 0:
        row.append(btn("‹ Назад", f"{prefix}:{page - 1}"))
    if more:
        row.append(btn("Далее ›", f"{prefix}:{page + 1}"))
    return row


def menu():
    return [btn("‹ Главное меню", "home")]


def message_of(event):
    return event.message if isinstance(event, CallbackQuery) else event


class View:
    def __init__(self, bot, db):
        self.bot = bot
        self.db = db

    async def show(self, event, text, rows, *, photo=False):
        msg = message_of(event)
        markup = kb(rows)
        if isinstance(event, CallbackQuery) and bool(msg.photo) == photo and not msg.has_protected_content:
            try:
                if photo:
                    return await self.bot.edit_message_caption(
                        chat_id=msg.chat.id, message_id=msg.message_id, caption=text, reply_markup=markup
                    )
                return await self.bot.edit_message_text(
                    text, chat_id=msg.chat.id, message_id=msg.message_id, reply_markup=markup
                )
            except TelegramBadRequest as exc:
                if "not modified" in exc.message:
                    return
                if "message to edit not found" not in exc.message and "can't be edited" not in exc.message:
                    raise
        if not photo:
            return await self.bot.send_message(msg.chat.id, text, reply_markup=markup)
        cached = self.db.get("banner")
        try:
            sent = await self.bot.send_photo(
                msg.chat.id, cached or FSInputFile(ASSETS / "banner.jpg"), caption=text, reply_markup=markup
            )
        except TelegramBadRequest:
            if not cached:
                raise
            sent = await self.bot.send_photo(
                msg.chat.id, FSInputFile(ASSETS / "banner.jpg"), caption=text, reply_markup=markup
            )
        if sent.photo:
            self.db.set("banner", sent.photo[-1].file_id)
        return sent
