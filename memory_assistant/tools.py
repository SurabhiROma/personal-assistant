"""Four fake tools. They only ever create drafts, in memory.

No network, no accounts, no files outside the sqlite store. Each returns a
dict the assistant renders back to the user, and each one's call is written
to the event log - tool results are what make a day worth summarising.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import date, datetime


@dataclass
class Draft:
    kind: str
    data: dict
    created_at: str

    def line(self) -> str:
        d = self.data
        if self.kind == "calendar":
            return (f"[calendar draft] {d['title']} - {d['date']} {d['time']} "
                    f"({d['duration_min']} min, {d['channel']}) with {', '.join(d['attendees']) or 'no one yet'}")
        if self.kind == "todo":
            return f"[todo draft] {d['title']} - due {d['due']} (priority {d['priority']})"
        if self.kind == "note":
            return f"[note draft] {d['title']}: {d['body'][:80]}"
        if self.kind == "email":
            return (f"[email draft] to {', '.join(d['to'])} - \"{d['subject']}\"\n"
                    f"      {d['body'][:120]}")
        return f"[{self.kind}] {d}"


class Tools:
    """Holds every draft created this session. Nothing is ever 'sent'."""

    def __init__(self):
        self.drafts: list[Draft] = []

    def _add(self, kind: str, data: dict, now: datetime) -> Draft:
        d = Draft(kind, data, now.isoformat(timespec="seconds"))
        self.drafts.append(d)
        return d

    # --- the four tools ---------------------------------------------------
    def calendar_draft(self, *, title: str, on: date, time: str, duration_min: int,
                       attendees: list[str], channel: str, now: datetime) -> Draft:
        return self._add("calendar", {
            "title": title, "date": on.isoformat(), "time": time,
            "duration_min": duration_min, "attendees": attendees, "channel": channel,
        }, now)

    def todo_add(self, *, title: str, due: str, priority: str, now: datetime) -> Draft:
        return self._add("todo", {"title": title, "due": due, "priority": priority}, now)

    def note_write(self, *, title: str, body: str, now: datetime) -> Draft:
        return self._add("note", {"title": title, "body": body}, now)

    def email_draft(self, *, to: list[str], subject: str, body: str, now: datetime) -> Draft:
        return self._add("email", {"to": to, "subject": subject, "body": body}, now)

    def last(self, kind: str | None = None) -> Draft | None:
        for d in reversed(self.drafts):
            if kind is None or d.kind == kind:
                return d
        return None
