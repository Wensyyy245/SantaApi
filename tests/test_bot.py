"""Feed actual aiogram updates into the same Dispatcher used for polling."""

import json
import unittest
from unittest.mock import patch

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Message, Update, User
from cryptography.fernet import Fernet

from santa.bot import Santa
from santa.store import Store

ME = {"id": 999, "is_bot": True, "first_name": "SantaApi", "username": "SantaExampleBot"}
PHOTO = {"file_id": "banner-cached", "file_unique_id": "unique", "width": 1200, "height": 675}


def tg_user(uid):
    return {"id": uid, "is_bot": False, "first_name": "Лена <3", "username": f"person{uid}"}


def msg(uid, text=None, photo=False):
    data = {
        "message_id": 50,
        "chat": {"type": "private", "id": uid},
        "from": tg_user(uid),
        "date": 1700000000,
    }
    if text is not None:
        data["text"] = text
    if photo:
        data["photo"] = [PHOTO]
    return data


class FakeSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.joined = True
        self.fail_key = False

    async def close(self):
        pass

    async def stream_content(self, *args, **kwargs):
        yield b"test-file-key1\ntest-file-key2\n"

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        m = method.__api_method__
        if m == "getMe":
            return User.model_validate(ME)
        if m == "getChatMember":
            if self.joined is None:
                raise TelegramBadRequest(method=method, message="Access denied")
            return type(
                "Member",
                (),
                {
                    "status": "administrator"
                    if method.user_id == 999
                    else ("member" if self.joined else "left")
                },
            )()
        if m == "getChat":
            return type(
                "Channel",
                (),
                {"id": -1001234567890, "type": "channel", "username": "sponsors", "title": "Santa & Co"},
            )()
        if m == "getFile":
            return type("File", (), {"file_path": "file.txt"})()
        if m in ("sendPhoto", "sendMessage", "editMessageText", "editMessageCaption"):
            if self.fail_key and m == "sendMessage" and method.protect_content is True:
                raise TelegramBadRequest(method=method, message="Unavailable")
            return Message.model_validate(msg(int(method.chat_id), photo=m == "sendPhoto"))
        return True

    def last(self, name):
        return next(v for v in reversed(self.calls) if v.__api_method__ == name)

    def callback(self, prefix):
        for v in reversed(self.calls):
            markup = getattr(v, "reply_markup", None)
            if markup:
                for row in markup.inline_keyboard:
                    for b in row:
                        if (b.callback_data or "").startswith(prefix):
                            return b.callback_data
        raise AssertionError(f"No {prefix}")


