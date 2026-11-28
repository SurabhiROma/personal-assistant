"""Interactive chat.

    python -m memory_assistant.cli                 # cold start, empty memory
    python -m memory_assistant.cli --seed          # start on day 365
    python -m memory_assistant.cli --seed 60       # start on day 60
    python -m memory_assistant.cli --no-memory     # ablation arm
    python -m memory_assistant.cli --db mem.sqlite # persist to disk


Slash commands exist so you can inspect and drive the memory system by hand:

    /mem                 what the assistant currently sees as its prompt
    /prefs               tier 1
    /stats               row counts per tier
    /recall <query>      search every tier, with the tier each hit came from
    /history [key]       every change to a preference, including forgets
    /audit               what was refused or quarantined, and why
    /paste <text>        feed text in on the untrusted channel
    /day                 advance the clock one day (runs the nightly job)
    /days <n>            advance n days
    /quit
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

if __package__ in (None, ""):                      # allow `python cli.py`
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from memory_assistant.assistant import Assistant
from memory_assistant.clock import Clock
from memory_assistant.memory import Memory


def advance(asst: Assistant, n: int) -> None:
    for _ in range(n):
        asst.memory.end_of_day()
        asst.memory.clock.advance(days=1)
    print(f"-> now {asst.memory.clock.today().isoformat()} "
          f"({asst.memory.clock.today().strftime('%A')})")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=":memory:")
    ap.add_argument("--no-memory", action="store_true", help="ablation: run with memory off")
    ap.add_argument("--seed", type=int, nargs="?", const=365, metavar="DAYS",
                    help="start from a simulated history of DAYS days (default 365)")
    args = ap.parse_args(argv)

    if args.seed:
        from sim.seed_year import build_year
        print(f"Simulating {args.seed} days of history...")
        asst = build_year(args.db, days=args.seed)
        mem = asst.memory
        asst.memory_enabled = not args.no_memory
        print(f"  tiers now: {mem.stats()}")
    else:
        mem = Memory(args.db, clock=Clock())
        asst = Assistant(mem, memory_enabled=not args.no_memory)
    print(f"Assistant ready. Today is {mem.clock.today()} "
          f"({'memory ON' if asst.memory_enabled else 'memory OFF'}). /? for commands.")

    # When input is piped (a scripted demo), echo what was "typed" so the
    # transcript reads as a conversation rather than a list of replies.
    echo = not sys.stdin.isatty()

    while True:
        try:
            line = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if echo:
            print(line)
        if not line:
            continue
        if line in ("/quit", "/exit"):
            return 0
        if line == "/?":
            print(__doc__)
            continue
        if line == "/mem":
            print(mem.context())
            continue
        if line == "/prefs":
            print(mem.prefs.render())
            continue
        if line == "/stats":
            print(mem.stats())
            continue
        if line.startswith("/recall "):
            for h in mem.recall(line[8:], k=8):
                print(f"  [{h['tier']:<8} {h['period']:<10} {h['score']:.3f}] {h['text']}")
            continue
        if line.startswith("/history"):
            parts = line.split(maxsplit=1)
            for h in mem.prefs.history(parts[1] if len(parts) > 1 else None):
                print(f"  {h['at']}  {h['action']:<7} {h['key']}: {h['old_value']} -> {h['new_value']}")
            continue
        if line == "/audit":
            for r in mem.store.q("SELECT * FROM audit ORDER BY id DESC LIMIT 20"):
                print(f"  {r['at']}  {r['decision']:<9} {r['reason']}  |  {r['payload'][:60]}")
            continue
        if line.startswith("/paste "):
            print(asst.paste(line[7:]).text)
            continue
        if line == "/day":
            advance(asst, 1)
            continue
        if line.startswith("/days "):
            advance(asst, int(line.split()[1]))
            continue

        print(asst.handle(line).text)


if __name__ == "__main__":
    raise SystemExit(main())
