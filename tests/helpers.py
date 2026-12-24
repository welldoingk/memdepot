from __future__ import annotations

import datetime as dt
import hashlib
import shutil
import time
import uuid
from pathlib import Path

import numpy as np

from memdepot import backup
from memdepot.errors import MemdepotError
from memdepot.models import Spec
from memdepot.service import Memory
from memdepot.store import Access, Store, open_store

DAY = dt.date(2026, 12, 23)


class Db:
    """A place for one database, and the stores a test opened on it."""

    def __init__(self, kind: str, where: str, folder: Path, admin: str = ""):
        self.kind, self.where, self.folder, self.opened, self.admin, self.kept = kind, where, folder, [], admin, []

    @property
    def log(self) -> Path:
        return Path(f"{self.where}.removed.jsonl") if self.kind == "sqlite" else self.folder / "removed.jsonl"

    # restoring, as the command does it, but with nobody else there: backup.py only wants to know where things are
    is_file = True

    @property
    def database(self) -> str:
        return self.where

    @property
    def removed_log(self) -> Path:
        return self.log

    def backup(self, clock=None) -> Path:
        return backup.before(self, "test", clock)

    def restore(self, path: Path, as_it_was: bool = False, clock=None) -> dict:
        """Nobody has the database open. When it is refused, not a byte has changed."""
        self.close()
        before = self.bytes()
        try:
            plan = backup.plan_restore(self, str(path), as_it_was, clock)
            done = backup.put_back(self, plan, clock=clock)
        except MemdepotError:
            assert self.bytes() == before, "something was refused, and something has changed"
            raise
        finally:
            assert [p.name for p in self.folder.iterdir() if ".part" in p.name or ".unfinished" in p.name] == []
        assert (done["notes"], done["trashed"]) == (plan.notes, plan.trashed)
        return {**done, "plan": plan}

    def bytes(self) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in Path(self.where).parent.iterdir() if p.is_file() and not p.name.startswith("kept_")}

    def open(self, clock=None) -> Store:
        store = open_store(self.where, removed_log=self.log, clock=clock)
        self.opened.append(store)
        return store

    def close(self) -> None:
        for s in self.opened:
            s.close()
        self.opened = []

    # the whole database as it lies on the disk, while nobody has it open
    def keep(self) -> str:
        """A copy of it, to be put back later."""
        self.kept.append(f"kept_{uuid.uuid4().hex[:16]}")
        if self.kind == "sqlite":
            shutil.copy(self.where, self.folder / self.kept[-1])
        else:
            self._admin(f"CREATE DATABASE {self.kept[-1]} TEMPLATE {self._name()}")
        return self.kept[-1]

    def put_back(self, kept: str | None) -> None:
        """What is there now is lost. None: there is no database any more, and the next open() makes a new one."""
        if self.kind == "sqlite":
            for end in ("", "-wal", "-shm"):
                Path(self.where + end).unlink(missing_ok=True)
            if kept:
                shutil.copy(self.folder / kept, self.where)
        else:
            self._admin(f"DROP DATABASE {self._name()} WITH (FORCE)", f"CREATE DATABASE {self._name()} TEMPLATE {kept or 'template1'}")

    def drop_kept(self) -> None:
        if self.kind == "postgres":
            self._admin(*(f"DROP DATABASE IF EXISTS {k} WITH (FORCE)" for k in self.kept))
        self.kept = []

    def _name(self) -> str:
        from psycopg.conninfo import conninfo_to_dict
        return conninfo_to_dict(self.where)["dbname"]

    def _admin(self, *commands: str) -> None:
        import psycopg
        with psycopg.connect(self.admin, autocommit=True) as db:
            for c in commands:
                db.execute(c)


def access(person: str, *teams: str, client: str = "claude-code") -> Access:
    return Access(person, client, frozenset({f"me:{person}", *teams}), f"me:{person}")


def owner(store: Store, client: str = "claude-code") -> Access:
    """The one person of this database, as its server would say."""
    return access(store.maintenance.person(), client=client)


def team(person: str, name: str) -> Access:
    """What sharing will use: writes to the team."""
    return Access(person, "share", frozenset({f"me:{person}", name}), name)


