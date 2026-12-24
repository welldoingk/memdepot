"""Eight programs save at the same time through the one server.

    uv run python scripts/bench_saves.py --disk real --folder ON_A_REAL_DISK [--seconds 40] [--models FOLDER]
    uv run python scripts/bench_saves.py --disk memory --folder /dev/shm
    ... --postgres postgresql://postgres@127.0.0.1:PORT/postgres        # makes a database of its own there and drops it

Nothing may be missing. On a real disk 95 of 100 saves take a quarter of a second or less; the longest one is
measured and written down, but a disk that stands still for seconds is not ours to pass or fail. In memory, where only the
code counts, the longest one takes a second or less. The time is what the program waits: sending, waiting for its turn,
writing, the answer. Every program saves again as soon as it has its answer, far more than eight people do."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

from own import lend_models, new_home

from corpus import Corpus
from memdepot.client import Client
from memdepot.home import Home

P95_ON_DISK, LONGEST_IN_MEMORY = 250.0, 1000.0


def child(home: str, number: int, seconds: float, begin: float) -> None:
    texts = Corpus(3000, seed=number).texts
    client = Client(Home(home), f"tool{number}")
    client.ask("status")
    time.sleep(max(0.0, begin - time.time()))
    out, end = [], time.monotonic() + seconds
    i = 0
    while time.monotonic() < end:
        began = time.perf_counter()
        client.save(f"{texts[i % len(texts)]} (tool{number}, {i})", "bench")
        out.append((round((time.perf_counter() - began) * 1000, 1), round(time.time() - begin, 1)))
        i += 1
    print(json.dumps(out))


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--disk", choices=("real", "memory"), default="real", help="what --folder, or the PostgreSQL server, lies on")
    p.add_argument("--folder")
    p.add_argument("--postgres")
    p.add_argument("--seconds", type=float, default=40)
    p.add_argument("--clients", type=int, default=8)
    p.add_argument("--models")
    p.add_argument("--child", nargs=4)
    a = p.parse_args()
    if a.child:                             # MEMDEPOT_DATABASE is what the parent made
        child(a.child[0], int(a.child[1]), float(a.child[2]), float(a.child[3]))
        return 0
    with new_home(a.folder, a.postgres) as home:
        if a.models:
            lend_models(home, a.models)
        client = Client(home, "bench")
        before, begin = client.ask("status"), time.time() + 3
        assert before["notes"] == 0
        running = [subprocess.Popen([sys.executable, __file__, "--child", str(home.folder), str(i), str(a.seconds), str(begin)], stdout=subprocess.PIPE)
                   for i in range(a.clients)]
        saves = sorted(tuple(x) for r in running for x in json.loads(r.communicate(timeout=a.seconds + 90)[0]))
        ms = [x for x, _ in saves]
        after = client.ask("status")
        client.ask("stop")
        client.close()
        with home.lock(wait=60):
            pass
        p95 = ms[int(len(ms) * .95)]
        fast = p95 <= P95_ON_DISK if a.disk == "real" else ms[-1] <= LONGEST_IN_MEMORY
        ok = fast and after["notes"] == len(ms) and after["pid"] == before["pid"]
        print(json.dumps({"store": after["store"], "meaning": after["meaning"], "disk": a.disk, "clients": a.clients, "seconds": a.seconds, "saves": len(ms),
                          "missing": len(ms) - after["notes"], "ms": {"p50": ms[len(ms) // 2], "p95": p95, "p99": ms[int(len(ms) * .99)], "longest": ms[-1]},
                          "passed": ok, "slowest_ms_at_s": saves[:-6:-1],
                          "load1": os.getloadavg()[0] if hasattr(os, "getloadavg") else None}))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
