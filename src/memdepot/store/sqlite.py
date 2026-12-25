"""One file. apsw brings its own current SQLite: the ones inside Python have the WAL-reset bug."""
from __future__ import annotations

import contextlib
import os
import queue
import sys
import threading
import time
from pathlib import Path

import apsw
import numpy as np

from .. import files, rank
from ..errors import MemdepotError
from .base import VISIBLE, Store, Tx, marks

BUSY_MS = 30_000
GLANCE_MS = 50             # how long the line of saves is held for a WAL that somebody still reads, before the next try
READERS = 4                # reading at the same time; each has a cache. No map of the file (mmap_size): the system counts it as memory of the
                           # server once for each of them, so 67 MB of database were 154, and a search is hardly faster
MAX_WAITING = 100          # saves waiting for their turn
TIDY_PAGES = 1000          # copy the WAL back after this many pages (4 KB each) ...
WAL_LIMIT_PAGES = 16_384   # ... and start it from the beginning again when it got this big


class SqliteTx(Tx):
    def __init__(self, db: apsw.Connection):
        super().__init__(lambda sql, args=(): db.execute(sql, args).fetchall())
        self.db = db

    def many(self, sql, rows):
        if rows:
            self.db.executemany(sql, rows)


class SqliteStore(Store):
    name = "sqlite"
    types = {"serial": "INTEGER PRIMARY KEY AUTOINCREMENT", "text": "TEXT", "vector": "BLOB", "clustered": " WITHOUT ROWID",
             "read_vector": "vector", "write_vector": "?"}

    def __init__(self, path: str | Path, removed_log=None, clock=None, own=None):
        self.path = Path(path).absolute()
        files.private_folder(self.path.parent)
        if not self.path.exists():           # SQLite gives -wal and -shm the same mode. (Opening and closing a file that is in use loses its locks.)
            os.close(files.open_private(self.path, os.O_RDWR | os.O_CREAT))
        info = self.path.stat()
        if info.st_nlink > 1:                # SQLite finds the WAL, and we the lock and the list of removals, by the name
            raise MemdepotError("unavailable", f"{self.path} has another name as well (a hard link). Through the other one a second server could write to it; make it a file of its own", "hard_link", path=str(self.path))
        if os.name == "posix" and info.st_mode & 0o077:     # put back from a copy, perhaps
            self.path.chmod(0o600)
        self._readers: queue.LifoQueue[apsw.Connection] = queue.LifoQueue()
        self._reading = threading.BoundedSemaphore(READERS)
        self._writer = self._connect(cache_mb=32)
        self._pages = self._copied = 0
        self._writer.set_wal_hook(self._on_commit)
        self._turn, self._waiting, self._count = threading.Lock(), 0, threading.Lock()
        self._vectors = VectorTable()
        self._closed, self._wake = threading.Event(), threading.Event()
        self._tidier = threading.Thread(target=self._tidy_loop, daemon=True, name="memdepot-tidy")
        super().__init__(removed_log or self.path.with_name(self.path.name + ".removed.jsonl"), clock, own)
        self._tidier.start()

    # ------------------------------------------------------------------ connections
    def _connect(self, cache_mb: int = 4) -> apsw.Connection:
        db = apsw.Connection(str(self.path))
        db.set_busy_timeout(BUSY_MS)
        deadline = time.monotonic() + BUSY_MS / 1000
        while True:                     # a new file changes to WAL only when nobody else has it open, and SQLite does not wait for that
            try:
                db.execute("PRAGMA journal_mode=WAL").fetchall()
                break
            except apsw.BusyError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.02)
        # every save reaches the disk; cleaning the WAL is never part of a save (it stopped saves for seconds)
        db.execute("PRAGMA synchronous=FULL; PRAGMA wal_autocheckpoint=0; PRAGMA foreign_keys=ON; PRAGMA secure_delete=ON;"
                   f" PRAGMA cache_size=-{cache_mb * 1024}; PRAGMA mmap_size=0; PRAGMA temp_store=MEMORY").fetchall()
        if sys.platform == "darwin":
            db.execute("PRAGMA fullfsync=1; PRAGMA checkpoint_fullfsync=1").fetchall()
        return db

    @contextlib.contextmanager
    def _read(self):
        """Never inside another one: with all of them doing that, everybody would wait for the next."""
        with self._reading:
            try:
                db = self._readers.get_nowait()
            except queue.Empty:
                db = self._connect()
            try:
                with self._view(db) as tx:
                    yield tx
            finally:
                self._readers.put(db)

    @contextlib.contextmanager
    def _view(self, db: apsw.Connection):
        db.execute("BEGIN")
        try:
            yield SqliteTx(db)
        finally:
            db.execute("COMMIT")

    @contextlib.contextmanager
    def _write(self, scope):
        with self._count:
            if self._waiting >= MAX_WAITING:
                raise MemdepotError("busy", "too many saves are waiting; try again", "too_many_saves")
            self._waiting += 1
        try:
            with self._turn:
                db = self._writer
                db.execute("BEGIN IMMEDIATE")            # the lock first: a plain BEGIN fails when somebody else writes in between
                tx = SqliteTx(db)
                try:
                    self._fence(tx)
                    yield tx
                    changes = db.execute("UPDATE meta SET value = CAST(value AS INTEGER) + 1 WHERE name = 'change' RETURNING CAST(value AS INTEGER)").fetchall()
                    db.execute("COMMIT")
                except BaseException:
                    if db.in_transaction:
                        db.execute("ROLLBACK")
                    raise
                if changes:
                    self._vectors.follow(tx, changes[0][0])
                self._log_write(tx.log)
        finally:
            with self._count:
                self._waiting -= 1
        self._wake.set()

    # ------------------------------------------------------------------ the WAL, on its own connection
    def _tidy_loop(self) -> None:
        db = self._connect()
        while not self._closed.is_set():
            self._wake.wait()
            self._wake.clear()
            if self._closed.is_set():
                break
            with contextlib.suppress(apsw.Error):        # busy or full disk: the next save tries again
                self._tidy(db)
            self._closed.wait(0.05)                      # not for every single save
        db.close()

    def _tidy(self, db: apsw.Connection) -> None:
        if self._pages < self._copied:
            self._copied = 0                             # SQLite has started the WAL from the beginning again
        if self._pages - self._copied < TIDY_PAGES:
            return
        pages, self._copied = db.wal_checkpoint(mode=apsw.SQLITE_CHECKPOINT_PASSIVE)
        if pages > WAL_LIMIT_PAGES and pages - self._copied < TIDY_PAGES:
            with self._turn:                             # almost everything is copied: what is left is short
                db.set_busy_timeout(GLANCE_MS)           # a search may be waiting for this very line (_near)
                try:
                    db.wal_checkpoint(mode=apsw.SQLITE_CHECKPOINT_TRUNCATE)
                finally:
                    db.set_busy_timeout(BUSY_MS)

    def _on_commit(self, _db, _name, pages: int) -> int:
        self._pages = pages
        return apsw.SQLITE_OK

    def _scrub(self) -> None:
        """After a purge: the file has zeros where the text was (secure_delete); the WAL still has the old pages. The line of
        saves is given back between two tries: a search that still reads the old state may be waiting for it (_near)."""
        deadline = time.monotonic() + BUSY_MS / 1000
        while True:
            with self._turn:
                self._writer.set_busy_timeout(GLANCE_MS)
                try:
                    self._writer.wal_checkpoint(mode=apsw.SQLITE_CHECKPOINT_TRUNCATE)
                    return
                except apsw.BusyError:
                    if time.monotonic() > deadline:
                        raise
                finally:
                    self._writer.set_busy_timeout(BUSY_MS)
            time.sleep(0.01)

    def close(self) -> None:
        self._closed.set()
        self._wake.set()
        if self._tidier.is_alive():
            self._tidier.join(timeout=60)
        with self._turn:
            while not self._readers.empty():
                self._readers.get_nowait().close()
            self._writer.close()

    def _sound(self, tx) -> bool:
        return all(tx.run(f"PRAGMA integrity_check({t})") == [("ok",)] for t in ("fact_index", "fact_word", "fact_day"))

    # ------------------------------------------------------------------ vectors: in memory, all compared
    def _to_db(self, vector: bytes) -> bytes:
        return vector

    def _from_db(self, value) -> bytes:
        return value

    def _near(self, tx, scopes, space, vector, at, limit):
        table = self._vectors
        change = tx.one("SELECT CAST(value AS INTEGER) FROM meta WHERE name = 'change'")[0]
        if not table.reached(change, space):             # first use, another model, or another process has written
            with self._turn, self._view(self._writer) as fresh:
                change = fresh.one("SELECT CAST(value AS INTEGER) FROM meta WHERE name = 'change'")[0]
                if not table.reached(change, space, wait=0):
                    table.load(change, space, len(vector), fresh.run(
                        "SELECT v.n, i.scope, v.vector FROM fact_vector v JOIN fact_index i ON i.n = v.n WHERE v.space = ?", (space,)))
        hidden = [r[0] for r in tx.run(f"""SELECT n FROM fact_index WHERE scope IN {marks(scopes)} AND starts > ?
                  UNION ALL SELECT n FROM fact_index WHERE scope IN {marks(scopes)} AND ends <= ?""", (*scopes, at, *scopes, at))]
        ns, vectors = table.near(vector, scopes, hidden, limit)
        names = {}
        for i in range(0, len(ns), 500):
            part = ns[i:i + 500]
            names.update(tx.run(f"SELECT i.n, i.id FROM fact_index i WHERE i.n IN {marks(part)} AND i.scope IN {marks(scopes)} AND {VISIBLE}", (*part, *scopes, at, at)))
        keep = [k for k, n in enumerate(ns) if n in names]
        return [names[ns[k]] for k in keep], vectors[keep]


