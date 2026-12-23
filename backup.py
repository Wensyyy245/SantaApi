"""Snapshot SQLite consistently while the bot is live. Save the encryption key separately."""

import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime

from dotenv import dotenv_values

from santa.ui import ROOT


def backup(path, folder):
    if not path.is_file():
        raise FileNotFoundError("Нет базы данных. Проверьте DATABASE_PATH.")
    folder.mkdir(parents=True, exist_ok=True)
    name = datetime.now(UTC).strftime("santa-%Y%m%d-%H%M%S-%f.sqlite3")
    snapshot = folder / name
    with snapshot.open("xb"):
        pass
    with (
        closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as src,
        closing(sqlite3.connect(snapshot)) as dest,
    ):
        src.backup(dest)
        if dest.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("Резервная копия не прошла проверку.")
    return snapshot


if __name__ == "__main__":
    os.umask(0o077)
    env = {**dotenv_values(ROOT / ".env", interpolate=False), **os.environ}
    path = ROOT / (env.get("DATABASE_PATH") or "data/santa.sqlite3")
    print("Снимок базы сохранён в", backup(path, ROOT / "backups"))
    print("Для восстановления также сохраните исходный VAULT_KEY или файл .key отдельно от снимка.")
