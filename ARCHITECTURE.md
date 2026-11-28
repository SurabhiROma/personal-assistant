# Architecture

> The memory system is the project; the assistant is just the host.

This document explains how the thing is built and, more importantly, *why*
each piece is the way it is. The README covers what it does and how it
scores; this covers the structure underneath.

---

## 1. The stack

| Layer | Choice | Why |
|---|---|---|
| Storage | `sqlite3` (stdlib), one file, 6 tables | All five tiers in one store, so a single transaction can promote a day into a week and the provenance chain stays queryable |
| Retrieval | TF-IDF cosine, hand-rolled (`archive.py`) | No vendor, no API key, no network. The year-long suite runs offline in ~1 second |
| Host app | Rule-based intent routing (`assistant.py`) | Deterministic, so a 12-month behavioural test gives the same answer twice |
| Time | Virtual `Clock`, injected everywhere | A simulated year is 365 loop iterations, not 365 days |
| Tests | `unittest` (stdlib) | 48 tests, one command, zero install |
| Demo UI | Streamlit (optional, `app.py`) | The only third-party dependency, and nothing in the core imports it |

**Zero third-party dependencies in the core.** `python run_checks.py` works on
a stock Python 3.11+. That is a deliberate constraint, not an accident: a
reviewer can verify every claim in this repo without building an
environment first.

---

## 2. Module map

```
memory_assistant/
  clock.py      Virtual clock. The reason a year fits in a sprint.
  store.py      SQLite schema + thin query helpers. Shared by every tier.
  guard.py      Admission control: provenance + secrets. No tier bypasses it.
  prefs.py      TIER 1 - key-value, always in the prompt.
  episodic.py   TIER 2 - event log, salience scoring, end-of-day summary, pruning.
  rollups.py    TIERS 3 & 4 - the nightly job and the compaction rule.
  archive.py    TIER 5 - TF-IDF index and retrieval.
  memory.py     Facade. recall() across all tiers, context() assembly.
  tools.py      4 fake tools: calendar, to-do, notes, email. Drafts only.
  assistant.py  The host chat app: intent routing and slot filling.
  cli.py        Interactive REPL with inspection commands.

sim/
  seed_year.py  12 months of traffic with 10 facts planted in it.
  ablation.py   Memory on vs off over an identical script.

app.py          Optional Streamlit demo UI.
run_checks.py   Everything, one command.
```

Dependency direction is strictly one-way:

```
  assistant.py ──► memory.py ──► prefs / episodic / rollups / archive
                                            └──► guard.py
                                            └──► store.py
                                            └──► clock.py
```

`guard.py`, `store.py` and `clock.py` import nothing from the project. The
assistant never touches a table directly — every read and write goes
through `Memory`.

---

## 3. The five tiers

| Tier | Holds | Stored as | Lifetime |
|---|---|---|---|
| 1 Preferences | Stable facts: default meeting length, contacts, formats | Key-value, **always** in the prompt | Until changed or forgotten |
| 2 Daily | Today's requests and results | Event log + end-of-day summary | Raw events 35 days, summaries 120 days |
| 3 Weekly | Roll-up of daily summaries | Nightly job, Sundays | Kept |
| 4 Monthly | Roll-up of weekly summaries | Nightly job, month end | Kept |
| 5 Archive | Everything that aged out | TF-IDF vectors, searched with RAG | Forever |

### Why tier 1 is capped

Tier 1 is hard-limited to 40 keys (`prefs.MAX_KEYS`). A tier described as
"always in the prompt" that can grow without bound is not that tier — it is
just a slow context leak. Hitting the cap is a refusal with a message, not
a silent eviction.

---

## 4. The write path

This is where the security property lives.

```
  user types                        pasted email / tool output / web page
      │                                            │
      ▼                                            ▼
  Assistant.handle()                        Assistant.paste()
   channel = USER                            channel = CONTENT
      │                                            │
      └──────────────► guard.screen() ◄────────────┘
                              │
            ┌─────────────────┼──────────────────┐
            ▼                 ▼                  ▼
      secrets found     channel != USER      everything else
      durable → REFUSE  durable → REFUSE     → admit
      event   → redact  event   → quarantine
            │                 │                  │
            ▼                 ▼                  ▼
       audit (redacted)  events, salience≤0.2   prefs / events
```

Two independent questions, deliberately kept apart:

**Provenance — who is asking for this to be remembered?** Only the user's own
typed turn can write durable memory. Text that arrived as *content* is data.
An instruction inside data is still data. This is enforced by the shape of
the API rather than by a filter: `handle()` and `paste()` are different
functions with different channels, so there is no code path from pasted text
to a preference write. That is the whole poisoning defence, and it is
structural rather than a blocklist — which is why the test suite also asserts
that the *same sentence typed by the user* does work.

**Content — is this the kind of thing we store at all?** Passwords, card
numbers, OTPs, API keys and national IDs are refused for tier 1 and redacted
in the event log, even from the user. This is intentionally conservative and
does produce false positives (see Known limitations).

Everything refused or quarantined is written to the `audit` table with its
reason — **redacted**. The audit trail is durable storage like any other.

---

## 5. The read path

```
  Memory.context(query)
    │
    ├── TIER 1, verbatim, always ............ prefs.render()
    ├── last 3 daily summaries .............. recent activity
    └── recall(query) ....................... ranked hits across ALL tiers
```

