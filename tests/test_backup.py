"""Backups, putting one back, export. SQLite only; PostgreSQL has its own backups."""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from helpers import Db, FakeModel, Person, index_is_right, no_id, owner, purge, refused, state, until
from memdepot import backup, check, files
from memdepot.client import Client
from memdepot.errors import MemdepotError
from memdepot.home import Home
from memdepot.service import Memory
from memdepot.store import base

SECRET = "zanzibarquokka"


@pytest.fixture
def db(tmp_path):
    files.private_folder(tmp_path / "here")
    found = Db("sqlite", str(tmp_path / "here/memory.db"), tmp_path / "here")
    yield found
    found.close()


def person(db, clock) -> Person:
    store = db.open(clock)
    return Person(store, owner(store))


def restored(db, path, clock, as_it_was=False) -> tuple[dict, Person]:
    done = db.restore(path, as_it_was, clock)
    return done, person(db, clock)


def place(folder: Path) -> Db:
    files.private_folder(folder)
    return Db("sqlite", str(folder / "memory.db"), folder)


def gone_for_good(me, note) -> None:
    me.forget(note)
    purge(me.store, me.who, note)


# ------------------------------------------------------------------ what comes back
def test_R7_a_backup_does_not_bring_back_what_was_removed(db, clock):
    me = person(db, clock)
    keep, bin_, gone = (me.save(t)["id"] for t in ("The blue pen is in the drawer", "The red pen is in the cup", f"The {SECRET} pen is in the bag"))
    copy = db.backup(clock)
    clock.tick(hours=1)
    gone_for_good(me, gone)
    me.forget(bin_)
    later = me.save("The black pen is new")["id"]
    done, me = restored(db, copy, clock)
    plan = done["plan"]
    assert (plan.notes, plan.trashed, plan.deleted_again, plan.comes_back, plan.lost, plan.other_memory) == (1, 1, 2, 0, 1, False)
    assert done["searched"] and me.texts("pen") == ["The blue pen is in the drawer"]
    assert [t["id"] for t in me.store.trashed(me.who)] == [bin_]
    for note in (gone, later):
        refused("not_found", me.store.read, me.who, note)
    index_is_right(me.store)
    # not a byte of it in the database or beside it. What was in use is kept, and has what was saved since
    assert [p.name for p in db.folder.iterdir() if p.is_file() and SECRET.encode() in p.read_bytes()] == []
    assert backup.look(done["kept"]).notes == {keep: True, bin_: False, later: True}

    done, me = restored(db, copy, clock, as_it_was=True)
    assert done["plan"].comes_back == 2 and {n["id"] for n in me.store.export(me.who)} == {keep, bin_, gone}
    # and it stays that way: what was asked back is not removed by the next ordinary restore
    done, me = restored(db, copy, clock)
    assert (done["notes"], done["trashed"], done["plan"].comes_back) == (3, 0, 0)


def test_the_backup_as_it_was_also_puts_things_back_into_the_trash(db, clock):
    me = person(db, clock)
    pen = me.save("The green pen is in the bag")["id"]
    me.forget(pen)
    copy = db.backup(clock)
    purge(me.store, me.who, pen)
    for as_it_was in (True, False):                      # asked back once, it stays
        done, me = restored(db, copy, clock, as_it_was)
        assert (done["notes"], done["trashed"]) == (0, 1)
    assert me.store.restore(me.who, pen)["notes"] == [pen] and me.texts("pen") == ["The green pen is in the bag"]


def test_a_backup_keeps_versions_trash_and_replacements(db, clock):
    me = person(db, clock)
    two_versions(me)
    a = me.save("The printer is on port 9100")
    clock.tick(minutes=1)
    me.save("The printer is on port 631", replaces=a["facts"], request_id="r1")
    me.forget(me.save("Old and thrown away")["id"])
    copy, before = db.backup(clock), state(me.store)
    me.save("The scanner is new", request_id="r2")
    done, me = restored(db, copy, clock)
    after = state(me.store)
    assert [r for r in after.pop("request") if r[0] != "r2"] == before.pop("request") and after == before and (done["notes"], done["trashed"], done["decisions"]) == (4, 1, 1)
    assert me.texts("printer port") == ["The printer is on port 631"]
    # what was answered since is not done a second time, and what is kept about it has no text
    refused("changed", me.save, "The scanner is new", request_id="r2")
    refused("changed", me.save, "Something else", request_id="r2")
    assert me.save("The scanner is new")["created"]
    assert me.save("The printer is on port 631", replaces=a["facts"], request_id="r1")["id"] == me.search("printer port")[0]["id"]


def two_versions(me) -> list[str]:
    return [me.save(t, decision_key="deploy.day", valid_from=f"2026-12-0{d}T00:00:00Z")["id"] for d, t in ((1, "decision: Tuesday"), (2, "decision: Thursday"))]


def test_B5_things_that_went_to_the_trash_apart_stay_apart(db, clock):
    """The backup as it was has the versions in two groups, the database has them in one by now."""
    me = person(db, clock)
    old, new = two_versions(me)
    me.forget(new, version=True)
    clock.tick(days=3)
    me.forget(old, version=True)
    before, copy = {t["id"]: t["trashed_at"] for t in me.store.trashed(me.who)}, db.backup(clock)
    me.store.restore(me.who, old)
    me.store.restore(me.who, new)
    me.forget(new)
    assert len({t["trashed_at"] for t in me.store.trashed(me.who)}) == 1
    _, me = restored(db, copy, clock, as_it_was=True)
    assert {t["id"]: t["trashed_at"] for t in me.store.trashed(me.who)} == before
    assert purge(me.store, me.who, new)["notes"] == [new]
    assert me.store.restore(me.who, old)["notes"] == [old]


