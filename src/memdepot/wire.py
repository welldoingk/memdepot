"""How a client and the server talk: a Unix socket or a named pipe of this user, both sides prove that they know the key,
then JSON as bytes. Nothing is ever unpickled. Everything but waiting for the next request has a time limit, also in the
middle of a message."""
from __future__ import annotations

import contextlib
import json
import os
import socket
import sys
import threading
from multiprocessing.connection import Client, Connection, answer_challenge, deliver_challenge

from .errors import MemdepotError

PROTOCOL = (5, 6)          # oldest and newest this program speaks. Another number whenever server.ARGUMENTS or an answer changes
FAMILY = "AF_PIPE" if sys.platform == "win32" else "AF_UNIX"
MAX_BYTES = 16 << 20
PROOF_SECONDS = 10


def within(seconds: float | None, conn: Connection | None, act, late=None):
    """act(), or TimeoutError and a closed connection. The connections of the standard library have no limit for the rest of
    a message that has begun, so somebody else waits. `late` gets what came too late."""
    if seconds is None:
        return act()
    out: list[tuple] = []
    given_up = threading.Event()

    def run():
        try:
            out.append((act(), None))
        except BaseException as e:
            out.append((None, e))
        if given_up.is_set() and late is not None and out[0][1] is None:
            late(out[0][0])
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(max(0.0, seconds))
    if t.is_alive():
        given_up.set()
        if conn is not None:
            _cut(conn, t)
        raise TimeoutError("no answer in time")
    value, error = out[0]
    if error is not None:
        raise error
    return value


def _cut(conn: Connection, waiting: threading.Thread) -> None:
    with contextlib.suppress(OSError):
        if FAMILY == "AF_UNIX":            # closing alone does not wake who reads
            with socket.socket(fileno=os.dup(conn.fileno())) as s:
                s.shutdown(socket.SHUT_RDWR)
            waiting.join(1)
        conn.close()


def reach(address: str, seconds: float) -> Connection:
    return within(seconds, None, lambda: Client(address, FAMILY), late=lambda conn: conn.close())


def prove(conn: Connection, key: bytes, server: bool, seconds: float = PROOF_SECONDS) -> None:
    """Both ways. Nothing but the proof has been sent when this fails."""
    def talk():
        for step in (deliver_challenge, answer_challenge) if server else (answer_challenge, deliver_challenge):
            step(conn, key)
    within(seconds, conn, talk)


def pack(message: dict) -> bytes:
    try:
        data = json.dumps(message, ensure_ascii=False).encode()
    except (UnicodeEncodeError, TypeError, ValueError) as e:
        raise MemdepotError("bad_request", "this cannot be written as JSON", "not_json") from e
    if len(data) > MAX_BYTES:
        raise MemdepotError("bad_request", f"this is larger than {MAX_BYTES >> 20} MB", "too_large", megabytes=MAX_BYTES >> 20)
    return data


def send(conn: Connection, message: dict | bytes, seconds: float | None = None) -> None:
    data = message if isinstance(message, bytes) else pack(message)
    within(seconds, conn, lambda: conn.send_bytes(data))


def receive(conn: Connection, seconds: float | None = None) -> dict:
    try:
        data = within(seconds, conn, lambda: conn.recv_bytes(MAX_BYTES))
    except OSError as e:
        if "message length" in str(e):     # not a broken connection: the same would come again
            raise MemdepotError("bad_request", "the answer is larger than this program takes; ask for less", "answer_too_large") from e
        raise
    out = json.loads(data)
    if not isinstance(out, dict):
        raise ValueError("not a message")
    return out


def common(theirs: list[int], ours: tuple[int, int] | None = None) -> int:
    """The newest protocol both speak."""
    ours = ours or PROTOCOL
    low, high = max(ours[0], theirs[0]), min(ours[1], theirs[1])
    if low > high:
        raise MemdepotError("unavailable", "the memdepot server and this tool have different versions; restart the tool", "versions_differ")
    return high