class VectorTable:
    """All live vectors of one space. Rows are only added at the end or marked as gone (scope GONE, then zeros), so a search
    can go on reading the arrays it started with while a save changes the table."""
    GONE = -1

    def __init__(self):
        self.ready = threading.Condition()
        self.change, self.space = -1, None
        self._empty(0, 0)

    def _empty(self, dims: int, room: int) -> None:
        self.rows = np.zeros((room, dims), np.float32)
        self.ns = np.zeros(room, np.int64)
        self.scopes = np.full(room, self.GONE, np.int64)
        self.used, self.place = 0, {}

    def reached(self, change: int, space: int, wait: float = 0.1) -> bool:
        """A save is visible to others an instant before its vectors are here: wait for them rather than read everything."""
        with self.ready:
            return self.space == space and self.ready.wait_for(lambda: self.change >= change, wait)

    def load(self, change: int, space: int, dims: int, rows: list[tuple[int, int, bytes]]) -> None:
        with self.ready:
            self._empty(dims, len(rows) + 1024)
            for at, (n, scope, v) in enumerate(rows):
                self.rows[at] = np.frombuffer(v, np.float32)
                self.ns[at], self.scopes[at], self.place[n] = n, scope, at
            self.used, self.change, self.space = len(rows), change, space
            self.ready.notify_all()

    def follow(self, tx: Tx, change: int) -> None:
        """Our own transaction, right after its commit."""
        with self.ready:
            if self.space is None or tx.reload or change != self.change + 1:
                self.space = None                        # and nothing stays behind: from here on nobody would delete it
                self._empty(0, 0)
            else:
                for n in tx.gone:
                    self._drop(n)
                for space, n, scope, v in tx.vectors:
                    if space == self.space:
                        self._drop(n)
                        self._add(n, scope, np.frombuffer(v, np.float32))
                self.change = change
            self.ready.notify_all()

    def _drop(self, n: int) -> None:
        at = self.place.pop(n, None)
        if at is not None:
            self.scopes[at] = self.GONE
            self.rows[at] = 0

    def _add(self, n: int, scope: int, v: np.ndarray) -> None:
        if self.used == len(self.ns):
            live = np.flatnonzero(self.scopes[:self.used] != self.GONE)
            room = max(1024, len(live) * 5 // 4)
            old = self.rows, self.ns, self.scopes
            self._empty(self.rows.shape[1], len(live) + room)
            self.rows[:len(live)], self.ns[:len(live)], self.scopes[:len(live)] = old[0][live], old[1][live], old[2][live]
            self.used, self.place = len(live), {int(k): at for at, k in enumerate(self.ns[:len(live)])}
        at = self.used
        self.rows[at], self.ns[at], self.place[n] = v, n, at
        self.scopes[at] = scope
        self.used = at + 1

    def near(self, vector: np.ndarray, scopes: list[int], hidden: list[int], limit: int) -> tuple[list[int], np.ndarray]:
        with self.ready:
            rows, ns, owner = self.rows[:self.used], self.ns[:self.used], self.scopes[:self.used]
            out = [self.place[n] for n in hidden if n in self.place]
        seen = (np.isin(owner, scopes) if len(scopes) > 1 else owner == scopes[0]) & (owner != self.GONE)
        seen[out] = False
        count = int(seen.sum())
        if not count:
            return [], np.zeros((0, len(vector)), np.float32)
        score = np.where(seen, rows @ vector, -2.0)
        last = np.partition(score, len(score) - limit)[len(score) - limit] if count > limit else -1.5
        at = np.flatnonzero(seen & (score >= last - rank.SLACK))
        found = rows[at]                                 # a copy; what went away while it was made is marked by now
        stay = owner[at] != self.GONE
        return [int(n) for n in ns[at][stay]], found[stay]