def test_the_plan_counts_a_version_that_has_to_make_room(db, clock):
    """Two versions for one instant, from two histories: one goes to the trash, and the plan says so before."""
    me = person(db, clock)
    first = me.save("decision: Tuesday", decision_key="deploy.day", valid_from="2026-12-01T00:00:00Z")["id"]
    me.forget(first)
    second = me.save("decision: Friday", decision_key="deploy.day", valid_from="2026-12-01T00:00:00Z")["id"]
    copy = db.backup(clock)
    me.forget(second)
    me.store.restore(me.who, first)
    me.forget(first)
    me.store.restore(me.who, second)
    me.forget(second)
    me.store.restore(me.who, first)
    lines = db.log.read_bytes().splitlines(keepends=True)
    db.close()
    db.log.write_bytes(b"".join(x for x in lines if not (second.encode() in x and b'"trash"' in x)))        # of these the file knows only the restore
    db.put_back(None)
    done, me = restored(db, copy, clock)
    assert (done["plan"].notes, done["plan"].trashed) == (done["notes"], done["trashed"]) == (1, 1)
    assert me.answer("deploy.day") == "decision: Tuesday"


# ------------------------------------------------------------------ whose backup it is (N2)
def test_N2_a_backup_in_a_new_database_beside_the_old_list(db, clock):
    """The database is lost. The new one has another person, and still knows what was deleted after the backup was made."""
    me = person(db, clock)
    keep, gone = me.save("The blue pen stays")["id"], me.save("The green pen is in the bag")["id"]
    copy = db.backup(clock)
    gone_for_good(me, gone)
    for asked_before in (True, False):                   # a tool may have made a new, empty database already
        db.close()
        db.put_back(None)
        if asked_before:
            assert person(db, clock).who != me.who
        done, again = restored(db, copy, clock)
        assert again.who == me.who and (done["notes"], done["plan"].deleted_again, done["plan"].other_memory) == (1, 1, asked_before)
        assert again.store.read(me.who, keep)["text"] == "The blue pen stays"
        refused("not_found", again.store.read, me.who, gone)


def test_N2_where_nothing_is_known_about_it(db, clock):
    """On another computer there is no list. Nobody can say what was deleted since, so it is not kept quiet."""
    me = person(db, clock)
    gone = me.save("The green pen is in the bag")["id"]
    copy = db.backup(clock)
    gone_for_good(me, gone)
    db.close()
    db.put_back(None)
    db.log.unlink()
    new = person(db, clock).who
    assert "as it was" in refused("bad_copy", db.restore, copy, False, clock).message
    assert person(db, clock).who == new                                        # nothing has changed
    done, again = restored(db, copy, clock, as_it_was=True)
    assert done["notes"] == 1 and again.who == me.who and again.texts("pen") == ["The green pen is in the bag"]
    later = db.backup(clock)                                                   # from now on it is known here
    again.forget(gone)
    done, again = restored(db, later, clock)
    assert (done["notes"], done["trashed"]) == (0, 1)


def test_N2_an_empty_backup_does_not_vouch_for_the_next_one(db, clock):
    """The first counterexample of the third review: E has no notes any more, but has a history; F was made after it."""
    me = person(db, clock)
    gone_for_good(me, me.save("The first pen")["id"])
    e = db.backup(clock)
    two = me.save("The second pen")["id"]
    f = db.backup(clock)
    gone_for_good(me, two)
    db.close()
    db.put_back(None)
    db.log.unlink()
    for copy in (f, e, f):
        refused("bad_copy", db.restore, copy, False, clock)
    done, me = restored(db, e, clock, as_it_was=True)
    assert (done["notes"], done["trashed"]) == (0, 0)
    refused("bad_copy", db.restore, f, False, clock)                           # what was learned with E is known as far as E goes
    assert restored(db, e, clock)[0]["notes"] == 0


def test_N2_only_a_new_database_takes_another_name(db, clock, tmp_path):
    """The shorter one: a backup from before the first memory, of somebody else, and there is a note here already."""
    other = place(tmp_path / "there")
    them = person(other, clock)
    empty = other.backup(clock)
    them.save("The red cup is theirs")
    full = other.backup(clock)
    other.close()
    me = person(db, clock)
    pen = me.save("The blue pen is mine")["id"]
    for copy in (empty, full):
        for as_it_was in (False, True):
            assert "another memory" in refused("bad_copy", db.restore, copy, as_it_was, clock).message
    me = person(db, clock)
    assert me.store.read(me.who, pen)


def test_a_backup_from_before_the_first_memory_of_the_same_person(db, clock):
    me = person(db, clock)
    empty = db.backup(clock)
    pen = me.save("The blue pen is mine")["id"]
    done, me = restored(db, empty, clock)
    assert (done["notes"], done["plan"].lost, me.store.export(me.who)) == (0, 1, [])
    assert backup.look(done["kept"]).notes == {pen: True}


# ------------------------------------------------------------------ a refusal changes nothing (C1)
def test_C1_a_backup_that_is_refused_does_not_move_the_time(db, clock, tmp_path):
    """Its clock was ahead. The trash here still has all its days."""
    other = place(tmp_path / "there")
    clock.tick(days=40)
    person(other, clock).save("The red cup is theirs")
    theirs = other.backup(clock)
    other.close()
    clock.tick(days=-40)
    me = person(db, clock)
    pen = me.save("The green pen is in the bag")["id"]
    me.forget(pen)
    now, who = me.store.now(), me.who
    for as_it_was in (False, True):
        refused("bad_copy", db.restore, theirs, as_it_was, clock)              # which also compares every byte
    me = person(db, clock)
    assert me.who == who and me.store.now()[:19] == now[:19]
    assert me.store.maintenance.purge_expired() == 0 and me.store.restore(me.who, pen)["notes"] == [pen]


def harmed(path: Path, *commands) -> Path:
    out = path.with_name(f"harmed-{no_id()}.db")
    out.write_bytes(path.read_bytes())
    out.chmod(0o600)
    with contextlib.closing(sqlite3.connect(out)) as c, c:
        for x in commands:
            c.execute(x)
    return out


