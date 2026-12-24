"""The short form of an id: what people type and tools pass on."""
from __future__ import annotations

import uuid

import pytest

from helpers import Person, access, refused
from memdepot.ids import beginning, check_id, short


def test_a_short_id_is_the_beginning_of_the_long_one():
    for _ in range(200):
        whole = str(uuid.uuid4())
        kind, start = beginning(short("n", whole))
        assert kind == "n" and whole.startswith(start) and len(start) == 11
    assert beginning(short("n", whole).upper()) == ("n", start)


@pytest.mark.parametrize("wrong", ["1", 1, None, "", "n-", "n-4f7k2m", "n-4f7k2m0i", "x-4f7k2m0a", "4f7k2m0a", "n-4f7k2m0a1", "%", "not-an-id-but-thirty-six-characters!"])
def test_what_is_no_id(wrong):
    assert beginning(wrong) is None
    refused("bad_id", check_id, wrong)


def test_a_memory_is_found_by_its_short_id(db):
    store = db.open()
    me, you = Person(store, access("ann")), Person(store, access("bob"))
    note = me.save("The kettle is red. The lamp is blue.", facts=["The kettle is red.", "The lamp is blue."])
    n, f = short("n", note["id"]), short("f", note["facts"][1])
    assert store.read(me.who, n)["id"] == store.read(me.who, f)["id"] == note["id"]
    refused("not_found", store.read, you.who, n)
    refused("not_found", store.read, me.who, short("n", str(uuid.uuid4())))
    refused("not_found", store.read, me.who, "f" + n[1:])                       # a note's id is not a fact's
    newer = me.save("The kettle is green.", replaces=[short("f", note["facts"][0])])
    assert store.read(me.who, newer["id"])["replaces"] == [note["facts"][0]]
    me.forget(n)
    refused("not_found", store.read, me.who, n)
    assert store.restore(me.who, n)["notes"] == [note["id"]]


def test_two_that_begin_the_same_are_not_mixed_up(db, monkeypatch):
    store = db.open()
    me, made = Person(store, access("ann")), iter(["0a0b0c0d-0e00-4000-8000-000000000001", "0a0b0c0d-0e00-4000-8000-000000000002"])
    me.save("the first one makes the scope as well")
    monkeypatch.setattr("memdepot.store.base.uuid.uuid4", lambda real=uuid.uuid4: uuid.UUID(next(made, str(real()))))
    ids = [me.memory.store.save(me.who, f"r{i}", draft(f"thing {i}"))["id"] for i in range(2)]
    assert ids[0][:13] == ids[1][:13]
    assert "more than one" in refused("bad_id", store.read, me.who, short("n", ids[0])).message
    assert store.read(me.who, ids[1])["text"] == "thing 1"


def draft(text):
    from memdepot.store import Draft, Fact
    return Draft(text=text, source_ref="s", facts=(Fact(text),), day="2026-12-23")
