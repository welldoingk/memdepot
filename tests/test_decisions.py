"""Versions of a decision: the newest one counts, and the older ones stay. With several processes at the same time: test_crash.py."""
from __future__ import annotations

import datetime as dt
import itertools
import random
import string

import pytest

from helpers import FakeModel, Person, access, index_is_right, no_id, owner, refused, state
from memdepot import service
from memdepot.cli import left_out
from memdepot.store import base

T = ["2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z", "2026-12-03T00:00:00Z"]
LATER = [t.replace("T00", "T12") for t in T]
KEY = "deploy.day"
A, B, C = "decision: Tuesday", "decision: Thursday", "decision: Friday"


@pytest.fixture
def me(db, clock):
    return Person(db.open(clock), access("ann"))


def decide(me, text, at, **more):
    return me.save(text, decision_key=KEY, valid_from=at, **more)


def answers(me) -> list:
    return [me.answer(KEY, t) for t in LATER]


def test_D1_going_back_to_an_old_answer_is_a_new_version(me):
    saved = [decide(me, x, t) for x, t in zip((A, B, A), T, strict=True)]
    assert all(s["created"] for s in saved) and len({s["id"] for s in saved}) == 3
    assert len(me.store.history(me.who, "", KEY)) == 3
    assert answers(me) == [A, B, A]
    assert me.answer(KEY) == A
    assert me.answer(KEY, "2026-11-30T00:00:00Z") is None
    index_is_right(me.store)


@pytest.mark.parametrize("order", list(itertools.permutations(range(3))))
def test_D2_the_order_of_saving_does_not_matter(me, order):
    for i in order:
        decide(me, (A, B, A)[i], T[i])
    assert answers(me) == [A, B, A] and me.answer(KEY) == A
    index_is_right(me.store)


def test_D3_a_version_in_between(me):
    for x, t in zip((A, B, A), T, strict=True):
        decide(me, x, t)
    decide(me, C, "2026-12-01T18:00:00Z")
    assert [me.answer(KEY, t) for t in ("2026-12-01T12:00:00Z", "2026-12-01T20:00:00Z", LATER[1], LATER[2])] == [A, C, B, A]


@pytest.mark.parametrize("key", [None, KEY])
def test_D4_the_same_request_twice(me, clock, key):
    first = me.save("decision: the port is 8080", request_id="r1", decision_key=key)
    before = state(me.store)
    clock.tick(hours=1)
    again = me.save("decision: the port is 8080", request_id="r1", decision_key=key)
    assert again == first and state(me.store) == before
    refused("request_conflict", me.save, "decision: the port is 9090", request_id="r1", decision_key=key)
    refused("request_conflict", me.save, "decision: the port is 8080", request_id="r1", decision_key=key, source="other")
    assert state(me.store) == before
    # another tool may use the same number
    other = me.save("decision: the port is 9090", request_id="r1", who=access("ann", client="codex"))
    assert other["created"]


def test_D4_after_seven_days_the_request_is_forgotten_but_the_note_is_not(me, clock):
    first = me.save("the port is 8080", request_id="r1")
    clock.tick(days=8)
    again = me.save("the port is 8080", request_id="r1")
    assert again["id"] == first["id"] and not again["created"]
    assert me.store.maintenance.counts()["note"] == 1


def test_D5_two_texts_at_one_instant(me):
    first = decide(me, A, T[0])
    assert decide(me, A + "  ", T[0]) == {**first, "created": False}
    before = state(me.store)
    refused("decision_conflict", decide, me, B, T[0])
    assert state(me.store) == before


def test_D6_offsets_name_the_same_instant(me):
    first = decide(me, A, "2026-12-01T09:00:00+09:00")
    assert decide(me, A, T[0])["id"] == first["id"]
    refused("decision_conflict", decide, me, B, T[0])


def test_D7_a_version_for_tomorrow_takes_over_without_a_write(me, clock):
    decide(me, A, None)
    clock.tick(minutes=1)
    decide(me, B, "2026-12-24T00:00:00Z")
    assert me.answer(KEY) == A
    before = state(me.store)
    clock.tick(days=1)
    assert me.answer(KEY) == B and state(me.store) == before