@pytest.mark.parametrize("command", [
    "UPDATE removed SET at = 'soon' WHERE action = 'trash'", "UPDATE removed SET seq = 1 << 60 WHERE action = 'trash'", "UPDATE removed SET action = 'forget' WHERE action = 'trash'",
    "UPDATE removed SET action = 'restore' WHERE action = 'trash'", "UPDATE note SET trashed_at = NULL, trash_batch = NULL", "UPDATE event SET at = '9999-12-31T23:59:59.999999Z'",
    "DELETE FROM meta", "UPDATE meta SET value = 99 WHERE name = 'schema'", "DROP TABLE fact_word", "CREATE TABLE more(x)", "INSERT INTO scope(id) VALUES('team:1')",
    "CREATE TRIGGER t AFTER INSERT ON event BEGIN DELETE FROM note; END",
    "UPDATE note SET text = 'The green pen is in the bin'", "UPDATE fact SET text = 'The green pen is in the bin'", "UPDATE note SET source_ref = 'somebody'",
    "UPDATE fact SET id = '00000000-0000-0000-0000-000000000000'", "DELETE FROM fact"])
def test_a_harmed_backup_is_refused(db, clock, command):
    me = person(db, clock)
    pen = me.save("The green pen is in the bag")["id"]
    me.forget(pen)
    bad = harmed(db.backup(clock), command)
    for as_it_was in (False, True):
        refused("bad_copy", db.restore, bad, as_it_was, clock)
    assert [t["id"] for t in person(db, clock).store.trashed(me.who)] == [pen]


@pytest.mark.parametrize("cut", [0, 100, 0.5, 0.95, -1])
def test_a_file_that_is_no_backup(db, clock, cut):
    me = person(db, clock)
    for i in range(30):
        me.save(f"ordinary note number {i} about the garden and the fence")
    copy = db.backup(clock)
    data = copy.read_bytes()
    bad = copy.with_name("bad.db")
    bad.write_bytes(data[:cut if isinstance(cut, int) else int(len(data) * cut)])
    refused("bad_copy", db.restore, bad, False, clock)
    refused("not_found", backup.plan_restore, db, "2020-01-01")
    refused("bad_request", backup.plan_restore, db, db.where)


def test_the_approval_is_for_what_was_shown(db, clock):
    me = person(db, clock)
    me.save("The green pen is in the bag")
    copy = db.backup(clock)
    plan = backup.plan_restore(db, str(copy), clock=clock)
    assert plan == backup.plan_restore(db, copy.name, clock=clock)             # by name, and as often as one likes
    later = me.save("The red pen came in between")["id"]
    db.close()
    refused("changed", backup.put_back, db, plan, clock=clock)
    assert person(db, clock).store.read(me.who, later)
    db.close()
    assert backup.plan_restore(db, str(copy), clock=clock).lost == 1


def test_a_database_that_cannot_be_read_any_more(db, clock):
    """The reason why somebody needs a backup. Its bytes are kept, and the list beside it still says what was deleted."""
    me = person(db, clock)
    keep, gone = me.save("The blue pen stays")["id"], me.save("The green pen is in the bag")["id"]
    copy = db.backup(clock)
    gone_for_good(me, gone)
    db.close()
    broken = b"\0" * 5000 + os.urandom(3000)
    Path(db.where).write_bytes(broken)
    done, me = restored(db, copy, clock)
    assert [n["id"] for n in me.store.export(me.who)] == [keep] and done["plan"].deleted_again == 1
    assert Path(done["kept"]).read_bytes() == broken


# ------------------------------------------------------------------ a stop in the middle
STEPS = ["unpacked", "compared", "kept", "replaced", "done"]
KILLED = """
import os, signal, sys
from memdepot import backup, check, files
from memdepot.home import Home
home, step = Home(sys.argv[1]), sys.argv[3]
stop = lambda: os._exit(9)
if step == "replaced":                 # after the new file is in its place, before anybody has opened it
    was = files.replace
    files.replace = lambda a, b: (was(a, b), str(b) == home.database and stop())
backup.put_back(home, backup.plan_restore(home, sys.argv[2]), lambda s: s == step and stop())
"""


@pytest.mark.parametrize("step", STEPS)
def test_a_stop_in_the_middle_leaves_the_old_one_or_the_new_one(tmp_path, step):
    home = Home(tmp_path / "home")
    db = Db("sqlite", home.database, home.folder)
    me = person(db, None)
    keep, gone = me.save("The blue pen stays")["id"], me.save(f"The {SECRET} pen is in the bag")["id"]
    copy = db.backup()
    gone_for_good(me, gone)
    later = me.save("The red pen came later")["id"]
    db.close()
    done = subprocess.run([sys.executable, "-c", KILLED, str(home.folder), str(copy), step], capture_output=True, timeout=60)
    assert done.returncode == 9, done.stderr.decode()
    client = Client(home, "test")                        # whoever comes next, with the real server
    try:
        client.ask("status")
        there = {n for n in (keep, gone, later) if not isinstance(attempt(lambda n=n: client.ask("read", id=n)), str)}
        assert there == ({keep} if step in ("replaced", "done") else {keep, later})
    finally:
        client.ask("stop")
        client.close()
    with home.lock(wait=60) as free:                     # Windows lets nobody read the file of a lock that is held
        assert free
    left = [p.name for p in home.folder.rglob("*") if ".part" in p.name or ".unfinished" in p.name]
    assert left == [] and [p.name for p in home.folder.iterdir() if p.is_file() and SECRET.encode() in p.read_bytes()] == []


def attempt(call):
    try:
        return call()
    except MemdepotError as e:
        return e.code


