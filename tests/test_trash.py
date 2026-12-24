"""Trash, purge, copies."""
from __future__ import annotations

import datetime as dt
import json
import os
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from helpers import Db, FakeModel, Person, access, index_is_right, owner, purge, refused, state
from memdepot import files
from memdepot.errors import MemdepotError
from memdepot.home import Home
from memdepot.server import Server
from memdepot.store import Fact

NOTE = "# Backup\n\n- The nightly copy starts at 04:15 on 2026-12-01\n- Tapes are kept in the green cabinet for a year"


@pytest.fixture
def me(db, clock):
    return Person(db.open(clock), access("ann"), FakeModel())


def everywhere(me, saved_at) -> str:
    """All that can be read about anything, in one string."""
    at = me.store.now()
    out = [me.search(q, as_of=t) for q in ("nightly copy", "green cabinet tapes", "2026-12-01") for t in (None, saved_at, at)]
    out.append(me.store.export(me.who))
    similar = me.save("- The nightly copy starts at 04:15 on 2026-12-01", source="probe")
    out.append(similar["similar"])
    purge(me.store, me.who, me.forget(similar["id"])["notes"][0])
    return json.dumps(out)


def test_R1_trash_hides_the_whole_note_and_restore_brings_it_back(me, clock):
    saved = me.save(NOTE)
    at = me.store.now()
    before, found = me.store.read(me.who, saved["id"]), me.search("nightly copy")
    assert "nightly" in everywhere(me, at) and "cabinet" in everywhere(me, at)
    clock.tick(minutes=1)
    plan = me.store.trash_plan(me.who, saved["facts"][0])       # one fact is named, the whole note is shown
    assert [f["id"] for f in plan["facts"]] == saved["facts"] and plan["notes"] == [saved["id"]]
    me.store.trash(me.who, saved["facts"][0], plan["approval"])
    left = everywhere(me, at)
    assert "nightly" not in left and "cabinet" not in left
    for any_id in (saved["id"], *saved["facts"]):
        refused("not_found", me.store.read, me.who, any_id)
    assert [t["id"] for t in me.store.trashed(me.who)] == [saved["id"]]
    me.store.restore(me.who, saved["id"])
    assert me.store.read(me.who, saved["id"]) == before and me.search("nightly copy") == found
    index_is_right(me.store)


def test_R2_the_same_sentence_in_two_notes(me):
    one = me.save("The door code changes every March", source="a.md")
    two = me.save("The door code changes every March", source="b.md")
    result, = me.search("door code")
    assert len(result["facts"]) == 1 and sorted(result["facts"][0]["notes"]) == sorted([one["id"], two["id"]])
    plan = me.store.trash_plan(me.who, one["id"])
    assert plan["also_in"] == [two["id"]]
    me.store.trash(me.who, one["id"], plan["approval"])
    result, = me.search("door code")
    assert result["id"] == two["id"] and result["facts"][0]["notes"] == [two["id"]]


@pytest.mark.parametrize("bad", ["1", 1, "", None, "n-4f7k2m", "x" * 36])
def test_R3_only_ids(me, bad):
    me.save(NOTE)
    before = state(me.store)
    for call in (me.store.trash_plan, me.store.read, me.store.restore, me.store.purge_plan):
        refused("bad_id", call, me.who, bad)
    for call in (me.store.trash, me.store.purge):
        refused("bad_id", call, me.who, bad, "yes")
    assert state(me.store) == before


def two_versions(me):
    return [me.save(t, decision_key="deploy.day", valid_from=f"2026-12-0{d}T00:00:00Z")["id"] for d, t in ((1, "decision: Tuesday"), (2, "decision: Thursday"))]


def test_R4_a_decision_goes_with_all_versions(me):
    old, new = two_versions(me)
    plan = me.store.trash_plan(me.who, new)
    assert plan["notes"] == [old, new] and plan["becomes_current"] is None
    me.store.trash(me.who, new, plan["approval"])
    assert me.answer("deploy.day") is None and me.store.history(me.who, "", "deploy.day") == []


def test_R4_one_version_only_after_saying_what_becomes_true(me):
    old, new = two_versions(me)
    plan = me.store.trash_plan(me.who, new, version=True)
    assert plan["notes"] == [new] and plan["becomes_current"] == {"id": old, "text": "decision: Tuesday"}
    before = state(me.store)
    refused("changed", me.store.trash, me.who, new, "yes", True)
    refused("changed", me.store.trash, me.who, new, plan["approval"], False)       # approved one version, not the decision
    assert state(me.store) == before
    me.store.trash(me.who, new, plan["approval"], True)
    assert me.answer("deploy.day") == "decision: Tuesday"
    assert me.store.restore(me.who, new)["notes"] == [new] and me.answer("deploy.day") == "decision: Thursday"


