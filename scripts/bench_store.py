"""The store alone, without a model: 10,000 facts, 150 questions, after a warm-up, three rounds (the limit: p95 of
each round 50 ms or less).

    uv run python scripts/bench_store.py sqlite [FOLDER]
    uv run python scripts/bench_store.py postgresql://postgres@127.0.0.1:PORT/postgres
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
import time

from own import forget_the_users, new_database

from corpus import Corpus
from helpers import DAY, access
from memdepot import rank, search
from memdepot.store import open_store

LIMIT = 50.0


def spread(ms: list[float]) -> dict:
    ms = sorted(ms)
    return {"p50": round(ms[len(ms) // 2], 1), "p95": round(ms[int(len(ms) * .95)], 1), "max": round(ms[-1], 1)}


def timed(call, *args, **more) -> float:
    began = time.perf_counter()
    call(*args, **more)
    return (time.perf_counter() - began) * 1000


def main(where: str, folder: str | None = None) -> int:
    who, facts = access("ann"), int(os.environ.get("FACTS", "10000"))
    corpus = Corpus(facts)
    questions = corpus.questions(150)
    forget_the_users()
    with tempfile.TemporaryDirectory(dir=folder) as tmp, new_database(where) if where != "sqlite" else contextlib.nullcontext(f"{tmp}/memory.db") as place:
        store = open_store(place)
        load = timed(corpus.load, store, who) / 1000
        space, at = store.maintenance.active_space()["id"], store.now()

        def ask(q, v):
            search.search(store, who, q, at, DAY, space=space, vector=v)
        first = timed(ask, *questions[0])
        for q, v in questions[:50]:
            ask(q, v)
        rounds = [spread([timed(ask, q, v) for q, v in questions]) for _ in range(3)]
        out = {"store": store.name, "facts": facts, "load_s": round(load, 1), "first_search_ms": round(first, 1), "rounds": rounds,
               "words_ms": spread([timed(store.words, who, rank.question_words(q), at, 60, .5) for q, _ in questions]),
               "near_ms": spread([timed(store.near, who, space, v, at, 60) for _, v in questions]),
               "load1": os.getloadavg()[0] if hasattr(os, "getloadavg") else None}
        store.close()
    print(json.dumps(out))
    return 0 if all(r["p95"] <= LIMIT for r in rounds) else 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
