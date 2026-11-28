"""Tier mechanics: what survives a summarisation, and what is forgotten.

These are the invariants the four checks above depend on, tested directly
rather than through the assistant.
"""
from __future__ import annotations

import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from memory_assistant.clock import Clock
from memory_assistant.episodic import FACT_THRESHOLD, score_salience
from memory_assistant.memory import Memory
from memory_assistant.prefs import MAX_KEYS


def fresh(when=datetime(2025, 1, 6, 9, 0)) -> Memory:
    return Memory(clock=Clock(when))


class Salience(unittest.TestCase):
    def test_commitments_score_high(self):
        self.assertGreaterEqual(
            score_salience("Remember: the Northwind contract renews on 14 August", "decision"),
            FACT_THRESHOLD)

    def test_small_talk_scores_low(self):
        self.assertLess(score_salience("ok thanks", "request"), FACT_THRESHOLD)


class DailySummary(unittest.TestCase):
    def test_high_salience_survives_as_a_fact_low_does_not(self):
        m = fresh()
        m.log("ok thanks", "request")
        m.log("Remember: I'm allergic to shellfish", "decision", salience=0.95)
        s = m.episodic.close_day()
        self.assertTrue(any("shellfish" in f for f in s["facts"]))
        self.assertFalse(any("ok thanks" in f for f in s["facts"]))

    def test_prose_is_lossy_but_facts_are_verbatim(self):
        m = fresh()
        needle = "Remember: the Lisbon offsite is confirmed for October"
        m.log(needle, "decision", salience=0.95)
        s = m.episodic.close_day()
        self.assertIn(needle, s["facts"])


class Compaction(unittest.TestCase):
    def _week(self) -> Memory:
        m = fresh(datetime(2025, 1, 6, 9, 0))      # Monday
        for i in range(7):
            m.log(f"Remember: fact number {i} about project alpha", "decision", salience=0.95)
            m.log("ok", "request")
            m.end_of_day()
            m.clock.advance(days=1)
        return m

    def test_weekly_rollup_fires_on_sunday(self):
        m = self._week()
        self.assertIsNotNone(
            m.store.one("SELECT 1 FROM summaries WHERE tier='weekly' AND period='2025-W02'"))

    def test_every_fact_survives_the_weekly_rollup(self):
        m = self._week()
        wk = m.store.one("SELECT facts FROM summaries WHERE tier='weekly'")
        for i in range(7):
            self.assertIn(f"fact number {i}", wk["facts"])

    def test_overflow_is_pushed_to_the_archive_not_dropped(self):
        m = fresh(datetime(2025, 1, 6, 9, 0))
        for i in range(7):
            for j in range(5):                      # 35 facts, weekly cap is 12
                m.log(f"Remember: distinct item {i}-{j} happened", "decision", salience=0.95)
            m.end_of_day()
            m.clock.advance(days=1)
        wk = m.store.one("SELECT facts FROM summaries WHERE tier='weekly'")
        self.assertNotIn("item 6-4", wk["facts"])
        self.assertTrue(m.archive.search("distinct item 6-4"))

    def test_monthly_rollup_and_archive_absorb(self):
        m = fresh(datetime(2025, 3, 1, 9, 0))
        for _ in range(31):
            m.log("Remember: the Helix pilot was reviewed", "decision", salience=0.95)
            m.end_of_day()
            m.clock.advance(days=1)
        self.assertIsNotNone(
            m.store.one("SELECT 1 FROM summaries WHERE tier='monthly' AND period='2025-03'"))
        self.assertTrue(m.archive.search("Helix pilot"))


class Forgetting(unittest.TestCase):
    def test_raw_events_are_pruned_but_only_after_summarising(self):
        m = fresh(datetime(2025, 1, 6, 9, 0))
        m.log("Remember: day one happened", "decision", salience=0.95)
        for _ in range(60):
            m.log("routine ping", "request")
            m.end_of_day()
            m.clock.advance(days=1)
        remaining = m.store.q("SELECT DISTINCT day FROM events ORDER BY day")
        self.assertNotIn("2025-01-06", [r["day"] for r in remaining])
        # ...and the fact from that day is still reachable
        self.assertTrue(m.recall("day one happened"))

    def test_preference_tier_is_capped_so_it_stays_promptable(self):
        m = fresh()
        for i in range(MAX_KEYS):
            m.remember(f"k{i}", str(i))
        ok, msg = m.remember("one_too_many", "x")
        self.assertFalse(ok)
        self.assertIn("full", msg)


class ContextAssembly(unittest.TestCase):
    def test_preferences_are_always_present(self):
        m = fresh()
        m.remember("meeting_length_min", "25")
        self.assertIn("meeting_length_min: 25", m.context())

    def test_recall_labels_the_tier_it_came_from(self):
        m = fresh()
        m.log("Remember: the Lisbon offsite is in October", "decision", salience=0.95)
        m.end_of_day()
        hits = m.recall("Lisbon offsite")
        self.assertTrue(hits)
        self.assertIn(hits[0]["tier"], {"event", "daily"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
