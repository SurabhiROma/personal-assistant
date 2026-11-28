"""Check 2 - default applied.

"Set up a catch-up with Rahul" with no details. The assistant must produce a
complete draft from stored defaults and ask nothing.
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
    clock = Clock(datetime(2025, 6, 2, 9, 0))   # a Monday
    a = Assistant(Memory(clock=clock), clock=clock)
    for line in BOOTSTRAP:
        a.handle(line)
    return a


class Defaults(unittest.TestCase):
    def test_bootstrap_actually_stored(self):
        p = taught().memory.prefs.all()
        self.assertEqual(p["meeting_length_min"], "25")
        self.assertEqual(p["meeting_time"], "morning")
        self.assertEqual(p["meeting_channel"], "zoom")
        self.assertEqual(p["contact_rahul"], "rahul@contoso.com")
        self.assertEqual(p["no_meeting_day"], "friday")

    def test_catch_up_with_rahul_asks_nothing(self):
        r = taught().handle("Set up a catch-up with Rahul")
        self.assertEqual(r.questions, [], f"should not have asked: {r.questions}")

    def test_catch_up_uses_every_stored_default(self):
        r = taught().handle("Set up a catch-up with Rahul")
        used = {u.split("=")[0] for u in r.used_memory}
        self.assertTrue({"meeting_length_min", "meeting_time", "meeting_channel",
                         "contact_rahul"} <= used, used)
        self.assertIn("25 min", r.text)
        self.assertIn("10:00", r.text)
        self.assertIn("zoom", r.text)
        self.assertIn("rahul@contoso.com", r.text)

    def test_no_meeting_day_is_respected(self):
        clock = Clock(datetime(2025, 6, 5, 9, 0))   # Thursday -> next day is Friday
        a = Assistant(Memory(clock=clock), clock=clock)
        for line in BOOTSTRAP:
            a.handle(line)
        d = a.tools  # noqa
        r = a.handle("Set up a catch-up with Rahul")
        booked = a.tools.last("calendar").data["date"]
        self.assertNotEqual(datetime.fromisoformat(booked).strftime("%A"), "Friday")

    def test_unknown_contact_is_the_only_question(self):
        r = taught().handle("Set up a catch-up with Fenella")
        self.assertEqual(len(r.questions), 1)
        self.assertIn("Fenella", r.questions[0])

    def test_email_defaults_applied(self):
        r = taught().handle("Draft an email to Priya about the hiring loop")
        self.assertEqual(r.questions, [])
        self.assertIn("priya@contoso.com", r.text)
        self.assertIn("Cheers, Sam", a_body(r))


def a_body(reply) -> str:
    return reply.text


if __name__ == "__main__":
    unittest.main(verbosity=2)