@pytest.mark.parametrize("what", ["take_over", "compare", "before", "replace"])
def test_an_error_in_the_middle_changes_nothing(db, clock, monkeypatch, what):
    me = person(db, clock)
    me.save("The blue pen stays")
    copy = db.backup(clock)
    later = me.save("The red pen came later")["id"]
    replace = files.replace

    def fails(*args, **more):
        if what == "replace" and str(args[1]) != db.where:
            return replace(*args, **more)
        raise OSError(28, "no space left")
    where = {"take_over": type(me.store.maintenance), "replace": files}.get(what, backup)
    with monkeypatch.context() as m, pytest.raises(OSError, match="no space"):
        m.setattr(where, what, fails)
        db.restore(copy, False, clock)
    assert person(db, clock).store.read(me.who, later) and not list(db.folder.glob("*.part*")) + list(db.folder.glob("*.unfinished"))


def test_the_comparison_notices(db, clock, monkeypatch):
    """Whatever goes wrong while the new file is made, it is not put in the place of the old one."""
    me = person(db, clock)
    two_versions(me)
    a = me.save("The blue pen stays")
    me.save("The blue pen is lost", replaces=a["facts"])
    me.forget(me.save("Thrown away")["id"])
    copy = db.backup(clock)
    kind = type(me.store.maintenance)
    take_over = kind.take_over
    for harm in ("UPDATE note SET text = 'x' WHERE decision_key IS NULL AND trashed_at IS NULL", "DELETE FROM replacement", "DELETE FROM fact WHERE seq = 0 AND note_id IN (SELECT id FROM note WHERE decision_key IS NOT NULL)",
                 "UPDATE note SET trashed_at = NULL, trash_batch = NULL", "UPDATE note SET valid_from = '2026-11-01T00:00:00.000000Z' WHERE valid_from LIKE '2026-12-01%'",
                 "DELETE FROM fact_word", "DELETE FROM fact_index", "DELETE FROM removed WHERE action = 'trash'", "UPDATE meta SET value = 'somebody' WHERE name = 'person'"):
        def harmful(self, *args, harm=harm):
            take_over(self, *args)
            with self.store._write(None) as tx:
                tx.run(harm)
        with monkeypatch.context() as m:
            m.setattr(kind, "take_over", harmful)
            assert "did not come out right" in refused("bad_copy", db.restore, copy, False, clock).message, harm
    assert db.restore(copy, False, clock)["notes"] == 4


# ------------------------------------------------------------------ with the server and its clients (C2)
def test_C2_what_is_saved_while_a_backup_is_put_back(tmp_path):
    """Tools go on saving all the time. Every memory that was confirmed is in the new database, or in the one that was kept, and all
    is of one person."""
    home = Home(tmp_path / "home")
    client = Client(home, "test")
    keep = client.save("The blue pen stays", "chat")["id"]
    copy = backup.before(home, "test")
    saved, wrong, stop = [], [], threading.Event()

    def tool(name):
        mine, i = Client(home, name), 0
        while not stop.is_set():
            i += 1
            try:
                saved.append(mine.save(f"{name} says thing number {i}", "chat")["id"])
            except MemdepotError as e:
                wrong.append(e)
        mine.close()
    tools = [threading.Thread(target=tool, args=(f"tool{i}",)) for i in range(3)]
    for t in tools:
        t.start()
    try:
        while len(saved) < 20:
            time.sleep(0.01)
        for _ in range(5):                               # what was saved since is part of what is approved
            try:
                done = backup.restore(home, backup.plan_restore(home, str(copy)))
                break
            except MemdepotError as e:
                assert e.code == "changed"
        else:
            stop.set()                                   # they are too fast: then the last one in peace
            for t in tools:
                t.join()
            done = backup.restore(home, backup.plan_restore(home, str(copy)))
        before = len(saved)
        while not stop.is_set() and len(saved) < before + 10:
            time.sleep(0.01)
    finally:
        stop.set()
        for t in tools:
            t.join(40)
    assert not wrong
    now, was = backup.look(home.database), backup.look(done["kept"])
    assert keep in now.notes and set(saved) <= now.notes.keys() | was.notes.keys() and len(now.scopes) == 1 and now.scope == was.scope
    client.ask("stop")
    client.close()


