"""Virtual clock.

Everything in the system reads time from here, never from datetime.now().
That is what makes "a year of behaviour" testable in a 2.5-hour sprint:
the simulator advances the clock by days and the scheduled rollup jobs fire
exactly as they would in wall-clock time.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta


class Clock:
    def __init__(self, start: datetime | None = None):
        self._now = start or datetime(2025, 1, 1, 9, 0, 0)

    def now(self) -> datetime:
        return self._now

    def today(self) -> date:
        return self._now.date()

    def iso(self) -> str:
        return self._now.isoformat(timespec="seconds")

    def set(self, when: datetime) -> None:
        self._now = when

    def advance(self, days: int = 0, hours: int = 0, minutes: int = 0) -> datetime:
        self._now = self._now + timedelta(days=days, hours=hours, minutes=minutes)
        return self._now

    # --- calendar helpers used by the rollup scheduler -------------------
    def week_key(self, d: date | None = None) -> str:
        d = d or self.today()
        y, w, _ = d.isocalendar()
        return f"{y}-W{w:02d}"

    def month_key(self, d: date | None = None) -> str:
        d = d or self.today()
        return f"{d.year}-{d.month:02d}"

    def year_key(self, d: date | None = None) -> str:
        d = d or self.today()
        return str(d.year)
