"""The most memory the server ever takes with the local model and 10,000 facts, all asked over the real connection.

    uv run python scripts/bench_memory.py MODELS_FOLDER [FACTS]

Vectors are made up (embedding 10,000 texts would take many minutes and does not change what stays in memory); saving, the last
vectors and every question go through the real model. After one client, eight of them search and save long notes at the same time.
`of_files_mb` is what the system can take back at any time: pages of files, above all of the model's (memory_of.py). The database is a new one
in a temporary folder, whatever MEMDEPOT_DATABASE says."""
from __future__ import annotations

import json
import os
import platform
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import version

from memory_of import end, kinds, mapped, memory
from own import lend_models, new_home

from corpus import Corpus
from memdepot.client import Client
from memdepot.models import MEANING
from memdepot.store import Access, open_store

LIMIT_MB = 1250


def main(models: str, facts: str = "10000") -> int:
    corpus = Corpus(int(facts), dims=MEANING.dims)
    questions = corpus.questions(100)
    with new_home() as home:
        lend_models(home, models)
        store = open_store(home.database)
        person = store.maintenance.person()
        who, m = Access(person, "bench", frozenset({f"me:{person}"}), f"me:{person}"), store.maintenance
        corpus.put(store, who)
        space, at = m.open_space(MEANING.repo, MEANING.revision, MEANING.dims)["id"], 0
        while rows := m.pending(space, 5000):
            m.put_vectors(space, [(n, corpus.vectors[(at + i) % len(corpus.vectors)]) for i, (n, *_) in enumerate(rows)])
            at += len(rows)
        m.activate(space)
        store.close()
        client = Client(home, "bench", patience=60)

        def all_read() -> None:
            """A long note is saved before the model reads it. What that takes belongs to the save."""
            while client.ask("status")["unread"]:
                time.sleep(0.05)
        out = {"system": platform.platform(), "cores": os.cpu_count(), "onnxruntime": version("onnxruntime"), "facts": client.ask("status")["facts"]}
        pid = client.server["pid"]
        out["started"] = memory(pid)
        ms = []
        for q, _ in questions:
            began = time.perf_counter()
            assert client.search(q)["search"] == "words+meaning"
            ms.append(round((time.perf_counter() - began) * 1000))
        out["after_100_searches"] = memory(pid)
        ms.sort()
        out["search_ms"] = {"p50": ms[50], "p95": ms[95]}
        client.save("\n\n".join(corpus.texts[:60]), "one long note")
        for t in corpus.texts[:20]:
            client.save(t + " again", "short notes")
        client.save(" ".join(corpus.texts[:300])[:200_000], "one long decision", decision_key="long")
        all_read()
        out["after_saves"] = memory(pid)

        def busy(number: int) -> None:
            mine = Client(home, f"tool{number}", patience=60)
            for i in range(4):
                mine.search(questions[number * 4 + i][0])
                mine.save("\n\n".join(corpus.texts[number * 100 + i * 20:number * 100 + i * 20 + 20]) + f"\n\ntool {number}", "long notes")
            mine.close()
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(busy, range(8)))
        all_read()
        out["after_eight_at_once"], out["model_file"] = memory(pid), mapped(pid, "model_quantized.onnx")
        if found := kinds(pid):
            out["kinds"] = found
        client.ask("stop")
        client.close()
        with home.lock(wait=60):
            out["most_mb"] = end(pid) or out["after_eight_at_once"]["most_mb"]
            print(json.dumps(out))
    return 0 if out["most_mb"] <= LIMIT_MB else 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