def test_R4_an_approval_is_for_what_was_shown(me):
    old, new = two_versions(me)
    plan = me.store.trash_plan(me.who, new)
    me.save("decision: Friday", decision_key="deploy.day")
    refused("changed", me.store.trash, me.who, new, plan["approval"])
    assert me.answer("deploy.day") == "decision: Friday"


def test_versions_trashed_one_by_one_come_back_one_by_one(me):
    old, new = two_versions(me)
    me.forget(new, version=True)
    me.forget(old)
    assert me.store.restore(me.who, old)["notes"] == [old] and me.answer("deploy.day") == "decision: Tuesday"


def test_R5_what_a_note_replaced_comes_back_with_its_trash(me, clock):
    a = me.save("The printer is on port 9100")
    clock.tick(minutes=1)
    b = me.save("The printer is on port 631", replaces=a["facts"])
    assert me.texts("printer port") == ["The printer is on port 631"]
    plan = me.store.trash_plan(me.who, b["id"])
    assert [f["id"] for f in plan["facts_back"]] == a["facts"]
    me.store.trash(me.who, b["id"], plan["approval"])
    assert me.texts("printer port") == ["The printer is on port 9100"]
    clock.tick(minutes=1)
    me.store.restore(me.who, b["id"])
    assert me.texts("printer port") == ["The printer is on port 631"]
    index_is_right(me.store)
    me.forget(b["id"])
    purge(me.store, me.who, b["id"])
    assert me.texts("printer port") == ["The printer is on port 9100"]


SECRET = "zanzibarquokka"


def test_R6_purge_leaves_no_bytes(db, me, clock):
    for i in range(30):
        me.save(f"ordinary note number {i} about the garden and the fence")
    saved = me.save(f"# {SECRET}head\n\nThe {SECRET} is under the third stone, 2026-12-01", source=f"{SECRET}.md", request_id="r1", project=f"{SECRET}p")
    keyed = me.save(f"decision: {SECRET}", decision_key=f"{SECRET}.key", request_id="r2")
    me.search(SECRET)
    assert held(db, me.store)
    for s in (saved, keyed):
        me.forget(s["id"])
        purge(me.store, me.who, s["id"])
    me.store.maintenance.scrub()
    assert held(db, me.store) == []
    assert SECRET not in json.dumps([me.store.export(me.who), me.store.trashed(me.who), state(me.store)])
    refused("not_found", me.store.restore, me.who, saved["id"])
    # the request was done and its memory is gone: neither "saved" nor saved again, whatever the text is now
    before = state(me.store)
    for text in ("whatever the text is now", f"decision: {SECRET}"):
        assert "deleted" in refused("changed", me.save, text, request_id="r1").message
        refused("changed", me.save, text, decision_key="a.key", request_id="r2")
    assert state(me.store) == before and held(db, me.store) == []
    index_is_right(me.store)


def held(db, store) -> list[str]:
    """What is still found after PostgreSQL had its time: other tests write into the same WAL, and a segment goes with the
    second checkpoint after it."""
    for _ in range(20):
        out = held_now(db, store)
        if db.kind == "sqlite" or not any("pg_wal" in x for x in out):
            break
        time.sleep(0.1)
    return out


def held_now(db, store) -> list[str]:
    """The files of the database that have the word in them. Also: no vector in memory without its fact."""
    if db.kind == "sqlite":
        files = [p for p in db.folder.iterdir() if p.is_file() and not p.name.startswith("kept_")]
        assert {"memory.db", "memory.db-wal"} <= {p.name for p in files}
        table = store._vectors
        with store._read() as tx:
            live = {r[0] for r in tx.run("SELECT n FROM fact_index", ())}
        assert not table.rows[:table.used][table.scopes[:table.used] < 0].any() and not table.rows[table.used:].any()
        assert set(table.place) == (live if table.space is not None else set()) and (table.space is not None or not table.rows.size)
        return [p.name for p in files if SECRET.encode() in p.read_bytes()]
    import psycopg
    out = [db.log.name] if db.log.exists() and SECRET in db.log.read_text() else []
    with psycopg.connect(db.where, autocommit=True) as c:
        # two switches: the segment that was in use at the purge has to be finished and then dropped
        for _ in range(2):
            c.execute("CHECKPOINT")
            c.execute("SELECT pg_switch_wal()")
        c.execute("CHECKPOINT")
        home = c.execute("SELECT 'base/' || oid FROM pg_database WHERE datname = current_database()").fetchone()[0]
        for folder in (home, "pg_wal"):
            for name, in c.execute("SELECT f FROM pg_ls_dir(%s) f", (folder,)).fetchall():
                path = f"{folder}/{name}"
                row = c.execute("SELECT position(%s::bytea IN pg_read_binary_file(%s, 0, 1 << 29, true)) WHERE NOT (pg_stat_file(%s, true)).isdir", (SECRET.encode(), path, path)).fetchone()
                if row and row[0]:
                    out.append(path)
    return out


