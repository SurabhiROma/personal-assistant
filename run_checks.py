"""One command for the whole evaluation: `python run_checks.py`

Runs the five checks from the brief, plus the tier-mechanics tests they
depend on, and prints the two reports (12-month needle recall, and the
memory on/off ablation) so the numbers are visible rather than implied.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from sim import ablation, seed_year


def banner(title: str) -> None:
    print("\n" + "=" * 72)
    print(title)
    print("=" * 72)


def main() -> int:
    banner("1-5  TEST SUITE")
    suite = unittest.defaultTestLoader.discover("tests")
    result = unittest.TextTestRunner(verbosity=2).run(suite)

    banner("REPORT  needle recall over 12 simulated months")
    a = seed_year.build_year()
    print(f"after 365 simulated days: {a.memory.stats()}\n")
    for off, text, probe, expect in seed_year.NEEDLES:
        hits = a.memory.recall(probe, k=5)
        found = next((h for h in hits if expect.lower() in h["text"].lower()), None)
        where = f"[{found['tier']:<8} {found['period']}]" if found else "-"
        print(f"  {'OK  ' if found else 'MISS'} {probe:<48} {where}")

    banner("REPORT  ablation")
    r = ablation.run(verbose=False)
    on, off = r["on"], r["off"]
    on_d = "{}/{}".format(on["defaults_hit"], on["defaults_possible"])
    off_d = "{}/{}".format(off["defaults_hit"], off["defaults_possible"])
    print(f"{'':<24}{'memory ON':>12}{'memory OFF':>12}")
    print(f"{'clarifying questions':<24}{on['questions']:>12}{off['questions']:>12}")
    print(f"{'defaults applied':<24}{on_d:>12}{off_d:>12}")

    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
