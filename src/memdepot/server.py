"""The one server of a database. Clients start it when it is not there; it ends when nobody has asked for a while.

A connection answers one request after the other; who wants several at once opens several. The tools' own protocol is not
known here: that is mcp.py, one small process for each tool.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import signal
import sys
import threading
import time
import traceback
from multiprocessing import AuthenticationError
from multiprocessing.connection import Listener

from . import __version__, wire
from . import models as local_models
from .backup import before_upgrade, daily, tidy
from .checker import Checker
from .client import AFTER, CANNOT, OTHER_HOME, TOO_LATE
from .errors import MemdepotError
from .home import Home
from .service import Memory, find_models
from .store import Access, open_store

IDLE_SECONDS = 15 * 60
FILLING_SECONDS = 6 * 3600 # a server that nobody asks goes on that long with vectors that are missing: 10,000 facts take half an hour, or two on a slow computer
HOUSEKEEPING_SECONDS = 60
HOLD_SECONDS = 5           # how often the lock in the database is looked at
ANSWER_SECONDS = 30        # for a client to take its answer
LOG_BYTES = 1 << 20
log = logging.getLogger("memdepot")

SAVE = ("text", "source_ref", "request_id", "project", "decision_key", "valid_from", "replaces", "facts")
ARGUMENTS = {"save": SAVE, "search": ("question", "k", "as_of"), "read": ("id", "before", "facts_from"), "status": (), "stop": (),
             # for a person's commands only: mcp.py does not know them
             "forget_plan": ("id", "version", "whole"), "forget": ("id", "approval", "version"), "trashed": ("whole",), "unforget": ("id",),
             "purge_plan": ("id", "whole"), "purge": ("id", "approval"), "decisions": (), "check_index": (), "try_model": (), "try_check": (),
             "browse": ("project", "made_by", "kind", "state", "since", "until", "before", "limit"), "groups": ()}
SHOWN = 300                # characters of a text in a list; `whole` asks for all of it


class Server:
    def __init__(self, home: Home, memory: Memory, idle: float = IDLE_SECONDS):
        home.check()
        self.home, self.memory, self.idle = home, memory, idle
        self.key = home.key(make=True)      # read once: who can change the file later still does not get in
        memory.store.maintenance.person()   # made now, not by the first who asks
        self.identity = home.identity()     # of the file that is open, not of what may lie there later
        self.running, self.last = 0, time.monotonic()
        self.count = threading.Condition()
        self.ending = threading.Event()
        self.wake = threading.Event()       # there is work for the housekeeping
        self.asked, self.looked = 1, 0      # how often vectors may have been missing, and up to which of these somebody has looked. 1: from before

    def _more(self) -> None:
        """Vectors are missing. Counted here and not when they are being made: the housekeeping may be busy with something else for long."""
        with self.count:
            self.asked += 1
        self.wake.set()

    def _filling(self) -> bool:
        return self.looked < self.asked or self.memory.filling

    # ------------------------------------------------------------------ requests
    def access(self, client: str) -> Access:
        """A personal store has one person and one scope. The tool only brings its label."""
        person = self.memory.store.maintenance.person()
        scope = f"me:{person}"
        return Access(person, client, frozenset({scope}), scope)

    def answer(self, client: str, op: str, args: dict) -> dict:
        if op not in ARGUMENTS or not isinstance(args, dict) or set(args) - set(ARGUMENTS[op]):
            raise MemdepotError("bad_request", "no such request", "no_such_request")
        who = self.access(client)
        listed = (lambda x: x) if args.get("whole") is True else self._short
        try:
            if op == "save":
                if not args.get("request_id"):          # made here it would be another one when the client asks again
                    raise MemdepotError("bad_request", "a save needs a request id, the same one when it is sent again", "request_id_missing")
                out = self.memory.save(who, **args)
                if out.get("meaning") == "pending":
                    self._more()
                return out
            if op == "search":
                return self.memory.search(who, args.pop("question", ""), **args)
            if op == "read":
                return self.memory.store.read(who, args.get("id"), args.get("before"), args.get("facts_from", 0))
            if op == "forget_plan":
                return listed(self.memory.forget_plan(who, args.get("id"), args.get("version") is True))
            if op == "forget":
                return self.memory.forget(who, args.get("id"), args.get("approval"), args.get("version") is True)
            if op == "trashed":
                return {"notes": listed(self.memory.store.trashed(who))}
            if op == "unforget":
                out = self.memory.unforget(who, args.get("id"))
                self._more()
                return out
            if op == "purge_plan":
                return listed(self.memory.store.purge_plan(who, args.get("id")))
            if op == "purge":
                return self.memory.store.purge(who, args.get("id"), args.get("approval"))
            if op == "check_index":
                return {"right": self.memory.store.maintenance.check_index()}
            if op == "try_model":
                return self.memory.try_model()
            if op == "try_check":
                return {"check": self.memory.checker.test() if self.memory.checker else None}
            if op == "browse":
                return self._short(self.memory.store.browse(who, **args, shown=SHOWN))
            if op == "groups":
                return self.memory.store.groups(who)
            if op == "decisions":
                return {"decisions": [self._short(d) for d in self.memory.store.decisions(who, 10)]}
        except TypeError as e:              # an argument is missing or of another kind
            raise MemdepotError("bad_request", "an argument is missing or of the wrong kind", "argument_wrong") from e
        if op == "stop":
            self.ending.set()
        return {"version": __version__, "pid": os.getpid(), "store": self.memory.store.name, **self.memory.store.counts(who),
                "trashed": len(self.memory.store.trashed(who)), **self.memory.meaning(),
                **({"check": check} if self.memory.checker and (check := self.memory.checker.state()) else {})}

    @classmethod
    def _short(cls, x):
        """Long texts cut, all the way down."""
        if isinstance(x, dict):
            return {k: v[:SHOWN] + "…" if k == "text" and isinstance(v, str) and len(v) > SHOWN else cls._short(v) for k, v in x.items()}
        return [cls._short(v) for v in x] if isinstance(x, list) else x

    def serve(self, conn) -> None:
        """One connection, on its own thread."""
        with contextlib.suppress(EOFError, OSError, AuthenticationError, ValueError, KeyError, TypeError, MemdepotError), conn:
            wire.prove(conn, self.key, server=True)
            wire.send(conn, {"protocol": wire.PROTOCOL, "version": __version__, "pid": os.getpid(), "database": self.identity}, wire.PROOF_SECONDS)
            hello = wire.receive(conn, wire.PROOF_SECONDS)
            if hello.get("retire") is True and hello["protocol"][0] > wire.PROTOCOL[1]:      # only somebody newer may ask for that
                log.info("a newer memdepot takes over")
                self.ending.set()
                return
            wire.common(hello["protocol"])
            client = str(hello["client"])[:100]
            while True:
                message = wire.receive(conn)
                with self.count:
                    if self.ending.is_set():
                        return              # not begun: the client asks the next server
                    self.running, self.last = self.running + 1, time.monotonic()
                try:
                    out = self._outcome(client, message)
                    try:
                        data = wire.pack({"id": message.get("id"), **out})
                    except MemdepotError:   # search and read hand out pages; this is for what no page can make smaller
                        data = wire.pack({"id": message.get("id"), "error": {"code": "bad_request", "message": "the answer is too large; ask for less", "reason": "answer_too_large"}})
                    wire.send(conn, data, ANSWER_SECONDS)
                finally:
                    with self.count:
                        self.running, self.last = self.running - 1, time.monotonic()
                        self.count.notify_all()

    def _outcome(self, client: str, message: dict) -> dict:
        try:
            return {"ok": self.answer(client, message.get("op"), message.get("args") or {})}
        except MemdepotError as e:
            return {"error": {"code": e.code, "message": e.message, "reason": e.message.reason, "values": e.message.values}}
        except Exception as e:              # where, not what: a message could hold a memory
            places = " < ".join(f"{f.name}:{f.lineno}" for f in reversed(traceback.extract_tb(e.__traceback__)))
            log.error("%s in %s: %s", type(e).__name__, message.get("op"), places)
            return {"error": {"code": "internal", "message": "memdepot made a mistake; see server.log", "reason": "mistake"}}

    # ------------------------------------------------------------------ life
    def run(self) -> None:
        address = self.home.new_address()
        accepting = threading.Thread(target=self._accept, args=(Listener(address, wire.FAMILY, backlog=64),), daemon=True)
        housekeeping = threading.Thread(target=self._housekeeping, daemon=True)
        accepting.start()
        housekeeping.start()
        self.home.publish({"address": address, "pid": os.getpid(), "version": __version__})
        log.info("serving, pid %s", os.getpid())
        held = time.monotonic()
        while not self.ending.wait(min(1.0, self.idle / 4)):
            if time.monotonic() - held > HOLD_SECONDS:
                if not self.memory.store.hold(wait=HOLD_SECONDS):
                    log.error("the lock in the database is lost")
                    self.ending.set()
                held = time.monotonic()
            with self.count:
                if not self.running and time.monotonic() - self.last > (max(self.idle, FILLING_SECONDS) if self._filling() else self.idle):
                    self.ending.set()
        # everything that is ours ends before this returns, and with it the lock: from then on the next server is there
        self.home.publish(None)
        for _ in range(50):                 # accept() has no time limit and does not notice a closed socket: knock
            with contextlib.suppress(OSError):
                wire.reach(address, 1).close()
            accepting.join(0.2)
            if not accepting.is_alive():
                break
        with self.count:
            self.count.wait_for(lambda: not self.running, 30)
        self.wake.set()
        housekeeping.join(30)
        self.memory.store.close()
        log.info("ended")

    def _accept(self, listener: Listener) -> None:
        with listener:                      # which also removes the socket
            while not self.ending.is_set():
                try:
                    conn = listener.accept()    # without the key here: a client that says nothing must not stop the others
                except OSError:
                    time.sleep(0.05)
                    continue
                if self.ending.is_set():
                    conn.close()
                    return
                threading.Thread(target=self.serve, args=(conn,), daemon=True).start()

    def _housekeeping(self) -> None:
        checked = cleaned = None
        while not self.ending.is_set():
            self.wake.clear()
            try:                            # first: the day may have been missed, and what follows deletes
                daily(self.home)
            except Exception as e:
                log.error("the backup of today: %s", type(e).__name__)
            today = time.strftime("%Y-%m-%d")
            if checked != today:
                checked = today             # not every minute when it fails: with very many memories it takes some seconds
                try:
                    self.memory.store.maintenance.check_daily(today)
                except Exception as e:
                    log.error("checking the tables for searching: %s", type(e).__name__)
            asked = self.asked              # what is saved from here on may come too late for this round
            try:
                self.memory.fill_vectors(stop=self.ending.is_set)
            except Exception as e:
                log.error("filling vectors: %s", type(e).__name__)
            self.looked = asked             # also when the model does not work: nobody stays up for that
            try:                            # what cannot be done now is tried again in the next round
                self.memory.store.maintenance.clean_up(daily=cleaned != today)
                cleaned = today
            except Exception as e:
                log.error("cleaning up: %s", type(e).__name__)
            self.wake.wait(HOUSEKEEPING_SECONDS)


def main(folder: str | None = None, idle: float = IDLE_SECONDS, models=None) -> int:
    os.umask(0o077)
    local_models.one_heap()
    after = os.environ.pop(AFTER, None)
    home = Home(folder)
    try:
        home.check()
    except PermissionError as e:
        print(f"memdepot: {e.filename} cannot be trusted: {e.strerror}", file=sys.stderr)
        return 1
    # a client that looks whether a server is there holds the lock for a moment
    with home.lock(wait=0.25) as ours:
        if not ours:                        # somebody else serves this database already
            return 0
        if after is not None and after != home.mark():
            return TOO_LATE
        if home.log.exists() and home.log.stat().st_size > LOG_BYTES:
            home.log.unlink()
        logging.basicConfig(filename=home.log, level=logging.INFO, format="%(asctime)s %(message)s")
        try:
            tidy(home)
            before_upgrade(home)
            store = open_store(home.database, removed_log=home.removed_log, own=2)      # a server that was killed may still have it for a moment
            local = models(home.models) if models else find_models(home.models, rerank=home.settings().get("rerank") is True)
            wanted = local_models.MEANING
            wrong = local is None and not models and local_models.there(home.models, wanted)
            memory = Memory(store, local, trouble=local_models.WRONG.format(wanted.repo) if wrong else "", checker=Checker(home))
            if not local and memory.meaning().get("why"):
                log.warning("no search by meaning: %s", memory.meaning()["why"])
            server = Server(home, memory, idle)
        except Exception as e:
            if isinstance(e, MemdepotError) and e.code == "taken":
                log.error("a server of another home has this database open")
                return OTHER_HOME
            if isinstance(e, MemdepotError):       # whoever has started this one reads it, and says it (Client._refused)
                log.error("%s%s", CANNOT, json.dumps({"code": e.code, **e.message.told()}))
                return 1
            # a database's own message can hold a value of a row
            told = json.dumps(str(e))[:300] if isinstance(e, OSError) or type(e).__name__ in ("OperationalError", "CantOpenError", "NotADBError") else ""
            log.error("%s%s %s", CANNOT, type(e).__name__, told)
            return 1
        with contextlib.suppress(ValueError):
            signal.signal(signal.SIGTERM, lambda *_: server.ending.set())
        server.run()
    return 0
