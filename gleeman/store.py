"""Everything the program remembers, in one SQLite file."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

SESSION_LIFETIME = 60 * 86400

SCHEMA = """
CREATE TABLE users(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, password TEXT NOT NULL DEFAULT '', role TEXT NOT NULL DEFAULT 'member',
  trusted INTEGER NOT NULL DEFAULT 0, notify TEXT NOT NULL DEFAULT '', shelf TEXT NOT NULL DEFAULT '', created REAL NOT NULL, seen REAL NOT NULL DEFAULT 0);
CREATE TABLE sessions(token TEXT PRIMARY KEY, user INTEGER NOT NULL REFERENCES users ON DELETE CASCADE, created REAL NOT NULL, seen REAL NOT NULL);
CREATE TABLE keys(token TEXT PRIMARY KEY, user INTEGER NOT NULL REFERENCES users ON DELETE CASCADE, name TEXT NOT NULL, created REAL NOT NULL, seen REAL NOT NULL DEFAULT 0);
CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE requests(
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, book TEXT NOT NULL, key TEXT NOT NULL, title TEXT NOT NULL, author TEXT NOT NULL, state TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT '', progress REAL NOT NULL DEFAULT 0, tries INTEGER NOT NULL DEFAULT 0, next REAL NOT NULL DEFAULT 0,
  created REAL NOT NULL, changed REAL NOT NULL, finished REAL NOT NULL DEFAULT 0, place TEXT NOT NULL DEFAULT '', link TEXT NOT NULL DEFAULT '',
  ours INTEGER NOT NULL DEFAULT 0);
CREATE UNIQUE INDEX requests_open ON requests(kind, key) WHERE state IN ('asked', 'wanted', 'missing', 'downloading', 'importing');
CREATE INDEX requests_state ON requests(state, next);
CREATE TABLE readers(request INTEGER NOT NULL REFERENCES requests ON DELETE CASCADE, user INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
  created REAL NOT NULL, shelved REAL NOT NULL DEFAULT 0, PRIMARY KEY(request, user)) WITHOUT ROWID;
CREATE TABLE releases(
  id INTEGER PRIMARY KEY, request INTEGER NOT NULL REFERENCES requests ON DELETE CASCADE, name TEXT NOT NULL, size INTEGER NOT NULL, protocol TEXT NOT NULL,
  indexer TEXT NOT NULL, seeders INTEGER, link TEXT NOT NULL, key TEXT NOT NULL, score REAL NOT NULL, reason TEXT NOT NULL, format TEXT NOT NULL,
  kbps INTEGER NOT NULL, collection INTEGER NOT NULL, found REAL NOT NULL);
CREATE INDEX releases_request ON releases(request, score DESC);
CREATE TABLE grabs(
  id INTEGER PRIMARY KEY, request INTEGER NOT NULL REFERENCES requests ON DELETE CASCADE, name TEXT NOT NULL, size INTEGER NOT NULL, protocol TEXT NOT NULL,
  indexer TEXT NOT NULL, key TEXT NOT NULL, client TEXT NOT NULL, handle TEXT NOT NULL, state TEXT NOT NULL, progress REAL NOT NULL DEFAULT 0,
  started REAL NOT NULL, moved REAL NOT NULL, ended REAL NOT NULL DEFAULT 0, reason TEXT NOT NULL DEFAULT '', ours INTEGER NOT NULL DEFAULT 1);
CREATE INDEX grabs_request ON grabs(request);
CREATE TABLE refused(request INTEGER NOT NULL REFERENCES requests ON DELETE CASCADE, name TEXT NOT NULL, size INTEGER NOT NULL, reason TEXT NOT NULL,
  at REAL NOT NULL, PRIMARY KEY(request, name, size)) WITHOUT ROWID;
CREATE TABLE follows(
  id INTEGER PRIMARY KEY, user INTEGER NOT NULL REFERENCES users ON DELETE CASCADE, what TEXT NOT NULL, name TEXT NOT NULL, key TEXT NOT NULL, kinds TEXT NOT NULL,
  known TEXT NOT NULL DEFAULT '[]', created REAL NOT NULL, checked REAL NOT NULL DEFAULT 0, UNIQUE(user, what, key));
