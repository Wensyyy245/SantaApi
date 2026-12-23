"""Private, ID-restricted, button-driven administration."""

import asyncio
import csv
import io
import re
import secrets
import time
from contextlib import suppress
from dataclasses import dataclass

from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.types import BufferedInputFile, FSInputFile, InputProfilePhotoStatic

from .store import Problem, now
from .ui import ASSETS, PAGE, btn, e, menu, num, pager, points, stamp

FIELDS = {
    "models": ("Модели", 400),
    "instructions": ("Инструкция к ключу", 1400),
    "support": ("Контакт поддержки", 80),
    "promo": ("Текст карточки", 900),
}


def admin_back():
    return [btn("‹ Админка", "a:home")]


def user_back(uid):
    return [btn("‹ К участнику", f"a:user:{uid}")]


def short(u):
    return "@" + u["username"] if u["username"] else u["name"][:24]


@dataclass
class Pending:
    kind: str
    args: tuple
    expires: float
    token: str


class AdminPanel:
    def __init__(self, app):
        self.app = app
        self.db = app.db
        self.bot = app.bot
        self.sessions = {}
        self.campaign = None

    def cancel(self, uid):
        self.sessions.pop(uid, None)

    def waiting(self, uid):
        pending = self.sessions.get(uid)
        return bool(pending and pending.expires > time.monotonic())

    def stage(self, uid, kind, *args):
        nonce = secrets.token_urlsafe(10)
        self.sessions[uid] = Pending(kind, args, time.monotonic() + 600, nonce)
        return nonce

    async def show(self, ev, text, rows):
        await self.app.view.show(ev, text, rows)

    async def ask(self, ev, text, kind, *args, back="a:home"):
        self.stage(ev.from_user.id, kind, *args)
        await self.show(ev, text + "\n\n<i>Ожидаю ответ в течение 10 минут.</i>", [[btn("Отмена", back)]])

    async def confirm(self, ev, text, kind, *args, back="a:home"):
        nonce = self.stage(ev.from_user.id, "confirm", kind, *args)
        await self.show(
            ev, text, [[btn("Подтвердить", "a:yes:" + nonce, style="danger"), btn("Отмена", back)]]
        )

    async def callback(self, ev, action):
        actor = ev.from_user.id
        if actor not in self.app.admins:
            raise Problem("Доступ закрыт.")
        op, *args = action.split(":")
        if op == "yes":
            pending = self.sessions.get(actor)
            if not self.waiting(actor) or pending.kind != "confirm" or not args or args[0] != pending.token:
                raise Problem("Подтверждение уже использовано или устарело.")
            self.cancel(actor)
            return await self.execute(ev, *pending.args)
        self.cancel(actor)
        if op == "home":
            total = self.db.value("SELECT COUNT(*) FROM users WHERE started IS NOT NULL")
            left = sum(p["left_count"] for p in self.db.prizes())
            pause = self.db.get("paused") == "1"
            text = (
                f"🎛 <b>SantaApi · Управление</b>\n\nУчастники · {total}\nСвободные ключи · {left}\n"
                f"Активные подписки · {len(self.db.channels())}\nВыдача · {'пауза' if pause else 'работает'}"
            )
            rows = [
                [btn("📊 Статистика", "a:stats"), btn("👥 Участники", "a:users:all:0")],
                [btn("🔑 Склад и тарифы", "a:stock"), btn("📢 Подписки", "a:channels")],
                [btn("🧾 Выдачи", "a:orders:0"), btn("🏆 Топ", "a:top")],
                [btn("💬 Рассылка", "a:mail"), btn("🛠 Настройки", "a:settings")],
                [btn("📒 Журнал", "a:log:0"), btn("📥 Экспорт CSV", "a:export")],
                [btn("▶️ Включить выдачу" if pause else "⏸ Остановить выдачу", "a:pause")],
                menu(),
            ]
        elif op == "stats":
            t = now()
            s = self.db.one(
                """SELECT COUNT(*) total,count(verified) checked,coalesce(sum(blocked),0) banned,
                coalesce(sum(points),0) balance,count(credited) referred,count(inviter) invited,
                count(CASE WHEN started>=? THEN 1 END) today,
                count(CASE WHEN started>=? THEN 1 END) week,
                count(CASE WHEN last_seen>=? THEN 1 END) active
                FROM users WHERE started IS NOT NULL""",
                t - t % 86400,
                t - 604800,
                t - 86400,
            )
            orders = self.db.one(
                """SELECT count(*) n,coalesce(sum(cost),0) spent,
                count(CASE WHEN issued>=? THEN 1 END) recent,count(CASE WHEN cost=0 THEN 1 END) gifts
                FROM stock WHERE owner IS NOT NULL""",
                t - 86400,
            )
            text = (
                f"📊 <b>Статистика · UTC</b>\n\nУчастники · {s['total']}\nСегодня +{s['today']} · за 7 дней +{s['week']}\n"
                f"Активны за 24 ч · {s['active']}\nПрошли проверку · {s['checked']}\nЗаблокированы · {s['banned']}\n"
                f"Засчитано приглашений · {s['referred']} из {s['invited']}\n\n"
                f"Баллы у участников · {s['balance']}\nПотрачено баллов · {orders['spent']}\n"
                f"Выдано ключей · {orders['n']} (за сутки {orders['recent']})\nИз них подарков · {orders['gifts']}\n\n"
                "<b>Тариф · выдано / осталось</b>\n"
            )
            text += "\n".join(f"{p['name']} · {p['sent']} / {p['left_count']}" for p in self.db.prizes())
            rows = [[btn("Обновить", "a:stats"), btn("Топ приглашений", "a:top")], admin_back()]
        elif op == "top":
            items = self.db.rows("""SELECT u.*,count(v.credited) n FROM users u JOIN users v ON u.uid=v.inviter
                 WHERE v.credited IS NOT NULL GROUP BY u.uid ORDER BY n DESC,u.uid LIMIT 10""")
            text = "🏆 <b>Топ по подтверждённым приглашениям</b>"
            if not items:
                text += "\nПока нет приглашений."
            rows = [
                [btn(f"{i}. {short(u)} · {u['n']}", f"a:user:{u['uid']}")] for i, u in enumerate(items, 1)
            ]
            rows += [admin_back()]
        elif op == "users":
            kind, page = args[0], max(0, num(args[1]))
            filt = {"all": "1", "blocked": "blocked=1", "new": "verified IS NULL"}.get(kind, "1")
            items = self.db.rows(
                f"SELECT * FROM users WHERE started IS NOT NULL AND {filt} ORDER BY started DESC,uid LIMIT ? OFFSET ?",
                PAGE + 1,
                page * PAGE,
            )
            text = "👥 <b>Участники</b> · выберите профиль" if items else "В этом списке пока пусто."
            rows = [
                [btn("🔎 Найти по ID или @username", "a:find")],
                [
                    btn("Все", "a:users:all:0"),
                    btn("Ожидают", "a:users:new:0"),
                    btn("Блок", "a:users:blocked:0"),
                ],
            ]
            rows.extend(
                [
                    [
                        btn(
                            f"{'🚫 ' if u['blocked'] else ''}{short(u)} · {u['uid']} · {u['points']} б.",
                            f"a:user:{u['uid']}",
                        )
                    ]
                    for u in items[:PAGE]
                ]
            )
            rows.extend([pager(page, len(items) > PAGE, "a:users:" + kind), admin_back()])
        elif op == "find":
            return await self.ask(
                ev, "🔎 Введите числовой ID участника или @username.", "find", back="a:users:all:0"
            )
        elif op == "user":
            uid = num(args[0])
            u = self.db.user(uid)
            if not u:
                raise Problem("Участник не найден.")
            refs = self.db.one("SELECT count(*) total,count(credited) done FROM users WHERE inviter=?", uid)
            issued = self.db.value("SELECT count(*) FROM stock WHERE owner=?", uid)
            text = (
                f"👤 <b>{e(u['name'])}</b> · {e(short(u))}\nID · <code>{uid}</code>\n"
                f"Статус · {'блокировка' if u['blocked'] else 'активен' if u['verified'] else 'ожидает проверки'}\n"
                f"Старт · {stamp(u['started'])} UTC\nПоследний визит · {stamp(u['last_seen'])} UTC\n"
                f"Пригласил · {u['inviter'] or '—'}\nЗасчитано · {refs['done']} из {refs['total']}\n"
                f"Выдано · {issued}\nБаланс · <b>{points(u['points'])}</b>"
            )
            rows = [
                [btn("± Баллы", f"a:adjust:{uid}"), btn("Обнулить", f"a:reset:{uid}")],
                [btn("📒 Операции", f"a:ledger:{uid}:0"), btn("👥 Друзья", f"a:refs:{uid}:0")],
                [btn("Выдачи", f"a:orders:0:{uid}"), btn("🎁 Подарить", f"a:gift:{uid}")],
            ]
            if uid not in self.app.admins:
                rows.append(
                    [
                        btn("Снять блокировку", f"a:unban:{uid}")
                        if u["blocked"]
                        else btn("Заблокировать", f"a:ban:{uid}", style="danger")
                    ]
                )
            rows += [[btn("‹ Участники", "a:users:all:0")], admin_back()]
        elif op in ("refs", "ledger"):
            uid, page = map(num, args)
            if op == "refs":
                items = self.db.rows(
                    "SELECT * FROM users WHERE inviter=? ORDER BY started DESC LIMIT ? OFFSET ?",
                    uid,
                    PAGE + 1,
                    page * PAGE,
                )
                text = f"👥 <b>Друзья · {uid}</b>\n✅ — засчитан"
                rows = [
                    [btn(f"{'✅' if u['credited'] else '▫️'} {short(u)} · {u['uid']}", f"a:user:{u['uid']}")]
                    for u in items[:PAGE]
                ]
            else:
                items = self.db.rows(
                    "SELECT * FROM ledger WHERE uid=? ORDER BY id DESC LIMIT ? OFFSET ?",
                    uid,
                    PAGE + 1,
                    page * PAGE,
                )
                text = f"📒 <b>Баллы · {uid}</b>\n\n" + "\n".join(
                    f"{stamp(i['ts'])} · <b>{i['delta']:+}</b> · {e(i['reason'])}" for i in items[:PAGE]
                )
                rows = []
            if not items:
                text += "\nПока нет записей."
            rows += [pager(page, len(items) > PAGE, f"a:{op}:{uid}"), user_back(uid)]
        elif op == "adjust":
            uid = num(args[0])
            return await self.ask(
                ev,
                f"Изменение баллов для <code>{uid}</code>. Введите число со знаком, например +5 или -2.",
                "adjust",
                uid,
                back=f"a:user:{uid}",
            )
        elif op in ("reset", "ban", "unban"):
            uid = num(args[0])
            if uid in self.app.admins and op != "reset":
                raise Problem("Администраторов нельзя блокировать.")
            verb = {
                "reset": "Обнулить баллы участника",
                "ban": "Заблокировать участника",
                "unban": "Разблокировать участника",
            }[op]
            return await self.confirm(ev, f"{verb} <code>{uid}</code>?", op, uid, back=f"a:user:{uid}")
        elif op == "gift":
            uid = num(args[0])
            if len(args) == 2:
                p = self.db.prize(num(args[1]))
                return await self.confirm(
                    ev,
                    f"Выдать <b>{p['name']}</b> участнику <code>{uid}</code> без списания баллов?",
                    "gift",
                    uid,
                    p["pid"],
                    back=f"a:user:{uid}",
                )
            text = "🎁 <b>Подарок со склада</b>\nБаллы не будут списаны."
            rows = [
                [btn(f"{p['name']} · осталось {p['left_count']}", f"a:gift:{uid}:{p['pid']}")]
                for p in self.db.prizes()
            ] + [user_back(uid)]
        elif op == "stock":
            text = "🔑 <b>Склад ключей</b>\n\nВыберите тариф для загрузки, изменения цены или управления партиями."
            rows = [
                [
                    btn(
                        f"{'🟢' if p['enabled'] else '⏸'} {p['name']} · {p['price']} б. · {p['left_count']} шт.",
                        f"a:tier:{p['pid']}",
                    )
                ]
                for p in self.db.prizes()
            ]
            rows += [admin_back()]
        elif op == "tier":
            pid = num(args[0])
            p = self.db.prize(pid)
            text = (
                f"🔑 <b>{p['name']}</b> · {points(p['price'])}\n\nСвободно · {p['left_count']}\nВыдано · {p['sent']}\n\n"
                f"{e(p['details'] or 'Дополнительные условия не заданы.')}"
            )
            rows = [
                [btn("＋ Добавить ключи", f"a:add:{pid}", style="success")],
                [btn("Партии загрузок", f"a:batches:{pid}:0")],
                [btn("Цена", f"a:price:{pid}"), btn("Условия", f"a:details:{pid}")],
                [btn("Приостановить" if p["enabled"] else "Возобновить", f"a:toggle:{pid}")],
                [btn("‹ Склад", "a:stock")],
            ]
        elif op in ("price", "details", "add", "toggle"):
            pid = num(args[0])
            p = self.db.prize(pid)
            if op == "toggle":
                self.db.update_prize(actor, pid, "enabled", 1 - p["enabled"])
                return await self.callback(ev, f"tier:{pid}")
            prompt = {
                "price": "Введите новую цену в баллах от 1 до 1 000 000.",
                "details": "Укажите срок действия, лимиты и условия поставщика. До 500 символов. Для очистки отправьте «-».",
                "add": "Пришлите ключи текстом или файлом .txt (UTF-8, до 1 МБ). По одному ключу на строку, до 5000 строк. Дубли будут пропущены.\n\nЗагружайте только ключи, которые вы вправе выдавать. Бот попытается удалить сообщение после импорта.",
            }[op]
            return await self.ask(
                ev, f"<b>Тариф · {p['name']}</b>\n\n" + prompt, op, pid, back=f"a:tier:{pid}"
            )
        elif op == "batches":
            pid, page = map(num, args)
            items = self.db.rows(
                """SELECT b.bid,b.created,count(*) total,
                sum(s.owner IS NULL AND s.removed IS NULL) n FROM batches b JOIN stock s USING(bid)
                WHERE b.pid=? GROUP BY b.bid ORDER BY b.bid DESC LIMIT ? OFFSET ?""",
                pid,
                PAGE + 1,
                PAGE * page,
            )
            text = f"📦 <b>Партии · {self.db.prize(pid)['name']}</b>\nНажмите, чтобы снять с выдачи остаток партии."
            if not items:
                text += "\nСклад пуст."
            rows = [
                [
                    btn(
                        f"№{b['bid']} · {stamp(b['created'])} · {b['n']} из {b['total']}",
                        f"a:remove:{pid}:{b['bid']}",
                    )
                ]
                for b in items[:PAGE]
            ]
            rows += [pager(page, len(items) > PAGE, f"a:batches:{pid}"), [btn("‹ Тариф", f"a:tier:{pid}")]]
        elif op == "remove":
            pid, bid = map(num, args)
            return await self.confirm(
                ev,
                f"Удалить все свободные ключи партии №{bid}? Выданные останутся в истории. Повторно загрузить удалённые ключи не получится.",
                op,
                pid,
                bid,
                back=f"a:batches:{pid}:0",
            )
        elif op == "channels":
            text = (
                "📢 <b>Обязательные подписки</b>\n\n🟢 — проверяется при входе и обмене. "
                "Если нет активных каналов, друг получает зачёт сразу после запуска. Для проверки добавьте бота в администраторы каждого канала."
            )
            rows = [
                [btn(f"{'🟢' if c['enabled'] else '⏸'} {c['title']}", f"a:channel:{c['cid']}")]
                for c in self.db.channels(False)
            ]
            rows += [[btn("＋ Добавить канал", "a:newchannel", style="success")], admin_back()]
        elif op == "newchannel":
            return await self.ask(
                ev,
                "Укажите @username публичного канала. Для закрытого канала пришлите его ID и рабочую ссылку через пробел.\n\n<code>-1001234567890 https://t.me/+EXAMPLE</code>",
                "channel",
                back="a:channels",
            )
        elif op == "channel":
            cid = num(args[0])
            ch = self.db.one("SELECT * FROM channels WHERE cid=?", cid)
            if not ch:
                raise Problem("Канал уже удалён.")
            text = f"<b>{e(ch['title'])}</b>\nID · <code>{cid}</code>\n{e(ch['link'])}"
            rows = [
                [btn("Проверить права", f"a:checkchannel:{cid}")],
                [
                    btn("Отключить" if ch["enabled"] else "Включить", f"a:switch:{cid}"),
                    btn("Удалить", f"a:delete:{cid}"),
                ],
                [btn("‹ Подписки", "a:channels")],
            ]
        elif op in ("switch", "delete", "checkchannel"):
            cid = num(args[0])
            if op == "delete":
                return await self.confirm(
                    ev, "Убрать канал из списка подписок?", op, cid, back="a:channels"
                )
            if op == "checkchannel" or not self.db.value("SELECT enabled FROM channels WHERE cid=?", cid):
                await self.check_channel(cid)
            if op == "switch":
                self.db.change_channel(actor, cid)
                return await self.callback(ev, "channels")
            text = "✅ Бот является администратором канала."
            rows = [[btn("‹ Канал", f"a:channel:{cid}")]]
        elif op == "orders":
            page = num(args[0])
            uid = num(args[1]) if len(args) > 1 else None
            items = self.db.rows(
                """SELECT s.id,s.bid,s.owner,s.issued,s.cost,p.name FROM stock s JOIN prizes p USING(pid)
                WHERE s.owner IS NOT NULL AND (? IS NULL OR s.owner=?)
                ORDER BY issued DESC,s.id DESC LIMIT ? OFFSET ?""",
                uid,
                uid,
                PAGE + 1,
                page * PAGE,
            )
            text = "🧾 <b>Выдачи · UTC</b>\n\n" + (
                "\n\n".join(
                    f"№{i['id']} · {i['name']} · {points(i['cost'])}\n{stamp(i['issued'])} · <code>{i['owner']}</code> · партия {i['bid']}"
                    for i in items[:PAGE]
                )
                or "Здесь появятся выдачи."
            )
            rows = [pager(page, len(items) > PAGE, "a:orders"), user_back(uid) if uid else admin_back()]
            if uid:
                for b in rows[0]:
                    b.callback_data += f":{uid}"
        elif op == "log":
            page = num(args[0])
            items = self.db.rows(
                "SELECT * FROM audit ORDER BY id DESC LIMIT ? OFFSET ?", PAGE + 1, page * PAGE
            )
            text = "📒 <b>Действия администраторов · UTC</b>\n\n" + (
                "\n\n".join(
                    f"{stamp(i['ts'])} · <code>{i['actor']}</code>\n{e(i['event'])}" for i in items[:PAGE]
                )
                or "Записей пока нет."
            )
            rows = [pager(page, len(items) > PAGE, "a:log"), admin_back()]
        elif op == "export":
            text = "📥 <b>Выгрузка CSV</b>\nВыгрузки содержат ID участников. Сами ключи в них не попадают."
            rows = [[btn("Участники", "a:csv:users"), btn("Выдачи", "a:csv:orders")], admin_back()]
        elif op == "csv":
            return await self.export(actor, args[0])
        elif op == "settings":
            text = "🛠 <b>Настройки SantaApi</b>\n\nИзменения вступают в силу сразу. Состав моделей и ограничения уточните у поставщика ключей."
            rows = [[btn(title, f"a:field:{field}")] for field, (title, _) in FIELDS.items()]
            rows += [
                [btn("Установить аватарку", "a:avatar"), btn("Статус inline", "a:inline")],
                [btn("Обнулить баллы всех", "a:resetall", style="danger")],
                admin_back(),
            ]
        elif op == "inline":
            me = await self.bot.get_me()
            self.app.me = me
            text = (
                f"@{me.username} · "
                + (
                    "✅ Inline включён"
                    if me.supports_inline_queries
                    else "⚠️ Включите /setinline через @BotFather и задайте фразу «🎁 Бесплатные API-ключи от Санты»."
                )
                + "\n\nОбновите меню через /start. Кнопка «Отправить карточку» открывает выбор чата, затем Telegram показывает миниатюру баннера."
            )
            rows = [[btn("Проверить ещё раз", "a:inline")], [btn("‹ Настройки", "a:settings")]]
        elif op == "avatar":
            return await self.confirm(
                ev,
                "Установить изображение Санты с ключом как фотографию профиля бота?",
                op,
                back="a:settings",
            )
        elif op == "field":
            field = args[0]
            title, limit = FIELDS[field]
            prompt = f"<b>{title}</b>\n\n{e(self.db.get(field) or 'Не задано')}\n\nПришлите новый текст без разметки, до {limit} символов."
            if field == "support":
                prompt += " Для очистки отправьте «-»."
            elif field == "promo":
                prompt += " Первая строка станет заголовком. Кнопку с личной ссылкой бот добавит сам."
            return await self.ask(ev, prompt, "field", field, back="a:settings")
        elif op == "pause":
            paused = self.db.get("paused") == "1"
            return await self.confirm(
                ev,
                "Включить обмен?"
                if paused
                else "Остановить все новые выдачи? Ранее выданные ключи останутся доступны.",
                "pause",
                "0" if paused else "1",
            )
        elif op == "resetall":
            return await self.ask(
                ev,
                "⚠️ <b>Обнуление всех баллов</b>\nИстория и выданные ключи сохранятся. Для продолжения напишите <code>ОБНУЛИТЬ ВСЕМ</code>.",
                "resetall",
                back="a:settings",
            )
        elif op == "mail":
            if self.campaign and not self.campaign.done():
                text = "Рассылка выполняется."
                rows = [[btn("Остановить", "a:stopmail")], admin_back()]
            else:
                return await self.ask(
                    ev,
                    "💬 Пришлите текст рассылки до 3000 символов. Перед отправкой появится предпросмотр.",
                    "mail",
                )
        elif op == "stopmail":
            if self.campaign and not self.campaign.done():
                self.campaign.cancel()
            return await self.callback(ev, "home")
        else:
            raise Problem("Этот экран устарел. Откройте /admin.")
        await self.show(ev, text, rows)

    async def check_channel(self, cid):
        try:
            chat = await self.bot.get_chat(cid)
            member = await self.bot.get_chat_member(chat.id, self.app.me.id)
        except TelegramAPIError:
            raise Problem("Нет доступа к каналу. Проверьте адрес и права бота.") from None
        if chat.type not in ("channel", "supergroup") or member.status not in ("administrator", "creator"):
            raise Problem("Назначьте бота администратором канала или супергруппы.")
        return chat

    async def receive(self, msg):
        actor = msg.from_user.id
        if actor not in self.app.admins or not self.waiting(actor):
            raise Problem("Откройте /admin.")
        state = self.sessions[actor]
        kind, args = state.kind, state.args
        s = (msg.text or "").strip()
        if kind == "confirm":
            raise Problem("Используйте кнопки подтверждения или /cancel.")
        if kind == "add":
            try:
                if msg.document:
                    doc = msg.document
                    if (
                        not (doc.file_name or "").lower().endswith(".txt")
                        or not doc.file_size
                        or doc.file_size > 1_000_000
                    ):
                        raise Problem("Пришлите .txt до 1 МБ.")
                    buf = await self.bot.download(doc)
                    s = buf.read().decode("utf-8-sig")
                bid, n, dupes = self.db.load_keys(actor, args[0], s)
            except UnicodeDecodeError:
                raise Problem("Файл должен быть сохранён в UTF-8.") from None
            finally:
                with suppress(TelegramAPIError):
                    await self.bot.delete_message(actor, msg.message_id)
            self.cancel(actor)
            return await self.show(
                msg,
                f"✅ <b>{self.db.prize(args[0])['name']} · партия №{bid}</b>\nДобавлено · {n}\nПропущено дублей · {dupes}",
                [
                    [btn("Загрузить ещё", f"a:add:{args[0]}"), btn("К тарифу", f"a:tier:{args[0]}")],
                    admin_back(),
                ],
            )
        if not s:
            raise Problem("Нужен текстовый ответ.")
        if kind == "find":
            if s.startswith("@"):
                uid = self.db.value(
                    "SELECT uid FROM users WHERE lower(username)=? ORDER BY last_seen DESC LIMIT 1",
                    s[1:].lower(),
                )
            else:
                uid = num(s)
            if not uid or not self.db.user(uid):
                raise Problem("Участник не найден. Проверьте ID или имя.")
            return await self.callback(msg, f"user:{uid}")
        if kind == "adjust":
            uid = args[0]
            amount = num(s)
            if not 0 < abs(amount) <= 1_000_000:
                raise Problem("Введите ненулевое число в пределах ±1 000 000.")
            return await self.confirm(
                msg,
                f"Изменить баланс <code>{uid}</code> на <b>{amount:+}</b>?",
                kind,
                uid,
                amount,
                back=f"a:user:{uid}",
            )
        if kind in ("details", "price"):
            if kind == "details" and len(s) > 500:
                raise Problem("Слишком длинное описание.")
            self.db.update_prize(
                actor, args[0], kind, num(s) if kind == "price" else ("" if s == "-" else s)
            )
            return await self.callback(msg, f"tier:{args[0]}")
        if kind == "channel":
            link = None
            if re.fullmatch(r"@[a-zA-Z0-9_]{4,32}", s):
                cid = s
            elif re.fullmatch(r"-100\d{6,16}\s+https://t\.me/(?:\+|joinchat/)?[a-zA-Z0-9_-]+", s):
                raw, link = s.split()
                cid = num(raw)
            else:
                raise Problem("Нужен @username либо ID и ссылка https://t.me/…")
            chat = await self.check_channel(cid)
            if len(self.db.channels(False)) >= 40 and not self.db.value(
                "SELECT 1 FROM channels WHERE cid=?", chat.id
            ):
                raise Problem("Сначала удалите неиспользуемый канал.")
            self.db.save_channel(actor, chat.id, chat.title, link or f"https://t.me/{chat.username}")
            return await self.callback(msg, "channels")
        if kind == "field":
            field = args[0]
            if len(s) > FIELDS[field][1]:
                raise Problem("Текст превышает лимит.")
            self.db.setting(actor, field, "" if field == "support" and s == "-" else s)
            return await self.callback(msg, "settings")
        if kind == "resetall":
            if s != "ОБНУЛИТЬ ВСЕМ":
                raise Problem("Фраза не совпала. Баллы сохранены.")
            return await self.confirm(msg, "Окончательно обнулить все баллы?", kind, back="a:settings")
        if kind == "mail":
            if len(s) > 3000:
                raise Problem("Текст превышает 3000 символов.")
            n = self.db.value("SELECT count(*) FROM users WHERE started IS NOT NULL AND blocked=0")
            return await self.confirm(
                msg, f"<b>Предпросмотр · до {n} получателей</b>\n\n{e(s)}\n\nОтправить?", kind, s
            )
        raise Problem("Начните заново через /admin.")

    async def execute(self, ev, op, *args):
        actor = ev.from_user.id
        if op in ("ban", "unban", "reset", "adjust"):
            uid = args[0]
            if op in ("ban", "unban") and uid in self.app.admins:
                raise Problem("Администраторов нельзя блокировать.")
            self.db.moderate(actor, uid, op, *args[1:])
            return await self.callback(ev, f"user:{uid}")
        if op == "gift":
            uid, pid = args
            item = self.db.gift(actor, uid, pid)
            await self.app.notify(
                uid,
                f"🎁 Санта подарил вам ключ №{item}. Откройте подарок в «Моих ключах».",
                [[btn("🔐 Мои ключи", "orders:0")]],
            )
            await self.app.low_stock(pid)
            return await self.show(
                ev, f"Подарок №{item} закреплён за <code>{uid}</code>.", [user_back(uid), admin_back()]
            )
        if op == "pause":
            self.db.setting(actor, "paused", args[0])
            return await self.callback(ev, "home")
        if op == "resetall":
            n = self.db.reset_all(actor)
            return await self.show(ev, f"Обнулены баллы у {n} участников.", [admin_back()])
        if op == "remove":
            pid, bid = args
            n = self.db.remove_batch(actor, bid)
            return await self.show(
                ev, f"Удалено свободных ключей · {n}", [[btn("‹ К тарифу", f"a:tier:{pid}")], admin_back()]
            )
        if op == "delete":
            self.db.change_channel(actor, args[0], True)
            return await self.callback(ev, "channels")
        if op == "avatar":
            await self.bot.set_my_profile_photo(
                InputProfilePhotoStatic(photo=FSInputFile(ASSETS / "avatar.jpg"))
            )
            self.db.log(actor, "Обновлена аватарка")
            return await self.show(ev, "Аватарка обновлена.", [admin_back()])
        if op == "mail":
            if self.campaign and not self.campaign.done():
                raise Problem("Рассылка уже выполняется.")
            ids = [
                u[0] for u in self.db.rows("SELECT uid FROM users WHERE started IS NOT NULL AND blocked=0")
            ]
            self.db.log(actor, f"Рассылка · запуск на {len(ids)} участников")
            self.campaign = asyncio.create_task(self.broadcast(actor, ids, args[0]))
            return await self.show(
                ev, "Рассылка запущена.", [[btn("Остановить", "a:stopmail")], admin_back()]
            )
        raise Problem("Операция устарела.")

    async def broadcast(self, actor, ids, body):
        sent = failed = 0
        try:
            for uid in ids:
                if self.db.user(uid)["blocked"]:
                    continue
                try:
                    try:
                        await self.bot.send_message(uid, e(body))
                    except TelegramRetryAfter as ex:
                        await asyncio.sleep(ex.retry_after + 1)
                        await self.bot.send_message(uid, e(body))
                    sent += 1
                except TelegramAPIError:
                    failed += 1
                await asyncio.sleep(0.08)
        except asyncio.CancelledError:
            status = "остановлена"
        else:
            status = "завершена"
        summary = f"Рассылка {status} · доставлено {sent}, ошибок {failed}."
        self.db.log(actor, summary)
        await self.app.notify(actor, summary)

    async def export(self, actor, kind):
        queries = {
            "users": """SELECT uid,started,verified,inviter,credited,points,blocked,last_seen FROM users
                     WHERE started IS NOT NULL ORDER BY uid""",
            "orders": """SELECT id,bid,pid,owner,issued,cost FROM stock WHERE owner IS NOT NULL ORDER BY issued""",
        }
        if kind not in queries:
            raise Problem("Нет такого отчёта.")
        cur = self.db.db.execute(queries[kind])
        f = io.StringIO()
        out = csv.writer(f, delimiter=";")
        out.writerow([c[0] for c in cur.description])
        out.writerows(cur)
        self.db.log(actor, f"Экспорт {kind}")
        await self.bot.send_document(
            actor,
            BufferedInputFile(f.getvalue().encode("utf-8-sig"), filename=f"{kind}.csv"),
            caption="Даты в секундах Unix (UTC).",
            protect_content=True,
        )
