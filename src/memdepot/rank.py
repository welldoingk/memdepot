"""Everything that decides an order. The databases only answer small questions (which facts hold these words, which
vectors are near, which facts name this day), so SQLite and PostgreSQL cannot drift apart.

Facts are named by their id here (a UUID as text). It decides ties, and it stays the same when a store is moved.
"""
from __future__ import annotations

import math
from collections import Counter

import numpy as np

from .text import words

K1, B = 1.2, 0.75
RRF_K = 60
DIGITS = 6                 # scores are rounded before they are compared: the last bits differ between databases
FUSED_DIGITS = 9
SLACK = 2e-6               # what a store may leave out: only facts further than this below the last place
MIN_COVERAGE = 0.5         # share of the question's word weight a fact must hold, when meaning is searched as well
MAX_WORDS = 96
COMMON, COMMON_MIN = 0.1, 200   # a word in more than this share of the readable facts says nothing ...
RECENT = 1000                   # ... and when only such words are left, they are looked up in the newest facts

Ranked = list[tuple[str, float]]   # (fact id, score), best first


def question_words(question: str) -> dict[str, int]:
    return dict(Counter(words(question)).most_common(MAX_WORDS))


def common_from(facts: int) -> int:
    """A word held by more facts than this is common. Stores stop counting there, which bounds the cost."""
    return max(COMMON_MIN, int(facts * COMMON))


def weights(asked: dict[str, int], facts: int, held_by: dict[str, int]) -> dict[str, float]:
    return {w: q * math.log(1 + (facts - held_by.get(w, 0) + 0.5) / (held_by.get(w, 0) + 0.5)) for w, q in asked.items()}


def cut(scored: Ranked, limit: int) -> Ranked:
    """Round, then order by score and id, then cut. The caller hands over every fact near the last place, so a tie
    there is decided by the id and not by what the database happened to return first."""
    return sorted(((i, round(s, DIGITS) + 0.0) for i, s in scored), key=lambda x: (-x[1], x[0]))[:limit]


def cosines(question: np.ndarray, vectors: np.ndarray) -> np.ndarray:
    """The score both databases share: 64-bit, whatever found the candidates. Vectors have unit length."""
    return vectors.astype(np.float64) @ question.astype(np.float64)


def fuse(legs: dict[str, Ranked], weight: dict[str, float]) -> Ranked:
    """Reciprocal rank fusion. Ties: the better best place, then the id."""
    score: dict[str, float] = {}
    best: dict[str, int] = {}
    for leg, ranked in legs.items():
        for place, (fact, _) in enumerate(ranked, 1):
            score[fact] = score.get(fact, 0.0) + weight.get(leg, 1.0) / (RRF_K + place)
            best[fact] = min(best.get(fact, place), place)
    rounded = {f: round(s, FUSED_DIGITS) for f, s in score.items()}
    return sorted(rounded.items(), key=lambda x: (-x[1], best[x[0]], x[0]))


def blend(before: list[str], judged: dict[str, float]) -> list[str]:
    """The rerank model's order and the order before it count the same. The model alone puts old decisions first
    more often."""
    model = sorted(before, key=lambda f: (-judged[f], before.index(f)))
    both = {f: 1 / (RRF_K + 1 + before.index(f)) + 1 / (RRF_K + 1 + model.index(f)) for f in before}
    return sorted(before, key=lambda f: (-round(both[f], FUSED_DIGITS), before.index(f)))