class TestBot(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.session = FakeSession()
        self.bot = Bot("999:fake", session=self.session, default=DefaultBotProperties(parse_mode="HTML"))
        self.db = Store(":memory:", Fernet.generate_key(), 999)
        self.app = Santa(self.bot, self.db, User.model_validate(ME), {10})
        self.dp = self.app.dispatcher()
        self.addCleanup(self.db.close)
        self.addAsyncCleanup(self.session.close)

    async def feed(self, **kwargs):
        u = Update.model_validate({"update_id": 100, **kwargs}, context={"bot": self.bot})
        await self.dp.feed_update(self.bot, u)

    async def text(self, uid, text):
        await self.feed(message=msg(uid, text))

    async def click(self, uid, button, photo=False):
        await self.feed(
            callback_query={
                "id": "abc",
                "from": tg_user(uid),
                "chat_instance": "private",
                "data": button,
                "message": msg(uid, photo=photo),
            }
        )

    async def inline(self, uid, query="", chat_type="private"):
        await self.feed(
            inline_query={
                "from": tg_user(uid),
                "id": "q",
                "query": query,
                "offset": "",
                "chat_type": chat_type,
            }
        )
        return self.session.last("answerInlineQuery")

    async def test_inline_personal_and_credit_after_join(self):
        self.assertEqual((await self.inline(11)).button.start_parameter, "welcome")
        await self.text(11, "/start")
        self.assertEqual(self.db.get("banner"), PHOTO["file_id"])
        a = await self.inline(11)
        b = await self.inline(12)
        self.assertTrue(a.is_personal)
        self.assertEqual(a.cache_time, 0)
        self.assertEqual(a.results[0].photo_file_id, PHOTO["file_id"])
        url = a.results[0].reply_markup.inline_keyboard[0][0].url
        self.assertNotEqual(url, b.results[0].reply_markup.inline_keyboard[0][0].url)
        self.db.save_channel(10, -1001234567890, "Santa & Co", "https://t.me/sponsors")
        self.session.joined = False
        await self.text(12, "/start " + url.partition("?start=")[2])
        self.assertIsNone(self.db.user(12)["verified"])
        self.assertEqual(self.db.user(11)["points"], 0)
        self.session.joined = None
        await self.click(12, "check", True)
        self.assertIn("не подтвердил", self.session.last("editMessageCaption").caption)
        self.session.joined = True
        await self.click(12, "check", True)
        await self.click(12, "invite", True)
        self.assertEqual(self.db.user(11)["points"], 1)
        self.db.moderate(10, 11, "ban")
        self.assertFalse((await self.inline(11)).results)

    async def test_repeat_and_replay_through_keyboard(self):
        await self.text(12, "/start")
        self.db.moderate(10, 12, "adjust", 8)
        self.db.load_keys(10, 1, "TEST-1\nTEST-2")
        for index in (1, 2):
            await self.click(12, "prizes", True)
            await self.click(12, "prize:1", True)
            confirm = self.session.callback("claim:")
            await self.click(12, confirm, True)
            await self.click(12, confirm, True)
            self.assertTrue(self.session.last("answerCallbackQuery").show_alert)
            self.assertEqual(self.db.user(12)["points"], 8 - 4 * index)
            await self.click(12, "orders:0", True)
            await self.click(12, f"key:{index}", True)
            reply = self.session.last("sendMessage")
            self.assertTrue(reply.protect_content)
            self.assertIn(f"TEST-{index}", reply.text)
        await self.click(13, "key:1", True)
        self.assertIn("не найдена", self.session.last("answerCallbackQuery").text)

    async def test_subscription_rechecked_at_confirmation(self):
        self.db.save_channel(10, -1001234567890, "Test", "https://t.me/sponsors")
        await self.text(14, "/start")
        self.db.moderate(10, 14, "adjust", 4)
        self.db.load_keys(10, 1, "demo")
        await self.click(14, "prize:1", True)
        nonce = self.session.callback("claim:")
        self.session.joined = False
        await self.click(14, nonce, True)
        self.assertEqual(self.db.user(14)["points"], 4)
        self.assertEqual(self.db.prize(1)["left_count"], 1)

    async def test_failed_delivery_saved_once(self):
        await self.text(14, "/start")
        self.db.moderate(10, 14, "adjust", 8)
        self.db.load_keys(10, 1, "first-demo\nsecond-demo")
        await self.click(14, "prize:1", True)
        confirm = self.session.callback("claim:")
        self.session.fail_key = True
        with self.assertLogs("santa.bot", level="ERROR") as logged:
            await self.click(14, confirm, True)
        self.assertNotIn("first-demo", str(logged.output))
        self.session.fail_key = False
        await self.click(14, confirm, True)
        await self.click(14, "key:1", True)
        self.assertIn("first-demo", self.session.last("sendMessage").text)
        self.assertEqual(self.db.user(14)["points"], 4)
        self.assertEqual(self.db.prize(1)["left_count"], 1)

    async def test_admin_acl_and_text_file_import(self):
        await self.text(11, "/admin")
        self.assertIn("только для администраторов", self.session.last("sendMessage").text)
        await self.click(11, "a:add:4")
        self.assertFalse(self.app.panel.waiting(11))
        await self.text(10, "/admin")
        await self.click(10, "a:add:4")
        await self.text(10, "demo\ndemo\nsecond")
        self.assertEqual(self.db.prize(4)["left_count"], 2)
        await self.click(10, "a:add:1")
        doc = msg(10)
        doc["document"] = {
            "file_name": "keys.txt",
            "file_size": 35,
            "file_id": "x",
            "file_unique_id": "xyz",
        }
        await self.feed(message=doc)
        self.assertEqual(self.db.prize(1)["left_count"], 2)
        self.assertEqual(self.session.last("deleteMessage").message_id, 50)
        await self.click(10, "a:adjust:11")
        await self.text(10, "+20")
        confirm = self.session.callback("a:yes:")
        await self.click(10, confirm)
        await self.click(10, confirm)
        self.assertEqual(self.db.user(11)["points"], 20)
        await self.click(10, "a:newchannel")
        await self.text(10, "@sponsors")
        self.assertEqual(len(self.db.channels()), 1)

    async def test_screens_and_admin_operations(self):
        await self.text(11, "/start")
        await self.text(10, "/start")
        await self.text(10, "/admin")
        with patch("santa.bot.logger.error") as err:
            for action in [
                "home",
                "stats",
                "top",
                "users:all:0",
                "user:11",
                "ledger:11:0",
                "refs:11:0",
                "stock",
                "tier:2",
                "batches:2:0",
                "channels",
                "orders:0",
                "orders:0:11",
                "log:0",
                "settings",
                "inline",
                "export",
                "gift:11",
                "csv:orders",
                "csv:users",
                "field:models",
                "field:instructions",
            ]:
                await self.click(10, "a:" + action)
            for op in ("ban", "unban"):
                await self.click(10, f"a:{op}:11")
                await self.click(10, self.session.callback("a:yes:"))
                self.assertEqual(bool(self.db.user(11)["blocked"]), op == "ban")
            self.db.load_keys(10, 1, "test-private-key")
            await self.click(10, "a:gift:11:1")
            confirm = self.session.callback("a:yes:")
            await self.click(10, confirm)
            self.assertEqual(self.db.prize(1)["sent"], 1)
            await self.click(10, "a:csv:orders")
            self.assertNotIn(b"test-private-key", self.session.last("sendDocument").document.data)
            for action in ["home", "rules", "invite", "prizes", "prize:1", "orders:0", "key:1"]:
                await self.click(11, action, True)
            err.assert_not_called()
        for call in self.session.calls:
            if getattr(call, "reply_markup", None):
                for row in call.reply_markup.inline_keyboard:
                    self.assertTrue(row)
                    for b in row:
                        self.assertLessEqual(len((b.callback_data or "").encode()), 64)
            if getattr(call, "caption", None):
                self.assertLessEqual(len(call.caption), 1024)

    async def test_inline_fallback_and_switch(self):
        await self.text(11, "/invite")
        message = self.session.last("sendPhoto")
        self.assertIn("https://t.me/share/url?", message.reply_markup.inline_keyboard[1][0].url)
        self.app.me = User.model_validate({**ME, "supports_inline_queries": True})
        await self.click(11, "invite", True)
        edit = self.session.last("editMessageCaption")
        self.assertIsNotNone(edit.reply_markup.inline_keyboard[1][0].switch_inline_query_chosen_chat)
        self.assertIn("@SantaExampleBot", edit.caption)

    async def test_native_picker_on_both_screens_and_card_in_chosen_chat(self):
        self.app.me = User.model_validate({**ME, "supports_inline_queries": True})
        await self.text(11, "/start")
        home = self.session.last("sendPhoto")
        await self.click(11, "invite", True)
        invite = self.session.last("editMessageCaption")
        for screen in (home, invite):
            wire = json.loads(self.session.prepare_value(screen.reply_markup, self.bot, {}))
            choices = [
                b for row in wire["inline_keyboard"] for b in row if "Отправить карточку" in b["text"]
            ]
            self.assertEqual(len(choices), 1)
            button = choices[0]
            self.assertEqual(set(button) - {"text", "style"}, {"switch_inline_query_chosen_chat"})
            chooser = button["switch_inline_query_chosen_chat"]
            query = chooser["query"]
            self.assertTrue(query.strip())
            for kind in ("user", "group", "channel", "bot"):
                self.assertTrue(chooser[f"allow_{kind}_chats"])
            for chat in ("private", "group", "supergroup", "channel", "sender"):
                response = await self.inline(11, query, chat)
                self.assertTrue(response.is_personal)
                self.assertEqual(response.cache_time, 0)
                self.assertEqual(len(response.results), 1)
                card = response.results[0]
                self.assertEqual(card.photo_file_id, PHOTO["file_id"])
                self.assertIn("Санта раздаёт бесплатные API-ключи", card.caption)
                self.assertIn("лучшим моделям ИИ", card.caption)
                for model in ("Claude Fable", "GPT Astra", "DeepSeek", "Qwen"):
                    self.assertIn(model, card.caption)
                visible = " ".join((card.title, card.description, card.caption))
                self.assertNotRegex(
                    visible.lower(), "балл|подпис|друз|приглас|позови|обмен|ссылк|нажми|отправ"
                )
                link = card.reply_markup.inline_keyboard[0][0].url
                self.assertEqual(link, self.app.link(self.db.user(11)))
        # A manually typed username and a picker search yield the same personal result.
        manual = (await self.inline(11)).results[0]
        self.assertEqual(manual.caption, card.caption)
        self.assertEqual(manual.reply_markup, card.reply_markup)
        other = (await self.inline(12, query)).results[0]
        self.assertNotEqual(other.reply_markup, card.reply_markup)

    async def test_admin_changes_preview_and_caption_without_injecting_markup(self):
        await self.text(10, "/start")
        await self.click(10, "a:field:promo")
        await self.text(10, "Ключи <SantaApi>\n\nDeepSeek & Qwen")
        card = (await self.inline(11, "🎁")).results[0]
        self.assertEqual(card.title, "Ключи <SantaApi>")
        self.assertEqual(card.description, "DeepSeek & Qwen")
        self.assertEqual(card.caption, "<b>Ключи &lt;SantaApi&gt;</b>\n\nDeepSeek &amp; Qwen")
        self.assertEqual(card.reply_markup.inline_keyboard[0][0].url, self.app.link(self.db.user(11)))

    async def test_group_messages_and_callbacks_are_not_authorized(self):
        group = msg(10, "/admin")
        group["chat"] = {"type": "group", "id": -111}
        await self.feed(message=group)
        self.assertFalse(self.session.calls)
        await self.feed(
            callback_query={
                "id": "abc",
                "from": tg_user(10),
                "chat_instance": "group",
                "data": "a:add:2",
                "message": group,
            }
        )
        self.assertFalse(self.app.panel.waiting(10))
        self.assertEqual([m.__api_method__ for m in self.session.calls], ["answerCallbackQuery"])

    async def test_broadcast_preview_and_bulk_reset(self):
        await self.text(10, "/admin")
        await self.text(11, "/start")
        await self.text(12, "/start")
        self.db.moderate(10, 12, "ban")
        self.db.moderate(10, 11, "adjust", 12)
        await self.click(10, "a:mail")
        await self.text(10, "Всем <привет>!")
        self.assertIsNone(self.app.panel.campaign)
        self.assertIn("Предпросмотр", self.session.last("sendMessage").text)
        await self.click(10, self.session.callback("a:yes:"))
        await self.app.panel.campaign
        recipients = [
            m.chat_id
            for m in self.session.calls
            if m.__api_method__ == "sendMessage" and m.text == "Всем &lt;привет&gt;!"
        ]
        self.assertEqual(sorted(recipients), [10, 11])
        await self.click(10, "a:resetall")
        await self.text(10, "ОБНУЛИТЬ ВСЕМ")
        self.assertEqual(self.db.user(11)["points"], 12)
        await self.click(10, self.session.callback("a:yes:"))
        self.assertEqual(self.db.user(11)["points"], 0)

    async def test_edit_prices_channels_and_instructions(self):
        await self.text(10, "/admin")
        await self.click(10, "a:price:2")
        await self.text(10, "7")
        self.assertEqual(self.db.prize(2)["price"], 7)
        await self.click(10, "a:field:instructions")
        await self.text(10, "Инструкция <1>")
        self.assertEqual(self.db.get("instructions"), "Инструкция <1>")
        await self.click(10, "a:newchannel")
        await self.text(10, "-1001234567890 https://t.me/+EXAMPLE")
        self.assertEqual(len(self.db.channels()), 1)
        await self.click(10, "a:switch:-1001234567890")
        self.assertFalse(self.db.channels())
        self.assertEqual(len(self.db.channels(False)), 1)
        await self.click(10, "a:delete:-1001234567890")
        await self.click(10, self.session.callback("a:yes:"))
        self.assertFalse(self.db.channels(False))
