"""The one server of a home and those who ask it. These run on every system, with SQLite."""
from __future__ import annotations

import contextlib
import itertools
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from multiprocessing.connection import Listener, Pipe
from pathlib import Path

import pytest

from helpers import Person, access, purge, refused, state, until
from memdepot import client as client_module
from memdepot import files, server, wire
from memdepot.client import AFTER, OTHER_HOME, TOO_LATE, Client
from memdepot.errors import MemdepotError
from memdepot.home import Home
from memdepot.server import Server
from memdepot.service import Memory
from memdepot.store import open_store
from memdepot.text import digest

CLI = [sys.executable, "-P", "-m", "memdepot"]


@pytest.fixture
def home(tmp_path):
    home = Home(tmp_path / "home")
    yield home
    stop(home)


def stop(home) -> None:
    client = Client(home, "test")
    client.ask("stop")
    client.close()
    with home.lock(wait=20) as free:       # one that waited for its clients would take 30 seconds
        assert free, "the server does not end"


def cli(home, *args) -> dict:
    done = subprocess.run([*CLI, *args, "--json", "--home", str(home.folder)], capture_output=True, timeout=60)
    assert done.returncode == 0, done.stderr.decode()
    return json.loads(done.stdout)


def test_the_server_outlives_the_command_that_started_it(home):
    saved = cli(home, "save", "The blue lamp hangs in the hall. 파란 등은 복도에 있다.", "--source", "chat")
    first = cli(home, "status")
    time.sleep(1)
    found = cli(home, "search", "blue lamp")
    assert found["results"][0]["id"] == saved["id"] and "복도" in json.dumps(found, ensure_ascii=False)
    assert cli(home, "status")["pid"] == first["pid"] and first["notes"] == 1


def test_stop_ends_it_and_the_next_request_starts_another(home):
    client = Client(home, "test")
    saved = client.save("The kettle is in the kitchen.", "chat")
    pid = client.ask("status")["pid"]
    stop(home)
    assert "ended" in home.log.read_text() and home.info() is None
    assert not Path(f"{home.database}-wal").exists()                  # closed in order: one file is the whole database
    assert client.search("kettle")["results"][0]["id"] == saved["id"] and client.ask("status")["pid"] != pid
    client.close()


def test_it_ends_by_itself_when_nobody_asks(home):
    client = Client(home, "test", command=[*CLI, "serve", "--idle", "0.5", "--home", str(home.folder)])
    client.save("The ladder is in the shed.", "chat")
    client.close()
    with home.lock(wait=10) as free:
        assert free
    assert "ended" in home.log.read_text()


def test_many_who_start_at_once_get_one_server(home):
    clients = [Client(home, f"tool{i}") for i in range(6)]
    with ThreadPoolExecutor(6) as pool:
        saved = list(pool.map(lambda c: c.save(f"This came from {c.name}.", "chat"), clients))
        assert len({s["id"] for s in saved}) == 6 and len(set(pool.map(lambda c: c.ask("status")["pid"], clients))) == 1
    for c in clients:
        c.close()


def test_a_repeated_request_is_answered_again_not_done_again(home):
    client = Client(home, "test")
    more = {"request_id": "5d0c2f7e-0f0c-4c39-8a52-1f6f3c1d2b10"}
    first = client.save("Once is enough.", "chat", **more)
    client.close()                          # as if the answer had been lost on the way
    assert client.save("Once is enough.", "chat", **more)["id"] == first["id"] and client.ask("status")["notes"] == 1
    client.close()


def test_a_stranger_in_the_place_of_the_server_gets_nothing(home):
    """It listens where the server should, but does not know the key."""
    with home.lock() as held:
        assert held
        home.key(make=True)
        address, heard = home.new_address(), []
        with Listener(address, wire.FAMILY) as stranger, ThreadPoolExecutor(1) as pool:
            home.publish({"address": address, "pid": os.getpid(), "version": "0"})

            def listen():
                with stranger.accept() as conn:
                    try:
                        wire.prove(conn, b"a guess", server=True)
                        while True:
                            heard.append(conn.recv_bytes())
                    except Exception:
                        return
            listening = pool.submit(listen)
            with pytest.raises(MemdepotError) as e:
                Client(home, "test").save("SECRET-LOOKING text", "chat")
            listening.result(20)
        assert e.value.code == "unavailable" and heard == []
        home.publish(None)