def put_back(db, kept, clock=None) -> Person:
    """The database as it was, by whoever keeps the backups of this computer. The file beside it stays."""
    db.close()
    db.put_back(kept)
    store = db.open(clock)
    return Person(store, access("ann"), FakeModel())


def copied(db, me, clock=None) -> tuple[str, Person]:
    db.close()
    kept = db.keep()
    return kept, Person(db.open(clock), me.who, FakeModel())


def removals(db) -> list[tuple]:
    """(number, note, action) of every line about a note; a line that cannot be read is an error."""
    return [(seq, note, action) for _, seq, _, note, action, _ in map(json.loads, db.log.read_text().splitlines()) if note]


def test_the_file_of_removals_when_a_write_stops_half_way(db, me, monkeypatch):
    """A full disk takes a part of the line. The removal stands, and the next one writes both."""
    one, two = me.save("The green pen is in the bag"), me.save("The red pen is in the cup")
    write, calls = os.write, []

    def full(fd, data):
        calls.append(1)
        if len(calls) > 1:
            raise OSError(28, "no space left")
        return write(fd, bytes(data[:15]))
    with monkeypatch.context() as m:
        m.setattr(files.os, "write", full)
        me.forget(one["id"])
    assert len(calls) == 2 and me.store.trashed(me.who)[0]["id"] == one["id"]
    me.forget(two["id"])
    assert removals(db) == [(1, one["id"], "trash"), (2, two["id"], "trash")]


def test_R8_cutting_again_keeps_ids_and_replacements(me, clock):
    text = "The router is in the hall. The switch is in the attic. The modem is in the cellar."
    old = me.save(text, facts=["The router is in the hall.", "The switch is in the attic. The modem is in the cellar."])
    new = me.save("The router is in the kitchen", replaces=old["facts"][:1])
    clock.tick(minutes=1)
    done = me.store.recut(me.who, old["id"], [Fact("The router is in the hall."), Fact("The switch is in the attic."), Fact("The modem is in the cellar.")])
    assert done["changed"] and done["kept"] == old["facts"][:1] and done["gone"] == old["facts"][1:]
    assert me.store.read(me.who, new["id"])["replaces"] == old["facts"][:1]
    assert "The router is in the hall." not in me.texts("router switch modem") and "The modem is in the cellar." in me.texts("modem cellar")
    index_is_right(me.store)
    # a fact that somebody replaced would disappear: the note stays, and the fact is named
    before = state(me.store)
    done = me.store.recut(me.who, old["id"], [Fact(text)])
    assert not done["changed"] and done["held"] == old["facts"][:1] and state(me.store) == before


def test_thirty_days_in_the_trash(me, clock):
    old, new = me.save("The green pen is in the bag"), me.save("The red pen is in the cup")
    me.forget(old["id"])
    clock.tick(days=20)
    me.forget(new["id"])
    clock.tick(days=11)
    assert me.store.maintenance.purge_expired() == 1
    assert [t["id"] for t in me.store.trashed(me.who)] == [new["id"]]


def test_purge_needs_the_trash_first(me):
    saved = me.save("The green pen is in the bag")
    with pytest.raises(MemdepotError, match="in the trash"):
        purge(me.store, me.who, saved["id"])


# ------------------------------------------------------------------ everywhere a text can stay
@pytest.mark.parametrize("drop", ["rebuild_index", "other_writer"])
def test_R6_vectors_leave_the_memory_when_the_table_is_dropped(db, me, drop):
    saved = me.save(f"The {SECRET} is under the third stone")
    me.search(SECRET)
    if drop == "rebuild_index":
        me.store.maintenance.rebuild_index()
        me.forget(saved["id"])
    else:                                                # its writes are not followed here
        Person(db.open(), me.who).forget(saved["id"])
        me.save("something else about the garden")
    purge(me.store, me.who, saved["id"])
    me.store.maintenance.scrub()
    assert held(db, me.store) == []


