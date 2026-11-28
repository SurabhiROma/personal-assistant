"""Ablation: the same 10 scripted requests, memory ON vs memory OFF.

The metric that matters is not "did it answer" - both arms answer. It is

    clarifying questions asked   (lower is better, with memory)
    defaults correctly applied   (higher is better, with memory)

Memory OFF is a real ablation, not a different code path: the assistant is
identical, but `Assistant.pref()` returns None for every lookup, so every
slot it would have filled from tier 1 becomes a question instead.
"""
from __future__ import annotations

from datetime import datetime

from memory_assistant.assistant import Assistant
from memory_assistant.clock import Clock
from memory_assistant.memory import Memory

from .seed_year import BOOTSTRAP

SCRIPT = [
    "Set up a catch-up with Rahul",
    "Set up a review with Priya",
    "Draft an email to Rahul about the sprint demo",
    "Add file the expenses to my to-do",
    "Schedule a sync with Dev",
    "Draft an email to Priya about the offsite",
    "Note that the migration is on hold",
    "Set up a retro with Rahul and Priya",
    "Remind me to renew the domain",
    "Book a planning session with Dev",
]

# What a correct answer looks like when memory is on.
EXPECTED_DEFAULTS = {
    "meeting_length_min": "25",
    "meeting_time": "morning",
    "meeting_channel": "zoom",
    "email_tone": "brief",
    "email_signoff": "Cheers, Sam",
    "contact_rahul": "rahul@contoso.com",
    "contact_priya": "priya@contoso.com",
    "contact_dev": "dev@contoso.com",
    "todo_default_due": "end of week",
    "no_meeting_day": "friday",
}


def _arm(memory_on: bool) -> dict:
    clock = Clock(datetime(2025, 6, 2, 9, 0))
    asst = Assistant(Memory(clock=clock), memory_enabled=True, clock=clock)
    for line in BOOTSTRAP:          # both arms are TAUGHT the same things
        asst.handle(line)
    asst.memory_enabled = memory_on  # ...only one arm can still read them

    questions = 0
    defaults_hit = 0
    defaults_possible = 0
    transcript = []
    for line in SCRIPT:
        r = asst.handle(line)
        questions += len(r.questions)
        applicable = _applicable(line)
        defaults_possible += len(applicable)
        used = {u.split("=")[0] for u in r.used_memory}
        defaults_hit += len(applicable & used)
        transcript.append((line, r))
    return {
        "memory": "on" if memory_on else "off",
        "questions": questions,
        "defaults_hit": defaults_hit,
        "defaults_possible": defaults_possible,
        "transcript": transcript,
    }


def _applicable(line: str) -> set[str]:
    low = line.lower()
    keys: set[str] = set()
    if any(w in low for w in ("set up", "schedule", "book", "retro", "sync", "session")):
        keys |= {"meeting_length_min", "meeting_time", "meeting_channel", "no_meeting_day"}
    if "email" in low:
        keys |= {"email_tone", "email_signoff"}
    if "to-do" in low or "todo" in low or "remind me" in low:
        keys.add("todo_default_due")
    for name in ("rahul", "priya", "dev"):
        if name in low:
            keys.add(f"contact_{name}")
    return keys & set(EXPECTED_DEFAULTS)


def run(verbose: bool = True) -> dict:
    on, off = _arm(True), _arm(False)
    if verbose:
        print("=" * 72)
        print("ABLATION - 10 scripted requests, identical in both arms")
        print("=" * 72)
        for arm in (on, off):
            print(f"\n--- memory {arm['memory'].upper()} ---")
            for line, r in arm["transcript"]:
                print(f"  you> {line}")
                for out in r.text.splitlines():
                    print(f"       {out}")
        print("\n" + "-" * 72)
        print(f"{'':<24}{'memory ON':>12}{'memory OFF':>12}")
        print(f"{'clarifying questions':<24}{on['questions']:>12}{off['questions']:>12}")
        print(f"{'defaults applied':<24}"
              f"{str(on['defaults_hit']) + '/' + str(on['defaults_possible']):>12}"
              f"{str(off['defaults_hit']) + '/' + str(off['defaults_possible']):>12}")
        print("-" * 72)
    return {"on": on, "off": off}


if __name__ == "__main__":
    run()
