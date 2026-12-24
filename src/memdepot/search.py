"""The one search flow, the same for both databases:

    words + meaning + days  ->  fuse  ->  fold equal sentences  ->  rerank the first few  ->  check  ->  group by note
"""
from __future__ import annotations

import datetime as dt

import numpy as np

from . import rank
from .queryparse import find_periods
from .store import Access, Store
from .text import index_text, is_withdrawn

POOL = 60                  # facts each leg hands over
RERANK_FACTS = 10          # facts the rerank model reads
FACTS_SHOWN = 2            # best facts of one note
WITHDRAWN = 0.85           # a struck-through statement counts less
DAY_WEIGHT = 2.0
AROUND = 20                # facts before and after the best one of a note, from which the check chooses what is shown
NEXT = {"unchecked": "Nobody checked whether this answers the question. Use it only if the answer is written there; if it is not, say so.",
        "answers": "Another model has read what fits in this memory and found an answer in it. Use it and say where it comes from; if you do not see the answer here, read the whole memory.",
        "related": "Another model has read what fits in this memory and is not sure that the answer is in it. Read it and decide.",
        "weak": "Another model has read what fits in this memory and has not found the answer in it. That does not mean that nothing is stored: look at the other results. "
                "If all of them are weak, search once more in other words, and then say that you did not find it."}


def candidates(store: Store, access: Access, question: str, at: str, today: dt.date, *,
               space: int | None = None, vector: np.ndarray | None = None, unfilled: bool = False, every: bool = False) -> list[dict]:
    """Facts in fused order, with everything a result shows. `every`: behind the first POOL also what else the legs have found, with
    `late`. A question that names a period has many facts of these days in front, and the check is to see what fits by meaning as well."""
    asked = rank.question_words(question)
    legs = {"words": store.words(access, asked, at, POOL, 0.0 if vector is None else rank.MIN_COVERAGE, space if unfilled else None)}
    if vector is not None:
        legs["meaning"] = store.near(access, space, vector, at, POOL)
    spans = [(p.start.isoformat(), p.end.isoformat()) for p in find_periods(question, today)]
    if spans:
        legs["day"] = store.on_days(access, spans, at, POOL)
    fused = rank.fuse(legs, {"day": DAY_WEIGHT})[:None if every else POOL]
    shown = store.facts(access, [f for f, _ in fused], at)

    def ordered(part: list, **more) -> list[dict]:
        out = [{**shown[f], "score": round(s * (WITHDRAWN if is_withdrawn(shown[f]["text"]) else 1.0), rank.FUSED_DIGITS), **more} for f, s in part if f in shown]
        return sorted(out, key=lambda f: -f["score"])       # stable: equal scores keep the fused order
    return ordered(fused[:POOL]) + ordered(fused[POOL:], late=True)


def fold(facts: list[dict]) -> list[dict]:
    """One line for the same sentence in several notes, if heading, project and decision are the same as well."""
    first: dict[str, dict] = {}
    for f in facts:
        first.setdefault(f["same"], f)
    return list(first.values())


def rerank(question: str, facts: list[dict], model) -> list[dict]:
    head = {f["id"]: f for f in facts[:RERANK_FACTS]}
    if len(head) < 2:
        return facts
    scores = model.score(question, [index_text(f["project"], f["day"], f["context"], f["text"]) for f in head.values()])
    order = rank.blend(list(head), dict(zip(head, (round(s, rank.DIGITS) for s in scores), strict=True)))
    return [head[i] for i in order] + facts[RERANK_FACTS:]


def group(store: Store, access: Access, facts: list[dict], at: str, k: int, said: dict[str, str] | None = None) -> list[dict]:
    """One result for a note, with its best facts, in the order of the best one."""
    notes: dict[str, list[dict]] = {}
    for f in facts:
        notes.setdefault(f["note_id"], []).append(f)
    top = [found[:FACTS_SHOWN] for found in list(notes.values())[:k]]
    twins = store.twins(access, [f["same"] for found in top for f in found], at)
    out = []
    for found in top:
        f = found[0]
        support = (said or {}).get(f["note_id"], "unchecked")
        out.append({"id": f["note_id"], "facts": [{"id": x["id"], "context": x["context"], "text": x["text"],
                                                   "notes": twins.get(x["same"], [x["note_id"]])} for x in found],
                    "project": f["project"], "decision_key": f["decision_key"], "since": f["since"], "saved_by": f["made_by"],
                    "source_ref": f["source_ref"], "score": f["score"], "support": support, "next": NEXT[support]})
    return out


def search(store: Store, access: Access, question: str, at: str, today: dt.date, *, k: int = 5,
           space: int | None = None, vector: np.ndarray | None = None, unfilled: bool = False, reranker=None, check=None) -> list[dict]:
    """`unfilled`: some facts may not have their vector yet. `check`: a Check of checker.py, when somebody wants one."""
    facts = fold(candidates(store, access, question, at, today, space=space, vector=vector, unfilled=unfilled, every=check is not None))
    if reranker is not None:
        facts = rerank(question, facts, reranker)
    if check is None or not facts:
        return group(store, access, facts, at, k)
    facts, said = check.look(question, facts, lambda middle: store.around(access, middle, AROUND, at))
    there = store.facts(access, [f["id"] for f in facts], at)        # it took a while: what went into the trash meanwhile is not shown
    return group(store, access, [f for f in facts if f["id"] in there], at, k, said)