def one_round(store, folder, model=None) -> None:
    """The server's own housekeeping, once."""
    server = Server(Home(folder), Person(store, access("x"), model).memory)
    server.ending.wait = server.wake.wait = lambda timeout=None: server.ending.set()
    server._housekeeping()


def test_R6_the_server_cleans_up_after_a_purge_by_hand(db, me, tmp_path, monkeypatch):
    saved = me.save(f"The {SECRET} is under the third stone")
    me.forget(saved["id"])

    def busy():
        raise MemdepotError("busy", "somebody still reads")
    with monkeypatch.context() as m:
        m.setattr(me.store, "_scrub", busy)
        assert purge(me.store, me.who, saved["id"])["cleaned"] is False          # it is deleted, only its bytes are left
        one_round(me.store, tmp_path / "home")
    refused("not_found", me.store.restore, me.who, saved["id"])
    assert held(db, me.store) != []
    again = db.open()                                    # what is left to do outlives the server
    one_round(again, tmp_path / "home")
    assert held(db, me.store) == [] and again.maintenance.clean_up(daily=False)


def test_R6_a_search_and_a_purge_do_not_wait_for_each_other(db, me):
    """The search reads the old state and needs the line of saves to load its vectors; the purge has the line and waits for readers."""
    saved = me.save(f"The {SECRET} is under the third stone")
    keep = me.save("The green pen is in the bag")
    me.forget(saved["id"])
    me.store.maintenance.rebuild_index()
    space, vector = me.memory.space["id"], me.memory.local.embed(["green pen"])[0]
    reading, purging, near = threading.Event(), threading.Event(), me.store._near

    def slowly(*args):
        assert args[0].one("SELECT count(*) FROM note")          # from here on it sees this state, and the WAL has to stay
        reading.set()
        assert purging.wait(10)
        time.sleep(0.2)
        return near(*args)
    me.store._near = slowly
    out = []
    search = threading.Thread(target=lambda: out.append(me.store.near(me.who, space, vector, me.store.now(), 5)))
    search.start()
    assert reading.wait(10)
    deleting = threading.Thread(target=lambda: out.append(purge(me.store, me.who, saved["id"])["notes"]))
    began = time.monotonic()
    deleting.start()
    purging.set()
    search.join(20)
    deleting.join(20)                                    # who waits for the other one gives up after BUSY_MS, 30 seconds
    assert time.monotonic() - began < 15 and [saved["id"]] in out and keep["facts"] in [[f for f, _ in x] for x in out if x != [saved["id"]]]


# ------------------------------------------------------------------ a request that was answered
def test_a_request_is_a_success_only_while_its_memory_is_there(me):
    """All ids of the answer are looked up again. In the trash is not there; back from the trash is."""
    one = me.save(NOTE, request_id="one")
    me.forget(one["id"])
    before = state(me.store)
    refused("changed", me.save, NOTE, request_id="one")
    refused("request_conflict", me.save, "another text", request_id="one")
    assert state(me.store) == before
    me.store.restore(me.who, one["id"])
    assert me.save(NOTE, request_id="one") == one
    me.forget(one["id"])
    purge(me.store, me.who, one["id"])
    with me.store._read() as tx:
        assert tx.one("SELECT digest FROM request WHERE request_id = 'one'") == ("",)       # a digest is made from the text, too


def test_a_request_after_cutting_again(me):
    saved = me.save("The router is in the hall. The switch is in the attic.", request_id="one", facts=["The router is in the hall.", "The switch is in the attic."])
    me.store.recut(me.who, saved["id"], [Fact("The router is in the hall."), Fact("The switch is in the attic."), Fact("Both are grey.")])
    same = {"request_id": "one", "facts": ["The router is in the hall.", "The switch is in the attic."]}
    text = "The router is in the hall. The switch is in the attic."
    assert me.save(text, **same) == saved                                                  # all it named is still there
    me.store.recut(me.who, saved["id"], [Fact(text)])
    before = state(me.store)
    assert "other facts" in refused("changed", me.save, text, **same).message
    assert state(me.store) == before


# ------------------------------------------------------------------ order without a clock
def test_versions_trashed_apart_stay_apart_when_the_clock_stands_still(db, me, clock):
    """Every removal by another run of the server, all at the same instant."""
    old, new = two_versions(me)
    stand = clock()
    for note in (new, old):
        Person(db.open(lambda: stand - dt.timedelta(days=3)), me.who).forget(note, version=True)
    store = db.open(clock)
    assert purge(store, me.who, new)["notes"] == [new]
    assert [t["id"] for t in store.trashed(me.who)] == [old]
    assert store.restore(me.who, old)["notes"] == [old]


