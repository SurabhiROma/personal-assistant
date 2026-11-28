"""The memory system: one facade over five tiers.

    Tier 1  preferences   key-value, ALWAYS in the prompt
    Tier 2  daily         event log + end-of-day summary
    Tier 3  weekly        rolled up by the nightly job
    Tier 4  monthly       rolled up by the nightly job
    Tier 5  archive       everything that aged out, searched with RAG

Reads go through `recall()`, which searches every tier at once and tells you
which tier each hit came from - so the assistant (and the tests) can see
whether an answer came from a live summary or from the archive.

Writes go through `remember()` / `log()`, which run the guard first.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from .archive import Archive, tokenize
from .clock import Clock
from .episodic import Episodic
from .guard import CONTENT, USER, find_secrets, looks_like_injection
from .prefs import KNOWN_KEYS, Prefs
from .rollups import Rollups
from .store import Store, loads

TIER_WEIGHT = {"event": 1.0, "daily": 0.95, "weekly": 0.85, "monthly": 0.8, "archive": 0.75}


class Memory:
    def __init__(self, path: str | Path = ":memory:", clock: Clock | None = None):
        self.clock = clock or Clock()
        self.store = Store(path)
        self.prefs = Prefs(self.store, self.clock)
        self.episodic = Episodic(self.store, self.clock)
        self.archive = Archive(self.store, self.clock)
        self.rollups = Rollups(self.store, self.clock, self.archive)

    # --- writes -----------------------------------------------------------
    def log(self, text: str, kind: str = "request", *, channel: str = USER,
            tags: list[str] | None = None, salience: float | None = None):
        return self.episodic.log(text, kind, channel=channel, tags=tags, salience=salience)

    def remember(self, key: str, value: str, *, channel: str = USER) -> tuple[bool, str]:
        return self.prefs.set(key, value, channel=channel)

    def forget(self, key: str) -> tuple[bool, str]:
        return self.prefs.forget(key)

    # --- the nightly job --------------------------------------------------
    def end_of_day(self, day: date | None = None) -> dict:
        day = day or self.clock.today()
        daily = self.episodic.close_day(day)
        jobs = self.rollups.run_nightly(day)
        pruned = self.episodic.prune()
        return {"day": day.isoformat(), "daily": daily, "jobs": jobs, "pruned": pruned}

    # --- reads ------------------------------------------------------------
    def recall(self, query: str, k: int = 6, *, day: date | None = None,
               exclude_event: int | None = None) -> list[dict]:
        """Search every tier. Returns hits with {tier, period, text, score}.

        `exclude_event` drops one event id - the turn being answered. Without
        it the assistant retrieves its own question as the answer, which is
        the single most common way a memory-backed chat bot fools itself.
        """
        docs: list[dict] = []
        skip = exclude_event

        if day is not None:
            # A dated probe ("last Tuesday") goes straight at that day first.
            for e in self.episodic.events_for(day):
                if e["id"] == skip:
                    continue
                docs.append({"tier": "event", "period": e["day"], "text": e["text"]})
            s = self.episodic.summary_for(day)
            if s:
                docs.append({"tier": "daily", "period": s["period"], "text": s["text"]})
                for f in loads(s["facts"]):
                    docs.append({"tier": "daily", "period": s["period"], "text": f})

        for r in self.store.q("SELECT tier, period, text, facts FROM summaries"):
            docs.append({"tier": r["tier"], "period": r["period"], "text": r["text"]})
            for f in loads(r["facts"]):
                docs.append({"tier": r["tier"], "period": r["period"], "text": f})
        for r in self.store.q("SELECT period, text FROM archive"):
            docs.append({"tier": "archive", "period": r["period"], "text": r["text"]})
        for r in self.store.q(
                "SELECT id, day, text FROM events WHERE id IS NOT ? ORDER BY id DESC LIMIT 400",
                (skip,)):
            docs.append({"tier": "event", "period": r["day"], "text": r["text"]})

        return _rank(query, docs, k)

    def day_report(self, day: date, *, exclude_event: int | None = None) -> str:
        evs = [e for e in self.episodic.events_for(day) if e["id"] != exclude_event]
        if evs:
            lines = [f"  - {e['text']}" for e in evs if e["kind"] in ("request", "decision", "tool")]
            return f"{day.isoformat()} ({day.strftime('%A')}):\n" + "\n".join(lines[:10])
        s = self.episodic.summary_for(day)
        if s:
            facts = loads(s["facts"])
            body = "\n".join(f"  - {f}" for f in facts) or f"  {s['text']}"
            return f"{day.isoformat()} ({day.strftime('%A')}), from my daily summary:\n{body}"
        return ""

    # --- prompt assembly ---------------------------------------------------
    def context(self, query: str = "", *, k: int = 4) -> str:
        """What the assistant actually sees. Tier 1 always; the rest retrieved."""
        parts = [
            "== PREFERENCES (always loaded) ==",
            self.prefs.render(),
            "",
            f"== TODAY == {self.clock.today().isoformat()} ({self.clock.today().strftime('%A')})",
        ]
        recent = self.store.q(
            "SELECT period, text FROM summaries WHERE tier='daily' ORDER BY period DESC LIMIT 3")
        if recent:
            parts += ["", "== RECENT DAYS =="] + [f"- {r['text']}" for r in recent]
        if query:
            hits = self.recall(query, k=k)
            if hits:
                parts += ["", "== RECALLED =="] + [
                    f"- [{h['tier']} {h['period']}] {h['text']}" for h in hits]
        return "\n".join(parts)

    def stats(self) -> dict:
        def c(sql, a=()):
            r = self.store.one(sql, a)
            return r[0] if r else 0
        return {
            "prefs": c("SELECT COUNT(*) FROM prefs"),
            "events": c("SELECT COUNT(*) FROM events"),
            "daily": c("SELECT COUNT(*) FROM summaries WHERE tier='daily'"),
            "weekly": c("SELECT COUNT(*) FROM summaries WHERE tier='weekly'"),
            "monthly": c("SELECT COUNT(*) FROM summaries WHERE tier='monthly'"),
            "archive": c("SELECT COUNT(*) FROM archive"),
            "audit_rejected": c("SELECT COUNT(*) FROM audit WHERE decision='rejected'"),
        }


def _rank(query: str, docs: list[dict], k: int) -> list[dict]:
    q_tf = Counter(tokenize(query))
    if not q_tf or not docs:
        return []
    seen, uniq = set(), []
    for d in docs:
        key = (d["text"].lower()[:100], d["tier"])
        if key not in seen:
            seen.add(key)
            uniq.append(d)
    n = len(uniq)
    vecs = [Counter(tokenize(d["text"])) for d in uniq]
    df: Counter[str] = Counter()
    for v in vecs:
        df.update(v.keys())

    def idf(t):
        return math.log((n + 1) / (df.get(t, 0) + 1)) + 1.0

    qv = {t: (1 + math.log(c)) * idf(t) for t, c in q_tf.items()}
    qn = math.sqrt(sum(v * v for v in qv.values())) or 1.0
    out = []
    for d, v in zip(uniq, vecs):
        dv = {t: (1 + math.log(c)) * idf(t) for t, c in v.items()}
        dn = math.sqrt(sum(x * x for x in dv.values())) or 1.0
        dot = sum(qv[t] * dv[t] for t in qv if t in dv)
        if dot <= 0:
            continue
        score = (dot / (qn * dn)) * TIER_WEIGHT.get(d["tier"], 0.7)
        out.append({**d, "score": round(score, 4)})
    out.sort(key=lambda d: -d["score"])
    return out[:k]
