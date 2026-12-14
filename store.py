"""Tiny SQLite store for Analytics & History (explored sessions, comparisons, simulation runs)."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path


class Store:
    def __init__(self, path: str):
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._mem = sqlite3.connect(":memory:", check_same_thread=False) if path == ":memory:" else None
        with self._conn() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS history(
                id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, kind TEXT NOT NULL,
                source TEXT NOT NULL, title TEXT NOT NULL, session_key INTEGER, payload TEXT NOT NULL)""")

    def _conn(self):
        return self._mem or sqlite3.connect(self.path)

    def add(self, kind: str, source: str, title: str, payload: dict, session_key: int | None = None) -> int:
        with self._conn() as c:
            cur = c.execute("INSERT INTO history(ts,kind,source,title,session_key,payload) VALUES(?,?,?,?,?,?)",
                            (time.time(), kind, source, title, session_key, json.dumps(payload)))
            return cur.lastrowid

    def list(self, kind: str | None = None, limit: int = 200) -> list[dict]:
        q, args = "SELECT id,ts,kind,source,title,session_key FROM history", []
        if kind:
            q += " WHERE kind=?"; args.append(kind)
        q += " ORDER BY id DESC LIMIT ?"; args.append(limit)
        with self._conn() as c:
            rows = c.execute(q, args).fetchall()
        return [dict(zip(("id", "ts", "kind", "source", "title", "session_key"), r)) for r in rows]

    def get(self, hid: int) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT id,ts,kind,source,title,session_key,payload FROM history WHERE id=?", (hid,)).fetchone()
        if not r:
            return None
        d = dict(zip(("id", "ts", "kind", "source", "title", "session_key", "payload"), r))
        d["payload"] = json.loads(d["payload"])
        return d

    def clear(self) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM history")
