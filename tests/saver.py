"""One client process: saves through the server and writes down only what it was told is saved.

    python saver.py HOME COMMAND_JSON LOG NAME COUNT [KEY [now]]"""
from __future__ import annotations

import datetime as dt
import json
import sys
import time

from memdepot.client import Client
from memdepot.home import Home


def main(home, command, log, name, count, key=None, when=None) -> None:
    client = Client(Home(home), name, command=json.loads(command) or None)
    with open(log, "a", buffering=1, encoding="utf-8") as out:
        for i in range(int(count)):
            more = {"decision_key": key} if when else {"decision_key": key, "valid_from": (dt.datetime(2026, 1, 1) + dt.timedelta(minutes=2 * i + (name[-1] == "1"))).isoformat()} if key else {}
            text = f"{name} says number {i} on 2026-01-{i % 28 + 1:02d}: word{name}x{i} 기억 {i}"
            began = time.perf_counter()
            answer = client.save(text, "saver", **more)
            out.write(json.dumps({"id": answer["id"], "facts": answer["facts"], "created": answer["created"], "text": text, "ms": round((time.perf_counter() - began) * 1000, 2)}) + "\n")
    client.close()


if __name__ == "__main__":
    main(*sys.argv[1:])
