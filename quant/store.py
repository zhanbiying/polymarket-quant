"""One writer per key, atomic replacement of each snapshot."""

import json
import os
import sqlite3
import threading
from contextlib import closing
from pathlib import Path


class Store:
    def __init__(self, path=None):
        self.dsn = os.getenv("DATABASE_URL") if path is None else None
        self.path = Path(path or "data/quant.sqlite")
        if not self.dsn:
            self.path.parent.mkdir(exist_ok=True, parents=True)
        self.lock = threading.Lock()
        self.execute(
            "CREATE TABLE IF NOT EXISTS snapshots (name TEXT PRIMARY KEY, payload TEXT NOT NULL)"
        )

    def execute(self, sql, args=(), *, many=False):
        with self.lock:
            if self.dsn:
                import psycopg

                conn = psycopg.connect(self.dsn, connect_timeout=6)
                sql = sql.replace("?", "%s")
            else:
                conn = sqlite3.connect(self.path, timeout=8)
            with closing(conn):
                cursor = conn.execute(sql, args)
                result = (
                    (cursor.fetchall() if many else cursor.fetchone()) if cursor.description else None
                )
                conn.commit()
                return result

    def dashboard(self):
        rows = self.execute(
            "SELECT name, payload FROM snapshots WHERE name <> 'rapid' AND substr(name, 1, 9) <> ?",
            ("training:",),
            many=True,
        )
        return {name: json.loads(value) for name, value in rows}

    def get(self, key, default=None):
        record = self.execute("SELECT payload FROM snapshots WHERE name=?", (key,))
        return json.loads(record[0]) if record else default

    def put(self, key, value):
        self.execute(
            "INSERT INTO snapshots(name,payload) VALUES(?,?) ON CONFLICT(name) DO UPDATE "
            "SET payload=excluded.payload",
            (key, json.dumps(value, allow_nan=False, ensure_ascii=False)),
        )
