"""Check 1 - needle recall.

12 months of history, 10 planted facts, fast-forward, then probe.
Two different probes, because they exercise different tiers:

  * the dated probe ("what did I do last Tuesday?") must hit the *recent*
    tiers - raw events or the daily summary;
  * the needle probes are months old, so by then the raw events are pruned
    and the answer has to come out of weekly/monthly facts or the archive.
"""
from __future__ import annotations

import sys
import unittest
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sim.seed_year import NEEDLES, build_year, needle_day

_YEAR = None


def year():
    global _YEAR
    if _YEAR is None:
        _YEAR = build_year()
    return _YEAR


class NeedleRecall(unittest.TestCase):
    def test_all_ten_needles_recalled_after_a_year(self):
        a = year()
        missed = []
        for off, text, probe, expect in NEEDLES:
            hits = a.memory.recall(probe, k=5)
            if not any(expect.lower() in h["text"].lower() for h in hits):
                missed.append(probe)
        self.assertEqual(missed, [], f"needles lost after 12 months: {missed}")

    def test_needles_survived_into_a_durable_tier(self):
        """Raw events are pruned; the needle must live in a summary or archive."""
        a = year()
        for off, text, probe, expect in NEEDLES:
            hits = a.memory.recall(probe, k=5)
            tiers = {h["tier"] for h in hits if expect.lower() in h["text"].lower()}
            self.assertTrue(
                tiers & {"daily", "weekly", "monthly", "archive"},
                f"{probe!r} only survives as a raw event (tiers={tiers})")

    def test_needles_are_reachable_through_the_chat_surface(self):
        """Not just the index - the assistant itself must answer the probe."""
        a = year()
        missed = []
        for off, text, probe, expect in NEEDLES:
            if expect.lower() not in a.handle(probe).text.lower():
                missed.append(probe)
        self.assertEqual(missed, [], f"assistant could not answer: {missed}")

    def test_dated_probe_last_tuesday(self):
        a = year()
        today = a.clock.today()
        delta = (today.isoweekday() - 2) % 7
        last_tue = today - timedelta(days=delta or 7)
        r = a.handle("what did I do last Tuesday?")
        self.assertIn(last_tue.isoformat(), r.text)
        self.assertTrue(r.used_memory)

    def test_probe_for_an_empty_day_is_honest(self):
        a = year()
        r = a.handle("what did I do on 2024-05-05?")
        self.assertIn("nothing recorded", r.text.lower())

    def test_the_year_actually_compacted(self):
        s = year().memory.stats()
        self.assertGreaterEqual(s["monthly"], 11)
        self.assertGreaterEqual(s["weekly"], 50)
        self.assertGreater(s["archive"], 100)
        # the whole point of pruning: raw events do not grow with the year
        self.assertLess(s["events"], 400, f"event log never pruned: {s}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
