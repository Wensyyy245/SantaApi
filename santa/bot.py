"""Private Telegram screens and per-sender inline photo cards."""

import asyncio
import logging
import time
import traceback
from contextlib import suppress
from urllib.parse import urlencode

from aiogram import Dispatcher
from aiogram.exceptions import TelegramAPIError
from aiogram.types import (
    CallbackQuery,
    InlineQuery,
    InlineQueryResultCachedPhoto,
    InlineQueryResultsButton,
    Message,
    SwitchInlineQueryChosenChat,
)

from .admin import AdminPanel
from .store import Problem
from .ui import PAGE, View, btn, copy_btn, e, kb, menu, num, pager, points, stamp

logger = logging.getLogger(__name__)


class Santa:
    def __init__(self, bot, db, me, admins):
        self.bot, self.db, self.me, self.admins = bot, db, me, frozenset(admins)
        self.view = View(bot, db)
        self.panel = AdminPanel(self)
        self.inline_last_check = time.monotonic()
        self.locks = [asyncio.Lock() for _ in range(128)]

    def dispatcher(self):
        dp = Dispatcher()
        # The same guard enforces private, matching chat IDs for messages and callbacks.
        dp.message.register(self.private)
        dp.callback_query.register(self.private)
        dp.inline_query.register(self.inline)
        return dp

    def link(self, user):
        return f"https://t.me/{self.me.username}?start=r{user['code']}"

    def share(self, user):
        if self.me.supports_inline_queries:
            # Telegram opens its own chat picker, then requests results as the sender.
            # A nonempty query starts the inline search without another keystroke.
            return btn(
                "🎁 Отправить карточку",
                switch_inline_query_chosen_chat=SwitchInlineQueryChosenChat(
                    query="🎁",
                    allow_user_chats=True,
                    allow_group_chats=True,
                    allow_channel_chats=True,
                    allow_bot_chats=True,
                ),
                style="primary",
            )
        query = urlencode({"url": self.link(user), "text": self.db.get("promo").partition("\n")[0][:160]})
        return btn("💌 Поделиться ссылкой", url="https://t.me/share/url?" + query)

    async def inline(self, q: InlineQuery):
        if q.from_user.is_bot:
            return
        user = self.db.visit(q.from_user.id, q.from_user.username, q.from_user.full_name, start=False)
        results = []
        button = None
        photo = self.db.get("banner")
        if not user["blocked"]:
            if photo:
                heading, newline, body = self.db.get("promo").partition("\n")
                results = [
                    InlineQueryResultCachedPhoto(
                        id=f"santa-card-{user['code']}",
                        photo_file_id=photo,
                        title=heading[:80],
                        description=" ".join(body.split())[:180] or None,
                        caption=f"<b>{e(heading)}</b>{e(newline + body)}",
                        parse_mode="HTML",
                        reply_markup=kb(
                            [[btn("🎁 Открыть SantaApi", url=self.link(user), style="primary")]]
                        ),
                    )
                ]
            else:
                button = InlineQueryResultsButton(text="Запустить SantaApi", start_parameter="welcome")
        await self.bot.answer_inline_query(q.id, results, cache_time=0, is_personal=True, button=button)

    async def private(self, event: Message | CallbackQuery):
        cb = isinstance(event, CallbackQuery)
        user = event.from_user
        msg = event.message if cb else event
        if (
            not user
            or user.is_bot
            or not isinstance(msg, Message)
            or msg.chat.type != "private"
            or msg.chat.id != user.id
        ):
            if cb:
                with suppress(TelegramAPIError):
                    await self.bot.answer_callback_query(event.id, "Откройте личный чат с ботом.")
            return
        async with self.locks[user.id % len(self.locks)]:
            try:
                await self.route(event, user, cb)
            except Problem as ex:
                if cb:
                    with suppress(TelegramAPIError):
                        await self.bot.answer_callback_query(event.id, str(ex)[:195], show_alert=True)
                        return
                with suppress(TelegramAPIError):
                    await self.bot.send_message(
                        user.id,
                        e(ex),
                        reply_markup=kb(
                            [[btn("⚙️ Админка", "a:home")] if user.id in self.admins else [], menu()]
                        ),
                    )
            except Exception as ex:
                # Exceptions from libraries can carry the Telegram request, including secrets.
                loc = traceback.extract_tb(ex.__traceback__)[-1]
                logger.error("Ошибка обработки %s (%s:%d)", type(ex).__name__, loc.name, loc.lineno)
                with suppress(TelegramAPIError):
                    await self.bot.send_message(
                        user.id,
                        "Не удалось обновить экран. Если вы подтвердили обмен, сначала проверьте «Мои ключи».",
                        reply_markup=kb([[btn("🔐 Мои ключи", "orders:0")], menu()]),
                    )
            else:
                if cb:
                    with suppress(TelegramAPIError):
                        await self.bot.answer_callback_query(event.id)

    async def route(self, event, tg, cb):
        uid = tg.id
        text = "" if cb else (event.text or "").strip()
        head, _, payload = text.partition(" ")
        cmd = head.split("@")[0].lower()
        action = (
            (event.data or "")
            if cb
            else {
                "/prizes": "prizes",
                "/invite": "invite",
                "/keys": "orders:0",
                "/rules": "rules",
                "/admin": "a:home",
            }.get(cmd, "home")
        )
        if not cb and cmd == "/id":
            await self.bot.send_message(uid, f"Ваш Telegram ID · <code>{uid}</code>")
            return
        ref = payload[1:] if cmd == "/start" and payload.startswith("r") else None
        u = self.db.visit(uid, tg.username, tg.full_name, ref=ref)
        if action.startswith("a:") or (
            uid in self.admins and not cb and not text.startswith("/") and self.panel.waiting(uid)
        ):
            if uid not in self.admins:
                raise Problem("Доступ только для администраторов.")
            if action.startswith("a:"):
                return await self.panel.callback(event, action[2:])
            return await self.panel.receive(event)
        self.panel.cancel(uid)
        if action == "hide" and cb and event.message.has_protected_content:
            await self.bot.delete_message(uid, event.message.message_id)
            return
        if u["blocked"]:
            raise Problem("Доступ к SantaApi приостановлен. " + self.db.get("support"))
        if not await self.subscribed(event, uid):
            return
        parent = self.db.verify(uid)
        if parent:
            await self.notify(
                parent, "🎉 <b>+1 балл</b>\nДруг прошёл проверку подписок. Спасибо за приглашение!"
            )
        await self.screen(event, action, self.db.user(uid))

    async def notify(self, uid, text, rows=None):
        with suppress(TelegramAPIError):
            await self.bot.send_message(uid, text, reply_markup=kb(rows) if rows else None)

    async def subscribed(self, event, uid):
        channels = self.db.channels()

        async def member(cid):
            try:
                m = await asyncio.wait_for(self.bot.get_chat_member(cid, uid), timeout=5)
                return m.status in ("creator", "administrator", "member") or (
                    m.status == "restricted" and m.is_member
                )
            except (TelegramAPIError, TimeoutError):
                return None

        flags = await asyncio.gather(*(member(c["cid"]) for c in channels))
        if channels != self.db.channels():
            raise Problem("Список подписок изменился. Нажмите ещё раз.")
        if all(flags):
            return True
        rows = [
            [btn(("✅ " if flag else "📢 ") + c["title"], url=c["link"])]
            for c, flag in zip(channels, flags)
        ]
        rows.append([btn("Проверить подписки", "check", style="success")])
        warning = (
            "\n\n⚠️ Telegram не подтвердил часть подписок. Повторите проверку чуть позже."
            if None in flags
            else ""
        )
        if self.db.get("support"):
            warning += "\nПомощь · " + e(self.db.get("support"))
        if uid in self.admins:
            rows.append([btn("⚙️ Админка", "a:home")])
        await self.view.show(
            event,
            "🔔 <b>Остался один шаг</b>\n\nПодпишитесь на каналы ниже и нажмите «Проверить подписки». Так мы сможем засчитать приглашение."
            + warning,
            rows,
            photo=True,
        )
        return False

    async def screen(self, event, action, u):
        uid = u["uid"]
        op, _, arg = action.partition(":")
        balance = u["points"]
        rows = []
        if (
            op in ("invite", "home", "check")
            and not self.me.supports_inline_queries
            and time.monotonic() - self.inline_last_check > 30
        ):
            self.inline_last_check = time.monotonic()
            with suppress(TelegramAPIError):
                self.me = await self.bot.get_me()
        if op in ("home", "check"):
            first = self.db.one("SELECT * FROM prizes WHERE enabled=1 ORDER BY price LIMIT 1")
            status = (
                "Выдача ключей на паузе."
                if self.db.get("paused") == "1" or not first
                else (f"Первый приз — <b>{e(first['name'])}</b> за {points(first['price'])}.")
            )
            condition = " и подпишется на нужные каналы" if self.db.channels() else ""
            text = (
                f"🎅 <b>Добро пожаловать в SantaApi!</b>\n\n"
                f"Здесь можно получить API-ключ для своего бота, сайта или приложения с ИИ.\n\n"
                f"Отправьте другу личную ссылку. Когда он впервые запустит бота{condition}, вы получите <b>1 балл</b>.\n\n"
                f"{status}\n❄️ У вас <b>{points(balance)}</b>"
            )
            rows = [
                [btn("🎁 Призы", "prizes", style="primary"), btn("👥 Пригласить", "invite")],
                [self.share(u)],
                [btn("🔐 Мои ключи", "orders:0"), btn("📖 Правила", "rules")],
            ]
            if uid in self.admins:
                rows.append([btn("⚙️ Админка", "a:home")])
        elif op == "invite":
            counts = self.db.one(
                """SELECT count(credited) AS done,
                count(CASE WHEN verified IS NULL THEN 1 END) AS pending FROM users WHERE inviter=?""",
                uid,
            )
            url = self.link(u)
            how = (
                "Нажмите «Отправить карточку», выберите чат и коснитесь картинки. "
                f"Ваша ссылка уже в кнопке под ней. Карточку также можно вызвать через <b>@{self.me.username}</b> и пробел."
                if self.me.supports_inline_queries
                else "Отправьте ссылку другу или выберите чат кнопкой ниже."
            )
            text = (
                f"✉️ <b>Ваше приглашение</b>\n\n{url}\n\n"
                f"{how}\n\n"
                f"✅ Засчитано · <b>{counts['done']}</b>\n⏳ Ждём подписки · <b>{counts['pending']}</b>\n"
                f"❄️ Доступно · <b>{points(balance)}</b>"
            )
            rows = [
                [copy_btn("Скопировать ссылку", url)],
                [self.share(u)],
            ]
        elif op == "prizes":
            text = (
                f"🎁 <b>Хранилище SantaApi</b>\nУ вас <b>{points(balance)}</b>\n\n"
                f"<b>Модели</b>\n{e(self.db.get('models'))}\n\n"
                "Доступные модели и ограничения зависят от поставщика ключа. Выберите приз, чтобы посмотреть условия."
            )
            if self.db.get("paused") == "1":
                text += "\n\n⏸ Выдача приостановлена."
            for p in self.db.prizes():
                icon = "⏸" if not p["enabled"] else ("🔑" if p["left_count"] else "⏳")
                rows.append([btn(f"{icon} {p['name']} · {points(p['price'])}", f"prize:{p['pid']}")])
            rows.append([btn("👥 Позвать друзей", "invite")])
        elif op == "prize":
            p = self.db.prize(num(arg))
            diff = p["price"] - balance
            text = (
                f"🔑 <b>API-ключ · {p['name']}</b>\n\nСтоимость · {points(p['price'])}\n"
                f"У вас · {points(balance)}\n\n{e(p['details'] or 'Один обмен — один индивидуальный ключ.')}\n\n"
            )
            if not p["enabled"] or self.db.get("paused") == "1":
                text += "Выдача на паузе."
            elif not p["left_count"]:
                text += "Эти ключи закончились. Загляните позже."
            elif diff > 0:
                text += f"Осталось набрать {points(diff)}."
                rows.append([btn("Пригласить друзей", "invite")])
            else:
                nonce = self.db.quote(uid, p["pid"])
                text += f"Подтвердите обмен. После него останется {points(-diff)}."
                rows.append([btn(f"Забрать за {points(p['price'])}", f"claim:{nonce}", style="success")])
            rows.append([btn("‹ Все призы", "prizes")])
        elif op == "claim":
            item = self.db.redeem(uid, arg)
            order = self.db.order(uid, item)
            await self.send_key(uid, item)
            await self.low_stock(order["pid"])
            text = (
                f"🎉 <b>Ключ №{item} выдан</b>\n\n{order['name']} · списано {points(order['cost'])}. "
                "Повторно открыть выдачу можно в «Моих ключах»."
            )
            rows = [
                [btn("🔁 Ещё один такой ключ", f"prize:{order['pid']}")],
                [btn("🔐 Мои ключи", "orders:0")],
            ]
        elif op == "orders":
            page = max(0, min(num(arg), 10**8))
            items = self.db.rows(
                """SELECT s.id,s.issued,p.name FROM stock s JOIN prizes p USING(pid)
                WHERE s.owner=? ORDER BY s.issued DESC,s.id DESC LIMIT ? OFFSET ?""",
                uid,
                PAGE + 1,
                PAGE * page,
            )
            text = "🔐 <b>Мои ключи</b>\n\n" + (
                "Выберите выдачу. Повторный просмотр бесплатный."
                if items
                else "Здесь появится ваш первый API-ключ. Можно получить его за приглашения."
            )
            for row in items[:PAGE]:
                rows.append(
                    [btn(f"№{row['id']} · {row['name']} · {stamp(row['issued'])[:8]}", f"key:{row['id']}")]
                )
            rows.extend([pager(page, len(items) > PAGE, "orders"), [btn("🎁 К призам", "prizes")]])
        elif op == "key":
            return await self.send_key(uid, num(arg))
        elif op == "rules":
            text = (
                "📖 <b>Как получить ключ</b>\n\n"
                "1. Отправьте другу ссылку из раздела «Пригласить».\n"
                "2. Друг должен впервые открыть бота по вашей ссылке и пройти проверку подписок. За него вы получите 1 балл.\n"
                "3. Выберите приз и подтвердите списание. Если ключи закончились, баллы останутся у вас.\n\n"
                "Один и тот же приз можно выбирать сколько угодно раз. Каждый новый обмен даёт другой ключ.\n\n"
                "Повторные запуски и приглашения самого себя не учитываются. Подписки проверяются и при обмене. "
                "Не передавайте ключ другим людям. Номинал относится к API, вывести деньги нельзя.\n\n"
                f"Ваш ID · <code>{uid}</code>"
            )
            if self.db.get("support"):
                text += "\nПоддержка · " + e(self.db.get("support"))
            rows = [[btn("👥 Пригласить", "invite")]]
        else:
            raise Problem("Этот экран устарел. Откройте /start.")
        if op not in ("home", "check"):
            rows.append(menu())
        await self.view.show(event, text, rows, photo=True)

    async def low_stock(self, pid):
        p = self.db.prize(pid)
        if p["left_count"] in (0, 3):
            for admin in self.admins:
                await self.notify(
                    admin,
                    f"📦 <b>{p['name']}</b> · остаток ключей {p['left_count']}",
                    [[btn("Пополнить", f"a:add:{pid}")]],
                )

    async def send_key(self, uid, item):
        row = self.db.order(uid, item)
        value = self.db.reveal(uid, item)
        rows = [[copy_btn("Копировать ключ", value)]] if len(value) <= 256 else []
        rows.append([btn("Скрыть сообщение", "hide")])
        await self.bot.send_message(
            uid,
            f"🔑 <b>Выдача №{item} · {row['name']}</b>\n\n<code>{e(value)}</code>\n\n"
            f"{e(self.db.get('instructions'))}\n\nВосстановить ключ можно в разделе «Мои ключи».",
            protect_content=True,
            reply_markup=kb(rows),
        )


# Some hosts previously auto-selected this module as the entry point.
if __name__ == "__main__":
    from .__main__ import main

    main()
