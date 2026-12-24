"""Who sees what, with accesses made by hand: there are no logins yet.

Ann and Bob are in team T1; only Ann is in T2."""
from __future__ import annotations

import inspect
import json
import threading

import numpy as np
import pytest

from helpers import FakeModel, Person, access, no_id, refused, state, team
from memdepot import search
from memdepot.errors import MemdepotError
from memdepot.home import Home
from memdepot.server import Server
from memdepot.store import Fact

ANN, BOB = access("ann", "team:1", "team:2"), access("bob", "team:1")
T1, T2 = team("ann", "team:1"), team("ann", "team:2")
QUESTIONS = ["harbour lantern", "harbour", "2026-12-01", "where is the lantern kept"]


@pytest.fixture
def two(db, clock):
    store, model = db.open(clock), FakeModel()
    return Person(store, ANN, model), Person(store, BOB, model)


def all_that_can_be_read(p: Person, ids: list[str]) -> str:
    """Every reading method, with questions and with ids."""
    s, at, out = p.store, p.store.now(), []
    space = s.maintenance.active_space()["id"]
    for q in QUESTIONS:
        v = p.memory.local.embed([q])[0]
        out += [p.memory.search(p.who, q, k=50), p.memory.search(p.who, q, k=50, as_of="2026-12-23T10:00:00Z")]
        out += [s.words(p.who, {w: 1 for w in q.split()}, at, 50), s.near(p.who, space, v, at, 50)]
        out.append(search.candidates(s, p.who, q, at, p.store._clock().date(), space=space, vector=v))      # all an outside model could get
    out += [s.on_days(p.who, [("2026-01-01", "2026-12-31")], at, 50), s.facts(p.who, ids, at), s.history(p.who, "", "lantern.key")]
    with s._read() as tx:
        same = [r[0] for r in tx.run("SELECT DISTINCT same FROM fact_index", ())]       # even if somebody knew them
    out += [s.twins(p.who, same, at), s.trashed(p.who), s.export(p.who), s.around(p.who, {i: 0 for i in ids}, 50, at)]
    return json.dumps(out)


def outcome(call, *args) -> tuple:
    try:
        call(*args)
        return ("ok",)
    except MemdepotError as e:
        return e.code, e.message


def test_P1_nothing_of_others_can_be_seen(two):
    ann, bob = two
    private = ann.save("the harbour lantern is kept in box nine, 2026-12-01")
    secret = ann.save("the harbour lantern of team two is red, since 2026-12-01", who=T2)
    keyed = ann.save("the harbour lantern code is seventeen", decision_key="lantern.key")
    binned = ann.save("the harbour lantern was blue")
    ann.forget(binned["id"])
    shared = ann.save("the harbour lantern belongs to everybody", who=T1)
    hidden = [i for s in (private, secret, keyed, binned) for i in (s["id"], *s["facts"])]

    seen = all_that_can_be_read(bob, hidden)
    assert not [i for i in hidden if i in seen] and not [w for w in ("nine", "red,", "seventeen", "blue", "lantern.key") if w in seen]
    assert shared["id"] in seen
    assert all(i in all_that_can_be_read(ann, hidden) for i in (private["id"], secret["id"], keyed["id"]))
    # an id that is not Bob's and one that does not exist get the same answer
    s = bob.store
    for call in (lambda i: s.read(BOB, i), lambda i: s.trash_plan(BOB, i), lambda i: s.trash(BOB, i, "x"), lambda i: s.restore(BOB, i), lambda i: s.purge_plan(BOB, i), lambda i: s.purge(BOB, i, "x"),
                 lambda i: s.recut(BOB, i, [Fact("x")]), lambda i: bob.save("mine", replaces=[i])):
        nothing = outcome(call, no_id())
        assert nothing[0] == "not_found" and {outcome(call, i) for i in hidden} == {nothing}
    # what Bob saves is not compared with what he cannot see
    assert not [x for x in bob.save("the harbour lantern is kept in box nine, 2026-12-01")["similar"] if x["note_id"] != shared["id"]]


def test_P1_somebody_whose_scopes_are_all_unused_finds_nothing(db, clock):
    """Carl's scopes do not exist yet. A row that is being deleted belongs to nobody, and he must not be that nobody: his search
    begins, then Ann's note goes to the trash, then the vectors are compared."""
    store, model = db.open(clock), FakeModel()
    ann, carl = Person(store, ANN, model), Person(store, access("carl", "team:9"), model)
    saved = ann.save("the harbour lantern is kept in box nine, 2026-12-01")
    space, v, at = store.maintenance.active_space()["id"], model.embed(["harbour lantern"])[0], store.now()
    assert store.near(ANN, space, v, at, 5)
    assert not [i for i in (saved["id"], *saved["facts"], "nine") if i in all_that_can_be_read(carl, [saved["id"], *saved["facts"]])]
    near, begun, gone = store._near, threading.Event(), threading.Event()

    def in_between(*args):
        begun.set()
        assert gone.wait(10)
        return near(*args)
    store._near = in_between
    out = []
    asking = [threading.Thread(target=lambda who=who: out.append(store.near(who, space, v, at, 5))) for who in (carl.who, BOB)]
    for t in asking:
        t.start()
    if begun.wait(1):                       # who can read nothing does not even get there
        ann.forget(saved["id"])
    gone.set()
    for t in asking:
        t.join(10)
    assert out == [[], []]


