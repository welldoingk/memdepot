"""Asks the server of a home, and starts it when it is not there.

When the connection breaks, the same request goes out again with the same request id, so nothing is saved twice. After
30 seconds it gives up with an error, whatever it is waiting for; it never waits for ever.
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from multiprocessing import AuthenticationError

from . import files, wire
from .errors import MemdepotError, Said
from .home import Home

PATIENCE = 30.0
OTHER_HOME = 3             # exit code of a server that found another one at the same database
TOO_LATE = 4               # exit code of a server that nobody waits for any more (Home.mark)
ONE_HEAP = ("MallocMaxMagazines", "MallocMaxMediumMagazines")      # what macOS calls them
AFTER = "MEMDEPOT_AFTER"   # tells a server the mark of the moment when it was started
CANNOT = "cannot start: "   # how a server begins the line that says why it gave up
START_AGAIN = 3.0          # seconds a started server gets before another one is started


class Client:
    def __init__(self, home: Home, name: str, command: list[str] | None = None, patience: float = PATIENCE, newest: bool = False):
        """`name` is the label of the tool, fixed when it was connected. `command` starts a server (tests bring their own).
        `newest`: an older server that still understands us is not enough, because it does not know all that will be asked; ours comes then."""
        self.home, self.name, self.patience = home, name, patience
        # -P: never import from the folder we happen to be in
        self.command = command or [sys.executable, "-P", "-m", "memdepot", "serve", "--home", str(home.folder)]
        self.speaks = (wire.PROTOCOL[1] if newest else wire.PROTOCOL[0], wire.PROTOCOL[1])
        self.conn, self.server, self.started, self.child, self.logged = None, None, -START_AGAIN, None, 0
        self._turn = threading.Lock()          # one question at a time: two threads would read parts of each other's answers

    # ------------------------------------------------------------------ requests
    def save(self, text: str, source_ref: str, **more) -> dict:
        return self.ask("save", text=text, source_ref=source_ref, **more)

    def search(self, question: str, **more) -> dict:
        return self.ask("search", question=question, **more)

    def ask(self, op: str, **args) -> dict:
        """Every request goes through here, so this is where a save gets its id: once, before the first try."""
        late = "What was asked may still be done"
        if op == "save":
            args["request_id"] = args.get("request_id") or str(uuid.uuid4())
            late = "The memory may still be saved, only later. " + (
                "Look for it before you save it again: a new request would keep it a second time" if args.get("decision_key") or args.get("replaces") else
                "You can save it again: the same text with the same source and project is not kept twice")
        message, deadline = wire.pack({"id": str(uuid.uuid4()), "op": op, "args": args}), time.monotonic() + self.patience
        if not self._turn.acquire(timeout=max(0, self.patience)):
            raise MemdepotError("unavailable", f"this connection still waits for another answer after {self.patience:g} seconds", "server_busy", seconds=self.patience)
        try:
            return self._ask(op, message, deadline, late)
        finally:
            self._turn.release()

    def _ask(self, op: str, message: bytes, deadline: float, late: str) -> dict:
        while True:
            conn = self._connection(deadline, start=op != "stop")
            if conn is None:
                return {"running": False}
            if op != "stop" and self.server.get("database") != self.home.identity():
                self.close()
                raise MemdepotError("unavailable", f"the memdepot server (pid {self.server.get('pid')}) has another database open than {self.home.database if self.home.is_file else 'the one asked for'};"
                                    " end it with `memdepot stop` and ask again", "server_other_database")
            try:
                wire.send(conn, message, deadline - time.monotonic())
                out = wire.receive(conn, deadline - time.monotonic())
            except TimeoutError as e:
                self.close()
                raise MemdepotError("unavailable", f"no answer from the memdepot server in {self.patience:g} seconds. {late}; see {self.home.log}", "server_no_answer", seconds=self.patience, log=str(self.home.log)) from e
            except (EOFError, OSError):
                self.close()
                continue
            except (MemdepotError, ValueError):
                self.close()
                raise
            if "error" in out:
                said = out["error"]
                raise MemdepotError(said["code"], Said(said["message"], said.get("reason", ""), **said.get("values", {})))
            return out["ok"]

    def close(self) -> None:
        if self.conn:
            self.conn.close()
        self.conn = None

    # ------------------------------------------------------------------ finding the server
    def _refused(self) -> MemdepotError | None:
        """What the server we have started says in its log, when it will not serve this database: trying again would change nothing."""
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError, AssertionError):
            log = self.home.log.read_bytes()
            log = log[self.logged:] if len(log) > self.logged else log         # a long one is begun anew
            for line in reversed(log.decode("utf-8", "replace").splitlines()):
                if CANNOT in line:
                    said = json.loads(line.partition(CANNOT)[2])
                    return MemdepotError(said["code"], Said(said["text"], said["reason"], **said["values"]))
        return None

    def _connection(self, deadline: float, start: bool = True):
        """None when nobody is there and none shall be started."""
        while self.conn is None:
            if time.monotonic() > deadline:
                raise MemdepotError("unavailable", f"the memdepot server does not answer; see {self.home.log}", "server_silent", log=str(self.home.log))
            try:
                self.home.find()
                self.home.check()
                info, key = self.home.info(), self.home.key()
                if info and key:
                    try:
                        self._open(info["address"], key, deadline)
                        break
                    except AuthenticationError as e:
                        raise MemdepotError("unavailable", "another program answers in the place of the memdepot server; nothing was sent to it", "server_foreign") from e
            except PermissionError as e:
                raise MemdepotError("unavailable", f"{e.filename} cannot be trusted: {e.strerror}", "folder_refused", path=str(e.filename), why=str(e.strerror)) from e
            except (EOFError, OSError, ValueError):
                pass
            if not start:
                with self.home.lock() as free:
                    if free:               # and whoever was started before this moment comes too late
                        self.home.publish(None)
                        return None
            elif self.child is not None and self.child.poll() == 1 and (why := self._refused()):
                self.child = None
                raise why
            elif time.monotonic() - self.started > START_AGAIN or (self.child is not None and self.child.poll() in (0, TOO_LATE)):
                with self.home.lock() as free:
                    pass
                if free:                   # the one we started has given up (0: another one was still ending), or is just about to end
                    if self.child is not None:
                        with contextlib.suppress(subprocess.TimeoutExpired):
                            self.child.wait(1)
                        if self.child.returncode == OTHER_HOME:
                            self.child = None
                            raise MemdepotError("unavailable", f"a memdepot server of another home has this database open; see {self.home.log}", "server_other_home", log=str(self.home.log))
                    self.logged = self.home.log.stat().st_size if self.home.log.exists() else 0
                    self.child = launch(self.command, self.home)
                    self.started = time.monotonic()
            time.sleep(0.03)
        return self.conn

    def _open(self, address: str, key: bytes, deadline: float) -> None:
        def left() -> float:
            return min(wire.PROOF_SECONDS, deadline - time.monotonic())
        files.check_socket(address)
        conn = wire.reach(address, left())
        try:
            wire.prove(conn, key, server=False, seconds=left())
            self.server = wire.receive(conn, left())
            old = self.speaks[0] > self.server["protocol"][1]          # it speaks nothing we still know: it may finish, then ours comes
            if not old:                                                  # a newer one is left alone, whatever we would like
                wire.common(self.server["protocol"], self.speaks)
            wire.send(conn, {"protocol": self.speaks, "client": self.name, "retire": old}, left())
            if old:
                raise EOFError
        except BaseException:
            conn.close()
            raise
        self.conn = conn


def launch(command: list[str], home: Home) -> subprocess.Popen:
    """A server that goes on when the tool that started it ends."""
    quiet = {"env": {**os.environ, AFTER: home.mark(), **({"MEMDEPOT_DATABASE": home.trial} if home.trial else {})}, "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "cwd": home.folder}
    if sys.platform == "darwin":           # or malloc has a heap for every core, and keeps in each what was used once (models.one_heap)
        for name in ONE_HEAP:
            quiet["env"].setdefault(name, "1")
    if sys.platform != "win32":
        return subprocess.Popen(command, start_new_session=True, **quiet)
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    try:                                   # a tool may end all it has started when it ends; ask to be left out of that
        return subprocess.Popen(command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **quiet)
    except PermissionError:
        return subprocess.Popen(command, creationflags=flags, **quiet)