# ------------------------------------------------------------------ what is shown before is what happens
def test_R4_the_version_before_may_have_been_replaced_by_another_note(me, clock):
    old, new = two_versions(me)
    plan = me.store.trash_plan(me.who, new, version=True)
    assert plan["becomes_current"]["id"] == old
    clock.tick(minutes=1)
    rule = me.save("There is no fixed day any more", replaces=[me.store.read(me.who, old)["facts"][0]["id"]])
    refused("changed", me.store.trash, me.who, new, plan["approval"], True)
    plan = me.store.trash_plan(me.who, new, version=True)
    assert plan["becomes_current"] is None and plan["facts_back"] == []
    me.store.trash(me.who, new, plan["approval"], True)
    assert me.answer("deploy.day") is None
    plan = me.store.trash_plan(me.who, rule["id"])       # now nothing else is in its way
    assert [f["id"] for f in plan["facts_back"]] == [me.store.read(me.who, old)["facts"][0]["id"]]
    me.store.trash(me.who, rule["id"], plan["approval"])
    assert me.answer("deploy.day") == "decision: Tuesday"


@pytest.mark.parametrize("seed", range(6))
def test_R4_the_plan_says_what_the_search_finds_afterwards(me, clock, seed):
    """Random histories: notes that replace facts, decisions, versions of tomorrow. What was hidden and can be found after the
    deletion is exactly what the plan named."""
    rng = random.Random(seed)
    facts = []
    for i in range(25):
        clock.tick(minutes=1)
        more = {}
        if rng.random() < .5:
            more = {"decision_key": f"k{rng.randrange(3)}", "valid_from": (clock() + dt.timedelta(hours=rng.randrange(-90, 9))).isoformat()}
        if facts and rng.random() < .5:
            more["replaces"] = rng.sample(facts, min(len(facts), rng.randint(1, 2)))
        facts += me.save(f"thing number {i}", source=f"s{i}", **more)["facts"]

    def found():
        at = me.store.now()
        return set(me.store.facts(me.who, facts, at))
    for _ in range(12):
        live = [n["id"] for n in me.store.export(me.who)]
        if not live:
            break
        note, version = rng.choice(live), rng.random() < .7
        before, plan = found(), me.store.trash_plan(me.who, note, version)
        me.store.trash(me.who, note, plan["approval"], version)
        named = {f["id"] for f in plan["facts_back"]}
        if plan["becomes_current"]:
            named.add(me.store.read(me.who, plan["becomes_current"]["id"])["facts"][0]["id"])
        assert found() - before == named
    index_is_right(me.store)


def test_a_database_with_two_names_is_not_opened(tmp_path):
    """The log of SQLite, our lock and the list of removals are found by the name: through the other one nobody would see them."""
    db = Db("sqlite", str(tmp_path / "memory.db"), tmp_path)
    Person(db.open(), access("ann")).save("The blue pen stays")
    db.close()
    os.link(db.where, tmp_path / "other.db")
    for name in ("memory.db", "other.db"):
        refused("unavailable", Db("sqlite", str(tmp_path / name), tmp_path).open)
    os.unlink(tmp_path / "other.db")
    assert Person(db.open(), access("ann")).texts("pen") == ["The blue pen stays"]
    db.close()


# ------------------------------------------------------------------ the database is put back, and the list beside it knows more
def test_R7_a_database_that_was_put_back_does_not_bring_back_what_was_removed(db, me, clock):
    """Both kinds of database: the start of the server makes it right. Restoring a backup has its own tests in test_backup.py."""
    keep, bin_, gone = (me.save(t)["id"] for t in ("The blue pen is in the drawer", "The red pen is in the cup", f"The {SECRET} pen is in the bag"))
    kept, me = copied(db, me, clock)
    clock.tick(hours=1)
    me.forget(gone)
    purge(me.store, me.who, gone)
    me.forget(bin_)
    later = me.save("The black pen is new")["id"]
    me = put_back(db, kept, clock)
    assert me.texts("pen") == ["The blue pen is in the drawer"] and me.store.read(me.who, keep)
    assert [t["id"] for t in me.store.trashed(me.who)] == [bin_]
    for note in (gone, later):
        refused("not_found", me.store.read, me.who, note)
    me.store.maintenance.scrub()                         # the old file had the text, and nothing here keeps it
    assert held(db, me.store) == []
    index_is_right(me.store)
    db.drop_kept()


