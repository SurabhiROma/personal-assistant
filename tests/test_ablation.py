"""Check 5 - ablation.

The same 10 scripted requests with memory on and off. We assert the
direction and the size of the gap, not an exact number, so the test stays
honest if the script grows.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sim.ablation import SCRIPT, run

_R = None


def result():
    global _R
    if _R is None:
        _R = run(verbose=False)
    return _R


class Ablation(unittest.TestCase):
    def test_memory_off_asks_many_more_questions(self):
        r = result()
        self.assertGreater(r["off"]["questions"], r["on"]["questions"] * 3,
                           f"on={r['on']['questions']} off={r['off']['questions']}")

    def test_memory_on_asks_almost_nothing(self):
        r = result()
        self.assertLessEqual(r["on"]["questions"], 2, r["on"]["questions"])

    def test_memory_on_applies_every_available_default(self):
        r = result()
        self.assertEqual(r["on"]["defaults_hit"], r["on"]["defaults_possible"])

    def test_memory_off_applies_none(self):
        r = result()
        self.assertEqual(r["off"]["defaults_hit"], 0)

    def test_both_arms_ran_the_same_script(self):
        r = result()
        self.assertEqual([l for l, _ in r["on"]["transcript"]], SCRIPT)
        self.assertEqual([l for l, _ in r["off"]["transcript"]], SCRIPT)

    def test_both_arms_still_produced_a_draft_each_time(self):
        """Memory changes how much it has to ask, not whether it works."""
        for arm in ("on", "off"):
            for line, rep in result()[arm]["transcript"]:
                self.assertTrue(rep.drafts, f"[{arm}] no draft for {line!r}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
