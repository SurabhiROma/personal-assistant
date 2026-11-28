"""SQLite storage shared by every memory tier.

One file, five tables. Keeping the tiers in one store means a single
transaction can promote a day into a week, and the provenance chain
(event -> daily -> weekly -> monthly -> archive) is queryable.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS prefs (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    confidence  REAL NOT NULL DEFAULT 1.0,
    source      TEXT NOT NULL DEFAULT 'user',
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pref_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    key         TEXT NOT NULL,
    old_value   TEXT,
    new_value   TEXT,
    action      TEXT NOT NULL,          -- set | update | forget
    at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    day         TEXT NOT NULL,          -- YYYY-MM-DD
    at          TEXT NOT NULL,
    kind        TEXT NOT NULL,          -- request | tool | note | decision
    text        TEXT NOT NULL,
    tags        TEXT NOT NULL DEFAULT '[]',
    salience    REAL NOT NULL DEFAULT 0.5
);
CREATE INDEX IF NOT EXISTS idx_events_day ON events(day);

CREATE TABLE IF NOT EXISTS summaries (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    tier        TEXT NOT NULL,          -- daily | weekly | monthly
    period      TEXT NOT NULL,          -- 2025-03-14 | 2025-W11 | 2025-03
    text        TEXT NOT NULL,
    facts       TEXT NOT NULL DEFAULT '[]',   -- survivors: durable one-liners
    source_ids  TEXT NOT NULL DEFAULT '[]',
    created_at  TEXT NOT NULL,
    UNIQUE(tier, period)
);

CREATE TABLE IF NOT EXISTS archive (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    period      TEXT NOT NULL,
    text        TEXT NOT NULL,
    vector      TEXT NOT NULL,          -- json {token: weight}
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          TEXT NOT NULL,
    decision    TEXT NOT NULL,          -- admitted | rejected
    reason      TEXT NOT NULL,
    payload     TEXT NOT NULL
);
"""


class Store:
    def __init__(self, path: str | Path = ":memory:"):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False because a host may not keep one thread per
        # user. Streamlit, for instance, runs every rerun on an arbitrary
        # worker thread, so a Memory held across reruns is created on one
        # thread and used from another. One Memory is only ever driven by one
        # logical user, one call at a time, and Python's sqlite3 serialises
        # at the module level, so sharing the connection this way is safe.
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.commit()

    def q(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        return list(self.db.execute(sql, args))

    def one(self, sql: str, args: tuple = ()) -> sqlite3.Row | None:
        cur = self.db.execute(sql, args)
        return cur.fetchone()

    def run(self, sql: str, args: tuple = ()) -> int:
        cur = self.db.execute(sql, args)
        self.db.commit()
        return cur.lastrowid or 0

    def close(self) -> None:
        self.db.close()

    def __del__(self):
        # The simulator and the test suite create hundreds of short-lived
        # in-memory stores; without this they emit a ResourceWarning each.
        try:
            self.db.close()
        except Exception:
            pass


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)


def loads(s: str) -> Any:
    return json.loads(s)
