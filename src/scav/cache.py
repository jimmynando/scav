"""SQLite cache of source results, keyed by (source, query, limit), with a time-to-live."""

import json
import sqlite3
import time
from pathlib import Path

DEFAULT_TTL = 7 * 24 * 3600  # 7 days


class Cache:
    def __init__(self, path: Path, ttl: float = DEFAULT_TTL):
        self.path = Path(path)
        self.ttl = ttl
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS results (key TEXT PRIMARY KEY, value TEXT, created REAL)")

    def get(self, source: str, query: str, limit: int) -> list[dict] | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT value, created FROM results WHERE key = ?", (_key(source, query, limit),)
            ).fetchone()
        if row is None or time.time() - row[1] > self.ttl:
            return None
        return json.loads(row[0])

    def set(self, source: str, query: str, limit: int, results: list[dict]) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO results (key, value, created) VALUES (?, ?, ?)",
                (_key(source, query, limit), json.dumps(results), time.time()),
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path)


def _key(source: str, query: str, limit: int) -> str:
    # MediaWiki search ignores case and extra spaces, so the cache does too
    return json.dumps([source, " ".join(query.split()).casefold(), limit])
