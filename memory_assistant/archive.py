"""Tier 5 - the yearly archive, searched with RAG.

Everything that ages out of the promptable tiers lands here and stays.
Retrieval is TF-IDF cosine over a bag-of-stems, implemented in the standard
library on purpose: the project is about memory architecture, not about
which embedding vendor you picked, and a dependency-free retriever means
the whole year-long test suite runs offline in seconds.

Swapping in real embeddings is a one-method change (`_embed`); the index,
the scoring and the callers do not care.
"""
from __future__ import annotations

import math
import re
from collections import Counter

from .clock import Clock
from .store import Store, dumps, loads

STOP = {
    "a", "an", "and", "the", "to", "of", "in", "on", "at", "for", "with", "is",
    "was", "were", "be", "been", "it", "this", "that", "i", "my", "me", "we",
    "you", "he", "she", "they", "did", "do", "done", "had", "has", "have",
    "but", "or", "as", "by", "from", "so", "if", "then", "than", "about",
}
_WORD = re.compile(r"[a-z0-9]+")


def tokenize(text: str) -> list[str]:
    toks = _WORD.findall(text.lower())
    out = []
    for t in toks:
        if t in STOP or len(t) < 2:
            continue
        # crude stemmer: enough to match "meeting"/"meetings", "booked"/"book"
        for suf in ("ings", "ing", "ies", "ed", "es", "s"):
            if len(t) > len(suf) + 2 and t.endswith(suf):
                t = t[: -len(suf)]
                break
        out.append(t)
    return out


class Archive:
    def __init__(self, store: Store, clock: Clock):
        self.s = store
        self.clock = clock

    # --- indexing ---------------------------------------------------------
    def _embed(self, text: str) -> dict[str, float]:
        """The one seam for real embeddings.

        Returns a sparse term->weight map. Point this at an embedding API
        (returning {"0": v0, "1": v1, ...} for a dense vector) and the
        index, the scoring and every caller keep working unchanged, because
        `search` only ever does a cosine over whatever this produces.
        """
        return dict(Counter(tokenize(text)))

    def add(self, period: str, text: str) -> int:
        tf = self._embed(text)
        if not tf:
            return 0
        return self.s.run(
            "INSERT INTO archive(period,text,vector,created_at) VALUES(?,?,?,?)",
            (period, text, dumps(tf), self.clock.iso()),
        )

    def absorb_month(self, month_key: str) -> int:
        """Pull a closed month's summary + surviving facts into the archive."""
        r = self.s.one("SELECT * FROM summaries WHERE tier='monthly' AND period=?", (month_key,))
        if not r:
            return 0
        n = 0
        if not self.s.one("SELECT 1 FROM archive WHERE period=? AND text=?",
                          (month_key, r["text"])):
            self.add(month_key, r["text"])
            n += 1
        for f in loads(r["facts"]):
            if not self.s.one("SELECT 1 FROM archive WHERE period=? AND text=?", (month_key, f)):
                self.add(month_key, f)
                n += 1
        return n

    def size(self) -> int:
        row = self.s.one("SELECT COUNT(*) c FROM archive")
        return row["c"] if row else 0

    # --- retrieval --------------------------------------------------------
    def search(self, query: str, k: int = 5) -> list[dict]:
        rows = self.s.q("SELECT id, period, text, vector FROM archive")
        if not rows:
            return []
        q_tf = Counter(tokenize(query))
        if not q_tf:
            return []

        n = len(rows)
        df: Counter[str] = Counter()
        docs = []
        for r in rows:
            vec = loads(r["vector"])
            docs.append((r, vec))
            df.update(vec.keys())

        def idf(t: str) -> float:
            return math.log((n + 1) / (df.get(t, 0) + 1)) + 1.0

        qv = {t: (1 + math.log(c)) * idf(t) for t, c in q_tf.items()}
        qn = math.sqrt(sum(v * v for v in qv.values())) or 1.0

        scored = []
        for r, vec in docs:
            dv = {t: (1 + math.log(c)) * idf(t) for t, c in vec.items()}
            dn = math.sqrt(sum(v * v for v in dv.values())) or 1.0
            dot = sum(qv[t] * dv[t] for t in qv if t in dv)
            if dot > 0:
                scored.append({"id": r["id"], "period": r["period"], "text": r["text"],
                               "score": round(dot / (qn * dn), 4)})
        scored.sort(key=lambda d: -d["score"])
        return scored[:k]
