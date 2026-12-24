"""A memdepot server that kills itself around commits, as often as KILLS says: odd times just before the commit, even
times right after it, when the saver has not heard yet. Then it stays. Vectors come from FakeModel.

    python crashing_server.py HOME KILLS EVERY"""
from __future__ import annotations

import contextlib
import os
import random
import signal
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from helpers import FakeModel  # noqa: E402

from memdepot import server  # noqa: E402
from memdepot.store import base  # noqa: E402

ONCE = threading.Lock()


def die(note: Path, how: str) -> None:
    if not ONCE.acquire(blocking=False):        # another thread is already at it
        threading.Event().wait()
    with note.open("a") as f:
        f.write(how)
    os.kill(os.getpid(), signal.SIGKILL) if hasattr(signal, "SIGKILL") else os._exit(9)


def main(home: str, kills: int, every: int) -> int:
    note, real = Path(home) / "deaths", server.open_store

    def open_store(*args, **more):
        store = real(*args, **more)
        deaths = len(note.read_text()) if note.exists() else 0         # we are the one server now: nobody else adds to it
        left = random.Random(deaths).randint(1, every)
        write = store._write

        @contextlib.contextmanager
        def dying(scope):
            nonlocal left
            with write(scope) as tx:
                yield tx
                if isinstance(tx, base.Tx) and scope is not None:
                    left -= 1
                    if left == 0 and deaths % 2 == 0:
                        die(note, "b")
            if scope is not None and left == 0:
                die(note, "a")
        if deaths < kills:
            store._write = dying
        return store
    server.open_store = open_store
    return server.main(home, idle=20, models=lambda _: FakeModel())


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], int(sys.argv[2]), int(sys.argv[3])))