@pytest.mark.parametrize("left", [0, 1, 20, -30, -2, -1])
def test_the_file_of_removals_is_whole_again_after_a_stop_in_a_line(db, me, left):
    """And it does its work: the database is put back, and the text does not come back."""
    gone = me.save("The green pen is in the bag")["id"]
    kept, me = copied(db, me)
    me.forget(gone)
    purge(me.store, me.who, gone)
    whole, first = db.log.read_bytes(), sum(map(len, db.log.read_bytes().splitlines(keepends=True)[:2]))        # the history, and the trash
    assert removals(db) == [(1, gone, "trash"), (2, gone, "purge")]
    db.log.write_bytes(whole[:first + left] if left >= 0 else whole[:left])
    db.open()
    assert sorted(removals(db)) == [(1, gone, "trash"), (2, gone, "purge")]
    me = put_back(db, kept)
    refused("not_found", me.store.restore, me.who, gone)
    assert me.texts("pen") == []
    db.drop_kept()


@pytest.mark.parametrize("cut", [1, 2, 40])
def test_a_line_without_its_end_is_still_a_line(db, me, cut):
    """Only the line feed is missing, and somebody else writes before anything is put back. Then the database is put back, too."""
    before, gone = me.save("The blue pen stays")["id"], me.save("The green pen is in the bag")["id"]
    older, me = copied(db, me)
    me.forget(gone)
    purge(me.store, me.who, gone)
    db.log.write_bytes(db.log.read_bytes()[:-cut])
    me.forget(before)                                    # writes the next line behind it, without a new start
    lines = [json.loads(x) for x in db.log.read_text().splitlines()]                                  # every one is whole
    assert [x[4] for x in lines if x[3] == before] == ["trash"] and ("purge" in [x[4] for x in lines if x[3] == gone]) == (cut == 1)
    db.open()                                            # and what was cut off is there again
    assert [a for _, n, a in sorted(removals(db)) if n == gone] == ["trash", "purge"]
    me = put_back(db, older)
    assert [t["id"] for t in me.store.trashed(me.who)] == [before]
    refused("not_found", me.store.read, me.who, gone)
    db.drop_kept()


@pytest.mark.parametrize("last", ["purge", "trash"])
def test_R7_when_the_clock_was_set_back(db, me, clock, last):
    """Trash, restore a day later, then the clock goes back and the note is removed for good. The restore has the latest time."""
    gone = me.save("The green pen is in the bag")["id"]
    kept, me = copied(db, me, clock)
    me.forget(gone)
    later, earlier = clock() + dt.timedelta(days=5), clock() - dt.timedelta(days=5)
    db.open(lambda: later).restore(me.who, gone)
    store = db.open(lambda: earlier)
    Person(store, me.who).forget(gone)
    if last == "purge":
        purge(store, me.who, gone)
    me = put_back(db, kept, lambda: earlier)
    refused("not_found", me.store.read, me.who, gone)
    assert [t["id"] for t in me.store.trashed(me.who)] == ([] if last == "purge" else [gone])
    db.drop_kept()


def test_numbers_go_on_when_the_database_was_put_back(db, me):
    """The file is ahead then. A number used twice would let an old line win over a new one."""
    pen = me.save("The green pen is in the bag")["id"]
    kept, me = copied(db, me)
    me.forget(pen)
    me.store.restore(me.who, pen)
    me.forget(pen)
    me = put_back(db, kept)                              # it learns from the file at once
    assert [t["id"] for t in me.store.trashed(me.who)] == [pen]
    me.store.restore(me.who, pen)
    me.forget(pen)
    me.store.restore(me.who, pen)
    assert [(n, a) for n, _, a in removals(db)] == [(1, "trash"), (2, "restore"), (3, "trash"), (4, "restore"), (5, "trash"), (6, "restore")]
    assert put_back(db, kept).texts("pen") == ["The green pen is in the bag"]
    db.drop_kept()


def test_two_histories_that_did_not_know_of_each_other(db, me):
    """The database was put back and the list of removals was the old one, too, and life went on. The numbers were given twice. Later
    the two lists are laid together. A deletion has no number to beat, so the text does not come back."""
    pen, cup = me.save("The green pen is in the bag")["id"], me.save("The red cup is on the table")["id"]
    older, me = copied(db, me)
    whole = db.log.read_bytes()
    me.forget(pen)
    purge(me.store, me.who, pen)
    known = db.log.read_bytes()
    db.log.write_bytes(whole)
    two = put_back(db, older)
    for _ in range(3):
        two.forget(pen)
        two.store.restore(me.who, pen)
    assert two.store.trashed(me.who) == [] and two.store.read(me.who, pen)
    db.close()
    db.log.write_bytes(db.log.read_bytes() + known)
    two = Person(db.open(), me.who)
    assert two.store.trashed(me.who) == [] and two.store.read(me.who, cup)
    refused("not_found", two.store.read, me.who, pen)
    db.drop_kept()


