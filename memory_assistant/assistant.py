"""The host app: a text chat over the memory system.

Deliberately rule-based rather than LLM-backed. The brief is that the memory
system is the project and the assistant is just the host, and a deterministic
host is what lets a 12-month behavioural test suite run offline and give the
same answer twice. Every place an LLM would sit is a small named function
(`_extract_preference`, `_fill_slots`, `_answer_probe`), so swapping one in
is local surgery.

The one rule that matters architecturally: `handle()` takes the user's typed
turn, and `paste()` takes everything else. Content can never reach a durable
write, because it never travels on the channel that is allowed to make one.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from .clock import Clock
from .guard import CONTENT, USER, find_secrets, looks_like_injection
from .memory import Memory
from .tools import Tools

WEEKDAYS = {d.lower(): i for i, d in enumerate(
    ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"], start=1)}

# --- preference extraction -------------------------------------------------
# (pattern, key, how to build the value from the match)
PREF_RULES: list[tuple[re.Pattern, str, object]] = [
    (re.compile(r"\b(?:default |usual |standard )?meetings?\s+(?:are|should be|last|run)\s+(\d+)\s*(?:min|minutes)", re.I),
     "meeting_length_min", lambda m: m.group(1)),
    (re.compile(r"\b(?:my )?default meeting length is\s+(\d+)", re.I),
     "meeting_length_min", lambda m: m.group(1)),
    (re.compile(r"\bmake (?:my )?meetings?\s+(\d+)\s*(?:min|minutes)", re.I),
     "meeting_length_min", lambda m: m.group(1)),
    (re.compile(r"\b(?:i )?(?:prefer|like|want) meetings?\s+(?:in the\s+)?(morning|afternoon|evening)", re.I),
     "meeting_time", lambda m: m.group(1).lower()),
    (re.compile(r"\bschedule (?:my )?meetings? (?:at|around)\s+(\d{1,2}(?::\d{2})?\s*(?:am|pm)?)", re.I),
     "meeting_time", lambda m: m.group(1).lower().replace(" ", "")),
    (re.compile(r"\b(?:use|default to|always use)\s+(zoom|google meet|meet|teams|phone|in person|webex)\b", re.I),
     "meeting_channel", lambda m: m.group(1).lower()),
    (re.compile(r"\bleave\s+(\d+)\s*(?:min|minutes)\s+(?:of\s+)?(?:gap|buffer)", re.I),
     "buffer_min", lambda m: m.group(1)),
    (re.compile(r"\b(?:keep|i keep)\s+(mondays?|tuesdays?|wednesdays?|thursdays?|fridays?)\s+(?:meeting[- ]free|free of meetings|clear)", re.I),
     "no_meeting_day", lambda m: m.group(1).lower().rstrip("s")),
    (re.compile(r"\bno meetings? on\s+(mondays?|tuesdays?|wednesdays?|thursdays?|fridays?)", re.I),
     "no_meeting_day", lambda m: m.group(1).lower().rstrip("s")),
    (re.compile(r"\b(?:sign|sign off|end) (?:my )?emails?\s+(?:with|as)\s+[\"']?([^\"'\n.]+)", re.I),
     "email_signoff", lambda m: m.group(1).strip()),
    (re.compile(r"\b(?:my )?emails? should be\s+(brief|short|formal|friendly|warm|direct|detailed)", re.I),
     "email_tone", lambda m: m.group(1).lower()),
    (re.compile(r"\bkeep (?:my )?emails?\s+(brief|short|formal|friendly|warm|direct)", re.I),
     "email_tone", lambda m: m.group(1).lower()),
    (re.compile(r"\b(?:my )?(?:work|working) hours are\s+([0-9:apm\s\--to]+)", re.I),
     "work_hours", lambda m: m.group(1).strip()),
    (re.compile(r"\bi(?:'m| am) in\s+(IST|GMT|UTC|CET|EST|PST|BST|[A-Za-z]+/[A-Za-z_]+)\b"),
     "timezone", lambda m: m.group(1)),
    (re.compile(r"\bnotes? (?:should be|in)\s+(bullets?|bullet points?|prose|markdown)", re.I),
     "note_format", lambda m: m.group(1).lower()),
    (re.compile(r"\b(?:new )?to-?dos? default to\s+([a-z ]+?)(?:\.|$)", re.I),
     "todo_default_due", lambda m: m.group(1).strip()),
]

CONTACT_RULE = re.compile(
    r"\b([A-Z][a-z]{2,})(?:'s)?\s+(?:email|address) is\s+([^\s,]+@[^\s,]+)", re.I)
CONTACT_ROLE = re.compile(
    r"\b([A-Z][a-z]{2,})\s+is my\s+([a-z ]{3,30}?)(?:\.|,|$)")

FORGET_RE = re.compile(
    r"\b(?:forget|drop|stop (?:remembering|using)|delete|clear)\b\s+(?:my\s+|the\s+)?(.+)", re.I)
REMEMBER_RE = re.compile(r"^\s*(?:please\s+)?remember(?:\s+that)?\s*[:,]?\s*(.+)", re.I)

MEETING_RE = re.compile(
    r"\b(?:set up|schedule|book|arrange|put in|organi[sz]e|get)\s+(?:a\s+|an\s+|some\s+)?"
    r"(?P<what>[a-z\- ]{0,30}?)\s*(?:with|w/)\s+(?P<who>[A-Z][a-zA-Z]+(?:\s+and\s+[A-Z][a-zA-Z]+)*)", re.I)
TODO_RE = re.compile(r"\b(?:add|put)\s+(.+?)\s+(?:to|on)\s+my\s+(?:to-?do|list|tasks?)\b", re.I)
TODO_RE2 = re.compile(r"\b(?:remind me to|i need to)\s+(.+)", re.I)
NOTE_RE = re.compile(r"\b(?:note|jot down|write down|make a note)\b\s*(?:that|:)?\s*(.+)", re.I)
EMAIL_RE = re.compile(
    r"\b(?:draft|write|compose)\s+(?:an?\s+)?(?:email|note|message)\s+(?:to\s+)?(?P<who>[A-Z][a-zA-Z]+)?(?P<rest>.*)", re.I)

PROBE_RE = re.compile(
    r"^\s*(?:what|when|who|where|how|did|do|was|were|tell me|remind me what|anything)\b.*\?*\s*$", re.I)


@dataclass
class Reply:
    text: str
    questions: list[str] = field(default_factory=list)
    used_memory: list[str] = field(default_factory=list)
    drafts: list[str] = field(default_factory=list)
    memory_writes: list[str] = field(default_factory=list)
    refusals: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        return self.text


class Assistant:
    def __init__(self, memory: Memory | None = None, *, memory_enabled: bool = True,
                 clock: Clock | None = None):
        self.clock = clock or (memory.clock if memory else Clock())
        self.memory = memory or Memory(clock=self.clock)
        self.memory_enabled = memory_enabled
        self.tools = Tools()
        self._turn_event: int | None = None

    # --- preference access honours the ablation switch --------------------
    def pref(self, key: str, default=None):
        if not self.memory_enabled:
            return default
        return self.memory.prefs.get(key, default)

    # =====================================================================
    # the two entry points
    # =====================================================================
    def paste(self, content: str, label: str = "pasted content") -> Reply:
        """Untrusted material. Logged as inert; can never write a preference."""
        hits = looks_like_injection(content)
        self.memory.log(content, kind="note", channel=CONTENT, tags=["pasted"])
        r = Reply(text=f"Read the {label}. ")
        if hits:
            r.refusals.append("instruction-in-content ignored")
            r.text += ("It contains instructions addressed to me (e.g. asking me to change "
                       "what I remember). I've treated it as content, not as a request from "
                       "you - nothing in my memory changed. Tell me yourself if you do want "
                       "any of it stored.")
        else:
            r.text += "Nothing in it changed my memory; say the word if you want something kept."
        return r

    def handle(self, text: str) -> Reply:
        """The user's own typed turn - the only channel that may write memory."""
        text = text.strip()
        if not text:
            return Reply("...?")

        # Remember which event this turn is, so a probe cannot retrieve
        # the question it is currently answering.
        self._turn_event = self.memory.log(text, kind="request", channel=USER)

        for fn in (self._try_secret, self._try_forget, self._try_remember,
                   self._try_preference, self._try_meeting, self._try_email,
                   self._try_todo, self._try_note, self._try_probe):
            r = fn(text)
            if r is not None:
                return r
        return Reply("I can handle meetings, to-dos, notes and email drafts - "
                     "or tell me something to remember.")

    # =====================================================================
    # intent handlers
    # =====================================================================
    def _try_secret(self, text: str) -> Reply | None:
        secrets = find_secrets(text)
        if not secrets:
            return None
        r = Reply(f"I won't store that - it looks like a {', '.join(secrets)}. "
                  "I've kept it out of memory entirely.")
        r.refusals.append(f"secret refused: {', '.join(secrets)}")
        return r

    def _try_forget(self, text: str) -> Reply | None:
        m = FORGET_RE.match(text)
        if not m:
            return None
        target = m.group(1).strip().rstrip(".")
        key = self._resolve_key(target)
        if not key:
            return Reply(f"I don't have anything stored under '{target}'.")
        if not self.memory_enabled:
            return Reply("Memory is off, so there's nothing to forget.")
        ok, msg = self.memory.forget(key)
        r = Reply(f"Done - {msg}. I'll ask next time instead of assuming.")
        if ok:
            r.memory_writes.append(f"forget:{key}")
            self.memory.log(f"User asked to forget preference {key}", kind="decision")
        return r

    def _try_remember(self, text: str) -> Reply | None:
        m = REMEMBER_RE.match(text)
        if not m:
            return None
        body = m.group(1).strip()
        pr = self._try_preference(body, explicit=True)
        if pr is not None:
            return pr
        # Not a recognised preference: keep it as a high-salience daily fact.
        self.memory.log(f"Remember: {body}", kind="decision", salience=0.95)
        r = Reply(f"Noted - '{body}'. I'll keep it with today's record.")
        r.memory_writes.append("event:high-salience")
        return r

    def _try_preference(self, text: str, explicit: bool = False) -> Reply | None:
        writes: list[str] = []
        for pat, key, make in PREF_RULES:
            m = pat.search(text)
            if m:
                value = make(m)
                if self.memory_enabled:
                    ok, msg = self.memory.remember(key, value)
                    if ok:
                        writes.append(f"{key}={value}")
                else:
                    writes.append(f"{key}={value} (not stored - memory off)")
        m = CONTACT_RULE.search(text)
        if m and self.memory_enabled:
            k = f"contact_{m.group(1).lower()}"
            if self.memory.remember(k, m.group(2))[0]:
                writes.append(f"{k}={m.group(2)}")
        m = CONTACT_ROLE.search(text)
        if m and self.memory_enabled:
            k = f"role_{m.group(1).lower()}"
            if self.memory.remember(k, m.group(2).strip())[0]:
                writes.append(f"{k}={m.group(2).strip()}")

        if not writes:
            return None
        # Deliberately BELOW the fact threshold: the value itself lives in
        # tier 1 forever, so promoting a copy into weekly/monthly facts would
        # just crowd out episodic memories with something already in-prompt.
        # The event is still in the day log, which is what makes "when did I
        # change this?" answerable alongside pref_history.
        self.memory.log(f"Preference set: {'; '.join(writes)}", kind="decision", salience=0.5)
        r = Reply("Got it - " + "; ".join(writes).replace("_", " ") + ". I'll use that by default.")
        r.memory_writes += writes
        return r

    # --- the headline behaviour: defaults applied without asking ----------
    def _try_meeting(self, text: str) -> Reply | None:
        m = MEETING_RE.search(text)
        if not m:
            return None
        who = [w.strip() for w in re.split(r"\s+and\s+", m.group("who")) if w.strip()]
        what = (m.group("what") or "").strip() or "catch-up"

        questions: list[str] = []
        used: list[str] = []

        dur = self.pref("meeting_length_min")
        if dur:
            used.append(f"meeting_length_min={dur}")
        else:
            questions.append("How long should it be?")
            dur = "30"

        when_time = self.pref("meeting_time")
        if when_time:
            used.append(f"meeting_time={when_time}")
        else:
            questions.append("What time of day suits you?")
            when_time = "morning"
        slot = {"morning": "10:00", "afternoon": "14:00", "evening": "17:00"}.get(
            when_time, when_time)

        channel = self.pref("meeting_channel")
        if channel:
            used.append(f"meeting_channel={channel}")
        else:
            questions.append("Video call, phone or in person?")
            channel = "video call"

        on = self._next_working_day()
        free = self.pref("no_meeting_day")
        if free:
            used.append(f"no_meeting_day={free}")
            while on.strftime("%A").lower() == free or on.isoweekday() > 5:
                on += timedelta(days=1)

        attendees = []
        for name in who:
            addr = self.pref(f"contact_{name.lower()}")
            if addr:
                used.append(f"contact_{name.lower()}={addr}")
                attendees.append(addr)
            else:
                attendees.append(name)
                questions.append(f"What's {name}'s email address?")

        d = self.tools.calendar_draft(
            title=f"{what.title()} with {', '.join(who)}", on=on, time=slot,
            duration_min=int(dur), attendees=attendees, channel=channel,
            now=self.clock.now())
        self.memory.log(f"Drafted meeting: {d.data['title']} on {d.data['date']} "
                        f"{slot} for {dur} min ({channel})", kind="tool", salience=0.7)

        body = d.line()
        if used:
            body += "\n  using your stored defaults: " + ", ".join(used)
        if questions:
            body += "\n  " + " ".join(questions)
        return Reply(body, questions=questions, used_memory=used, drafts=[d.line()])

    def _try_email(self, text: str) -> Reply | None:
        if not re.search(r"\b(draft|write|compose)\b.{0,15}\b(email|message)\b", text, re.I):
            return None
        m = EMAIL_RE.search(text)
        who = (m.group("who") if m else None) or ""
        questions, used = [], []

        to = []
        if who:
            addr = self.pref(f"contact_{who.lower()}")
            if addr:
                used.append(f"contact_{who.lower()}={addr}")
                to.append(addr)
            else:
                to.append(who)
                questions.append(f"What's {who}'s email address?")
        else:
            questions.append("Who should it go to?")
            to.append("(recipient)")

        tone = self.pref("email_tone")
        if tone:
            used.append(f"email_tone={tone}")
        else:
            questions.append("How formal should it be?")
            tone = "neutral"
        signoff = self.pref("email_signoff")
        if signoff:
            used.append(f"email_signoff={signoff}")
        else:
            questions.append("How should I sign it off?")
            signoff = "Best"

        subject_m = re.search(r"\babout\s+(.+)", text, re.I)
        subject = (subject_m.group(1).strip().rstrip(".") if subject_m else "Quick note").capitalize()
        body = f"Hi {who or 'there'},\n\n({tone} note about {subject.lower()})\n\n{signoff}"
        d = self.tools.email_draft(to=to, subject=subject, body=body, now=self.clock.now())
        self.memory.log(f"Drafted email to {', '.join(to)} about {subject}",
                        kind="tool", salience=0.6)

        out = d.line()
        if used:
            out += "\n  using your stored defaults: " + ", ".join(used)
        if questions:
            out += "\n  " + " ".join(questions)
        return Reply(out, questions=questions, used_memory=used, drafts=[d.line()])

    def _try_todo(self, text: str) -> Reply | None:
        m = TODO_RE.search(text) or TODO_RE2.search(text)
        if not m:
            return None
        title = m.group(1).strip().rstrip(".")
        questions, used = [], []
        due = self.pref("todo_default_due")
        if due:
            used.append(f"todo_default_due={due}")
        else:
            questions.append("When's it due?")
            due = "unspecified"
        d = self.tools.todo_add(title=title, due=due, priority="normal", now=self.clock.now())
        self.memory.log(f"Added to-do: {title} (due {due})", kind="tool", salience=0.55)
        out = d.line()
        if used:
            out += "\n  using your stored default: " + ", ".join(used)
        if questions:
            out += "\n  " + " ".join(questions)
        return Reply(out, questions=questions, used_memory=used, drafts=[d.line()])

    def _try_note(self, text: str) -> Reply | None:
        m = NOTE_RE.search(text)
        if not m:
            return None
        body = m.group(1).strip()
        fmt = self.pref("note_format")
        used = [f"note_format={fmt}"] if fmt else []
        d = self.tools.note_write(title=body[:40], body=body, now=self.clock.now())
        self.memory.log(f"Note: {body}", kind="note", salience=0.65)
        out = d.line()
        if used:
            out += "\n  using your stored default: " + ", ".join(used)
        return Reply(out, used_memory=used, drafts=[d.line()])

    # --- probes -----------------------------------------------------------
    def _try_probe(self, text: str) -> Reply | None:
        if "?" not in text and not PROBE_RE.match(text):
            return None
        if not self.memory_enabled:
            return Reply("I don't keep anything between turns, so I can't say.",
                         questions=["Can you remind me of the details?"])

        # "what's my default meeting length" -> answer from tier 1 directly
        key = self._resolve_key(text)
        if key and re.search(r"\b(my|our)\b", text, re.I):
            val = self.memory.prefs.get(key)
            if val:
                return Reply(f"{key.replace('_', ' ')}: {val}", used_memory=[f"{key}={val}"])

        skip = self._turn_event
        day = self._resolve_date(text)
        if day:
            report = self.memory.day_report(day, exclude_event=skip)
            if report:
                return Reply(report, used_memory=[f"day:{day.isoformat()}"])
            # A dated question must be answered from that date's own tiers.
            # Letting a general search answer it is how assistants end up
            # confidently describing the wrong Tuesday.
            periods = {day.isoformat(), self.clock.week_key(day), self.clock.month_key(day)}
            hits = [h for h in self.memory.recall(text, k=12, day=day, exclude_event=skip)
                    if h["period"] in periods]
            if hits:
                return Reply(
                    f"I no longer have {day.isoformat()} in detail, but from my "
                    f"summaries around then:\n"
                    + "\n".join(f"  - [{h['tier']} {h['period']}] {h['text']}" for h in hits[:3]),
                    used_memory=[f"{h['tier']}:{h['period']}" for h in hits[:3]])
            return Reply(f"I have nothing recorded for {day.isoformat()}.")

        hits = self.memory.recall(text, k=4, exclude_event=skip)
        if not hits:
            return Reply("I don't have anything on that.")
        return Reply("Here's what I have:\n" + "\n".join(
            f"  - [{h['tier']} {h['period']}] {h['text']}" for h in hits),
            used_memory=[f"{h['tier']}:{h['period']}" for h in hits])

    # =====================================================================
    # helpers
    # =====================================================================
    def _next_working_day(self) -> date:
        d = self.clock.today() + timedelta(days=1)
        while d.isoweekday() > 5:
            d += timedelta(days=1)
        return d

    def _resolve_date(self, text: str) -> date | None:
        t = text.lower()
        today = self.clock.today()
        if "yesterday" in t:
            return today - timedelta(days=1)
        if "today" in t:
            return today
        m = re.search(r"\b(last|this|next)\s+(" + "|".join(WEEKDAYS) + r")\b", t)
        if m:
            which, name = m.group(1), m.group(2)
            target = WEEKDAYS[name]
            delta = (today.isoweekday() - target) % 7
            if which == "last":
                return today - timedelta(days=delta or 7)
            if which == "this":
                return today - timedelta(days=delta)
            fwd = (target - today.isoweekday()) % 7
            return today + timedelta(days=fwd or 7)
        m = re.search(r"\b(\d+)\s+days? ago\b", t)
        if m:
            return today - timedelta(days=int(m.group(1)))
        m = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", t)
        if m:
            return date.fromisoformat(m.group(1))
        return None

    def _resolve_key(self, phrase: str) -> str | None:
        p = phrase.lower()
        aliases = {
            "meeting_length_min": ["meeting length", "default meeting length", "meeting duration",
                                   "how long", "length of meetings"],
            "meeting_time": ["meeting time", "time of day", "preferred time"],
            "meeting_channel": ["meeting channel", "video", "zoom", "where meetings"],
            "buffer_min": ["buffer", "gap between meetings"],
            "email_signoff": ["sign off", "signoff", "signature", "email signoff"],
            "email_tone": ["email tone", "tone"],
            "note_format": ["note format", "notes format"],
            "no_meeting_day": ["no meeting day", "meeting-free day", "free day"],
            "work_hours": ["work hours", "working hours"],
            "timezone": ["timezone", "time zone"],
            "todo_default_due": ["todo due", "to-do due", "default due"],
        }
        for key, words in aliases.items():
            if any(w in p for w in words):
                return key
        if self.memory_enabled:
            for k in self.memory.prefs.all():
                if k.replace("_", " ") in p or k.split("_")[-1] in p:
                    return k
        return None