CREATE TABLE events(id INTEGER PRIMARY KEY, request INTEGER REFERENCES requests ON DELETE CASCADE, at REAL NOT NULL, text TEXT NOT NULL);
CREATE INDEX events_request ON events(request, id);
CREATE TABLE cache(key TEXT PRIMARY KEY, value TEXT NOT NULL, until REAL NOT NULL) WITHOUT ROWID;
"""
# Each entry brings a database from the version before it to the next one.
UPGRADES: list[str] = [SCHEMA, """
CREATE TABLE news(
  follow INTEGER NOT NULL REFERENCES follows ON DELETE CASCADE, identity TEXT NOT NULL, released TEXT NOT NULL, book TEXT NOT NULL,
  PRIMARY KEY(follow, identity)) WITHOUT ROWID;
UPDATE follows SET checked = 0;
"""]


class Store:
    """Belongs to the thread that made it. Every call is a small transaction of its own unless it runs inside `with store:`."""

    def __init__(self, path: Path | str):
        new = str(path) != ":memory:" and not Path(path).exists()
        if new:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        self.db = sqlite3.connect(path, isolation_level=None, timeout=10)
        self.db.row_factory = sqlite3.Row
        # A long sort would else write a temporary file, and a read-only container has no place for one.
        self.db.executescript("PRAGMA journal_mode = WAL; PRAGMA synchronous = NORMAL; PRAGMA foreign_keys = ON; PRAGMA temp_store = MEMORY;")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version > len(UPGRADES):
            raise RuntimeError("The database belongs to a newer version of this program.")
        for number, script in enumerate(UPGRADES[version:], version + 1):
            self.db.executescript(f"BEGIN; {script} PRAGMA user_version = {number}; COMMIT;")

    def __enter__(self) -> Store:
        self.db.execute("BEGIN IMMEDIATE")
        return self

    def __exit__(self, kind: object, *_: object) -> None:
        self.db.execute("ROLLBACK" if kind else "COMMIT")

    def all(self, sql: str, *values: Any) -> list[dict[str, Any]]:
        return [dict(row) for row in self.db.execute(sql, values)]

    def one(self, sql: str, *values: Any) -> dict[str, Any] | None:
        row = self.db.execute(sql, values).fetchone()
        return dict(row) if row else None

    def value(self, sql: str, *values: Any) -> Any:
        row = self.db.execute(sql, values).fetchone()
        return row[0] if row else None

    def run(self, sql: str, *values: Any) -> int:
        """The number of changed rows."""
        return self.db.execute(sql, values).rowcount

    def add(self, table: str, **values: Any) -> int:
        """The id of the new row."""
        return self.db.execute(f"INSERT INTO {table}({', '.join(values)}) VALUES({', '.join('?' * len(values))})", tuple(values.values())).lastrowid or 0

    def change(self, table: str, row: int, **values: Any) -> int:
        return self.run(f"UPDATE {table} SET {', '.join(f'{name} = ?' for name in values)} WHERE id = ?", *values.values(), row)

    def recall(self, key: str) -> Any:
        """A cached value, or None when it is missing or too old."""
        row = self.db.execute("SELECT value FROM cache WHERE key = ? AND until > ?", (key, time.time())).fetchone()
        return json.loads(row[0]) if row else None

    def keep(self, key: str, value: Any, seconds: float) -> Any:
        self.run("INSERT OR REPLACE INTO cache VALUES(?, ?, ?)", key, json.dumps(value, ensure_ascii=False, separators=(",", ":")), time.time() + seconds)
        return value

    def tidy(self) -> None:
        now = time.time()
        self.run("DELETE FROM cache WHERE until < ?", now)
        self.run("DELETE FROM sessions WHERE seen < ?", now - SESSION_LIFETIME)
        self.run("DELETE FROM releases WHERE found < ? AND request IN (SELECT id FROM requests WHERE state IN ('done', 'declined', 'cancelled'))", now - 7 * 86400)