def test_P1_a_vector_table_never_hands_out_what_went_away():
    """Straight at the table: whatever number a scope has, a row that is gone is not found."""
    from memdepot.store.sqlite import VectorTable
    table, v = VectorTable(), np.array([1, 0], np.float32)
    table.load(1, 1, 2, [(1, 5, v.tobytes()), (2, 6, v.tobytes())])
    table._drop(1)
    for scopes in ([5], [5, 6], [-1], [-1, 0], [0]):
        assert 1 not in table.near(v, scopes, [], 5)[0]
    assert table.near(v, [6], [], 5)[0] == [2]


def test_P1_status_counts_what_one_can_find(db, clock, tmp_path):
    store = db.open(clock)
    server = Server(Home(tmp_path / "home"), Person(store, ANN).memory)
    me = Person(store, server.access("cli"))
    ann = Person(store, ANN)
    ann.save("the harbour lantern is kept in box nine")
    kept = me.save("- the green pen is in the long bag\n- the red pen is in the tall cup")
    me.forget(me.save("thrown away")["id"])
    status = server.answer("cli", "status", {})
    assert (status["notes"], status["facts"]) == (1, 2) == (1, len(kept["facts"]))


@pytest.mark.slow
def test_P2_others_do_not_change_results_or_scores(two):
    ann, bob = two
    for i in range(300):
        bob.save(f"lantern number {i} hangs at gate {i % 7}" if i % 9 else f"harbour gate {i} opens at dawn")
    ask = lambda: json.dumps([bob.memory.search(BOB, q, k=50) for q in ("lantern gate 3", "harbour lantern", "gate", "opens at dawn")])  # noqa: E731
    before = ask()
    for i in range(1000):
        ann.save(f"harbour lantern gate {i} dawn")
    assert ask() == before


def test_P3_saving_the_same_text_tells_nothing(two):
    ann, bob = two
    text = "the harbour lantern is kept in box nine"
    mine = ann.save(text, request_id="r1")
    yours = bob.save(text, request_id="r1")
    assert yours["created"] and yours["id"] != mine["id"] and yours["similar"] == []
    assert bob.search("lantern")[0]["facts"][0]["notes"] == [yours["id"]]
    one = ann.save("decision: red", decision_key="k", valid_from="2026-12-01T00:00:00Z")
    two_ = bob.save("decision: blue", decision_key="k", valid_from="2026-12-01T00:00:00Z")
    assert one["created"] and two_["created"] and bob.answer("k") == "decision: blue"


def test_P4_reading_is_not_changing(two):
    ann, bob = two
    shared = ann.save("the harbour lantern belongs to everybody", who=T1)
    before = state(ann.store)
    for p in two:
        refused("other_scope", p.save, "the lantern is mine", replaces=shared["facts"])
        refused("other_scope", p.store.trash_plan, p.who, shared["id"])
        refused("other_scope", p.store.trash, p.who, shared["id"], "x")
        refused("other_scope", p.store.recut, p.who, shared["id"], [Fact("x")])
    # the other way round the private fact does not even exist for the team
    private = ann.save("the lantern is in box nine")
    refused("not_found", bob.save, "x", replaces=private["facts"])
    now = state(ann.store)
    assert now["replacement"] == [] and [n for n in now["note"] if n[0] == shared["id"]] == before["note"]


ARGUMENTS = {"asked": {"a": 1}, "at": "2026-12-23T00:00:00.000000Z", "limit": 5, "space": 1, "vector": [1.0], "spans": [], "ids": [], "same": [], "any_id": no_id(),
             "note_id": no_id(), "project": "", "decision_key": "k", "request_id": "r", "draft": None, "approval": "x", "facts": [],
             "middle": {}, "reach": 5}


def public(cls) -> list[str]:
    return [n for n, f in inspect.getmembers(cls, inspect.isfunction) if not n.startswith("_")]


def test_P7_every_method_asks_who(db):
    store = db.open()
    without = {"now", "close", "scrub", "hold"}          # touch no memory
    methods = [m for m in public(type(store)) if m not in without]
    assert len(methods) >= 15
    for name in methods:
        call = getattr(store, name)
        needed = [p for p in inspect.signature(call).parameters.values() if p.default is p.empty]
        assert needed[0].name == "access", name
        args = [ARGUMENTS[p.name] for p in needed[1:]]
        with pytest.raises(TypeError):
            call(**{p.name: a for p, a in zip(needed[1:], args, strict=True)})
        for nobody in (None, "me:ann", {"read": ["me:ann"]}):
            refused("access_required", call, nobody, *args)


@pytest.mark.parametrize("bad", [("", "c", frozenset({"a"}), "a"), ("p", "", frozenset({"a"}), "a"), ("p", "c", frozenset(), "a"), ("p", "c", frozenset({"b"}), "a"), ("p", "c", ["a"], "a")])
def test_an_access_is_complete_or_not_made(bad):
    from memdepot.store import Access
    refused("access_required", Access, *bad)
