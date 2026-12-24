"""How long a tool waits for a save when the local model is there, and from when on the memory is found by its meaning.

    uv run python scripts/bench_waits.py MODELS_FOLDER [FOLDER_ON_A_REAL_DISK]

One client over the real connection, nobody else, and the model is in memory already: 60 short memories one after the other, then longer
notes, and 100 questions to the 140 or so facts that are there by then. Then 120 facts that wait for the model, to see how long a store takes that gets its first model, or another one. The texts are made
up, of words that no model knows, and take it about twice as long as real ones of the same length."""
from __future__ import annotations

import json
import sys
import time

from own import lend_models, new_home

from corpus import Corpus
from memdepot.client import Client
from memdepot.store import Access, open_store


def main(models: str, folder: str | None = None) -> int:
    corpus, out = Corpus(3000, dims=8), {}
    texts = corpus.texts
    with new_home(folder) as home:
        lend_models(home, models)
        client = Client(home, "bench", patience=60)

        def filled() -> None:
            while client.ask("status")["unread"]:
                time.sleep(0.01)

        def save(text: str) -> tuple[float, float, str]:
            began = time.perf_counter()
            said = client.save(text, "bench")["meaning"]
            waited = time.perf_counter() - began
            filled()
            return round(waited * 1000, 1), round((time.perf_counter() - began) * 1000, 1), said
        save("the first one, so that the model is read")
        for name, some in (("short", texts[:60]), ("two_paragraphs", ["\n\n".join(texts[i:i + 2]) for i in range(100, 140, 2)])):
            found = [save(t) for t in some]
            waited, by_meaning = (sorted(x[i] for x in found) for i in (0, 1))
            out[name] = {"characters": sum(map(len, some)) // len(some), "vectors_at_once": sum(x[2] == "ready" for x in found), "of": len(some),
                         "save_ms": {"p50": waited[len(some) // 2], "p95": waited[int(len(some) * .95)], "longest": waited[-1]},
                         "until_found_by_meaning_ms": {"p50": by_meaning[len(some) // 2], "p95": by_meaning[int(len(some) * .95)]}}
        for facts in (8, 30):
            out[f"{facts}_facts_ms"] = dict(zip(("save", "until_found_by_meaning"), save("\n\n".join(texts[facts * 10:facts * 11])), strict=False))
        out["facts"], ms = client.ask("status")["facts"], []
        for question, _ in corpus.questions(100):
            began = time.perf_counter()
            assert client.search(question)["search"] == "words+meaning"
            ms.append(round((time.perf_counter() - began) * 1000))
        out["search_ms"] = {"p50": sorted(ms)[50], "p95": sorted(ms)[95]}
        client.ask("stop")
        with home.lock(wait=60):
            store = open_store(home.database)
            person = store.maintenance.person()
            Corpus(120, seed=5, dims=8).put(store, Access(person, "bench", frozenset({f"me:{person}"}), f"me:{person}"))
            store.close()
        waiting = client.ask("status")["unread"]
        client.search("wake up")
        began, before = time.perf_counter(), client.ask("status")["unread"]
        filled()
        out["filling"] = {"facts": waiting, "a_second": round(before / (time.perf_counter() - began), 1)}
        client.ask("stop")
        client.close()
        with home.lock(wait=60):
            print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