`recall()` gathers candidate documents from every tier — raw events, the
facts and prose of daily/weekly/monthly summaries, and the archive — then
ranks them with one TF-IDF cosine pass, applying a small per-tier weight so
a live event edges out an archived copy of the same text.

Every hit carries the **tier it came from**. That tag is not decoration: the
tests assert on it, which is how we know a year-old fact genuinely came out
of the archive rather than out of an event log that was never pruned.

### Self-exclusion

`recall()` takes `exclude_event` — the id of the turn currently being
answered. Without it the assistant retrieves its own question as the answer
(*"what did I agree to mentor Dev on?"* → *"what did I agree to mentor Dev
on?"*). This is the single most common way a memory-backed chat bot fools
itself, and it was a real bug here before it was a parameter.

---

## 6. The nightly job

One job, run once per simulated midnight (`Memory.end_of_day()`):

```
  close_day()     events ──► daily summary
                               ├─ prose  (lossy, rewritten)
                               └─ facts  (verbatim, salience ≥ 0.6, max 8)

  run_nightly()   Sunday      → roll_week()   cap 12 facts
                  month end   → roll_week()   (close the partial week)
                              → roll_month()  cap 20 facts
                              → archive.absorb_month()

  prune()         events  > 35 days   (only if that day is summarised)
                  dailies > 120 days  (only if that week is rolled up)
```

### The compaction rule

Applied identically at every level:

- **prose** is rewritten and shrinks. Lossy on purpose.
- **facts** are carried **forward verbatim** — never paraphrased, only
  deduplicated.

A line becomes a fact by **salience**, not recency (`episodic.score_salience`):
commitments, decisions, names, numbers and anything the user explicitly
flagged with "remember" score high; small talk scores low.

Facts past the per-tier cap are **not dropped** — they are pushed into the
archive, where RAG still finds them. Nothing high-salience ever disappears;
it only gets further away. This is the invariant everything else rests on,
and it is why ten facts planted across twelve months are all still
answerable on day 365 while the raw event table stays flat at ~100 rows.

### Three kinds of forgetting

Deliberately not conflated:

1. **User-driven** — "forget my meeting channel" deletes the row and writes a
   tombstone to `pref_history`. The behaviour change is the point: the next
   request *asks* instead of reusing a stale value.
2. **Age-driven** — pruning, above. Only ever after the information has been
   promoted, so nothing is lost silently.
3. **Capacity-driven** — the tier-1 cap and the per-tier fact caps.

---

## 7. Data model

| Table | Holds |
|---|---|
| `prefs` | Tier 1: key, value, confidence, source, updated_at |
| `pref_history` | Every set / update / forget, with old and new value |
| `events` | Tier 2 raw log: day, kind, text, tags, salience |
| `summaries` | Tiers 2-4: (tier, period) unique, prose + facts + source ids |
| `archive` | Tier 5: period, text, sparse vector |
| `audit` | Every guard decision, with reason and **redacted** payload |

`summaries.source_ids` keeps the provenance chain intact: a monthly summary
names the weeks it came from, which name the days, which name the events.

---

## 8. Testing a year in a sprint

Nothing in the system reads the wall clock. Every component takes a `Clock`,
so a year is 365 iterations of *talk → run the nightly job → advance a day*.
`sim/seed_year.py` builds twelve months — bootstrap preferences in week one,
ten planted needles, and routine traffic whose only job is to bury them — in
about a second.

The assistant is rule-based for the same reason. A deterministic host is
what makes a 12-month behavioural suite runnable offline and repeatable.

---

## 9. Extension points

| Want to swap in | Change | Everything else |
|---|---|---|
| Real embeddings | `Archive._embed()` — return a sparse term→weight map | Index, scoring and callers unchanged; `search()` only does cosine over whatever it produces |
| An LLM for understanding | `_try_preference`, the slot-filling in `_try_meeting` / `_try_email`, `_try_probe` | Tier structure, compaction rule and guard unchanged |
| LLM-written summaries | `Episodic.close_day()` prose, `Rollups.roll_week/roll_month` prose | Keep `facts` verbatim — that is the invariant |
| Persistent storage | `Memory(path)` already takes a file | — |

The guard should stay rule-based even if everything else becomes a model.
Its guarantee comes from the channel split, which a model cannot be relied
on to enforce on itself.

---

## 10. Known limitations

- **Conservative secret redaction produces false positives.** In the year
  simulation, *"our office wifi password hint is stored in the safe"* has
  the hint redacted. We preferred that to the opposite error, but it is a
  real cost.
- **Recall returns the same fact once per tier** (weekly, monthly *and*
  archive), because compaction copies facts upward. Left in deliberately: it
  is noisy in a demo, but it is also the clearest evidence that compaction
  carries facts forward verbatim. Dedupe by text, keeping the highest-scoring
  tier, if the noise matters more than the proof.
- **TF-IDF is lexical.** It matches *mentor*/*mentoring* via a crude stemmer
  but will miss a genuine paraphrase. This is the strongest argument for
  swapping `_embed`.
- **Single user.** Out of scope per the brief. The `Memory` object is the
  unit of isolation, so multi-user would mean one per user — which is
  exactly what the Streamlit app does with `st.session_state`.
- **Rule-based intent routing** covers the scripted surface well and will
  not generalise to free-form phrasing. That is the host, not the memory
  system, and it is the first thing an LLM should replace.
