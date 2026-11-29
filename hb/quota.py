"""Rolling prompt-token accounting shared by all processes using the same SQLite file."""
import sqlite3
import time
from contextlib import closing
from pathlib import Path


class HourlyQuota:
    def __init__(self, path, account, limit):
        self.path, self.account, self.limit = path, account, limit
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=5)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT, start REAL, tokens INTEGER
                );
                CREATE INDEX IF NOT EXISTS usage_account_start ON usage(account, start);
            """)

    def reserve(self, tokens):
        """Return (reservation ID, 0) or (None, seconds until capacity can free up)."""
        now = time.time()
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM usage WHERE start <= ?", (now - 3600,))
            total, oldest = db.execute("SELECT COALESCE(SUM(tokens),0), MIN(start) FROM usage WHERE account=?",
                                       (self.account,)).fetchone()
            if total + tokens > self.limit:
                return None, max(0.1, (oldest if oldest is not None else now) + 3600 - now)
            cur = db.execute("INSERT INTO usage(account,start,tokens) VALUES (?,?,?)", (self.account, now, tokens))
            return cur.lastrowid, 0

    def finish(self, reservation, tokens):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            if tokens is None:
                db.execute("DELETE FROM usage WHERE id=? AND account=?", (reservation, self.account))
            else:
                # If a very slow request outlasted its reservation, still record its actual usage.
                db.execute("INSERT OR REPLACE INTO usage(id,account,start,tokens) VALUES (?,?,?,?)",
                           (reservation, self.account, time.time(), tokens))

    def used(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            return db.execute("SELECT COALESCE(SUM(tokens),0) FROM usage WHERE account=? AND start>?",
                              (self.account, time.time() - 3600)).fetchone()[0]
