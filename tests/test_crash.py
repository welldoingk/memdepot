"""The server is killed around commits while other processes save through it.

Counted is only what a client was told is saved. Everything of it must be there afterwards, once, with its words, days
and vectors. A save that was done but not answered is asked again, and the answer has to be the first one ("created"):
the same text or the same instant would hide a second try that was taken for a new one."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

import numpy as np
import pytest

from helpers import FakeModel, index_is_right
from memdepot.client import Client
from memdepot.home import Home
from memdepot.service import Memory
from memdepot.store import Access, open_store
from memdepot.text import index_text

HERE = Path(__file__).parent
pytestmark = pytest.mark.slow


def run(db, tmp_path, monkeypatch, savers: list[list], kills: int, every: int) -> tuple[list[dict], object, Access]:
    monkeypatch.setenv("MEMDEPOT_DATABASE", db.where)
    home = Home(tmp_path / "home")
    command = [sys.executable, str(HERE / "crashing_server.py"), str(home.folder), str(kills), str(every)]
    logs = [tmp_path / f"{name}.log" for name, *_ in savers]
    running = [subprocess.Popen([sys.executable, str(HERE / "saver.py"), str(home.folder), json.dumps(command), str(log), *map(str, s)], env=os.environ, stderr=subprocess.PIPE)
               for s, log in zip(savers, logs, strict=True)]
    for p in running:
        _, err = p.communicate(timeout=150)
        assert p.returncode == 0, err.decode()[-2000:]
    client = Client(home, "test", command=command)
    client.ask("stop")                      # eight clients may each have started a server; the spare ones do not step in
    client.close()
    with home.lock(wait=30) as free:
        assert free
    deaths = (home.folder / "deaths").read_text()
    assert Counter(deaths) == {"b": kills // 2, "a": kills // 2}
    told = [json.loads(x) for log in logs for x in log.read_text(encoding="utf-8").splitlines()]
    store = open_store(db.where, removed_log=home.removed_log)
    db.opened.append(store)
    person = store.maintenance.person()
    return told, store, Access(person, "test", frozenset({f"me:{person}"}), f"me:{person}")


def everything_is_there(told, store, who) -> None:
    notes = {n["id"]: n for n in store.export(who)}
    assert Counter(n["text"] for n in notes.values()) == Counter(t["text"] for t in told)          # nothing lost, nothing twice
    assert all(t["created"] for t in told) and len({t["id"] for t in told}) == len(told)
    space = store.maintenance.active_space()["id"]
    left = store.maintenance.missing(space)          # saved without waiting for the model; the server ended before it had read them
    assert Memory(store, FakeModel()).fill_vectors() == left and store.maintenance.pending(space) == []        # so the next one does
    at, model = store.now(), FakeModel()
    for t in told:
        assert notes[t["id"]]["text"] == t["text"] and [f["id"] for f in notes[t["id"]]["facts"]] == t["facts"]
    # every vector is the one of its own text, also the ones of a server that was killed
    with store._read() as tx:
        rows = tx.run(f"""SELECT f.id, m.day, f.text, {'v.vector' if store.name == 'sqlite' else 'vector_send(v.vector)'} FROM fact f JOIN note m ON m.id = f.note_id
                          JOIN fact_vector v ON v.n = f.n WHERE v.space = ?""", (space,))
    read = (lambda v: np.frombuffer(v, np.float32)) if store.name == "sqlite" else lambda v: np.frombuffer(v, ">f4", offset=4)
    assert sorted(r[0] for r in rows) == sorted(f for t in told for f in t["facts"])
    assert np.allclose(np.stack([read(r[3]) for r in rows]), np.stack(model.embed([index_text("", d, "", t) for _, d, t, _ in rows])), atol=1e-6)
    for t in told[::7]:
        word = t["text"].split(": ")[1].split()[0]
        since = notes[t["id"]]["facts"][0]["since"]
        assert [i for i, _ in store.words(who, {word.lower(): 1}, since, 5)] == t["facts"]
        near = dict(store.near(who, space, model.embed([f"[{notes[t['id']]['day']}]\n{t['text']}"])[0], since if notes[t["id"]]["decision_key"] else at, 10))
        assert np.isclose(near[t["facts"][0]], 1.0, atol=1e-5)
    index_is_right(store)


def test_eight_clients_and_ten_kills(db, tmp_path, monkeypatch):
    """Two of them make decisions that hold from now on: nothing but the request id says that a second try is the same one."""
    told, store, who = run(db, tmp_path, monkeypatch, [[f"tool{i}", 50, *([f"key{i}", "now"] if i < 2 else [])] for i in range(8)], kills=10, every=30)
    assert len(told) == 400 and [len(store.history(who, "", f"key{i}")) for i in range(2)] == [50, 50]
    everything_is_there(told, store, who)


def test_D10_two_writers_of_one_decision(db, tmp_path, monkeypatch):
    told, store, who = run(db, tmp_path, monkeypatch, [["tool0", 100, "deploy.day"], ["tool1", 100, "deploy.day"]], kills=4, every=40)
    assert len(told) == 200
    line = store.history(who, "", "deploy.day")
    assert len(line) == 200 and all(a["until"] == b["since"] for a, b in zip(line, line[1:], strict=False)) and line[-1]["until"] is None
    everything_is_there(told, store, who)
