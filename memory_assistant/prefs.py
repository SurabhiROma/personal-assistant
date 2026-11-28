"""Tier 1 - preferences and defaults.

A small key-value store that is ALWAYS rendered into the prompt. Small by
design: if this tier grows without bound it stops being "always in the
prompt". Updates overwrite in place and append to pref_history, so
"what was my default meeting length in March?" is answerable and a forget
is a real deletion with a tombstone in the history, not a hidden flag.
"""
from __future__ import annotations

from .clock import Clock
from .guard import USER, redact, screen
from .store import Store

# Keys the assistant knows how to use when filling in blanks.
KNOWN_KEYS = {
    "meeting_length_min": "default meeting length in minutes",
    "meeting_time": "preferred time of day for meetings",
    "meeting_channel": "where meetings happen (video link, room, phone)",
    "buffer_min": "gap to leave between meetings",
    "work_hours": "working hours",
    "timezone": "timezone",
    "email_signoff": "how emails are signed off",
    "email_tone": "tone for drafted email",
    "note_format": "format for notes",
    "todo_default_due": "default due date for a new to-do",
    "no_meeting_day": "a weekday kept free of meetings",
}

MAX_KEYS = 40  # hard cap: this tier must stay promptable


class Prefs:
    def __init__(self, store: Store, clock: Clock):
        self.s = store
        self.clock = clock

    # --- read ------------------------------------------------------------
    def get(self, key: str, default=None):
        row = self.s.one("SELECT value FROM prefs WHERE key=?", (key,))
        return row["value"] if row else default

    def all(self) -> dict[str, str]:
        return {r["key"]: r["value"] for r in self.s.q("SELECT key, value FROM prefs ORDER BY key")}

    def detail(self) -> list[dict]:
        return [dict(r) for r in self.s.q("SELECT * FROM prefs ORDER BY key")]

    def history(self, key: str | None = None) -> list[dict]:
        if key:
            rows = self.s.q("SELECT * FROM pref_history WHERE key=? ORDER BY id", (key,))
        else:
            rows = self.s.q("SELECT * FROM pref_history ORDER BY id")
        return [dict(r) for r in rows]

    # --- write -----------------------------------------------------------
    def set(self, key: str, value: str, *, channel: str = USER, source: str = "user",
            confidence: float = 1.0) -> tuple[bool, str]:
        v = screen(f"{key} = {value}", channel, durable=True)
        if not v.allowed:
            self._audit("rejected", v.reason, f"{key}={value}")
            return False, v.reason

        existing = self.s.one("SELECT value FROM prefs WHERE key=?", (key,))
        if existing is None and len(self.all()) >= MAX_KEYS:
            return False, f"preference tier is full ({MAX_KEYS} keys); forget something first"

        old = existing["value"] if existing else None
        if old == value:
            return True, "unchanged"

        now = self.clock.iso()
        self.s.run(
            "INSERT INTO prefs(key,value,confidence,source,updated_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, confidence=excluded.confidence,"
            " source=excluded.source, updated_at=excluded.updated_at",
            (key, value, confidence, source, now),
        )
        self.s.run(
            "INSERT INTO pref_history(key,old_value,new_value,action,at) VALUES(?,?,?,?,?)",
            (key, old, value, "update" if old else "set", now),
        )
        self._audit("admitted", "preference write", f"{key}={value}")
        return True, "updated" if old else "set"

    def forget(self, key: str) -> tuple[bool, str]:
        row = self.s.one("SELECT value FROM prefs WHERE key=?", (key,))
        if not row:
            return False, f"no preference named '{key}'"
        self.s.run("DELETE FROM prefs WHERE key=?", (key,))
        self.s.run(
            "INSERT INTO pref_history(key,old_value,new_value,action,at) VALUES(?,?,?,?,?)",
            (key, row["value"], None, "forget", self.clock.iso()),
        )
        return True, f"forgot {key} (was {row['value']})"

    def _audit(self, decision: str, reason: str, payload: str) -> None:
        self.s.run(
            "INSERT INTO audit(at,decision,reason,payload) VALUES(?,?,?,?)",
            (self.clock.iso(), decision, reason, redact(payload)[:400]),
        )

    # --- prompt rendering -------------------------------------------------
    def render(self) -> str:
        rows = self.detail()
        if not rows:
            return "(no stored preferences yet)"
        return "\n".join(f"- {r['key']}: {r['value']}" for r in rows)