def test_D8_projects_do_not_share_keys(me):
    decide(me, A, T[0], project="shop")
    decide(me, B, T[1], project="blog")
    decide(me, C, T[0], project="blog")
    assert me.answer(KEY, project="shop") == A and me.answer(KEY, project="blog") == B
    assert me.answer(KEY, LATER[0], project="blog") == C


def test_D9_trash_and_back(me, clock):
    ids = [decide(me, x, t)["id"] for x, t in zip((A, B, A), T, strict=True)]
    assert sorted(me.forget(ids[0])["notes"]) == sorted(ids)
    assert answers(me) == [None] * 3 and me.texts("decision") == []
    clock.tick(hours=1)
    assert sorted(me.store.restore(me.who, ids[1])["notes"]) == sorted(ids)
    assert answers(me) == [A, B, A]
    index_is_right(me.store)


def test_D9_a_conflict_on_the_way_back_changes_nothing(me):
    ids = [decide(me, x, t)["id"] for x, t in zip((A, B, A), T, strict=True)]
    me.forget(ids[0])
    decide(me, C, T[1])
    before = state(me.store)
    refused("decision_conflict", me.store.restore, me.who, ids[0])
    assert state(me.store) == before and answers(me) == [None, C, C]


def test_D9_the_same_version_saved_again_meanwhile_is_no_conflict(me):
    ids = [decide(me, x, t)["id"] for x, t in zip((A, B, A), T, strict=True)]
    me.forget(ids[0])
    again = decide(me, B, T[1])["id"]
    assert sorted(me.store.restore(me.who, ids[0])["notes"]) == sorted([ids[0], ids[2]])
    assert answers(me) == [A, B, A] and [v["id"] for v in me.store.history(me.who, "", KEY)] == [ids[0], again, ids[2]]


def test_D11_what_looks_alike_is_not_folded(me):
    me.save("config lives in /srv/App/conf")
    me.save("config lives in /srv/app/conf")
    me.save("## Laptop\n\nconfig is in the home folder of the user")
    me.save("## Server\n\nconfig is in the home folder of the user")
    found = me.search("where is the config")
    assert len(found) == 4 and all(len(f["notes"]) == 1 for r in found for f in r["facts"])


def test_the_same_note_is_kept_once_for_each_tool_and_source(me):
    first = me.save("backups run at 04:15")
    assert me.save("backups run at 04:15  \n") == {**first, "created": False}
    assert me.save("backups run at 04:15", source="notes.md")["created"]
    assert me.save("backups run at 04:15", who=access("ann", client="codex"))["created"]
    assert me.save("Backups run at 04:15")["created"]


def test_replacing_twice_and_back(me, clock):
    """A, then B instead of A, then A instead of B: the last one is the answer, as with decisions."""
    a = me.save("the printer is on port 9100")
    clock.tick(minutes=1)
    b = me.save("the printer is on port 631", replaces=a["facts"])
    assert me.texts("printer port") == ["the printer is on port 631"]
    clock.tick(minutes=1)
    c = me.save("the printer is on port 9100", replaces=b["facts"])
    assert c["created"] and c["id"] != a["id"]
    assert [r["id"] for r in me.search("printer port")] == [c["id"]]
    index_is_right(me.store)


def test_saying_again_what_was_replaced_can_be_found(me, clock):
    a = me.save("the printer is on port 9100")
    clock.tick(minutes=1)
    me.save("the printer is on port 631", replaces=a["facts"])
    clock.tick(minutes=1)
    assert me.save("the printer is on port 9100")["created"]
    assert len(me.texts("printer port")) == 2


def test_replacing_what_does_not_exist(me):
    me.save("the first one makes the scope")
    before = state(me.store)
    refused("not_found", me.save, "x is y", replaces=["00000000-0000-4000-8000-000000000000"])
    refused("bad_id", me.save, "x is y", replaces=["1"])
    assert state(me.store) == before


