"""Shared, expiring HERE field cache, separate from the source toll database."""
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path


class HereCache:
    def __init__(self, path: Path):
        self.path = path
        self.ready = False

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=2)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("CREATE TABLE IF NOT EXISTS here_route_cache ("
                         "cache_key TEXT NOT NULL, field TEXT NOT NULL, value TEXT NOT NULL, "
                         "expires_at REAL NOT NULL, PRIMARY KEY (cache_key, field))")
            conn.execute("CREATE INDEX IF NOT EXISTS here_cache_expiry ON here_route_cache(expires_at)")
            conn.commit()
        self.ready = True

    def get(self, key: str) -> dict:
        if not self.ready:
            self.initialize()
        with closing(sqlite3.connect(self.path, timeout=2)) as conn:
            rows = conn.execute("SELECT field, value FROM here_route_cache "
                                "WHERE cache_key = ? AND expires_at > ?", (key, time.time()))
            return {field: json.loads(value) for field, value in rows}

    def put(self, key: str, values: dict, ttl: float):
        if ttl <= 0:
            return
        if not self.ready:
            self.initialize()
        now = time.time()
        with closing(sqlite3.connect(self.path, timeout=2)) as conn:
            conn.executemany("INSERT INTO here_route_cache VALUES (?, ?, ?, ?) "
                             "ON CONFLICT(cache_key, field) DO UPDATE SET "
                             "value=excluded.value, expires_at=excluded.expires_at", [
                                 (key, field, json.dumps(value, allow_nan=False), now + ttl)
                                 for field, value in values.items()])
            conn.execute("DELETE FROM here_route_cache WHERE expires_at <= ?", (now,))
            conn.commit()