class FakeModel:
    """Vectors from words: texts that share words are near each other. No file, no download."""
    spec = Spec("test/words", "1", "MIT", {}, dims=64)
    can_rank, ready = False, True

    def __init__(self, dims: int = 64, revision: str = "1"):
        self.spec = Spec("test/words", revision, "MIT", {}, dims=dims)
        self.broken = False

    def embed(self, texts):
        if self.broken:
            raise RuntimeError("no model")
        out = []
        for t in texts:
            v = np.full(self.spec.dims, 1e-3, np.float32)
            for w in t.lower().split():
                v[int(hashlib.md5(w.encode()).hexdigest()[:8], 16) % self.spec.dims] += 1
            out.append(v / np.linalg.norm(v))
        return out


def until(true, seconds: float = 60) -> None:
    """A test says what has to happen before what, not how long it takes: how busy the computer is decides nothing. `seconds` is for
    what never happens."""
    end = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < end, "it does not happen"
        time.sleep(0.01)


class SlowModel(FakeModel):
    """Not in memory yet; getting there takes a while, like the real one: until this file is there."""
    ready = False

    def __init__(self, go: Path):
        super().__init__()
        self.go = go

    def embed(self, texts):
        if not self.ready:
            until(self.go.exists)
            self.ready = True
        return super().embed(texts)


class Person:
    """Somebody with a tool, against one store."""

    def __init__(self, store: Store, who: Access, model=None):
        self.store, self.who = store, who
        self.memory = Memory(store, model, timezone=dt.UTC)

    def save(self, text, *, source="chat", who=None, **more) -> dict:
        return self.memory.save(who or self.who, text=text, source_ref=source, **more)

    def search(self, question, **more) -> list[dict]:
        return self.memory.search(self.who, question, **{"today": DAY, "k": 10, **more})["results"]

    def texts(self, question, **more) -> list[str]:
        return [f["text"] for r in self.search(question, **more) for f in r["facts"]]

    def forget(self, any_id, version=False) -> dict:
        return self.memory.forget(self.who, any_id, self.memory.forget_plan(self.who, any_id, version)["approval"], version)

    def answer(self, key, at=None, project="") -> str | None:
        """The text of a decision at a moment, from its versions and from a search: both must agree."""
        at = at or self.store.now()
        line = [v for v in self.store.history(self.who, project, key) if v["since"] <= at and (v["until"] is None or v["until"] > at)]
        assert len(line) <= 1, "two versions at once"
        found = [f["text"] for r in self.search("decision", as_of=at) if r["decision_key"] == key and r["project"] == project for f in r["facts"]]
        assert found == [v["text"] for v in line], (found, line)
        return found[0] if found else None


def purge(store: Store, who: Access, any_id: str) -> dict:
    """As the command does it: what is shown first is what goes."""
    plan = store.purge_plan(who, any_id)
    done = store.purge(who, any_id, plan["approval"])
    assert done["notes"] == [n["id"] for n in plan["notes"]]
    return done


def state(store: Store) -> dict:
    """Every row that says something true, for 'nothing changed'. The search tables come along."""
    tables = {"note": "id, text, trashed_at, valid_from, project", "fact": "id, note_id, seq, context, text", "replacement": "old_fact_id, new_note_id",
              "fact_index": "id, len, starts, ends, same", "removed": "seq, batch, note_id, action, at", "request": "request_id, digest, answer"}
    with store._read() as tx:
        return {t: sorted(tx.run(f"SELECT {c} FROM {t}", ()), key=repr) for t, c in tables.items()}


def index_is_right(store: Store) -> None:
    """The search tables are exactly what the notes say."""
    def rows():
        with store._read() as tx:
            return [sorted(tx.run(q, ()), key=repr) for q in ("SELECT n, id, scope, len, starts, ends, same FROM fact_index",
                                                              "SELECT scope, word, n, count FROM fact_word", "SELECT scope, day, n FROM fact_day")]
    before = rows()
    store.maintenance.rebuild_index()
    assert rows() == before


def refused(code: str, call, *args, **more) -> MemdepotError:
    import pytest                          # not above: the servers of the crash tests read this file at each of a hundred starts
    with pytest.raises(MemdepotError) as e:
        call(*args, **more)
    assert e.value.code == code, e.value
    return e.value


def no_id() -> str:
    return str(uuid.uuid4())
