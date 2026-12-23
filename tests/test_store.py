import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet

from santa.__main__ import open_store
from santa.store import DEFAULTS, LEGACY_PROMO, Problem, Store


def member(db, uid, amount=0):
    db.visit(uid, None, "Test")
    db.verify(uid)
    if amount:
        db.moderate(1, uid, "adjust", amount)


class TestStock(unittest.TestCase):
    def setUp(self):
        self.key = Fernet.generate_key()
        self.db = Store(":memory:", self.key, 551)
        self.addCleanup(self.db.close)
        member(self.db, 22, 100)
        member(self.db, 23, 10)

    def pay(self, pid=1):
        return self.db.redeem(22, self.db.quote(22, pid))

    def test_promo_upgrade_preserves_admin_edits_and_balances(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "existing.sqlite3"
            db = Store(path, self.key, 551)
            member(db, 27, 14)
            db.set("promo", LEGACY_PROMO)
            db.close()
            db = Store(path, self.key, 551)
            self.assertEqual(db.get("promo"), DEFAULTS["promo"])
            self.assertEqual(db.user(27)["points"], 14)
            db.setting(1, "promo", "Моя праздничная карточка")
            db.close()
            db = Store(path, self.key, 551)
            self.addCleanup(db.close)
            self.assertEqual(db.get("promo"), "Моя праздничная карточка")

    def test_repeat_every_prize_in_order(self):
        for pid, cost in enumerate((4, 5, 10, 20), 1):
            values = [f"demo-{pid}-{j}" for j in range(2)]
            self.db.load_keys(1, pid, "\n".join(values))
            a, b = self.pay(pid), self.pay(pid)
            self.assertNotEqual(a, b)
            self.assertEqual(self.db.reveal(22, a), values[0])
            self.assertEqual(self.db.reveal(22, b), values[1])
            self.assertEqual(self.db.order(22, b)["cost"], cost)
            with self.assertRaises(Problem):
                self.pay(pid)
        self.assertEqual(self.db.user(22)["points"], 22)

    def test_duplicate_upload_cross_tier_even_after_issue(self):
        _, count, dupes = self.db.load_keys(1, 1, " demo1 \n\ndemo2\ndemo1")
        self.assertEqual((count, dupes), (2, 1))
        self.pay()
        with self.assertRaises(Problem):
            self.db.load_keys(1, 2, "demo1\ndemo2")
        self.assertEqual(self.db.prize(2)["left_count"], 0)

    def test_confirm_replay_expiry_and_owner(self):
        self.db.load_keys(1, 1, "first\nsecond")
        old = self.db.quote(22, 1)
        nonce = self.db.quote(22, 1)
        for uid, n in [(22, old), (23, nonce)]:
            with self.assertRaises(Problem):
                self.db.redeem(uid, n)
        item = self.db.redeem(22, nonce)
        with self.assertRaises(Problem):
            self.db.redeem(22, nonce)
        with self.assertRaises(Problem):
            self.db.reveal(23, item)
        nonce = self.db.quote(22, 1)
        with patch("santa.store.now", return_value=9_000_000_000), self.assertRaises(Problem):
            self.db.redeem(22, nonce)
        self.assertEqual(self.db.user(22)["points"], 96)
        self.assertEqual(self.db.prize(1)["left_count"], 1)

    def test_gift_removal_and_no_stock(self):
        bid, *_ = self.db.load_keys(1, 4, "gift\nother")
        gift = self.db.gift(1, 23, 4)
        self.assertEqual(self.db.user(23)["points"], 10)
        self.assertEqual(self.db.remove_batch(1, bid), 1)
        self.assertEqual(self.db.reveal(23, gift), "gift")
        with self.assertRaises(Problem):
            self.db.gift(1, 23, 4)
        self.assertEqual(self.db.prize(4)["sent"], 1)

    def test_price_ban_and_pause(self):
        self.db.load_keys(1, 1, "unique")
        q = self.db.quote(22, 1)
        self.db.update_prize(1, 1, "price", 500)
        with self.assertRaises(Problem):
            self.db.redeem(22, q)
        with self.assertRaises(Problem):
            self.pay()
        self.db.update_prize(1, 1, "price", 5)
        self.db.setting(1, "paused", "1")
        with self.assertRaises(Problem):
            self.pay()
        self.db.setting(1, "paused", "0")
        self.db.moderate(1, 22, "ban")
        with self.assertRaises(Problem):
            self.pay()
        self.db.moderate(1, 22, "unban")
        self.pay()
        self.assertEqual(self.db.user(22)["points"], 95)

    def test_bad_rows_abort_whole_import(self):
        with self.assertRaises(Problem):
            self.db.load_keys(1, 2, "valid\nnot a key")
        self.assertFalse(self.db.prize(2)["left_count"])

    def test_rollback_on_write_error(self):
        self.db.load_keys(1, 1, "demo")
        self.db.db.execute(
            "CREATE TRIGGER broken BEFORE UPDATE OF owner ON stock BEGIN SELECT RAISE(ABORT,'failed'); END"
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.pay()
        self.assertEqual(self.db.user(22)["points"], 100)
        self.assertEqual(self.db.prize(1)["left_count"], 1)

    def test_referral_no_double_or_self_credit(self):
        db = self.db
        ref = db.user(22)["code"]
        db.visit(24, None, "New", ref=ref)
        db.visit(24, None, "New", ref=db.user(23)["code"])
        self.assertEqual(db.user(22)["points"], 100)
        self.assertEqual(db.verify(24), 22)
        self.assertIsNone(db.verify(24))
        self.assertEqual(db.user(22)["points"], 101)
        u = db.visit(29, None, "Inline", start=False)
        db.visit(29, None, "Inline", ref=u["code"])
        self.assertIsNone(db.verify(29))
        self.assertEqual(db.user(29)["points"], 0)
        db.visit(23, None, "Old", ref=ref)
        self.assertIsNone(db.user(23)["inviter"])
        db.moderate(1, 22, "ban")
        self.assertIsNone(db.visit(30, None, "Test", ref=ref)["inviter"])

    def test_resets_preserve_orders(self):
        self.db.load_keys(1, 1, "demo")
        order = self.pay()
        self.db.moderate(1, 23, "reset")
        self.assertEqual(self.db.user(23)["points"], 0)
        self.assertEqual(self.db.reset_all(1), 1)
        self.assertEqual(self.db.user(22)["points"], 0)
        self.assertEqual(self.db.reveal(22, order), "demo")
        self.assertEqual(self.db.value("SELECT sum(delta) FROM ledger"), 0)

    def test_restart_wrong_vault_and_plaintext_absent(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "s.db"
            db = open_store(path, None, 551)
            member(db, 88)
            key = "fake-example-not-real-sensitive"
            db.load_keys(1, 1, key)
            item = db.gift(1, 88, 1)
            db.close()
            self.assertNotIn(key.encode(), path.read_bytes())
            with self.assertRaises(Problem):
                open_store(path, Fernet.generate_key(), 551)
            with self.assertRaises(Problem):
                open_store(path, None, 552)
            db = open_store(path, None, 551)
            self.assertEqual(db.reveal(88, item), key)
            db.close()

    def test_race_for_last_key(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "db"
            db = Store(path, self.key, 551)
            db.load_keys(1, 1, "last")
            for uid in (34, 35):
                member(db, uid, 4)
            gate = threading.Barrier(2)

            def attempt(uid):
                other = Store(path, self.key, 551)
                try:
                    q = other.quote(uid, 1)
                    gate.wait(5)
                    return other.redeem(uid, q)
                except Problem:
                    return None
                finally:
                    other.close()

            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(attempt, (34, 35)))
            self.assertEqual(results.count(None), 1)
            self.assertEqual(db.value("SELECT sum(points) FROM users"), 4)
            self.assertEqual(db.prize(1)["sent"], 1)
            db.close()

    def test_hot_backup_restores_stock_history(self):
        from backup import backup

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "s.db"
            db = Store(path, self.key, 551)
            try:
                member(db, 24, 8)
                db.load_keys(1, 1, "issued\nnext")
                order = db.redeem(24, db.quote(24, 1))
                snapshot = backup(path, Path(folder) / "snapshots")
                dest = Store(snapshot, self.key, 551)
                try:
                    self.assertEqual(dest.reveal(24, order), "issued")
                    self.assertEqual(dest.prize(1)["left_count"], 1)
                    self.assertEqual(dest.user(24)["points"], 4)
                finally:
                    dest.close()
            finally:
                db.close()
