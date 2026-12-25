"""The folder of one memdepot, and what a server and its clients need to find and trust each other.

There is one server for a database, not for a folder: its files lie beside the database (`memory.db.server.lock`), and two
homes that name the same file meet there."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

from . import files, masked
from .errors import MemdepotError

POSTGRES = ("postgresql://", "postgres://")
SOCKET_PATH = 100          # bytes; macOS allows 104 for a Unix socket


def default_home() -> Path:
    if path := os.environ.get("MEMDEPOT_HOME"):
        return Path(path)
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "memdepot"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/memdepot"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "memdepot"


_keeping = threading.Lock()              # two threads of one program that each change a setting


class Home:
    def __init__(self, folder: str | Path | None = None, find: bool = True, database: str | None = None):
        """`find=False`: without a database. For what has to be possible also when nobody can tell where it is. `database`: this one, whatever
        is chosen: to try it out before it is."""
        self.trial = database
        self.folder = Path(folder or default_home()).absolute()
        files.private_folder(self.folder)
        self.models = self.folder / "models"
        self._settings, self._made = self.folder / "settings.json", self.folder / "tools.json"
        if find:
            self.find()

    # ------------------------------------------------------------------ what a person has chosen
    def settings(self) -> dict:
        """What is wrong in it is an error: it may name the database, and another one, with nothing in it, would be worse."""
        found = self._json(self._settings)
        chosen = found.get("database", "")
        if not isinstance(chosen, str) or (chosen and not chosen.startswith(POSTGRES) and not Path(chosen).is_absolute()):
            raise MemdepotError("unavailable", f'"database" in {self._settings} is not the whole path of a file; correct it, or delete it and run memdepot setup --database again', "setting_database", file=str(self._settings))
        return found

    @staticmethod
    def _json(path: Path) -> dict:
        try:
            found = json.loads(files.read_private(path) or b"{}")
        except ValueError:
            found = None
        if not isinstance(found, dict):
            raise MemdepotError("unavailable", f"{path} cannot be read; correct it, or delete it and run memdepot setup again", "file_unreadable", file=str(path))
        return found

    def keep(self, **changes) -> None:
        """None takes a setting away."""
        with _keeping:
            files.write_private(self._settings, json.dumps({k: v for k, v in {**self.settings(), **changes}.items() if v is not None}, indent=1), last=True)
        self.find()

    # ------------------------------------------------------------------ what this home has made in the files of the tools (tools.py)
    def is_here(self, folder) -> bool:
        """Is this the folder of this home, in whatever way it is written?"""
        return isinstance(folder, str) and bool(folder) and os.path.normcase(os.path.realpath(folder)) == os.path.normcase(os.path.realpath(self.folder))

    def _tools(self) -> dict:
        """It says which home has written it. One that was copied here from another home says nothing: neither what is ours, nor what
        somebody has agreed to."""
        found = {"made": {}, "decisions": [], **self._json(self._made)}
        if not isinstance(found["made"], dict) or not isinstance(found["decisions"], list):
            raise MemdepotError("unavailable", f"{self._made} cannot be read; correct it, or delete it and run memdepot setup again", "file_unreadable", file=str(self._made))
        return found if self.is_here(found.get("home")) else {"made": {}, "decisions": []}

    def _change_tools(self, change: Callable[[dict], dict]) -> None:
        """The only way to write it. From reading to replacing under one lock: two commands at once would each bring back what the
        other one has just taken away."""
        fd = files.open_private(self._made.with_name("tools.json.lock"), os.O_RDWR | os.O_CREAT)
        try:
            deadline = time.monotonic() + 10
            while not files.try_lock(fd):
                if time.monotonic() > deadline:
                    raise MemdepotError("unavailable", f"another program keeps {self._made} locked; try again", "file_locked", file=str(self._made))
                time.sleep(0.01)
            there = self._tools()
            if (new := {**there, **change(there)}) != there:
                files.write_private(self._made, json.dumps({**new, "home": str(self.folder)}, indent=1), last=True)
        finally:
            os.close(fd)

    def made(self) -> dict[str, dict]:
        """By file: our entry in it, as it was when it was made."""
        return self._tools()["made"]

    def keep_made(self, file: str, entry: dict | None) -> None:
        self._change_tools(lambda there: {"made": {k: v for k, v in {**there["made"], file: entry}.items() if v is not None}})

    def told_decisions(self) -> list[str]:
        """The tools whose model may read the text of the current decisions at every start. Somebody has said so for each. What the
        hook hands out and what status says about it are both this list, and nothing else."""
        return self._tools()["decisions"]

    def tell_decisions(self, tool: str, yes: bool) -> None:
        self._change_tools(lambda there: {"decisions": sorted({*map(str, there["decisions"]), tool} - (set() if yes else {tool}))})

    # ------------------------------------------------------------------ where the database is
    def find(self) -> None:
        """Where the database is. Again before every new connection: it can be chosen anew while a tool runs."""
        chosen = self.settings().get("database")
        given = self.trial or os.environ.get("MEMDEPOT_DATABASE") or chosen or str(self.folder / "memory.db")
        self.is_file = not given.startswith(POSTGRES)
        if self.is_file:                   # links lead to the same place
            files.private_folder(Path(given).absolute().parent)
            self._base = Path(given).absolute().resolve()
            self.database, self.removed_log = str(self._base), None                     # the store puts it beside the file
        else:                              # the server also takes a lock in the database: another home may name it, too
            self._base = self.folder / f"postgres-{hashlib.sha256(given.encode()).hexdigest()[:12]}"
            self.database, self.removed_log = given, self._beside("removed.jsonl")
        self.log = self._beside("server.log")
        self._lock, self._key, self._info, self._socket = (self._beside(f"server.{x}") for x in ("lock", "key", "json", "socket"))

    @property
    def shown(self) -> str:
        """The database, as it may be said to somebody."""
        return self.database if self.is_file else masked.address(self.database)

    def _beside(self, name: str) -> Path:
        return self._base.with_name(f"{self._base.name}.{name}")

    def check(self) -> None:
        """PermissionError when somebody else could put a database, a key or a server of theirs in the place of ours."""
        for folder in {self.folder, self._base.parent}:
            files.check_folder(folder)

    def identity(self) -> str | None:
        """Which database this is, as the server and a client see it. Not its name: a folder can be copied while its server
        runs, and a file can be put in the place of the open one."""
        if not self.is_file:
            return self._base.name
        try:
            info = os.stat(self.database)
        except FileNotFoundError:
            return None
        return f"{info.st_dev}-{info.st_ino}"

    # ------------------------------------------------------------------ one server
    @contextlib.contextmanager
    def lock(self, wait: float = 0.0):
        """Yields True while this process is the server. The system lets go of the lock when the process ends, however it ends."""
        fd = files.open_private(self._lock, os.O_RDWR | os.O_CREAT)
        deadline = time.monotonic() + wait
        try:
            while not (held := files.try_lock(fd)) and time.monotonic() < deadline:
                time.sleep(0.02)
            yield held
        finally:
            os.close(fd)

    def key(self, make: bool = False) -> bytes | None:
        """The secret both sides must know. Made by the first server."""
        if make and not self._key.exists():
            files.write_private(self._key, secrets.token_hex(32), last=True)
        return files.read_private(self._key, secret=True)

    # ------------------------------------------------------------------ where it listens
    def new_address(self) -> str:
        """Another one for every server: one that ends late cannot take the place of the next one away."""
        if not files.POSIX:
            return rf"\\.\pipe\memdepot-{secrets.token_hex(16)}"
        base = self._base
        if len(os.fsencode(self._beside("12345678.sock"))) > SOCKET_PATH:
            private = Path(tempfile.gettempdir()) / f"memdepot-{os.getuid()}"
            private.mkdir(mode=0o700, exist_ok=True)
            if private.is_symlink() or private.stat().st_mode & 0o077:
                raise PermissionError(1, "it is not a private folder", str(private))
            files.check_folder(private)
            base = private / hashlib.sha256(os.fsencode(self._base)).hexdigest()[:16]
        # A server that was killed left its socket. We hold the lock, so it is gone; and it wrote down which one was its own.
        last = (files.read_private(self._socket) or b"").decode("utf-8", "replace")
        if re.fullmatch(re.escape(str(base)) + r"\.[0-9a-f]{8}\.sock", last) and files.is_socket(last):
            Path(last).unlink(missing_ok=True)
        address = str(base.with_name(f"{base.name}.{secrets.token_hex(4)}.sock"))
        files.write_private(self._socket, address)             # before it is there: a stop in between leaves nothing unknown
        return address

    def publish(self, info: dict | None) -> None:
        """Never the same text twice: mark() tells one server, and one end of a server, from the next."""
        files.write_private(self._info, json.dumps(info or {"ended": secrets.token_hex(8)}))

    def mark(self) -> str:
        """Changes whenever a server is there or has ended. A server that was started for somebody who has been served by
        another one meanwhile, or after whom somebody said "stop", sees by it that nobody waits for it any more."""
        return hashlib.sha256(files.read_private(self._info) or b"").hexdigest()[:16]

    def info(self) -> dict | None:
        try:
            found = json.loads(files.read_private(self._info) or b"null")
        except ValueError:
            return None
        return found if isinstance(found, dict) and isinstance(found.get("address"), str) else None