@pytest.mark.parametrize("bad", [{"text": " "}, {"source": ""}, {"valid_from": T[0]}, {"decision_key": "k", "valid_from": "soon"}, {"facts": []},
                                 {"decision_key": "k", "facts": ["a"]}, {"text": "x" * 200_001}, {"decision_key": "  "}, {"decision_key": 7},
                                 {"facts": ["x" * 200_001]}, {"facts": ["x" * 101_000] * 2}, {"facts": ["x"] * 1001}, {"replaces": [T[0]] * 1001}, {"replaces": T[0]},
                                 {"request_id": ""}, {"request_id": "r" * 201}, {"project": "x" * 201},
                                 {"text": "가\0나"}, {"facts": ["a\0b"]}, {"source": "a\0"}, {"project": "\0"}, {"decision_key": "k\0"}, {"request_id": "r\0"}, {"text": "\ud800"}])
def test_bad_requests_change_nothing(me, bad):
    before = state(me.store)
    refused("bad_request", me.save, **{"text": "a", **bad})
    assert state(me.store) == before


def test_the_store_itself_refuses_what_only_one_database_could_keep(me):
    """Also for those who do not come through save() of the service: cutting again, and copies."""
    from memdepot.store import Draft, Fact
    saved, before = me.save("the port is 8080"), state(me.store)
    refused("bad_request", me.store.save, me.who, "r", Draft("a\0", "s", (Fact("a"),), "2026-12-01"))
    refused("bad_request", me.store.save, me.who, "r", Draft("a", "s", (Fact("a", "b\0"),), "2026-12-01"))
    refused("bad_request", me.store.recut, me.who, saved["id"], [Fact("a\0")])
    assert {k: v for k, v in state(me.store).items() if k != "request"} == {k: v for k, v in before.items() if k != "request"}


def test_a_word_of_thousands_of_letters(me):
    """PostgreSQL cannot index it as it is. It is found as a whole, not by its beginning, and leaves with its note."""
    long, other = "".join(random.Random(1).choices(string.ascii_letters, k=3900)), "x" * 64
    saved = me.save(f"the blob {long} lies there")
    me.save(f"the blob {long[:-1]} lies here")
    me.save(f"the sum {other} is right")
    assert [r["id"] for r in me.search(long.lower())] == [saved["id"]] and me.search(long[:200]) == [] and len(me.search(other)) == 1
    index_is_right(me.store)
    me.forget(saved["id"])
    assert me.search(long) == []
    index_is_right(me.store)
    assert me.save("a" + long * 2)["created"]


def test_an_empty_key_is_no_key(me):
    first = me.save("the port is 8080", decision_key="")
    assert me.save("the port is 8080", decision_key="") == {**first, "created": False} and me.save("the port is 8080")["id"] == first["id"]
    assert me.store.read(me.who, first["id"])["decision_key"] is None


def test_a_decision_made_after_the_clock_was_set_back_is_the_newest(db, me, clock):
    """Without a time given it holds from now on. "Now" is not before what was saved already, also after a restart."""
    me.save(A, decision_key=KEY)
    back = clock() - dt.timedelta(hours=2)
    again = Person(db.open(lambda: back), me.who)
    assert again.answer(KEY) == A
    again.save(B, decision_key=KEY)
    assert again.answer(KEY) == B and [v["text"] for v in again.store.history(me.who, "", KEY)] == [A, B]


@pytest.mark.parametrize("back", [dt.timedelta(hours=2), dt.timedelta(hours=49), dt.timedelta(days=400)])
def test_a_newer_decision_stays_the_newest_when_the_clock_goes_on(db, me, clock, back):
    """However far the clock was set back, the old decision does not come back when that time is reached again (N3)."""
    me.save(A, decision_key=KEY)
    clock.tick(**{"seconds": -back.total_seconds()})
    again = Person(db.open(clock), me.who)
    again.save(B, decision_key=KEY)
    assert again.answer(KEY) == B
    clock.tick(seconds=back.total_seconds() + 3600)
    assert again.answer(KEY) == B and Person(db.open(clock), me.who).answer(KEY) == B


