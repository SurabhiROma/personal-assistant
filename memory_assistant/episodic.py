"""Tier 2 - daily: the event log and the end-of-day summary.

The event log is the raw truth: every user request, every tool call, every
decision, timestamped. It is cheap to write and expensive to keep, so it is
pruned (see RAW_RETENTION_DAYS) once the day has been summarised.

The end-of-day summary is where the interesting design choice lives:
**what survives**. We split a day into

  prose   - a few lines of narrative, lossy, for "what was that week like"
  facts   - durable one-liners that must survive every later compaction

A fact survives because of salience, not because of recency. Salience is
scored from the event: commitments, names, numbers, decisions, and anything
the user explicitly flagged score high; small talk scores low.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

from .clock import Clock
from .guard import CONTENT, USER, redact, screen
from .store import Store, dumps, loads

RAW_RETENTION_DAYS = 35      # keep ~5 weeks of raw events, then prune
DAILY_RETENTION_DAYS = 120   # keep daily summaries ~4 months
FACT_THRESHOLD = 0.6         # salience at or above this survives compaction

_NAME = re.compile(r"\b(?:with|for|to|from)\s+([A-Z][a-z]{2,})")
_NUM = re.compile(r"\b\d+\b")
_COMMIT = re.compile(
    r"\b(decided|agreed|committed|signed|booked|confirmed|deadline|launch|offer|"
    r"hired|moved|started|finished|shipped|renewed|cancelled|promoted|"
    r"anniversary|birthday|allergic|prefers?|always|never)\b", re.I)
_FLAG = re.compile(r"\b(remember|note that|don't forget|important|for the record)\b", re.I)


def score_salience(text: str, kind: str) -> float:
    s = 0.3
    if kind == "decision":
        s += 0.3
    if kind == "tool":
        s += 0.1
    if _COMMIT.search(text):
        s += 0.3
    if _FLAG.search(text):
        s += 0.3
    if _NAME.search(text):
        s += 0.15
    if _NUM.search(text):
        s += 0.1
    if len(text) < 20:
        s -= 0.15
    return max(0.0, min(1.0, round(s, 2)))


class Episodic:
    def __init__(self, store: Store, clock: Clock):
        self.s = store
        self.clock = clock

    # --- write -----------------------------------------------------------
    def log(self, text: str, kind: str = "request", *, channel: str = USER,
            tags: list[str] | None = None, salience: float | None = None) -> int | None:
        v = screen(text, channel, durable=False)
        # The audit trail is durable storage like any other, so it gets the
        # redacted text too. Writing the raw string here would quietly undo
        # the refusal it is recording.
        if not v.allowed:
            self.s.run("INSERT INTO audit(at,decision,reason,payload) VALUES(?,?,?,?)",
                       (self.clock.iso(), "rejected", v.reason, redact(text)[:400]))
            return None
        stored = v.redacted or text
        if v.reason != "ok":
            self.s.run("INSERT INTO audit(at,decision,reason,payload) VALUES(?,?,?,?)",
                       (self.clock.iso(), "admitted", v.reason, redact(text)[:400]))
        sal = salience if salience is not None else score_salience(stored, kind)
        if channel == CONTENT:
            sal = min(sal, 0.2)   # pasted material never becomes a durable fact
        return self.s.run(
            "INSERT INTO events(day,at,kind,text,tags,salience) VALUES(?,?,?,?,?,?)",
            (self.clock.today().isoformat(), self.clock.iso(), kind, stored,
             dumps(tags or []), sal),
        )

    # --- read ------------------------------------------------------------
    def events_for(self, day: date) -> list[dict]:
        return [dict(r) for r in self.s.q(
            "SELECT * FROM events WHERE day=? ORDER BY id", (day.isoformat(),))]

    def summary_for(self, day: date) -> dict | None:
        r = self.s.one("SELECT * FROM summaries WHERE tier='daily' AND period=?",
                       (day.isoformat(),))
        return dict(r) if r else None

    # --- the end-of-day job ----------------------------------------------
    def close_day(self, day: date | None = None) -> dict | None:
        day = day or self.clock.today()
        evs = self.events_for(day)
        if not evs:
            return None

        facts = [e["text"] for e in evs if e["salience"] >= FACT_THRESHOLD]
        # Deduplicate while preserving order; a day rarely needs >8 facts.
        seen, keep = set(), []
        for f in facts:
            k = f.lower()[:80]
            if k not in seen:
                seen.add(k)
                keep.append(f)
        keep = keep[:8]

        kinds: dict[str, int] = {}
        for e in evs:
            kinds[e["kind"]] = kinds.get(e["kind"], 0) + 1
        shape = ", ".join(f"{n} {k}" for k, n in sorted(kinds.items()))
        headline = keep[0] if keep else evs[0]["text"]
        prose = (f"{day.isoformat()} ({day.strftime('%a')}): {len(evs)} events ({shape}). "
                 f"Main thread: {headline}")

        self.s.run(
            "INSERT INTO summaries(tier,period,text,facts,source_ids,created_at) "
            "VALUES('daily',?,?,?,?,?) ON CONFLICT(tier,period) DO UPDATE SET "
            "text=excluded.text, facts=excluded.facts, source_ids=excluded.source_ids",
            (day.isoformat(), prose, dumps(keep), dumps([e["id"] for e in evs]),
             self.clock.iso()),
        )
        return {"period": day.isoformat(), "text": prose, "facts": keep}

    # --- forgetting -------------------------------------------------------
    def prune(self) -> dict[str, int]:
        """Drop raw events and stale daily summaries that have been rolled up.

        Forgetting is a feature: without it the "always in prompt" tier and
        the daily tier both degrade into an unsearchable log. We only prune a
        day once a summary exists for it, so nothing is lost silently.
        """
        today = self.clock.today()
        raw_cut = (today - timedelta(days=RAW_RETENTION_DAYS)).isoformat()
        daily_cut = (today - timedelta(days=DAILY_RETENTION_DAYS)).isoformat()

        summarised = {r["period"] for r in self.s.q(
            "SELECT period FROM summaries WHERE tier='daily' AND period < ?", (raw_cut,))}
        n_ev = 0
        for d in summarised:
            n_ev += self.s.db.execute("DELETE FROM events WHERE day=?", (d,)).rowcount
        rolled = {r["period"] for r in self.s.q("SELECT period FROM summaries WHERE tier='weekly'")}
        n_sum = 0
        for r in self.s.q("SELECT period FROM summaries WHERE tier='daily' AND period < ?",
                          (daily_cut,)):
            d = date.fromisoformat(r["period"])
            y, w, _ = d.isocalendar()
            if f"{y}-W{w:02d}" in rolled:
                n_sum += self.s.db.execute(
                    "DELETE FROM summaries WHERE tier='daily' AND period=?", (r["period"],)).rowcount
        self.s.db.commit()
        return {"events_pruned": n_ev, "daily_summaries_pruned": n_sum}
