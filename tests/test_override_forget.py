"""Check 3 - override and forget.

Memory that changes over time. Changing a preference must take effect on the
very next turn and leave an auditable trail; forgetting one must really
remove it, and the assistant must go back to asking rather than quietly
reusing a stale value.
"""
from __future__ import annotations

import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from memory_assistant.assistant import Assistant
from memory_assistant.clock import Clock
from memory_assistant.memory import Memory
from sim.seed_year import BOOTSTRAP


def taught() -> Assistant:
    clock = Clock(datetime(2025, 6, 2, 9, 0))
    a = Assistant(Memory(clock=clock), clock=clock)
    for line in BOOTSTRAP:
        a.handle(line)
    return a


class OverrideAndForget(unittest.TestCase):
    def test_override_takes_effect_immediately(self):
        a = taught()
        self.assertIn("25 min", a.handle("Set up a catch-up with Rahul").text)
        a.handle("Make my meetings 50 minutes")
        self.assertEqual(a.memory.prefs.get("meeting_length_min"), "50")
        self.assertIn("50 min", a.handle("Set up a catch-up with Rahul").text)

    def test_override_keeps_an_audit_trail(self):
        a = taught()
        a.handle("Make my meetings 50 minutes")
        h = a.memory.prefs.history("meeting_length_min")
        self.assertEqual([x["action"] for x in h], ["set", "update"])
        self.assertEqual(h[-1]["old_value"], "25")
        self.assertEqual(h[-1]["new_value"], "50")

    def test_only_the_latest_value_is_in_the_prompt(self):
        a = taught()
        a.handle("Make my meetings 50 minutes")
        ctx = a.memory.context()
        self.assertIn("meeting_length_min: 50", ctx)
        self.assertNotIn("meeting_length_min: 25", ctx)

    def test_forget_removes_the_value(self):
        a = taught()
        a.handle("Forget my meeting channel")
        self.assertIsNone(a.memory.prefs.get("meeting_channel"))

    def test_after_forgetting_the_assistant_asks_again(self):
        a = taught()
        self.assertEqual(a.handle("Set up a catch-up with Rahul").questions, [])
        a.handle("Forget my meeting channel")
        r = a.handle("Set up a catch-up with Rahul")
        self.assertTrue(any("Video call" in q or "person" in q for q in r.questions), r.questions)
        self.assertNotIn("meeting_channel", {u.split("=")[0] for u in r.used_memory})

    def test_forget_leaves_a_tombstone_not_a_hole(self):
        a = taught()
        a.handle("Forget my meeting channel")
        h = a.memory.prefs.history("meeting_channel")
        self.assertEqual(h[-1]["action"], "forget")
        self.assertEqual(h[-1]["old_value"], "zoom")
        self.assertIsNone(h[-1]["new_value"])

    def test_forgetting_something_unknown_is_not_silent(self):
        a = taught()
        r = a.handle("Forget my favourite biscuit")
        self.assertIn("don't have anything stored", r.text)

    def test_other_preferences_are_untouched(self):
        a = taught()
        before = a.memory.prefs.all()
        a.handle("Forget my meeting channel")
        after = a.memory.prefs.all()
        self.assertEqual(set(before) - set(after), {"meeting_channel"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