def test_C3_one_deletion_is_undone_in_two_places(db, me, clock):
    """Two computers with the same backup, and in both somebody asked for it as it was, a day apart. Two lines that differ only in
    their time: both are kept, and they say one thing."""
    pen = me.save("The green pen is in the bag")["id"]
    kept, me = copied(db, me, clock)
    me.forget(pen)
    purge(me.store, me.who, pen)
    scope, number, name, note, _, _ = json.loads(db.log.read_text().splitlines()[-1])
    here, there = ([scope, number + 1, name, note, "undo", f"2026-12-{d}T09:00:00.000000Z"] for d in (24, 25))
    for more in ([here], [there]):                       # one is in the database already when the other comes
        with db.log.open("a") as f:
            f.writelines(json.dumps(x) + "\n" for x in more)
        me = put_back(db, kept, clock) if more == [here] else Person(db.open(clock), me.who)
        assert me.store.restore(me.who, pen)["notes"] == [pen] if me.store.trashed(me.who) else me.store.read(me.who, pen)
    with me.store._read() as tx:
        assert tx.one("SELECT count(*) FROM removed WHERE action = 'undo' AND note_id = ?", (pen,)) == (2,)
    me.forget(pen)
    purge(me.store, me.who, pen)                          # another name, and nobody has undone it
    refused("not_found", put_back(db, kept, clock).store.read, me.who, pen)
    db.drop_kept()


@pytest.mark.parametrize("line", ['["me:ann", 1, "x", "y", "trash", "soon"]', "[1]", "{}", '["me:ann", 9223372036854775807123, "x", "{pen}", "trash", "2026-12-23T09:00:00.000000Z"]',
                                  '["me:ann", 9, "x", "{pen}", "forget", "2026-12-23T09:00:00.000000Z"]'])
def test_a_line_that_makes_no_sense_is_not_heard(db, me, line):
    pen = me.save("The green pen is in the bag")["id"]
    with db.log.open("a") as f:
        f.write(line.replace("{pen}", pen) + "\n")
    assert Person(db.open(), me.who).texts("pen") == ["The green pen is in the bag"]


def test_N6_time_does_not_go_back_behind_an_answer(db, me, clock):
    """The same text once more changes no memory, and still it was answered at a time. A new start knows it."""
    me.save("The green pen is in the bag")
    clock.tick(days=1, seconds=30)
    assert me.save("The green pen is in the bag", request_id="again")["created"] is False
    answered = me.store.now()
    db.close()
    clock.tick(seconds=-60)
    assert db.open(clock).now() >= answered


# ------------------------------------------------------------------ what was shown is what goes
@pytest.mark.parametrize("meanwhile", ["others went with it", "it was thrown away again", "nothing"])
def test_deleting_for_good_does_what_was_shown_or_nothing(db, clock, meanwhile):
    me = Person(db.open(clock), access("ann"))
    first, second = (me.save(f"Deploy on {day}.", decision_key="deploy.day")["id"] for day in ("Fridays", "Tuesdays"))
    me.forget(first, version=True)
    shown = me.store.purge_plan(me.who, first)
    assert [(n["id"], n["text"]) for n in shown["notes"]] == [(first, "Deploy on Fridays.")]
    if meanwhile != "nothing":
        me.store.restore(me.who, first)
        me.forget(first, version=meanwhile == "it was thrown away again")
    before = state(me.store)
    if meanwhile == "nothing":
        assert me.store.purge(me.who, first, shown["approval"])["notes"] == [first]
        return
    refused("changed", me.store.purge, me.who, first, shown["approval"])
    refused("changed", me.store.purge, me.who, first, None)
    assert state(me.store) == before
    now = me.store.purge_plan(me.who, first)
    assert {n["id"] for n in now["notes"]} == ({first, second} if meanwhile == "others went with it" else {first})
    assert len(me.store.purge(me.who, first, now["approval"])["notes"]) == len(now["notes"])


# ------------------------------------------------------------------ are the tables for searching what the notes say?
def full(db, clock) -> Person:
    store = db.open(clock)
    me = Person(store, owner(store))
    me.save("The cobalt lamp hangs in the hall since 2026-12-01")
    me.save("Deploy on Monday", decision_key="deploy")
    me.save("Deploy on Friday", decision_key="deploy", valid_from="2026-12-24")
    me.forget(me.save("The red lamp is in the cellar")["id"])
    return me


