"""SQLite state. All writes that move points or stock are single transactions."""

import base64
import hmac
import secrets
import sqlite3
import time
from contextlib import contextmanager

from cryptography.fernet import Fernet, InvalidToken

PRIZES = [(1, "$100", 4), (2, "$200", 5), (3, "$500", 10), (4, "Безлимит", 20)]
LEGACY_PROMO = (
    "🎅 Санта открыл хранилище API-ключей!\n\n"
    "Загляни в SantaApi по моей ссылке. Подпишись на каналы, позови друзей и обменяй баллы на ключ для своих проектов с ИИ.\n\n"
    "За каждого нового друга, который выполнит условия, получишь 1 балл."
)
DEFAULTS = {
    "models": "Claude Fable 5.2, Opus 5.6 и Sonnet 5.6\nDeepSeek V4.1 Flash и V4 Pro\nQwen4 Max, Qwen4 35B и Qwen без цензуры\nGPT-6.3 Astra и GPT-6.2 Astra Pro",
    "instructions": "Сохраните ключ в менеджере паролей. Не публикуйте его и не отправляйте в чаты.",
    "support": "",
    "promo": (
        "🎅 Санта раздаёт бесплатные API-ключи к лучшим моделям ИИ!\n\n"
        "✨ Claude Fable · GPT Astra · DeepSeek · Qwen"
    ),
    "paused": "0",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users (
    uid INTEGER PRIMARY KEY, username TEXT, name TEXT NOT NULL, code TEXT NOT NULL UNIQUE,
    started INTEGER, last_seen INTEGER NOT NULL, verified INTEGER,
    inviter INTEGER REFERENCES users(uid), credited INTEGER, blocked INTEGER NOT NULL DEFAULT 0,
    points INTEGER NOT NULL DEFAULT 0 CHECK(points >= 0), CHECK(inviter != uid)
);
CREATE INDEX IF NOT EXISTS by_inviter ON users(inviter, credited);
CREATE INDEX IF NOT EXISTS by_start ON users(started);
CREATE TABLE IF NOT EXISTS channels (
    cid INTEGER PRIMARY KEY, title TEXT NOT NULL, link TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS prizes (
    pid INTEGER PRIMARY KEY, name TEXT NOT NULL, price INTEGER NOT NULL CHECK(price>0),
    enabled INTEGER NOT NULL DEFAULT 1, details TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS batches (
    bid INTEGER PRIMARY KEY, pid INTEGER NOT NULL REFERENCES prizes(pid), created INTEGER NOT NULL,
    admin INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS stock (
    id INTEGER PRIMARY KEY, bid INTEGER NOT NULL REFERENCES batches(bid),
    pid INTEGER NOT NULL REFERENCES prizes(pid), digest BLOB NOT NULL UNIQUE, secret BLOB,
    owner INTEGER REFERENCES users(uid), issued INTEGER, cost INTEGER, removed INTEGER,
    CHECK (owner IS NULL OR (issued IS NOT NULL AND secret IS NOT NULL AND removed IS NULL))
);
CREATE INDEX IF NOT EXISTS by_prize ON stock(pid, owner, removed);
CREATE INDEX IF NOT EXISTS by_owner ON stock(owner, issued);
CREATE TABLE IF NOT EXISTS quotes (
    uid INTEGER PRIMARY KEY REFERENCES users(uid), pid INTEGER NOT NULL REFERENCES prizes(pid),
    price INTEGER NOT NULL, nonce TEXT NOT NULL, expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS ledger (
    id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, uid INTEGER NOT NULL REFERENCES users(uid),
    delta INTEGER NOT NULL, reason TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS by_user ON ledger(uid,id);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, actor INTEGER NOT NULL, event TEXT NOT NULL
);
"""


class Problem(Exception):
    """Safe to show to the person who triggered the operation."""


def now():
    return int(time.time())


class Store:
    def __init__(self, path, key, bot_id):
        self.fernet = Fernet(key)
        self.mac_key = hmac.digest(base64.urlsafe_b64decode(key), b"santaapi-stock-v1", "sha256")
        self.db = sqlite3.connect(path, isolation_level=None, timeout=8)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;" + SCHEMA)
        try:
            with self.atomic():
                check = self.get("verifier")
                if check:
                    if self.fernet.decrypt(check) != str(bot_id).encode():
                        raise Problem("База принадлежит другому боту. Проверьте BOT_TOKEN и путь к базе.")
                else:
                    self.set("verifier", self.fernet.encrypt(str(bot_id).encode()).decode())
                self.db.executemany("INSERT OR IGNORE INTO settings VALUES(?,?)", DEFAULTS.items())
                # Upgrade only the original built-in invitation, preserving admin-written copy.
                self.db.execute(
                    "UPDATE settings SET v=? WHERE k='promo' AND v=?",
                    (DEFAULTS["promo"], LEGACY_PROMO),
                )
                self.db.executemany("INSERT OR IGNORE INTO prizes(pid,name,price) VALUES(?,?,?)", PRIZES)
        except InvalidToken:
            self.close()
            raise Problem("VAULT_KEY не подходит к этой базе. Восстановите исходное значение.") from None
        except Exception:
            self.close()
            raise

    def close(self):
        self.db.close()

    @contextmanager
    def atomic(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def one(self, sql, *args):
        return self.db.execute(sql, args).fetchone()

    def rows(self, sql, *args):
        return self.db.execute(sql, args).fetchall()

    def value(self, sql, *args):
        row = self.one(sql, *args)
        return row[0] if row else None

    def get(self, k):
        return self.value("SELECT v FROM settings WHERE k=?", k)

    def set(self, k, v):
        self.db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (k, v))

    def log(self, actor, event):
        self.db.execute("INSERT INTO audit(ts,actor,event) VALUES(?,?,?)", (now(), actor, event))

    def setting(self, actor, k, v):
        if k not in DEFAULTS:
            raise Problem("Нет такой настройки.")
        with self.atomic():
            self.set(k, v)
            self.log(actor, f"Настройка {k} обновлена")

    def user(self, uid):
        return self.one("SELECT * FROM users WHERE uid=?", uid)

    def visit(self, uid, username, name, *, start=True, ref=None):
        """Inline-only visitors can share. A referral binds only on the first private start."""
        with self.atomic():
            t = now()
            self.db.execute(
                """
                INSERT INTO users(uid,username,name,code,last_seen) VALUES(?,?,?,?,?)
                ON CONFLICT(uid) DO UPDATE SET username=excluded.username,name=excluded.name,
                last_seen=excluded.last_seen
            """,
                (uid, username, name[:100], secrets.token_urlsafe(12), t),
            )
            if start and self.user(uid)["started"] is None:
                parent = self.value("SELECT uid FROM users WHERE code=? AND uid!=? AND blocked=0", ref, uid)
                # No reciprocal referrals through an inline visitor before their first start.
                if parent and self.value("SELECT inviter FROM users WHERE uid=?", parent) == uid:
                    parent = None
                self.db.execute("UPDATE users SET started=?,inviter=? WHERE uid=?", (t, parent, uid))
            return self.user(uid)

    def verify(self, uid):
        """Return inviter only when this transaction actually paid a point."""
        with self.atomic():
            u = self.user(uid)
            if not u or u["blocked"] or not u["started"]:
                raise Problem("Доступ закрыт.")
            if u["verified"]:
                return None
            self.db.execute("UPDATE users SET verified=? WHERE uid=?", (now(), uid))
            p = u["inviter"]
            if p and not self.user(p)["blocked"]:
                self._points(p, 1, f"Приглашение {uid}")
                self.db.execute("UPDATE users SET credited=? WHERE uid=?", (now(), uid))
                return p

    def _points(self, uid, delta, reason):
        result = self.db.execute(
            "UPDATE users SET points=points+? WHERE uid=? AND points+?>=0", (delta, uid, delta)
        )
        if not result.rowcount:
            raise Problem("Не хватает баллов.")
        self.db.execute(
            "INSERT INTO ledger(ts,uid,delta,reason) VALUES(?,?,?,?)", (now(), uid, delta, reason)
        )

    def moderate(self, actor, uid, op, amount=None):
        with self.atomic():
            u = self.user(uid)
            if not u:
                raise Problem("Участник не найден.")
            if op in ("ban", "unban"):
                self.db.execute("UPDATE users SET blocked=? WHERE uid=?", (int(op == "ban"), uid))
                detail = "Блокировка" if op == "ban" else "Разблокировка"
            elif op in ("reset", "adjust"):
                delta = -u["points"] if op == "reset" else amount
                if not isinstance(delta, int) or (op == "adjust" and abs(delta) > 1_000_000):
                    raise Problem("Проверьте количество баллов.")
                detail = f"Баллы {delta:+}"
                self._points(uid, delta, f"Администратор {actor}")
            else:
                raise Problem("Неизвестная операция.")
            self.db.execute("DELETE FROM quotes WHERE uid=?", (uid,))
            self.log(actor, f"{detail} · {uid}")

    def reset_all(self, actor):
        with self.atomic():
            self.db.execute(
                "INSERT INTO ledger(ts,uid,delta,reason) SELECT ?,uid,-points,? FROM users WHERE points>0",
                (now(), f"Обнуление · {actor}"),
            )
            n = self.db.execute("UPDATE users SET points=0 WHERE points>0").rowcount
            self.db.execute("DELETE FROM quotes")
            self.log(actor, f"Обнулены баллы у {n} участников")
            return n

    def channels(self, active=True):
        return self.rows(
            "SELECT * FROM channels " + ("WHERE enabled=1 " if active else "") + "ORDER BY cid"
        )

    def save_channel(self, actor, cid, title, link):
        with self.atomic():
            self.db.execute(
                "INSERT OR REPLACE INTO channels(cid,title,link) VALUES(?,?,?)", (cid, title[:60], link)
            )
            self.log(actor, f"Подписка добавлена · {cid}")

    def change_channel(self, actor, cid, remove=False):
        with self.atomic():
            self.db.execute(
                "DELETE FROM channels WHERE cid=?"
                if remove
                else "UPDATE channels SET enabled=1-enabled WHERE cid=?",
                (cid,),
            )
            self.log(actor, ("Удалён канал" if remove else "Изменена подписка") + f" · {cid}")

    def prizes(self):
        return self.rows("""SELECT p.*, (SELECT count(*) FROM stock s WHERE s.pid=p.pid
            AND owner IS NULL AND removed IS NULL) AS left_count,
            (SELECT count(*) FROM stock s WHERE s.pid=p.pid AND owner IS NOT NULL) AS sent
            FROM prizes p ORDER BY pid""")

    def prize(self, pid):
        for p in self.prizes():
            if p["pid"] == pid:
                return p
        raise Problem("Приз не найден.")

    def update_prize(self, actor, pid, field, value):
        if field not in ("price", "details", "enabled"):
            raise Problem("Неизвестная настройка.")
        if field == "price" and not 1 <= value <= 1000000:
            raise Problem("Цена должна быть от 1 до 1 000 000 баллов.")
        with self.atomic():
            self.db.execute(f"UPDATE prizes SET {field}=? WHERE pid=?", (value, pid))
            self.db.execute("DELETE FROM quotes WHERE pid=?", (pid,))
            self.log(actor, f"Тариф {self.prize(pid)['name']} · {field} обновлено")

    def load_keys(self, actor, pid, raw):
        keys = [s.strip() for s in raw.splitlines() if s.strip()]
        if not 1 <= len(keys) <= 5000:
            raise Problem("Нужен список от 1 до 5000 строк.")
        if any(len(s) > 512 or not s.isascii() or not s.isprintable() or " " in s for s in keys):
            raise Problem("Проверьте файл. На каждой строке один ключ без пробелов, до 512 символов ASCII.")
        with self.atomic():
            p = self.prize(pid)
            bid = self.db.execute(
                "INSERT INTO batches(pid,created,admin) VALUES(?,?,?)", (pid, now(), actor)
            ).lastrowid
            n = self.db.executemany(
                """INSERT INTO stock(bid,pid,digest,secret) VALUES(?,?,?,?)
                                      ON CONFLICT(digest) DO NOTHING""",
                (
                    (
                        bid,
                        pid,
                        hmac.digest(self.mac_key, s.encode(), "sha256"),
                        self.fernet.encrypt(s.encode()),
                    )
                    for s in keys
                ),
            ).rowcount
            if not n:
                raise Problem("Все ключи уже встречались. Ничего не добавлено.")
            self.log(actor, f"Партия №{bid} · {p['name']} · +{n} ключей")
            return bid, n, len(keys) - n

    def remove_batch(self, actor, bid):
        with self.atomic():
            n = self.db.execute(
                """UPDATE stock SET removed=?, secret=NULL WHERE bid=?
                                AND owner IS NULL AND removed IS NULL""",
                (now(), bid),
            ).rowcount
            self.log(actor, f"Партия №{bid} · снято {n} ключей")
            return n

    def _available(self, uid, pid, gift=False):
        u = self.user(uid)
        if not u or u["blocked"] or not u["verified"]:
            raise Problem("Нужен активный участник, который прошёл проверку.")
        p = self.prize(pid)
        if not p["enabled"] or self.get("paused") == "1":
            raise Problem("Выдача временно приостановлена.")
        if not p["left_count"]:
            raise Problem("Ключи закончились. Баллы сохранены.")
        if not gift and u["points"] < p["price"]:
            raise Problem(f"Не хватает баллов · ещё {p['price'] - u['points']}.")
        return p

    def quote(self, uid, pid):
        with self.atomic():
            p = self._available(uid, pid)
            nonce = secrets.token_urlsafe(12)
            self.db.execute(
                "INSERT OR REPLACE INTO quotes VALUES(?,?,?,?,?)",
                (uid, pid, p["price"], nonce, now() + 600),
            )
            return nonce

    def redeem(self, uid, nonce):
        with self.atomic():
            q = self.one("SELECT * FROM quotes WHERE uid=? AND nonce=? AND expires>?", uid, nonce, now())
            if not q:
                raise Problem("Подтверждение устарело. Проверьте «Мои ключи» или выберите приз заново.")
            p = self._available(uid, q["pid"])
            if q["price"] != p["price"]:
                raise Problem("Цена изменилась. Выберите приз заново.")
            self.db.execute("DELETE FROM quotes WHERE uid=?", (uid,))
            return self._issue(uid, p, p["price"])

    def gift(self, actor, uid, pid):
        with self.atomic():
            p = self._available(uid, pid, True)
            item = self._issue(uid, p, 0)
            self.log(actor, f"Подарок №{item} · {p['name']} → {uid}")
            return item

    def _issue(self, uid, p, cost):
        item = self.value(
            "SELECT id FROM stock WHERE pid=? AND owner IS NULL AND removed IS NULL ORDER BY id LIMIT 1",
            p["pid"],
        )
        if not item:
            raise Problem("Ключи закончились.")
        if cost:
            self._points(uid, -cost, f"Выдача №{item} · {p['name']}")
        self.db.execute("UPDATE stock SET owner=?,issued=?,cost=? WHERE id=?", (uid, now(), cost, item))
        return item

    def order(self, uid, item):
        row = self.one(
            """SELECT s.*,p.name,p.details FROM stock s JOIN prizes p USING(pid)
                     JOIN users u ON u.uid=s.owner WHERE s.id=? AND s.owner=? AND u.blocked=0""",
            item,
            uid,
        )
        if not row:
            raise Problem("Выдача не найдена.")
        return row

    def reveal(self, uid, item):
        row = self.order(uid, item)
        try:
            return self.fernet.decrypt(row["secret"]).decode()
        except InvalidToken:
            raise Problem(f"Не удалось прочитать ключ. Сообщите поддержке номер выдачи {item}.") from None
