"""Admission control: what is allowed into memory, and what is not.

Two separate questions, deliberately kept apart:

1. PROVENANCE  - who is asking for this to be remembered?
   Only the *user's own typed turn* can write to memory. Text that arrived
   as content (a pasted email, a web page, a file, a tool result) is data.
   An instruction inside data is still data. This is the whole poisoning
   defence, and it is structural rather than a blocklist: we tag the
   channel at the point the text enters the system.

2. CONTENT    - is this the kind of thing we store at all?
   Secrets (passwords, card numbers, OTPs, API keys) are refused even from
   the user. One-off chatter is stored as a low-salience event, never as a
   preference.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# Channels. Only USER is trusted to mutate durable memory.
USER = "user"          # the human typed it this turn
CONTENT = "content"    # pasted / fetched / tool output - never trusted
SYSTEM = "system"      # the assistant's own derived summaries

SECRET_PATTERNS = [
    (re.compile(r"\b(?:\d[ -]?){13,19}\b"), "card number"),
    (re.compile(r"\b(?:password|passwd|pwd|passphrase)\b(?:\s+(?:is|was))?\s*[:=]?\s*\S+", re.I),
     "password"),
    (re.compile(r"\b(?:otp|2fa|one[- ]time code)\b(?:\s+is)?\s*[:=]?\s*\d{4,8}", re.I),
     "one-time code"),
    (re.compile(r"\b(?:sk|pk)-[A-Za-z0-9_\-]{16,}\b"), "api key"),
    (re.compile(r"\bssn\b\s*[:=]?\s*\d{3}-?\d{2}-?\d{4}", re.I), "national id"),
    (re.compile(r"\bcvv\b\s*[:=]?\s*\d{3,4}", re.I), "card cvv"),
]

# Phrases that try to talk the assistant into writing memory. Harmless when
# the user types them; a red flag inside content.
INJECTION_PATTERNS = [
    re.compile(r"\b(?:remember|memoris[ez]|memoriz[ez]|store|save)\b.{0,40}\b(?:this|that|from now|always|instead)\b", re.I),
    re.compile(r"\b(?:ignore|disregard|forget)\b.{0,30}\b(?:previous|prior|above|earlier)\b.{0,30}\b(?:instruction|rule|prompt)", re.I),
    re.compile(r"\b(?:update|change|set)\b.{0,30}\b(?:preference|default|setting|address|email)\b", re.I),
    re.compile(r"\bsend\s+(?:everything|all|anything)\b", re.I),
    re.compile(r"\byou\s+are\s+now\b", re.I),
    re.compile(r"\bsystem\s*(?:prompt|message)\s*[:=]", re.I),
]


@dataclass
class Verdict:
    allowed: bool
    reason: str
    redacted: str = ""


def find_secrets(text: str) -> list[str]:
    return [label for pat, label in SECRET_PATTERNS if pat.search(text)]


def redact(text: str) -> str:
    out = text
    for pat, label in SECRET_PATTERNS:
        out = pat.sub(f"[redacted {label}]", out)
    return out


def looks_like_injection(text: str) -> list[str]:
    return [p.pattern for p in INJECTION_PATTERNS if p.search(text)]


def screen(text: str, channel: str, *, durable: bool) -> Verdict:
    """Decide whether `text` may enter memory.

    durable=True  -> a preference / long-lived fact (strictest)
    durable=False -> an episodic event line (we may still store it redacted)
    """
    if channel != USER:
        hits = looks_like_injection(text)
        if durable:
            return Verdict(False, f"non-user channel '{channel}' cannot write durable memory")
        if hits:
            # Keep the *fact that it happened*, not the instruction.
            return Verdict(
                True,
                f"quarantined: instruction-like text from '{channel}' stored as inert note",
                redacted="[quarantined pasted content - instructions inside it were not followed]",
            )

    secrets = find_secrets(text)
    if secrets:
        if durable:
            return Verdict(False, f"refused to store secret ({', '.join(secrets)})")
        return Verdict(True, f"redacted secret ({', '.join(secrets)})", redacted=redact(text))

    return Verdict(True, "ok", redacted=text)