def test_the_server_answers_only_those_who_know_the_key_and_only_known_requests(home):
    client = Client(home, "test")
    client.ask("status")
    home._key.replace(home.folder / "aside")
    files.write_private(home._key, "0" * 64)
    with pytest.raises(MemdepotError, match="nothing was sent"):
        Client(home, "intruder").ask("status")
    (home.folder / "aside").replace(home._key)
    for op, args in (("drop", {}), ("save", {"text": "x"}), ("save", {"sql": "x"}), ("read", {"id": [1]}), ("search", {"question": "x", "k": "y"}), ("search", {"question": 7}), ("status", {"a": 1})):
        with pytest.raises(MemdepotError) as e:
            client.ask(op, **args)
        assert e.value.code in ("bad_request", "bad_id"), (op, e.value.code)
    assert client.ask("status")["notes"] == 0
    client.close()


def test_reading_while_the_server_writes_its_files(home):
    """Windows refuses to open a file that is being replaced, and to replace one that is open."""
    done, seen = threading.Event(), []

    def look():
        while not done.is_set():
            seen.append((home.info(), home.key()))
    with ThreadPoolExecutor(4) as pool:
        looking = [pool.submit(look) for _ in range(4)]
        try:
            for i in range(200):
                home.key(make=True)
                home.publish({"address": "nowhere", "pid": i, "version": "0"})
                if i % 3 == 0:
                    home.publish(None)
        finally:
            done.set()
        for x in looking:
            x.result(10)
    home.publish(None)
    assert {type(i) for i, _ in seen} <= {dict, type(None)} and len({k for _, k in seen if k}) == 1


@pytest.mark.skipif(sys.platform == "win32", reason="file modes; Windows permissions come with setup")
def test_only_the_owner_can_read_the_folder(home):
    client = Client(home, "test")
    client.save("Mine.", "chat")
    assert home.folder.stat().st_mode & 0o077 == 0
    assert [p.name for p in home.folder.iterdir() if p.stat().st_mode & 0o077] == []
    client.close()


