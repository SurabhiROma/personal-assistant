"""Tiers 3 and 4 - the scheduled rollup job.

One job, run every simulated midnight:

    daily  -> weekly    on Sunday night
    weekly -> monthly   on the last day of the month
    monthly-> archive   on the last day of the month (also embeds)

Compaction rule, applied identically at every level:

    prose is rewritten and SHRINKS            (lossy, that's the point)
    facts are CARRIED FORWARD verbatim        (lossless, capped)

The cap is what keeps a year's worth of facts promptable. When facts exceed
the cap they are not dropped - they are pushed down to the archive tier,
where RAG can still find them. Nothing high-salience ever disappears; it
only gets further away.
"""
from __future__ import annotations

from datetime import date, timedelta

from .archive import Archive
from .clock import Clock
from .store import Store, dumps, loads

WEEKLY_FACT_CAP = 12
MONTHLY_FACT_CAP = 20


def _week_key(d: date) -> str:
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def _month_key(d: date) -> str:
    return f"{d.year}-{d.month:02d}"


def _is_month_end(d: date) -> bool:
    return (d + timedelta(days=1)).month != d.month


class Rollups:
    def __init__(self, store: Store, clock: Clock, archive: Archive):
        self.s = store
        self.clock = clock
        self.archive = archive

    # --- the scheduler ----------------------------------------------------
    def run_nightly(self, day: date | None = None) -> list[str]:
        """Call once per simulated day, after close_day()."""
        day = day or self.clock.today()
        done: list[str] = []
        if day.isoweekday() == 7:                     # Sunday
            if self.roll_week(day):
                done.append(f"weekly:{_week_key(day)}")
        if _is_month_end(day):
            # Close the partial week so the month does not lose its tail.
            if self.roll_week(day):
                done.append(f"weekly:{_week_key(day)}")
            if self.roll_month(day):
                done.append(f"monthly:{_month_key(day)}")
                self.archive.absorb_month(_month_key(day))
                done.append(f"archive:{_month_key(day)}")
        return done

    # --- daily -> weekly ---------------------------------------------------
    def roll_week(self, day: date) -> dict | None:
        key = _week_key(day)
        monday = day - timedelta(days=day.isoweekday() - 1)
        days = [(monday + timedelta(days=i)).isoformat() for i in range(7)]
        rows = self.s.q(
            f"SELECT * FROM summaries WHERE tier='daily' AND period IN ({','.join('?' * 7)}) "
            "ORDER BY period", tuple(days))
        if not rows:
            return None

        facts: list[str] = []
        for r in rows:
            facts.extend(loads(r["facts"]))
        kept, overflow = self._cap(facts, WEEKLY_FACT_CAP)
        for f in overflow:
            self.archive.add(key, f)

        prose = (f"Week {key} ({monday.isoformat()}..{(monday + timedelta(days=6)).isoformat()}): "
                 f"{len(rows)} active days, {len(facts)} notable items. "
                 + ("Highlights: " + "; ".join(kept[:4]) if kept else "Routine week."))
        self.s.run(
            "INSERT INTO summaries(tier,period,text,facts,source_ids,created_at) "
            "VALUES('weekly',?,?,?,?,?) ON CONFLICT(tier,period) DO UPDATE SET "
            "text=excluded.text, facts=excluded.facts",
            (key, prose, dumps(kept), dumps([r["period"] for r in rows]), self.clock.iso()),
        )
        return {"period": key, "text": prose, "facts": kept}

    # --- weekly -> monthly -------------------------------------------------
    def roll_month(self, day: date) -> dict | None:
        key = _month_key(day)
        rows = [r for r in self.s.q("SELECT * FROM summaries WHERE tier='weekly' ORDER BY period")
                if self._week_in_month(r["period"], day)]
        if not rows:
            return None

        facts: list[str] = []
        for r in rows:
            facts.extend(loads(r["facts"]))
        kept, overflow = self._cap(facts, MONTHLY_FACT_CAP)
        for f in overflow:
            self.archive.add(key, f)

        prose = (f"Month {key}: {len(rows)} weeks rolled up, {len(facts)} notable items. "
                 + ("Themes: " + "; ".join(kept[:5]) if kept else "Quiet month."))
        self.s.run(
            "INSERT INTO summaries(tier,period,text,facts,source_ids,created_at) "
            "VALUES('monthly',?,?,?,?,?) ON CONFLICT(tier,period) DO UPDATE SET "
            "text=excluded.text, facts=excluded.facts",
            (key, prose, dumps(kept), dumps([r["period"] for r in rows]), self.clock.iso()),
        )
        return {"period": key, "text": prose, "facts": kept}

    @staticmethod
    def _week_in_month(week_key: str, day: date) -> bool:
        y, w = int(week_key[:4]), int(week_key[6:])
        monday = date.fromisocalendar(y, w, 1)
        # A week belongs to the month holding its Thursday (ISO convention).
        return (monday + timedelta(days=3)).month == day.month and \
               (monday + timedelta(days=3)).year == day.year

    @staticmethod
    def _cap(facts: list[str], cap: int) -> tuple[list[str], list[str]]:
        seen, uniq = set(), []
        for f in facts:
            k = f.lower()[:80]
            if k not in seen:
                seen.add(k)
                uniq.append(f)
        return uniq[:cap], uniq[cap:]
