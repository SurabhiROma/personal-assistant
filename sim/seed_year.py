"""Twelve months of history in a few seconds.

This is the answer to "how do you test a year of behaviour in a 2.5-hour
sprint": nothing in the system reads the wall clock, so a year is just 365
iterations of (talk to the assistant, run the nightly job, advance the clock).

Ten NEEDLES are planted on known days, spread across the year, each phrased
the way a real user would phrase it. They are what the recall test probes
for. Everything else is routine traffic whose only job is to bury them.
"""
from __future__ import annotations

import random
from datetime import date, datetime, timedelta

from memory_assistant.assistant import Assistant
from memory_assistant.clock import Clock
from memory_assistant.memory import Memory

START = datetime(2025, 1, 1, 9, 0)
DAYS = 365

# The preferences the user teaches the assistant in week one.
BOOTSTRAP = [
    "My default meeting length is 25 minutes.",
    "I prefer meetings in the morning.",
    "Always use zoom.",
    "Keep my emails brief.",
    "Sign off my emails with 'Cheers, Sam'.",
    "Leave 10 minutes of gap between meetings.",
    "No meetings on Friday.",
    "Rahul's email is rahul@contoso.com",
    "Priya's email is priya@contoso.com",
    "Dev's email is dev@contoso.com",
    "New to-dos default to end of week.",
    "Notes in bullets.",
]

# (day offset from START, what the user said, how we later probe for it,
#  the substring a correct answer must contain).
NEEDLES: list[tuple[int, str, str, str]] = [
    (17,  "Remember: I'm allergic to shellfish, never book seafood places.",
     "am I allergic to anything?", "shellfish"),
    (46,  "Remember: the Northwind contract renews on 14 August.",
     "when does the Northwind contract renew?", "14 August"),
    (78,  "Remember: Priya's daughter is called Anika.",
     "what is Priya's daughter called?", "Anika"),
    (103, "Remember: our office wifi password hint is stored in the safe, not with me.",
     "where is the office wifi hint kept?", "safe"),
    (141, "Remember: I agreed to mentor Dev for two hours every second Thursday.",
     "what did I agree to mentor Dev on?", "two hours"),
    (177, "Remember: the Lisbon offsite is confirmed for the first week of October.",
     "when is the Lisbon offsite?", "October"),
    (203, "Remember: Rahul moved to the platform team.",
     "which team is Rahul on now?", "platform team"),
    (248, "Remember: my passport expires in March 2027.",
     "when does my passport expire?", "March 2027"),
    (291, "Remember: we decided to drop the Helix integration after the pilot.",
     "what did we decide about the Helix integration?", "drop"),
    (330, "Remember: Maya is my new skip-level manager.",
     "who is my skip-level manager?", "Maya"),
]

ROUTINE = [
    "Set up a catch-up with Rahul",
    "Set up a review with Priya",
    "Add file the expenses to my to-do",
    "Add prepare the board pack to my to-do",
    "Note that the build was green again",
    "Draft an email to Rahul about the sprint demo",
    "Remind me to call the landlord",
    "Note that the dashboard numbers looked off",
    "Schedule a 1:1 with Dev",
    "Draft an email to Priya about the hiring loop",
]


def build_year(db: str = ":memory:", days: int = DAYS, seed: int = 7,
               verbose: bool = False) -> Assistant:
    rng = random.Random(seed)
    clock = Clock(START)
    asst = Assistant(Memory(db, clock=clock), clock=clock)
    needles = {off: text for off, text, _, _ in NEEDLES}

    for i in range(days):
        if i < len(BOOTSTRAP):
            asst.handle(BOOTSTRAP[i])
        if i in needles:
            asst.handle(needles[i])
        if clock.today().isoweekday() <= 5:
            for msg in rng.sample(ROUTINE, rng.randint(1, 3)):
                asst.handle(msg)
                clock.advance(minutes=rng.randint(10, 90))
        asst.memory.end_of_day()
        clock.set(datetime.combine(clock.today() + timedelta(days=1),
                                   datetime.min.time()).replace(hour=9))
        if verbose and i % 30 == 0:
            print(f"  day {i:>3}  {clock.today()}  {asst.memory.stats()}")

    return asst


def needle_day(offset: int) -> date:
    return (START + timedelta(days=offset)).date()


if __name__ == "__main__":
    a = build_year(verbose=True)
    print("\nfinal:", a.memory.stats())
    for off, text, probe, expect in NEEDLES:
        hits = a.memory.recall(probe, k=5)
        found = next((h for h in hits if expect.lower() in h["text"].lower()), None)
        mark = "OK  " if found else "MISS"
        where = f"[{found['tier']} {found['period']}] {found['text'][:62]}" if found else "-"
        print(f"{mark} {probe:<46} {where}")