# ------------------------------------------------------------------ one server for a database, whatever leads to it
def test_two_homes_with_one_database_get_one_server(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMDEPOT_DATABASE", str(tmp_path / "common.db"))
    one, two = Client(Home(tmp_path / "one"), "one"), Client(Home(tmp_path / "two"), "two")
    try:
        with ThreadPoolExecutor(2) as pool:
            saved, pid = pool.submit(one.save, "The blue lamp hangs in the hall.", "chat"), pool.submit(two.ask, "status")
            assert pid.result()["pid"] == one.ask("status")["pid"]
        assert two.ask("read", id=saved.result()["id"])["text"] == "The blue lamp hangs in the hall."
        if os.name == "posix":                  # a link is another name, not another database
            (tmp_path / "link").symlink_to(tmp_path / "common.db")
            monkeypatch.setenv("MEMDEPOT_DATABASE", str(tmp_path / "link"))
            three = Client(Home(tmp_path / "three"), "three")
            assert three.ask("status")["pid"] == pid.result()["pid"]
            three.close()
    finally:
        monkeypatch.setenv("MEMDEPOT_DATABASE", str(tmp_path / "common.db"))
        for c in (one, two):
            c.close()
        stop(Home(tmp_path / "one"))


def test_two_homes_with_one_postgres_database(db, tmp_path, monkeypatch):
    """They cannot see each other's files. The second server finds the first one in the database, and its client says so."""
    if db.kind == "sqlite":
        pytest.skip("the test above")
    monkeypatch.setenv("MEMDEPOT_DATABASE", db.where)
    first, second = Home(tmp_path / "one"), Home(tmp_path / "two")
    one, two = Client(first, "one"), Client(second, "two")
    assert one.ask("status")["store"] == "postgres"
    with pytest.raises(MemdepotError, match="another home"):
        two.ask("status")
    one.close()
    stop(first)
    assert two.ask("status")["notes"] == 0              # and now it is free
    two.close()
    stop(second)


@pytest.mark.skipif(sys.platform == "win32", reason="an open database cannot be moved there")
def test_the_server_must_have_the_database_the_client_means(home, tmp_path):
    """A folder copied while its server runs holds the address and the key of that server; and a file can be put in the place
    of the open one."""
    client = Client(home, "test")
    client.save("The blue lamp hangs in the hall.", "chat")
    shutil.copytree(home.folder, tmp_path / "copy", ignore=shutil.ignore_patterns("*.sock"))
    for folder, name in ((tmp_path / "copy", "copied"), (home.folder, "replaced")):
        if name == "replaced":
            shutil.copy(home.database, tmp_path / "back")
            os.replace(tmp_path / "back", home.database)
        with pytest.raises(MemdepotError, match="another database open"):
            (Client(Home(folder), name) if name == "copied" else client).save("lost?", "chat")
    client.ask("stop")                                  # which is the way out
    client.close()


# ------------------------------------------------------------------ servers that come and go
def test_a_server_that_ends_late_leaves_the_next_one_alone(home):
    """main() has returned and the lock is free, but the old process is still there, and ends later."""
    late = subprocess.Popen([sys.executable, "-P", "-c", "import sys; from memdepot import server; server.main(sys.argv[1]); print('over', flush=True); input()", str(home.folder)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    for _ in range(200):
        if home.info():
            break
        time.sleep(0.05)
    client = Client(home, "test")
    old, first = client.ask("status")["pid"], home.info()["address"]
    client.ask("stop")
    client.close()
    assert late.stdout.readline().strip() == b"over"
    assert sys.platform == "win32" or not Path(first).exists()          # it took its own away, before it let go of the lock
    new = Client(home, "test").ask("status")["pid"]
    address = home.info()["address"]
    assert new != old and address != first
    late.communicate(b"\n", timeout=20)
    assert late.returncode == 0 and (sys.platform == "win32" or Path(address).exists())
    assert Client(home, "someone new").ask("status")["pid"] == new


def odd(home, **how) -> list[str]:
    return [sys.executable, str(Path(__file__).with_name("odd_server.py")), str(home.folder), json.dumps(how)]


def test_nobody_steps_in_after_a_stop(home, tmp_path, monkeypatch):
    """Many clients start many servers. One wins; the others are still on their way when somebody says stop."""
    monkeypatch.setattr(client_module, "START_AGAIN", 1e6)                    # who starts another one does so for a reason, not because time has passed
    first, second = tmp_path / "the first may go on", tmp_path / "the second may go on"
    slow = Client(home, "slow", patience=60, command=odd(home, late=str(first)))
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(slow.ask, "status")
        until(lambda: slow.child)
        quick = Client(home, "quick", patience=60)
        pid = quick.ask("status")["pid"]
        assert waiting.result(60)["pid"] == pid != slow.child.pid
        stop(home)
        assert slow.child.poll() is None
        first.touch()
        assert slow.child.wait(60) == TOO_LATE and home.info() is None
    assert Client(home, "again").ask("stop") == {"running": False}          # which starts nobody
    late = subprocess.Popen(odd(home, late=str(second)), env={**os.environ, AFTER: home.mark()})
    Client(home, "stops before anybody is there").ask("stop")
    second.touch()
    assert late.wait(60) == TOO_LATE
    for c in (slow, quick):                                                 # and who does want something does not wait for START_AGAIN
        c.close()
    slow.command = quick.command
    assert slow.ask("status")["notes"] == 0
    slow.close()


def test_S4_versions_that_do_not_know_each_other(home):
    """In turn, ten times. Only the newer one may ask the other to end, and nobody starts what the other one has to end again."""
    def ask(name, speaks, op="status"):
        code = ("import json, sys; from memdepot import wire; wire.PROTOCOL = tuple(json.loads(sys.argv[2])); from memdepot.client import Client;"
                " from memdepot.errors import MemdepotError; from memdepot.home import Home\n"
                "try: print(json.dumps(Client(Home(sys.argv[1]), 'x', command=json.loads(sys.argv[3])).ask(sys.argv[4])))\n"
                "except MemdepotError as e: print(json.dumps({'refused': e.message}))")
        done = subprocess.run([sys.executable, "-P", "-c", code, str(home.folder), json.dumps(speaks), json.dumps(odd(home, protocol=speaks)), op], capture_output=True, timeout=60)
        assert done.returncode == 0, done.stderr.decode()
        return json.loads(done.stdout)
    first = ask("old", [1, 1])["pid"]
    new = ask("new", [2, 3])["pid"]
    assert new != first
    for _ in range(10):
        assert "restart the tool" in ask("old", [1, 1])["refused"]
        assert ask("new", [2, 3])["pid"] == new and ask("both", [1, 2])["pid"] == new
    assert home.log.read_text().count("serving") == 2
    ask("new", [2, 3], "stop")


def test_what_a_server_understands_belongs_to_the_number_it_speaks():
    """Whoever changes what can be asked, or how it is answered, gives it another number: a server from before may still be running."""
    assert (wire.PROTOCOL, digest(server.ARGUMENTS)[:16]) == ((5, 5), "85677a7a1b8a6077")


def test_a_server_from_before_ends_for_a_new_command(home):
    """The first number was spoken by a server that knew no purge_plan. It gives way, instead of saying that there is no such request."""
    old, new = Client(home, "old", command=odd(home, protocol=[1, 1])), Client(home, "new")
    code = "import sys; from memdepot import wire; wire.PROTOCOL = (1, 1); from memdepot.client import Client; from memdepot.home import Home; import json; print(Client(Home(sys.argv[1]), 'x', command=json.loads(sys.argv[2])).ask('status')['pid'])"
    pid = int(subprocess.run([sys.executable, "-P", "-c", code, str(home.folder), json.dumps(old.command)], capture_output=True, timeout=60, check=True).stdout)
    assert new.ask("status")["pid"] != pid
    new.close()


def test_the_first_save_does_not_wait_for_the_model(home, tmp_path):
    """It is found by its words at once, and its vector comes, also when the server is killed before it was made."""
    ready = tmp_path / "the model is in memory"
    client = Client(home, "test", command=odd(home, slow=str(ready)))
    pid = client.ask("status")["pid"]
    saved = client.save("The blue lamp hangs in the hall.", "chat")
    assert saved["meaning"] == "pending"
    os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
    client.child.wait(60)

    def filled():
        found = client.search("tell me where the lamp is please")              # most of these words are nowhere
        assert [r["id"] for r in found["results"]] == [saved["id"]]
        with contextlib.closing(sqlite3.connect(home.database)) as db:
            return db.execute("SELECT count(*) FROM fact_vector").fetchone()[0]
    state = client.ask("status")
    assert (state["meaning"], state["unread"], state["words_only"]) == (True, 1, False)
    ready.touch()
    until(filled)
    assert client.ask("status")["unread"] == 0
    assert client.save("The red lamp hangs in the hall.", "chat")["meaning"] == "ready"
    client.close()


def vectors(home) -> int:
    with contextlib.closing(sqlite3.connect(home.database)) as db:
        return db.execute("SELECT count(*) FROM fact_vector").fetchone()[0]


def test_a_server_nobody_asks_goes_on_until_all_vectors_are_there(home, tmp_path):
    """Before, it ended after its idle time, and the rest was not found by meaning before somebody asked again."""
    ready = tmp_path / "the model is in memory"
    client = Client(home, "test", command=odd(home, slow=str(ready), idle=0.5))
    client.save("The blue lamp hangs in the hall.", "chat")
    pid = home.info()["pid"]
    time.sleep(2)                          # four times as long as it waits for a request
    assert home.info() and home.info()["pid"] == pid
    ready.touch()
    until(lambda: home.info() is None)
    with home.lock(wait=60) as free:
        assert free and vectors(home) == 1
    client.close()


def test_vectors_are_missing_also_before_somebody_has_begun_to_make_them(home, tmp_path):
    """The housekeeping comes to them after the backup of the day. Before, a server whose backup took longer than its idle time ended without them."""
    past, ready = tmp_path / "the backup is done", tmp_path / "the model is in memory"
    client = Client(home, "test", command=odd(home, slow=str(ready), round=str(past), idle=0.5))
    client.save("The blue lamp hangs in the hall.", "chat")
    pid = home.info()["pid"]
    time.sleep(2)
    assert home.info() and home.info()["pid"] == pid
    ready.touch()
    past.touch()
    until(lambda: home.info() is None)
    with home.lock(wait=60) as free:
        assert free and vectors(home) == 1
    client.close()


def test_a_server_does_not_go_on_for_ever_with_vectors_that_do_not_come(home, tmp_path):
    ready = tmp_path / "the model is in memory"
    client = Client(home, "test", command=odd(home, slow=str(ready), idle=0.5, filling=1))
    client.save("The blue lamp hangs in the hall.", "chat")
    until(lambda: home.info() is None, 20)
    ready.touch()                          # it ends when the step that it was in is done
    with home.lock(wait=60) as free:
        assert free
    client.close()


def test_what_comes_back_from_the_trash_gets_its_vectors_at_once(home, tmp_path):
    """It went there before the model had read it. Before, its vectors came in the next round of the housekeeping: up to a minute later."""
    ready = tmp_path / "the model is in memory"
    client = Client(home, "test", command=odd(home, slow=str(ready)))
    saved = client.save("The blue lamp hangs in the hall.", "chat")
    client.ask("forget", id=saved["id"], approval=client.ask("forget_plan", id=saved["id"])["approval"])
    ready.touch()
    numbers = itertools.count()
    until(lambda: client.save(f"The pen number {next(numbers)}.", "chat")["meaning"] == "ready")       # it has done what there was
    until(lambda: client.ask("status")["unread"] == 0)
    client.ask("unforget", id=saved["id"])
    until(lambda: client.ask("status")["unread"] == 0, server.HOUSEKEEPING_SECONDS / 4)
    client.close()


def test_stop_does_not_wait_for_clients_that_stay_connected(home):
    clients = [Client(home, f"tool{i}") for i in range(4)]
    for c in clients:
        c.ask("status")
    stop(home)
    assert clients[0].ask("status")["notes"] == 0
    for c in clients:
        c.close()


# ------------------------------------------------------------------ an answer that is lost, late or too large
@pytest.mark.parametrize("way", ["save", "ask", "empty", "none"])
def test_an_answer_that_is_lost_does_not_save_twice(home, monkeypatch, way):
    """A decision without a time: nothing but the request id says that it is the same one."""
    client, receive, lost = Client(home, "test"), wire.receive, []
    client.ask("status")

    def lose(conn, *more):
        out = receive(conn, *more)
        if not lost:
            lost.append(out)
            raise EOFError
        return out
    monkeypatch.setattr(wire, "receive", lose)
    if way == "save":
        out = client.save("decision: one", "chat", decision_key="k")
    else:
        out = client.ask("save", text="decision: one", source_ref="chat", decision_key="k", **{"ask": {}, "empty": {"request_id": ""}, "none": {"request_id": None}}[way])
    assert out == lost[0]["ok"] and out["created"] and client.ask("status")["notes"] == 1
    client.close()


@pytest.mark.parametrize("more", [{}, {"decision_key": "lamp"}])
def test_a_save_that_nobody_waited_for(home, more):
    """Somebody holds the database up for longer than a client waits. What it is told then is what happens."""
    client = Client(home, "test")
    client.ask("status")
    client.patience = 1.0
    with contextlib.closing(sqlite3.connect(home.database, isolation_level=None)) as db:
        db.execute("BEGIN IMMEDIATE")
        with pytest.raises(MemdepotError) as e:
            client.save("The blue lamp hangs in the hall.", "chat", **more)
        db.execute("ROLLBACK")
    client.patience = 60
    assert "may still be saved, only later" in e.value.message
    until(lambda: client.ask("status")["notes"] == 1)                    # and it was
    assert client.save("The blue lamp hangs in the hall.", "chat", **more)["created"] is bool(more)
    assert ("is not kept twice" if not more else "Look for it before") in e.value.message
    client.close()


def test_one_client_in_many_threads_gives_everyone_their_own_answer(home):
    client = Client(home, "test")
    ids = {n: client.save(f"Lamp number {n} hangs in the hall. {'x ' * 5000}", "chat")["id"] for n in range(8)}

    def read(n):
        return all(client.ask("read", id=ids[n])["text"].startswith(f"Lamp number {n} ") for _ in range(20))
    with ThreadPoolExecutor(8) as pool:
        assert all(pool.map(read, range(8)))
    client.close()


def test_the_server_does_not_make_up_a_request_id(home):
    """Another program could speak to it without our client."""
    client = Client(home, "test")
    client.ask("status")
    for args in ({}, {"request_id": ""}, {"request_id": None}):
        wire.send(client.conn, {"id": "1", "op": "save", "args": {"text": "one", "source_ref": "chat", **args}})
        assert wire.receive(client.conn)["error"]["code"] == "bad_request"
    assert client.ask("status")["notes"] == 0
    client.close()


@pytest.mark.parametrize("moment", ["proof", "hello", "answer", "half an answer"])
def test_nobody_waits_longer_than_said(home, moment):
    """Something with our key answers, then stops at some point. The limit holds from the call on, wherever that is."""
    with home.lock() as held, ThreadPoolExecutor(1) as pool:
        assert held
        key, address, over = home.key(make=True), home.new_address(), threading.Event()
        with Listener(address, wire.FAMILY) as slow:
            home.publish({"address": address, "pid": os.getpid(), "version": "0"})
            Path(home.database).touch()

            def answer():
                with slow.accept() as conn:
                    if moment != "proof":
                        wire.prove(conn, key, server=True)
                        if moment != "hello":
                            wire.send(conn, {"protocol": wire.PROTOCOL, "version": "0", "pid": 1, "database": home.identity()})
                            wire.receive(conn)
                            wire.receive(conn)
                            if moment == "half an answer" and sys.platform != "win32":      # a pipe there hands out whole messages only
                                os.write(conn.fileno(), (1000).to_bytes(4, "big") + b'{"id": ')
                    over.wait(20)
            answering = pool.submit(answer)
            client, began = Client(home, "test", patience=1.0), time.monotonic()
            with pytest.raises(MemdepotError) as e:
                client.save("one", "chat")
            took = time.monotonic() - began
            over.set()
            answering.result(20)
        assert e.value.code == "unavailable" and 0.9 < took < 8 and client.conn is None         # the next limit is PROOF_SECONDS, 10
        home.publish(None)


def test_what_is_too_large_is_said_at_once(home, monkeypatch):
    client = Client(home, "test")
    saved = client.save("sample memory " * 90, "chat")
    monkeypatch.setattr(wire, "MAX_BYTES", 500)         # here only; the server sends as always
    for call in (lambda: client.search("sample"), lambda: client.save("x" * 600, "chat")):
        began = time.monotonic()
        with pytest.raises(MemdepotError) as e:
            call()
        assert e.value.code == "bad_request" and "larger" in e.value.message and time.monotonic() - began < 10          # not after its patience, 30
    monkeypatch.undo()
    assert client.search("sample")["results"][0]["id"] == saved["id"] and client.ask("status")["notes"] == 1
    client.close()


def test_an_answer_no_page_can_make_smaller(home, monkeypatch):
    """The server's side: it says so and goes on."""
    server = Server(home, Memory(open_store(home.database)))
    monkeypatch.setattr(Server, "answer", lambda *a: {"all": "x" * 20_000_000})
    ours, theirs = Pipe()
    serving = threading.Thread(target=server.serve, args=(theirs,))
    serving.start()
    wire.prove(ours, server.key, server=False)
    wire.receive(ours)
    wire.send(ours, {"protocol": wire.PROTOCOL, "client": "test"})
    for _ in range(2):
        wire.send(ours, {"id": 1, "op": "read", "args": {}})
        assert wire.receive(ours, 10)["error"]["code"] == "bad_request"
    ours.close()
    serving.join(10)
    assert not serving.is_alive() and server.running == 0
    server.memory.store.close()


# ------------------------------------------------------------------ whom the folder can be trusted with
@pytest.mark.skipif(sys.platform == "win32", reason="file modes; Windows permissions come with setup")
@pytest.mark.parametrize("harm", ["folder", "database folder", "key", "address", "link", "pipe"])
def test_what_others_could_change_is_not_trusted(home, tmp_path, monkeypatch, harm):
    if harm in ("folder", "database folder"):
        if harm == "database folder":
            (tmp_path / "shared").mkdir()
            monkeypatch.setenv("MEMDEPOT_DATABASE", str(tmp_path / "shared" / "memory.db"))
            home = Home(home.folder)
        folder = home.folder if harm == "folder" else tmp_path / "shared"
        folder.chmod(0o777)
        try:
            with pytest.raises(MemdepotError, match="cannot be trusted") as e:
                Client(home, "test").ask("status")
            assert e.value.code == "unavailable" and [p.name for p in folder.iterdir()] == []
            done = subprocess.run([*CLI, "serve", "--home", str(home.folder)], capture_output=True, timeout=30)
            assert done.returncode == 1 and b"cannot be trusted" in done.stderr and [p.name for p in folder.iterdir()] == []
        finally:
            folder.chmod(0o700)
        return
    Client(home, "test").ask("status")
    path = home._info if harm == "address" else home._key
    kept = path.read_bytes()
    if harm in ("key", "address"):
        path.chmod(0o666)
    else:
        path.unlink()
        if harm == "link":
            (home.folder / "real").write_bytes(kept)
            path.symlink_to(home.folder / "real")
        else:
            os.mkfifo(path, 0o600)                      # opening it to read would wait for ever
    with pytest.raises(MemdepotError, match="cannot be trusted"):
        Client(home, "test").ask("status")
    path.unlink()
    files.write_private(path, kept.decode())


@pytest.mark.skipif(sys.platform == "win32", reason="file modes")
def test_a_group_of_ones_own_is_nobody_else(home, monkeypatch):
    home.folder.chmod(0o775)
    for own in (True, False):
        monkeypatch.setattr(files, "_own_group", lambda gid, own=own: own)
        if own:
            home.check()
        else:
            with pytest.raises(PermissionError):
                home.check()
    home.folder.chmod(0o700)


@pytest.mark.skipif(sys.platform == "win32", reason="Unix sockets")
def test_a_long_path_gets_a_short_socket(tmp_path):
    home = Home(tmp_path / ("long" * 15) / ("path" * 15))
    client = Client(home, "test")
    address = client.ask("status") and home.info()["address"]
    assert len(os.fsencode(address)) <= 100 and not Path(address).is_relative_to(home.folder)
    assert Path(address).parent.stat().st_mode & 0o077 == 0
    client.close()
    stop(home)
    assert not Path(address).exists()
    left = socket.socket(socket.AF_UNIX)                # a server that was killed leaves its socket; the next one cleans up
    left.bind(address)
    left.close()
    client.ask("status")
    assert not Path(address).exists()
    client.close()
    stop(home)


@pytest.mark.skipif(sys.platform == "win32", reason="Unix sockets")
def test_only_the_socket_of_the_last_server_is_taken_away(monkeypatch):
    """Databases in one folder have similar names, and people have files of their own there. None of that is ours."""
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:              # a short path: the sockets lie beside the database
        only_the_socket_of_the_last_server(Path(folder).resolve(), monkeypatch)


def only_the_socket_of_the_last_server(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMDEPOT_DATABASE", str(tmp_path / "memory.db"))
    home, others = Home(tmp_path), []
    home.key(make=True)
    last = Path(home.new_address())
    left = socket.socket(socket.AF_UNIX)
    left.bind(str(last))
    left.close()
    for name in ("memory.db.backup.sock", "memory.db.00112233.sock"):
        others.append(tmp_path / name)
        others[-1].write_text("notes of the user")
    for name in ("memory.db.old.44556677.sock", "memory.db.8899aabb.sock"):          # of the database memory.db.old; and of nobody we know
        others.append(tmp_path / name)
        with socket.socket(socket.AF_UNIX) as s:
            s.bind(str(others[-1]))
    record = tmp_path / "memory.db.server.socket"
    client = Client(home, "test")
    client.ask("status")
    assert not last.exists() and all(p.exists() for p in others)
    client.close()
    stop(home)
    for claim in [*others, tmp_path / "memory.db", tmp_path / "gone.sock", ""]:        # whatever is written there, only a socket of this name goes
        record.write_text(str(claim))
        record.chmod(0o600)
        home.new_address()
    assert [p.name for p in others if not p.exists()] == ["memory.db.8899aabb.sock"] and Path(home.database).exists()
    link = tmp_path / "memory.db.0a0b0c0d.sock"
    link.symlink_to(others[2])
    record.write_text(str(link))
    home.new_address()
    assert link.is_symlink() and others[2].exists()


def test_a_server_that_lost_its_lock_cannot_save_any_more(db):
    """It finds out only seconds later. The database knows at once, because the next server has put its name there."""
    old, new = db.open(), db.open()
    assert old.hold()
    me = Person(old, access("ann"))
    kept = me.save("The blue pen stays")
    if db.kind == "postgres":
        assert not new.hold()
        import psycopg
        with psycopg.connect(db.where, autocommit=True) as other:
            other.execute("SELECT pg_terminate_backend(%s)", (old._held.info.backend_pid,))
        me.save("Nobody else is there yet, so nothing is wrong")
    assert new.hold(wait=5)
    before = state(new)
    for change in (lambda: me.save("lost?"), lambda: me.forget(kept["id"]), lambda: old.maintenance.purge_expired()):
        refused("unavailable", change)
    assert state(new) == before
    assert Person(new, me.who).save("The red pen is new")["created"]
    assert not old.hold()                                      # and then it ends, server.py: run()
    if db.kind == "postgres":
        old.close()
        new.close()


def test_C5_a_server_that_is_refused_changes_nothing(db, tmp_path, monkeypatch):
    """Two homes with one PostgreSQL. The list of removals of the second one knows of a deletion the first one does not; without the
    lock it may not say so."""
    if db.kind == "sqlite":
        pytest.skip("its list lies beside the file, so there are no two")
    monkeypatch.setenv("MEMDEPOT_DATABASE", db.where)
    a, b = Home(tmp_path / "a"), Home(tmp_path / "b")
    store = open_store(a.database, removed_log=a.removed_log)
    me = Person(store, access(store.maintenance.person()))
    pen = me.save("The green pen is in the bag")["id"]
    store.close()
    kept, whole = db.keep(), a.removed_log.read_bytes()
    store = open_store(a.database, removed_log=a.removed_log)
    me = Person(store, me.who)
    me.forget(pen)
    purge(store, me.who, pen)
    store.close()
    b.removed_log.write_bytes(a.removed_log.read_bytes())
    a.removed_log.write_bytes(whole)
    db.put_back(kept)
    store = open_store(a.database, removed_log=a.removed_log, own=2)
    before = state(store)
    assert server.main(str(b.folder)) == OTHER_HOME
    assert state(store) == before and Person(store, me.who).store.read(me.who, pen)
    store.close()
    open_store(b.database, removed_log=b.removed_log, own=2).close()           # now it may
    store = open_store(a.database, removed_log=a.removed_log)
    refused("not_found", store.read, me.who, pen)
    store.close()
    db.drop_kept()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows writes the names of settings in capitals")
@pytest.mark.parametrize("own", [None, "0"])
def test_on_macos_the_server_has_one_heap(home, monkeypatch, own):
    """malloc there reads it when a program starts, so it has to come from who starts the server. What the person has set stays."""
    seen = {}
    for name in client_module.ONE_HEAP:
        monkeypatch.delenv(name, raising=False)
        if own:
            monkeypatch.setenv(name, own)
    monkeypatch.setattr(client_module.sys, "platform", "darwin")
    monkeypatch.setattr(client_module.subprocess, "Popen", lambda command, **how: seen.update(how["env"]))
    client_module.launch(["x"], home)
    assert {seen[name] for name in client_module.ONE_HEAP} == {own or "1"}