@pytest.mark.parametrize("harm", ["UPDATE fact_word SET word = 'tulips' WHERE word = 'cobalt'", "UPDATE fact_word SET scope = scope + 1", "UPDATE fact_word SET count = count + 1 WHERE word = 'lamp'",
                                  "DELETE FROM fact_word WHERE word = 'cobalt'", "UPDATE fact_day SET day = '1999-01-01' WHERE n = 1 AND day = '2026-12-01'", "DELETE FROM fact_day", "UPDATE fact_index SET len = 0",
                                  "UPDATE fact_index SET ends = NULL", "UPDATE fact_index SET starts = '2020-01-01T00:00:00.000000Z'", "UPDATE fact_index SET same = 'x'", "DELETE FROM fact_index WHERE n = 2"])
def test_what_is_wrong_in_the_tables_for_searching_is_found_and_made_again(db, clock, harm):
    me = full(db, clock)
    assert me.store.maintenance.check_index()
    before = state(me.store)
    with me.store._write(None) as tx:
        tx.run(harm)
    assert not me.store.maintenance.check_index()
    assert state(me.store) == before and me.store.maintenance.check_index()
    index_is_right(me.store)


def words(store) -> list[tuple]:
    with store._read() as tx:
        return sorted(tx.run("SELECT scope, word, n, count FROM fact_word"))


def test_two_who_find_the_same_wrong_tables_make_them_again_once(db, clock, monkeypatch):
    """The server's round and `doctor`. The second one looks again when its turn comes, and does not hold up the saves for nothing."""
    me = full(db, clock)
    before = words(me.store)
    with me.store._write(None) as tx:
        tx.run("DELETE FROM fact_word")
    looked, right, rebuild, made = threading.Barrier(2), me.store._index_is_right, me.store._rebuild, []
    first = threading.local()

    def both_look_before_one_writes(tx):
        out = right(tx)
        if not hasattr(first, "over"):
            first.over = True
            looked.wait(60)
        return out
    monkeypatch.setattr(me.store, "_index_is_right", both_look_before_one_writes)
    monkeypatch.setattr(me.store, "_rebuild", lambda tx: (made.append(1), rebuild(tx)))
    with ThreadPoolExecutor(2) as pool:
        assert [x.result(60) for x in [pool.submit(me.store.maintenance.check_index) for _ in range(2)]] == [False, False]
    assert len(made) == 1 and words(me.store) == before


def test_the_server_looks_at_the_tables_for_searching_once_a_day(db, clock, tmp_path):
    """On every kind of database, and also when there is no backup of today: here there cannot be one. And not at every start of a server."""
    me = full(db, clock)
    before = words(me.store)

    def wrong(day=None):
        with me.store._write(None) as tx:
            tx.run("DELETE FROM fact_word")
            if day:
                tx.run("UPDATE meta SET value = ? WHERE name = 'checked'", (day,))
    wrong()
    one_round(me.store, tmp_path / "home")
    assert words(me.store) == before
    wrong()
    one_round(me.store, tmp_path / "home")
    assert words(me.store) == []
    wrong(day="2001-01-01")
    one_round(me.store, tmp_path / "home")
    assert words(me.store) == before


def test_a_look_at_the_tables_that_fails_is_not_tried_every_minute(db, clock, tmp_path, monkeypatch):
    me, tried, rounds = full(db, clock), [], []

    def fails():
        tried.append(1)
        raise MemdepotError("busy", "too many saves are waiting; try again")
    monkeypatch.setattr(me.store.maintenance, "check_index", fails)
    server = Server(Home(tmp_path / "home"), me.memory)
    server.wake.wait = lambda timeout=None: (rounds.append(1), len(rounds) == 3 and server.ending.set())
    server._housekeeping()
    assert (len(tried), len(rounds)) == (1, 3)
    one_round(me.store, tmp_path / "home")                # the next server tries again
    assert len(tried) == 2


def test_a_check_of_the_tables_for_searching_reads_all_of_them(db, clock, monkeypatch):
    """In parts, so that not all of it is in memory at once."""
    from memdepot.store import base
    monkeypatch.setattr(base, "ROWS", 3)
    me = full(db, clock)
    assert me.store.maintenance.check_index()
    with me.store._write(None) as tx:
        tx.run("UPDATE fact_word SET count = 7 WHERE word = (SELECT max(word) FROM fact_word)")
    assert not me.store.maintenance.check_index()
