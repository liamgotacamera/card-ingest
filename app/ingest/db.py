"""A small SQLite log of every file copied off a card.

It is how the page knows a shot is "already copied" when a card goes back in,
even after the files were renamed or filed into the archive.
"""
import sqlite3
import threading
from datetime import datetime

from . import config

_lock = threading.Lock()


def _connect():
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH, timeout=30)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS copied (
            key        TEXT PRIMARY KEY,
            dest       TEXT NOT NULL,
            sha256     TEXT NOT NULL,
            size       INTEGER NOT NULL,
            copied_at  TEXT NOT NULL
        )""")
    return conn


def copied_keys(keys) -> set:
    keys = list(keys)
    found = set()
    with _lock:
        conn = _connect()
        try:
            for i in range(0, len(keys), 500):
                chunk = keys[i:i + 500]
                marks = ",".join("?" * len(chunk))
                found.update(r[0] for r in conn.execute(f"SELECT key FROM copied WHERE key IN ({marks})", chunk))
        finally:
            conn.close()
    return found


def record(key: str, dest: str, sha256: str, size: int) -> None:
    with _lock:
        conn = _connect()
        try:
            with conn:
                conn.execute(
                    "INSERT OR REPLACE INTO copied (key, dest, sha256, size, copied_at) VALUES (?, ?, ?, ?, ?)",
                    (key, dest, sha256, size, datetime.now().isoformat(timespec="seconds")),
                )
        finally:
            conn.close()