def test_a_program_that_has_the_database_open_is_not_overrun(tmp_path):
    """Not a server, so our lock says nothing about it. While it is there the log of SQLite is there, too."""
    db = place(tmp_path / "here")
    me = person(db, None)
    me.save("The blue pen stays")
    copy = db.backup()
    program = "import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); c.execute('SELECT count(*) FROM note').fetchall(); print('open', flush=True); sys.stdin.read()"
    other = subprocess.Popen([sys.executable, "-c", program, db.where], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert other.stdout.readline().strip() == b"open"
    later = me.save("The red pen came later")["id"]
    db.close()
    refused("unavailable", backup.put_back, db, backup.plan_restore(db, str(copy)))
    other.communicate(timeout=20)
    assert person(db, None).store.read(me.who, later)
    db.close()


# ------------------------------------------------------------------ every day
def test_seven_days_are_kept(db, clock):
    me = person(db, clock)
    assert backup.daily(db, clock) is None               # nothing to keep yet
    me.save("The blue pen stays")
    days = []
    for i in range(10):
        made = backup.daily(db, clock)
        assert made and backup.daily(db, clock) is None  # once
        days.append(made["day"])
        if i == 1:
            kept = db.backup(clock)
        if i == 6:                                       # the computer was off for some days: they do not count
            assert [b["day"] for b in backup.listed(db) if b["why"] == "daily"] == days[::-1] and kept.exists()
            clock.tick(days=20)
        clock.tick(days=1)
    assert [b["day"] for b in backup.listed(db)] == days[:2:-1] and not kept.exists()
    if files.POSIX:
        assert backup.folder(db).stat().st_mode & 0o777 == 0o700 and all(Path(b["path"]).stat().st_mode & 0o777 == 0o600 for b in backup.listed(db))
    clock.tick(days=-300)                                # the clock was wrong all the time
    today = backup.daily(db, clock)["day"]
    assert today in [b["day"] for b in backup.listed(db)] and len(backup.listed(db)) == 7


def test_a_damaged_database_does_not_push_out_the_good_backups(db, clock, monkeypatch):
    me = person(db, clock)
    me.save("The blue pen stays")
    for _ in range(7):
        backup.daily(db, clock)
        clock.tick(days=1)
    good = [b["name"] for b in backup.listed(db)]
    with me.store._write(None) as tx:
        tx.run("UPDATE removed SET at = 'soon'")
    refused("bad_copy", backup.daily, db, clock)
    assert [b["name"] for b in backup.listed(db)] == good


def test_the_server_makes_the_backup_of_today(tmp_path):
    """Also when yesterday was missed: at its first round, before anything is deleted."""
    home = Home(tmp_path / "home")
    client = Client(home, "test")
    client.save("The blue pen stays", "chat")
    client.ask("stop")
    client.ask("status")
    until(lambda: backup.listed(home))
    assert [b["why"] for b in backup.listed(home)] == ["daily"]
    client.ask("stop")
    client.close()


def test_what_an_upgrade_would_change_is_kept_before(db, clock):
    me = person(db, clock)
    me.save("The blue pen stays")
    db.close()
    backup.before_upgrade(db)
    assert backup.listed(db) == []
    with contextlib.closing(sqlite3.connect(db.where)) as c, c:
        c.execute("UPDATE meta SET value = 0 WHERE name = 'indexing'")
    backup.before_upgrade(db)
    assert [b["why"] for b in backup.listed(db)] == ["before-upgrade"]


def test_the_database_of_the_program_with_the_other_model(db, clock, monkeypatch):
    """It has the same tables and another number. It is opened, a copy is kept before, and its backups can be restored. The older program
    does not open it any more: with two models at one database, each would delete the vectors of the other, again and again."""
    me = person(db, clock)
    me.save("The blue pen stays")
    db.close()
    with contextlib.closing(sqlite3.connect(db.where)) as c, c:
        c.execute("UPDATE meta SET value = 4 WHERE name = 'schema'")
    backup.before_upgrade(db)
    (kept,) = backup.listed(db)
    assert kept["why"] == "before-upgrade"
    assert person(db, clock).texts("pen") == ["The blue pen stays"]
    db.close()
    assert backup.look(db.where).schema == base.SCHEMA == 5
    assert restored(db, backup.folder(db) / kept["name"], clock)[1].texts("pen") == ["The blue pen stays"]
    db.close()
    monkeypatch.setattr(base, "SCHEMA", 4)
    monkeypatch.setattr(base, "READS", (4,))
    assert "a newer memdepot" in refused("unavailable", db.open, clock).message


def test_an_older_way_of_searching_does_not_matter_for_a_backup(db, clock):
    me = person(db, clock)
    me.save("The blue pen stays")
    old = harmed(db.backup(clock), "UPDATE meta SET value = 0 WHERE name = 'indexing'", "DELETE FROM fact_word")
    done, me = restored(db, old, clock)
    assert done["searched"] and me.texts("pen") == ["The blue pen stays"]


# ------------------------------------------------------------------ only what can be put back is a backup
def test_a_backup_from_the_time_of_another_model(db, clock):
    """Its vectors mean nothing to the model of today. The memories are found by their words at once, and by meaning when it has read them."""
    def with_model(revision: str) -> Memory:
        return Memory(person(db, clock).store, FakeModel(dims=32 if revision == "2" else 64, revision=revision), timezone=dt.UTC)

    def ask(memory: Memory) -> tuple:
        out = memory.search(owner(memory.store), "where is the blue pen")
        return out["search"], [r["facts"][0]["text"] for r in out["results"]][0], memory.meaning()["unread"]
    old = with_model("1")
    for n, text in enumerate(("The blue pen is in the drawer", "The red pen is in the cup")):
        old.save(owner(old.store), text=text, source_ref=f"chat {n}")
    assert ask(old) == ("words+meaning", "The blue pen is in the drawer", 0)
    copy = db.backup(clock)
    new = with_model("2")
    assert ask(new)[::2] == ("words", 2) and new.fill_vectors() == 2 and ask(new)[::2] == ("words+meaning", 0)
    db.restore(copy, False, clock)
    new = with_model("2")
    assert ask(new) == ("words", "The blue pen is in the drawer", 2)
    assert new.fill_vectors() == 2 and ask(new) == ("words+meaning", "The blue pen is in the drawer", 0)
    index_is_right(new.store)


def test_a_copy_that_has_changed_since_it_was_made(db, clock):
    """SQLite finds nothing wrong with a letter that has become another one."""
    me = person(db, clock)
    me.save("The base is closed")
    copy, other = db.backup(clock), db.backup(clock)
    plan = backup.plan_restore(db, str(copy), clock=clock)
    assert plan.as_made
    data = copy.read_bytes()
    assert b"base" in data
    copy.write_bytes(data.replace(b"base", b"baze"))
    assert "is not what it was" in refused("bad_copy", db.restore, copy, False, clock).message
    refused("bad_copy", backup.put_back, db, plan, clock=clock)
    with contextlib.closing(sqlite3.connect(other)) as c, c:                    # one that has changed, but a memdepot database all the same
        c.execute("UPDATE event SET actor = 'somebody else'")
    refused("bad_copy", db.restore, other, False, clock)
    copy.write_bytes(data)
    assert restored(db, copy, clock)[0]["notes"] == 1


def test_a_copy_without_its_record(db, clock, tmp_path):
    """Carried to another computer alone. It is taken, what can be checked is checked, and it is said that nobody knows the rest."""
    me = person(db, clock)
    me.save("The base is closed")
    copy = tmp_path / "carried.db"
    copy.write_bytes((made := db.backup(clock)).read_bytes())
    copy.chmod(0o600)
    plan = backup.plan_restore(db, str(copy), clock=clock)
    assert not plan.as_made
    copy.write_bytes(copy.read_bytes().replace(b"base", b"baze"))
    assert "a text in it" in refused("bad_copy", backup.plan_restore, db, str(copy), clock=clock).message
    copy.write_bytes(made.read_bytes())
    with contextlib.closing(sqlite3.connect(copy)) as c, c:                     # between the plan and the yes
        c.execute("UPDATE event SET actor = 'somebody else'")
    db.close()
    refused("changed", backup.put_back, db, plan, clock=clock)
    copy.write_bytes(made.read_bytes())
    assert backup.put_back(db, plan, clock=clock)["notes"] == 1


def test_seven_days_with_a_database_that_is_not_right(db, clock):
    """The tables for searching are made from the notes: a copy is put back without them, and all of it is found again. Everything
    else that is wrong makes no backup, the good ones stay, and it is said."""
    me = person(db, clock)
    pen = me.save("The blue pen stays")["id"]
    for i in range(8):
        if i == 1:
            with me.store._write(None) as tx:
                tx.run("DELETE FROM fact_index")
                tx.run("DELETE FROM fact_word")
        assert backup.daily(db, clock)
        clock.tick(days=1)
    good = [b["name"] for b in backup.listed(db)]
    assert len(good) == 7 and me.texts("pen") == []
    for name in good:
        assert backup.plan_restore(db, name, clock=clock).notes == 1
    done, me = restored(db, backup.folder(db) / good[0], clock)
    assert done["searched"] and me.texts("pen") == ["The blue pen stays"]
    index_is_right(me.store)
    good = [b["name"] for b in backup.listed(db)]
    with me.store._write(None) as tx:
        tx.run("UPDATE note SET text = 'The blue pen is gone'")
    for _ in range(7):
        refused("bad_copy", backup.daily, db, clock)
        assert "a text in it" in backup.trouble(db)["why"] and backup.trouble(db)["day"] == backup.today(clock)
        assert backup.daily(db, clock) is None                                  # not every minute
        clock.tick(hours=2)
        refused("bad_copy", backup.daily, db, clock)
        clock.tick(days=1)
    assert [b["name"] for b in backup.listed(db)] == good
    done, me = restored(db, backup.folder(db) / good[-1], clock)
    assert me.store.read(me.who, pen)["text"] == "The blue pen stays"
    assert backup.daily(db, clock) and backup.trouble(db) is None


def test_the_server_says_that_there_is_no_backup(tmp_path):
    home = Home(tmp_path / "home")
    db = Db("sqlite", home.database, home.folder)
    person(db, None).save("The blue pen stays")
    db.close()
    with contextlib.closing(sqlite3.connect(home.database)) as c, c:
        c.execute("UPDATE note SET text = 'The blue pen is gone'")
    client = Client(home, "test")
    try:
        client.ask("status")
        until(lambda: backup.trouble(home))
        step, = [s for s in check.check(home) if s.what == "backup"]
        assert step.ok is False and "could not be made" in step.detail and step.fix and backup.listed(home) == []
    finally:
        client.ask("stop")
        client.close()


def test_a_copy_that_lost_its_end_is_not_a_day(db, clock):
    me = person(db, clock)
    me.save("The blue pen stays")
    days = []
    for _ in range(7):
        days.append(backup.daily(db, clock))
        clock.tick(days=1)
    for b in days[-3:]:
        Path(b["path"]).write_bytes(Path(b["path"]).read_bytes()[:-1])
    for _ in range(3):
        days.append(backup.daily(db, clock))
        clock.tick(days=1)
    left = {b["name"]: b["whole"] for b in backup.listed(db)}
    assert all(b["name"] in left for b in days[:4]) and list(left.values()).count(True) == 7


def test_files_that_only_look_like_ours_stay(db, clock):
    me = person(db, clock)
    me.save("The blue pen stays")
    folder = backup.folder(db)
    files.private_folder(folder)
    mine = [Path(f"{db.where}{end}") for end in (".restoring", ".restoring.part", ".exporting", ".0123456789abcdef.part", ".notes.unfinished", ".0123456789abcdef.unfinished")]
    mine += [folder / n for n in ("2020-01-01.db", "2020-01-02.db.part1", "2020-01-02.db.partner", "letters.db")]
    for p in mine:
        p.write_text("mine")
    backup.tidy(db)
    for _ in range(9):
        backup.daily(db, clock)
        clock.tick(days=1)
    assert [p.name for p in mine if not p.exists() or p.read_text() != "mine"] == []
    (folder / f"{backup.today(clock)}.db").write_text("mine")
    assert "is not what memdepot has written there" in refused("unavailable", backup.daily, db, clock).message
    assert "could not be made" in backup.trouble(db)["why"]
    db.close()
    backup.put_back(db, backup.plan_restore(db, next(b["name"] for b in backup.listed(db) if b["whole"]), clock=clock), clock=clock)
    assert [p.name for p in mine if not p.exists() or p.read_text() != "mine"] == []


def test_a_lock_leaves_the_place_in_the_file(db, clock, monkeypatch):
    """Windows locks a byte from where one is, and memdepot locks one far behind the end. What was written next landed there: "no space
    left", and no backup on Windows. Here with a stand-in for its lock, so that every system sees it."""
    me = person(db, clock)
    me.save("The blue pen stays")
    if files.POSIX:
        at = []
        monkeypatch.setattr(files, "msvcrt", type("Windows", (), {"LK_NBLCK": 2, "locking": staticmethod(lambda fd, how, n: at.append(os.lseek(fd, 0, os.SEEK_CUR)))}), raising=False)
        lock = files.try_lock

        def as_there(fd, where=0):
            with monkeypatch.context() as m:
                m.setattr(files, "POSIX", False)
                return lock(fd, where)
        monkeypatch.setattr(files, "try_lock", as_there)
    with backup.scratch(Path(db.where)) as part:
        says = part.with_suffix(".unfinished")
        assert json.loads(says.read_bytes()) == part.name and says.stat().st_size < 200
    if files.POSIX:
        assert at == [files.FAR]
    assert backup.daily(db, clock) and backup.listed(db)[0]["whole"]


# ------------------------------------------------------------------ what is wrong with the tables for searching, or with one backup
LOST = ["UPDATE fact_word SET scope = scope + 1", "DELETE FROM fact_word; UPDATE fact_index SET len = 0", "UPDATE fact_word SET word = 'tulips' WHERE word = 'cobalt'",
        "UPDATE fact_index SET ends = starts", "DELETE FROM fact_index WHERE n > 1; INSERT INTO fact_day VALUES(1, '1999-01-01', 1)"]


@pytest.mark.parametrize("harm", LOST)
def test_no_harm_to_the_tables_for_searching_is_in_a_restore(db, clock, harm):
    """Sums that agree say little: another word, another scope. So they are never taken over, whatever they say."""
    me = person(db, clock)
    me.save("The cobalt lamp is in the hall")
    me.save("The red lamp is in the cellar")
    backup.daily(db, clock)
    with me.store._write(None) as tx:
        for command in harm.split("; "):
            tx.run(command)
    for _ in range(7):
        clock.tick(days=1)
        backup.daily(db, clock)
    db.close()
    there = [b["name"] for b in backup.listed(db) if b["whole"]]
    assert len(there) == 7
    for name in there if harm == LOST[0] else there[:1]:
        backup.put_back(db, backup.plan_restore(db, name, clock=clock), clock=clock)
        me = person(db, clock)
        assert me.texts("cobalt") == ["The cobalt lamp is in the hall"] and me.texts("tulips") == []
        index_is_right(me.store)
        db.close()


def test_a_file_in_the_place_of_a_backup_stays(db, clock):
    """Its record is still there from before, but it is somebody's file now: not ours to delete, and no day to count."""
    me = person(db, clock)
    me.save("The blue pen stays")
    mine = Path(backup.folder(db) / backup.daily(db, clock)["name"])
    mine.write_text("mine")
    for _ in range(8):
        clock.tick(days=1)
        backup.daily(db, clock)
    assert mine.exists() and mine.read_text() == "mine"
    there = backup.listed(db)
    assert [b["name"] for b in there if not b["whole"]] == [mine.name] and len(there) == 8
    today = Path(there[0]["path"])
    today.write_text("mine as well")
    refused("unavailable", backup.daily, db, clock)
    assert today.read_text() == "mine as well"


def test_damaged_backups_do_not_push_out_the_good_one(db, clock):
    """One letter, the same length. Six of them and a new one are not seven."""
    me = person(db, clock)
    me.save("The cobalt lamp is in the hall")
    good = backup.daily(db, clock)["name"]
    for _ in range(6):
        clock.tick(days=1)
        bad = backup.folder(db) / backup.daily(db, clock)["name"]
        bad.write_bytes(bad.read_bytes().replace(b"cobalt", b"cobolt", 1))
    for _ in range(3):
        clock.tick(days=1)
        backup.daily(db, clock)
    whole = [b["name"] for b in backup.listed(db) if b["whole"]]
    assert good in whole and len(whole) == 4 and len(backup.listed(db)) == 10
    for name in whole:
        assert backup.plan_restore(db, name, clock=clock).notes == 1


@pytest.mark.parametrize("said", ["{", "[]", '{"sha256": 1}', '{"sha256": "x", "bytes": 1e999, "whole": true}', "[" * 100_000])
def test_a_record_that_cannot_be_read_is_about_one_backup(db, clock, said):
    me = person(db, clock)
    me.save("The blue pen stays")
    bad, good = (backup.daily(db, clock)["name"] for _ in range(2) if clock.tick(days=1) is None)
    (backup.folder(db) / f"{bad}.sum").write_text(said)
    assert {b["name"]: b["whole"] for b in backup.listed(db)} == {bad: False, good: True}
    for name in (good, str(backup.folder(db) / good)):
        assert backup.plan_restore(db, name, clock=clock).notes == 1
    refused("bad_copy", backup.plan_restore, db, bad, clock=clock)
    clock.tick(days=1)
    assert backup.daily(db, clock) and backup.trouble(db) is None
    # and of today: it is not made again over one that nobody knows
    (backup.folder(db) / f"{backup.today(clock)}.db.sum").write_text(said)
    refused("unavailable", backup.daily, db, clock)
    assert backup.today(clock) == backup.trouble(db)["day"]


def test_whatever_goes_wrong_with_the_backup_of_today_is_written_down(db, clock, monkeypatch):
    me = person(db, clock)
    me.save("The blue pen stays")
    with monkeypatch.context() as m:
        m.setattr(backup, "listed", lambda home: (_ for _ in ()).throw(PermissionError(13, "Permission denied", "backups")))
        with pytest.raises(PermissionError):
            backup.daily(db, clock)
    said = backup.trouble(db)
    assert said["day"] == backup.today(clock) and "the backup was made, but" in said["why"] and "Permission denied" in said["why"]
    clock.tick(hours=2)                                                         # made it is, and the rest is tried again
    assert backup.daily(db, clock) and backup.trouble(db) is None and backup.daily(db, clock) is None


def test_the_approval_is_for_the_notes_that_would_go(db, clock):
    """The same number of others is not what was shown. Also one that lies in the trash goes."""
    me = person(db, clock)
    me.save("The base is closed")
    copy = db.backup(clock)
    me.save("Later one")
    plan = backup.plan_restore(db, str(copy), clock=clock)
    db.close()
    backup.put_back(db, plan, clock=clock)                                      # somebody else does the same, and goes on
    me = person(db, clock)
    other = me.save("A different one")["id"]
    now = backup.plan_restore(db, str(copy), clock=clock)
    assert (now.notes, now.lost) == (plan.notes, plan.lost) == (1, 1)
    refused("changed", backup.put_back, db, plan, clock=clock)
    assert len(me.store.export(me.who)) == 2
    me.forget(other)
    refused("changed", backup.put_back, db, now, clock=clock)
    assert backup.plan_restore(db, str(copy), clock=clock).lost == 1


def test_a_request_id_that_was_used_again_means_the_last_one(db, clock):
    me = person(db, clock)
    me.save("The base is closed", request_id="z")
    copy = db.backup(clock)
    clock.tick(days=8)
    gone = me.save(f"The {SECRET} pen", request_id="z")["id"]
    gone_for_good(me, gone)
    refused("changed", me.save, f"The {SECRET} pen", request_id="z")
    for as_it_was in (False, True):
        _, me = restored(db, copy, clock, as_it_was)
        refused("changed", me.save, f"The {SECRET} pen", request_id="z")
        assert [n["text"] for n in me.store.export(me.who)] == ["The base is closed"]
        with me.store._read() as tx:
            assert tx.run("SELECT note_id, digest FROM request") == [(gone, "")]
    assert SECRET.encode() not in b"".join(db.bytes().values())


def test_an_export_does_not_depend_on_the_tables_for_searching(db, clock, tmp_path):
    me = person(db, clock)
    me.save("Deploy on Monday", decision_key="deploy")
    me.save("Deploy on Friday", decision_key="deploy", valid_from="2026-12-24")
    backup.export(db, tmp_path / "before.jsonl")
    with me.store._write(None) as tx:
        tx.run("DELETE FROM fact_index")
        tx.run("DELETE FROM fact_day")
    backup.export(db, tmp_path / "after.jsonl")
    assert (tmp_path / "after.jsonl").read_text() == (tmp_path / "before.jsonl").read_text() != ""


def test_an_export_goes_on_while_a_server_starts(db, clock):
    """Starting takes away what a stop has left. Not what somebody still works with."""
    me = person(db, clock)
    me.save("The blue pen stays")
    with backup.scratch(Path(db.where)) as part:
        part.write_text("at work")
        backup.tidy(db)
        assert part.read_text() == "at work"
    assert not part.exists()


@pytest.mark.parametrize("what", ["the name", "the first start"])
def test_what_goes_wrong_afterwards_is_no_failure(db, clock, monkeypatch, what):
    """The new database is in its place. Whoever hears "failed" would do it again, or think that the old one is still there."""
    me = person(db, clock)
    me.save("The blue pen stays")
    copy = db.backup(clock)
    later = me.save("The red pen came later")["id"]
    with monkeypatch.context() as m:
        if what == "the name":
            m.setattr(files, "keep_name", lambda path: False)
        else:
            m.setattr(backup, "open_store", lambda *a, **k: (_ for _ in ()).throw(OSError(5, "no")))
        done = db.restore(copy, False, clock)
    assert done["warning"] and done["database"] == db.where and Path(done["kept"]).exists() and done["notes"] == 1
    refused("not_found", person(db, clock).store.read, me.who, later)


# ------------------------------------------------------------------ what was deleted does not come back another way
def test_an_answer_from_before_a_restore_is_not_done_again(db, clock):
    """The memory was saved after the copy, and deleted for good. The tool sends the same save once more."""
    me = person(db, clock)
    me.save("The blue pen stays")
    copy = db.backup(clock)
    gone = me.save(f"The {SECRET} pen", request_id="r1")["id"]
    thrown = me.save("The red pen", request_id="r2")["id"]
    lost = me.save("The green pen", request_id="r3")["id"]
    gone_for_good(me, gone)
    me.forget(thrown)
    _, me = restored(db, copy, clock)
    for text, request in ((f"The {SECRET} pen", "r1"), ("The red pen", "r2"), ("The green pen", "r3")):
        refused("changed", me.save, text, request_id=request)
    assert [n["text"] for n in me.store.export(me.who)] == ["The blue pen stays"]
    with me.store._read() as tx:
        assert {(r[0], r[1]) for r in tx.run("SELECT note_id, digest FROM request WHERE request_id IN ('r1', 'r2', 'r3')")} == {(n, "") for n in (gone, thrown, lost)}
    clock.tick(days=8)                                                          # and not for ever
    assert me.save("The green pen", request_id="r3")["created"]


def test_a_copy_from_before_the_first_memory_knows_the_answers_too(db, clock):
    me = person(db, clock)
    copy = db.backup(clock)
    me.save("The red pen", request_id="r1")
    _, me = restored(db, copy, clock)
    refused("changed", me.save, "The red pen", request_id="r1")
    assert me.save("The blue pen")["created"]


def test_an_export_right_after_an_old_file_was_put_back(db, clock, tmp_path):
    """By hand, and nobody has opened it yet: only the file beside it knows what was deleted."""
    me = person(db, clock)
    me.save("The blue pen stays")
    gone, thrown = me.save(f"The {SECRET} pen")["id"], me.save("The red pen")["id"]
    db.close()
    old = db.keep()
    me = person(db, clock)
    gone_for_good(me, gone)
    me.forget(thrown)
    db.close()
    db.put_back(old)
    before = db.bytes()
    assert backup.export(db, tmp_path / "all.jsonl") == 1 and SECRET not in (tmp_path / "all.jsonl").read_text()
    assert db.bytes() == before


# ------------------------------------------------------------------ export
def test_export(db, clock, tmp_path):
    me = person(db, clock)
    old, new = two_versions(me)
    a = me.save("The printer is on port 9100", project="office")
    b = me.save("프린터는 631번 포트를 쓴다", replaces=a["facts"], source="chat 7")
    me.forget(me.save("Thrown away")["id"])
    to = tmp_path / "out.jsonl"
    assert backup.export(db, to) == 4
    rows = {r["id"]: r for r in map(json.loads, to.read_text(encoding="utf-8").splitlines())}
    assert set(rows) == {old, new, a["id"], b["id"]} and "프린터는" in to.read_text(encoding="utf-8")
    assert rows[b["id"]]["replaces"] == a["facts"] and rows[a["id"]]["project"] == "office" and rows[new]["decision_key"] == "deploy.day"
    if files.POSIX:
        assert to.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        backup.export(db, to)
    assert not list(db.folder.glob("*.part*")) + list(db.folder.glob("*.unfinished"))
    assert me.save("The server goes on")["created"]
