"""Made-up facts, vectors and questions of any size: no real text, the same for the same seed.

Words follow a Zipf curve over a Korean and an English vocabulary, so a few words are in many facts and most are rare,
as in real notes. Vectors sit in clusters."""
from __future__ import annotations

import datetime as dt
import random
import uuid

import numpy as np

from memdepot.store import Access, Store
from memdepot.store.base import fact_ids
from memdepot.text import digest, instant, same_form

SYLLABLES = [chr(0xAC00 + i) for i in range(0, 11172, 19)]
PARTICLES = ["은", "는", "이", "가", "을", "를", "에", "로", "에서", "", "", ""]
DAY0 = dt.date(2025, 1, 1)


class Corpus:
    def __init__(self, n: int, dims: int = 384, seed: int = 7, vocabulary: int = 30000):
        rng = np.random.default_rng(seed)
        self.words = ["".join(rng.choice(SYLLABLES, rng.integers(2, 5))) if i % 5 < 3 else "".join(rng.choice(list("abcdefghijklmnoprstuvw"), rng.integers(3, 10)))
                      for i in range(vocabulary)]
        p = 1 / np.arange(1, vocabulary + 1) ** 1.02
        lengths = rng.integers(12, 60, n)
        draws = np.searchsorted(np.cumsum(p / p.sum()), rng.random(int(lengths.sum()))).clip(0, vocabulary - 1)
        parts = rng.integers(0, len(PARTICLES), len(draws))
        self.texts, self.days, at = [], [], 0
        for i, length in enumerate(lengths):
            self.texts.append(" ".join(self.words[w] + (PARTICLES[q] if self.words[w][0] > "z" else "")
                                       for w, q in zip(draws[at:at + length], parts[at:at + length], strict=True)) + ".")
            self.days.append(DAY0 + dt.timedelta(days=i % 700))
            at += length
        centers = rng.standard_normal((max(20, n // 50), dims), dtype=np.float32)
        centers /= np.linalg.norm(centers, axis=1, keepdims=True)
        v = centers[rng.integers(0, len(centers), n)] + 0.8 * rng.standard_normal((n, dims), dtype=np.float32) / np.sqrt(dims)
        self.vectors = (v / np.linalg.norm(v, axis=1, keepdims=True)).astype(np.float32)
        self.rng, self.dims = rng, dims
        ids = random.Random(seed)
        self.notes = [str(uuid.UUID(int=ids.getrandbits(128), version=4)) for _ in range(n)]
        self.facts = [fact_ids(i, [t])[0] for i, t in zip(self.notes, self.texts, strict=True)]

    def questions(self, count: int) -> list[tuple[str, np.ndarray]]:
        """Some words of one fact (and three common ones), and a vector near that fact."""
        out = []
        for i in self.rng.integers(0, len(self.texts), count):
            pick = list(self.rng.choice(self.texts[i].rstrip(".").split(), 6, replace=False)) + self.words[:3]
            v = self.vectors[i] + 0.5 * self.rng.standard_normal(self.dims, dtype=np.float32) / np.sqrt(self.dims)
            out.append((" ".join(pick), (v / np.linalg.norm(v)).astype(np.float32)))
        return out

    def put(self, store: Store, who: Access) -> None:
        """All at once, past save(), which would take minutes."""
        scope = store._own_scope(who)
        with store._write(None) as tx:
            tx.many("INSERT INTO note(id, scope, project, text, made_by, person_id, source_ref, created_at, day, same) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    [(i, scope, "", t, "bench", who.person, "bench", instant(d), d.isoformat(), digest("", "bench", "bench", same_form(t)))
                     for i, t, d in zip(self.notes, self.texts, self.days, strict=True)])
            tx.many("INSERT INTO fact(id, note_id, seq, context, text) VALUES(?,?,?,?,?)", [(f, i, 0, "", t) for f, i, t in zip(self.facts, self.notes, self.texts, strict=True)])
            store._index(tx, self.notes)
            tx.reload = True
        store._after_bulk()

    def load(self, store: Store, who: Access) -> int:
        """Everything into the store; returns the vector space."""
        space = store.maintenance.open_space("test/clusters", "1", self.dims)["id"]
        self.put(store, who)
        by_text = dict(zip((f"[{d.isoformat()}]\n{t}" for t, d in zip(self.texts, self.days, strict=True)), self.vectors, strict=True))
        while rows := store.maintenance.pending(space, 5000):
            store.maintenance.put_vectors(space, [(n, by_text[t]) for n, _, t in rows])
        return space