def test_versions_come_in_pages(me, monkeypatch):
    monkeypatch.setattr(base, "PAGE", 250)
    ids = [me.save(f"{i:03d}" + "x" * 97, decision_key=KEY, valid_from=f"2026-11-{i + 1:02d}T00:00:00Z")["id"] for i in range(7)]
    seen, before = [], None
    for _ in range(9):
        page = me.store.read(me.who, ids[3], before)
        seen = [v["id"] for v in page["versions"]] + seen
        assert len(page["versions"]) <= 2 and page["id"] == ids[3]
        before = page.get("older")
        if before is None:
            break
    assert seen == ids
    refused("bad_request", me.store.read, me.who, ids[0], "yesterday")


def test_a_large_search_answer_is_cut_between_results(me, monkeypatch):
    for i in range(5):
        me.save(f"blob {i} " + "가" * 5000, facts=[f"blob {i} " + "가" * 5000])
    whole = me.memory.search(me.who, "blob")
    assert len(whole["results"]) == 5 and "left_out" not in whole
    monkeypatch.setattr(service, "PAGE_BYTES", 40_000)
    some = me.memory.search(me.who, "blob")
    assert some["results"] == whole["results"][:1] and some["left_out"] == 4


def test_what_was_left_out_is_said_for_every_field(me):
    hidden = "password=" + "MadeupValue42"
    saved = me.save("fine", source=f"from {hidden}", project=hidden, facts=["fine", f"one\n{hidden}"])
    assert saved["redacted"] == [{"field": f, "kind": "assignment", "line": n, **more} for f, n, more in
                                 (("source_ref", 1, {}), ("project", 1, {}), ("facts", 2, {"fact": 2}))]
    assert me.save("decision", decision_key=hidden)["redacted"] == [{"field": "decision_key", "kind": "assignment", "line": 1}]
    assert "MadeupValue42" not in repr(state(me.store)) + repr(me.store.export(me.who)) + repr(left_out(saved)) and "facts 2, line 2" in repr(left_out(saved))


def test_a_note_with_many_facts_is_saved_before_its_vectors(db, clock):
    """The models take their time; the answer does not wait for hundreds of facts."""
    me = Person(db.open(clock), access("ann"), FakeModel())
    assert me.save("few", facts=["fact a", "fact b"])["meaning"] == "ready"
    many = me.save("many", facts=[f"number {i} is a fact" for i in range(service.FILL + 1)])
    assert many["meaning"] == "pending" and me.texts("number 7") and len(me.store.maintenance.pending(me.memory.space["id"])) == service.FILL + 1
    me.memory.fill_vectors()
    assert me.store.maintenance.pending(me.memory.space["id"]) == []


def test_secrets_never_reach_the_store(me):
    token = "ghp_" + "0123456789abcdefghijABCDEFGHIJ0123456789"
    saved = me.save(f"first line\nthe token is {token}", source=f"https://x:{token}@host/repo")
    assert saved["redacted"] == [{"field": "text", "kind": "github-token", "line": 2}, {"field": "source_ref", "kind": "github-token", "line": 1}]
    assert token not in repr(state(me.store)) and token not in repr(me.store.read(me.who, saved["id"]))


def test_the_list_of_what_is_decided_now(db, clock):
    """For the note at the start of a session, when somebody has asked for the text."""
    p = Person(store := db.open(clock), owner(db.open(clock)))
    for key, text, project in (("a", "Red.", ""), ("a", "Green.", ""), ("a", "Blue.", "shop"), ("b", "Oak.", ""), ("c", "Gone.", "")):
        note = p.save(text, decision_key=key, project=project)
        clock.tick(hours=1)
    p.save("No decision.")
    p.forget(note["id"])
    p.save("Later.", decision_key="d", valid_from="2027-06-01T00:00:00Z")
    assert [(d["project"], d["decision_key"], d["text"]) for d in store.decisions(p.who, 10)] == [("", "b", "Oak."), ("shop", "a", "Blue."), ("", "a", "Green.")]
    assert [d["text"] for d in store.decisions(p.who, 1)] == ["Oak."] and store.decisions(access(no_id()), 10) == []
