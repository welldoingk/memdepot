"""Who gets into the page in the browser, and what everybody else gets. Requests are written here byte by byte: a library would
not send most of what somebody else could."""
from __future__ import annotations

import contextlib
import json
import os
import re
import socket
import struct
import sys
import threading
import time
from pathlib import Path

import pytest

from helpers import until
from memdepot import __version__, cli, steps, web
from memdepot.desk import REQUESTS, Desk, Job
from memdepot.home import Home

LINUX = pytest.mark.skipif(sys.platform != "linux", reason="only there it can be looked up whose a connection is")


class Visitor:
    """Somebody who can reach the port."""

    def __init__(self, door: web.Door):
        self.door, self.port = door, door.server_address[1]
        self.cookie = None

    def raw(self, data: bytes) -> bytes:
        with socket.create_connection(("127.0.0.1", self.port), 20) as s:
            with contextlib.suppress(OSError):         # it may have answered already, and not want the rest
                s.sendall(data)
                s.shutdown(socket.SHUT_WR)
            out = b""
            while part := s.recv(1 << 16):
                out += part
            return out

    def ask(self, method: str, path: str, body: bytes = b"", *more: tuple[str, str], without: tuple[str, ...] = ()) -> bytes:
        """As a browser would. `more` takes the place of what has the same name, `without` leaves it out."""
        usual = {"Host": f"127.0.0.1:{self.port}", **({"Cookie": self.cookie} if self.cookie else {})}
        if method == "POST":
            usual |= {"Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/json", "Content-Length": str(len(body)), "Sec-Fetch-Site": "same-origin"}
        given = {k for k, _ in more} | set(without)
        lines = [f"{k}: {v}" for k, v in (*((k, v) for k, v in usual.items() if k not in given), *more)]
        return self.raw("\r\n".join([f"{method} {path} HTTP/1.1", *lines, "", ""]).encode() + body)

    def enter(self) -> Visitor:
        got = self.ask("GET", f"/{self.door.code}")
        self.cookie = re.search(rb"Set-Cookie: ([^;]+);", got)[1].decode()
        assert f"/{self.door.room}/".encode() in got
        return self

    def api(self, name: str, *more: tuple[str, str], room: str | None = None, without: tuple[str, ...] = (), **args) -> bytes:
        return self.ask("POST", f"/{room or self.door.room}/api/{name}", json.dumps(args).encode(), *more, without=without)

    def ok(self, name: str, **args) -> dict:
        got = self.api(name, **args)
        assert got.startswith(b"HTTP/1.1 200"), got
        return json.loads(got.partition(b"\r\n\r\n")[2])["ok"]


    def begin(self) -> None:
        """The first step: now there is a database."""
        plan = self.ok("database.plan")
        self.ok("database.use", path=plan["path"], approval=plan["approval"])


@contextlib.contextmanager
def opened(home: Home, view: str = "admin"):
    desk = Desk(home.folder, view, 900)
    with web.Door(desk) as door:
        threading.Thread(target=door.serve_forever, args=(0.02,), daemon=True).start()
        try:
            yield door
        finally:
            door.shutdown()
            desk.end(30)


@pytest.fixture
def door(computer):
    with opened(computer.home) as door:
        yield door


@pytest.fixture
def nothing(door) -> bytes:
    """What everybody gets who may not have anything."""
    return Visitor(door).ask("GET", "/")


# ------------------------------------------------------------------ nothing without the code
def strangers(door: web.Door) -> dict[str, bytes]:
    """Everything that somebody can try who does not know the code."""
    who, wrong = Visitor(door), "0" * 32
    known = Visitor(door)
    known.cookie = "=".join(door.cookie)
    out = {f"{m} {p}": who.ask(m, p) for m in ("GET", "POST", "HEAD", "PUT", "DELETE", "OPTIONS", "TRACE", "DANCE")
           for p in ("/", "/index.html", "/page.js", "/favicon.ico", "/api/hello", f"/{wrong}", f"/{wrong}/", f"/{wrong}/api/hello", f"/{wrong}/page.js", "/../../etc/passwd", "http://127.0.0.1/", "*")}
    out |= {"the folder alone": who.ask("GET", f"/{door.room}/"), "the folder alone, a file": who.ask("GET", f"/{door.room}/page.js"), "the folder alone, a request": who.api("hello"),
            "the cookie alone": known.ask("GET", "/"), "the cookie, another folder": known.api("hello", room=wrong), "the code and more": who.ask("GET", f"/{door.code}/"), "the code, asked": who.ask("GET", f"/{door.code}?x"),
            "the code in another way": who.ask("POST", f"/{door.code}"), "the code, but only for its head": who.ask("HEAD", f"/{door.code}"), "the code as a picture": who.ask("GET", f"/{door.code}", b"", ("Sec-Fetch-Dest", "image")),
            "a wrong cookie": who.api("hello", ("Cookie", f"{door.cookie[0]}={wrong}")), "two cookies": who.api("hello", ("Cookie", f"{known.cookie}; {door.cookie[0]}={wrong}")),
            "an old request": who.raw(b"GET /\r\n\r\n"), "not a request": who.raw(b"hello\r\n\r\n"), "another protocol": who.raw(b"\x16\x03\x01\x02\x00\x01\x00\x01\xfc\x03\x03\r\n\r\n"),
            "a new version": who.raw(b"GET / HTTP/3.0\r\n\r\n"), "a long line": who.raw(b"GET /" + b"a" * 70_000 + b" HTTP/1.1\r\n\r\n"), "a long header": who.raw(b"GET / HTTP/1.1\r\nX: " + b"a" * 70_000 + b"\r\n\r\n"),
            "many headers": who.raw(b"GET / HTTP/1.1\r\n" + b"X: a\r\n" * 200 + b"\r\n"), "wait for me": who.ask("POST", "/", b"x", ("Expect", "100-continue")), "letters": who.raw("GET /é가 HTTP/1.1\r\n\r\n".encode())}
    return out


def test_without_the_code_every_answer_is_the_same(computer, door):
    """Before anybody has come in and after, before the setup and after it: not one byte is different, and it says nothing."""
    before = strangers(door)
    assert {len(x) for x in before.values()} == {len(before["GET /"])}, {k: v[:200] for k, v in before.items() if v != before["GET /"]}
    inside = Visitor(door).enter()
    after = strangers(door)
    steps.mark(computer.home, "backups", "done")
    inside.begin()
    later = strangers(door)
    answers = {*before.values(), *after.values(), *later.values(), Visitor(door).ask("GET", f"/{door.code}"), inside.ask("GET", f"/{door.room}/nothing.js"), inside.ask("GET", f"/{door.room}/../desk.py")}
    assert len(answers) == 1
    said = answers.pop().decode()
    for word in ("memdepot", __version__, "Python", "Server:", "Date:", "BaseHTTP", str(computer.home.folder)):
        assert word not in said
    with opened(computer.home, "setup") as another:
        assert Visitor(another).ask("GET", "/").decode() == said


def test_one_code_lets_one_in(door, nothing):
    start, got = threading.Barrier(16), []

    def come() -> None:
        who = Visitor(door)
        start.wait()
        got.append(who.ask("GET", f"/{door.code}"))
    all_ = [threading.Thread(target=come) for _ in range(16)]
    for t in all_: t.start()
    for t in all_: t.join()
    assert sorted(b"Set-Cookie" in x for x in got) == [False] * 15 + [True] and got.count(nothing) == 15


def test_the_code_is_long_and_never_the_same(computer):
    with opened(computer.home) as one, opened(computer.home) as two:
        secrets_ = [x for d in (one, two) for x in (d.code, d.room, d.cookie[1])]
        assert len(set(secrets_)) == 6 and all(re.fullmatch("[0-9a-f]{32}", x) for x in secrets_) and one.server_address != two.server_address
        assert Visitor(one).enter().cookie and b"Set-Cookie" not in Visitor(two).ask("GET", f"/{one.code}")


# ------------------------------------------------------------------ another page, another name, another port, another user
def test_only_the_address_itself_is_the_host(door, nothing):
    """A name of somebody else can lead to this address (DNS rebinding); then the browser says that name."""
    who = Visitor(door).enter()
    port = who.port
    for host in ("evil.example", f"evil.example:{port}", "127.0.0.1", "127.0.0.1:80", f"localhost:{port}", f"127.0.0.1:{port}.evil.example", f"[::1]:{port}", f"127.0.0.1.:{port}", f"0x7f.1:{port}", f"127.1:{port}", ""):
        assert who.api("hello", ("Host", host)) == nothing and who.ask("GET", f"/{door.room}/", b"", ("Host", host)) == nothing, host
    assert who.api("hello", without=("Host",)) == nothing
    assert who.api("hello", ("Host", f"127.0.0.1:{port}"), ("Host", "evil.example")) == nothing
    assert who.ok("hello")
    with opened(Home(door.desk.folder)) as fresh:              # and the code is not used up by such a request
        assert Visitor(fresh).ask("GET", f"/{fresh.code}", b"", ("Host", "evil.example")) == nothing and Visitor(fresh).enter()


def test_another_page_can_ask_for_nothing(door, nothing):
    """It can make a browser send a request, with the cookie even; but not without saying who asks."""
    who = Visitor(door).enter()
    port = who.port
    steps_before = who.ok("setup")
    for origin in ("http://evil.example", "null", f"http://localhost:{port}", "http://127.0.0.1", f"http://127.0.0.1:{port + 1}", f"https://127.0.0.1:{port}", f"http://127.0.0.1:{port}/", ""):
        assert who.api("setup.mark", ("Origin", origin), step="model", **{"as": "skipped"}) == nothing, origin
    assert who.api("setup.mark", step="model", without=("Origin",), **{"as": "skipped"}) == nothing
    for site in ("cross-site", "same-site", "none"):
        assert who.api("setup.mark", ("Sec-Fetch-Site", site), step="model", **{"as": "skipped"}) == nothing, site
    for site in ("cross-site", "same-site"):                   # a link or a frame in another page
        assert who.ask("GET", f"/{door.room}/", b"", ("Sec-Fetch-Site", site)) == nothing
    for kind in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x", ""):         # what a form can send without being asked
        assert who.api("setup.mark", ("Content-Type", kind), step="model", **{"as": "skipped"}) == nothing, kind
    assert who.api("setup.mark", step="model", without=("Content-Type",), **{"as": "skipped"}) == nothing
    for name in REQUESTS:                                      # nothing is there for a GET, a picture or a script
        assert who.ask("GET", f"/{door.room}/api/{name}") == nothing
    preflight = who.ask("OPTIONS", f"/{door.room}/api/hello", b"", ("Origin", "http://evil.example"), ("Access-Control-Request-Method", "POST"), ("Access-Control-Request-Private-Network", "true"))
    assert preflight == nothing and b"access-control" not in (preflight + who.api("hello")).lower()
    assert who.ok("setup") == steps_before
    old = who.api("hello", without=("Sec-Fetch-Site",))        # a browser that does not know it: the Origin is enough
    assert old.startswith(b"HTTP/1.1 200")


def test_the_cookie_goes_to_this_page_only(door):
    """A cookie does not care about the port, so another program on this computer would get it. Not when it belongs to a folder that this
    program cannot name."""
    got = Visitor(door).ask("GET", f"/{door.code}").decode()
    set_ = re.findall(r"Set-Cookie: (.*)\r\n", got)
    assert set_ == [f"{door.cookie[0]}={door.cookie[1]}; Path=/{door.room}/; HttpOnly; SameSite=Strict"]


@LINUX
def test_another_user_of_this_computer_gets_nothing(door, nothing, monkeypatch):
    """Also with the right code, which is in the list of processes while the browser starts, and it is not used up."""
    assert door.told is True
    whose = web.whose
    monkeypatch.setattr(web, "whose", lambda *a: os.getuid() + 1)
    assert Visitor(door).ask("GET", f"/{door.code}") == nothing
    monkeypatch.setattr(web, "whose", lambda *a: None)             # it should always be known here
    assert Visitor(door).ask("GET", f"/{door.code}") == nothing
    monkeypatch.setattr(web, "whose", whose)
    inside = Visitor(door).enter()
    monkeypatch.setattr(web, "whose", lambda *a: os.getuid() + 1)
    assert inside.api("hello") == nothing


@LINUX
def test_whose_connection_it_is(door, tmp_path):
    """An IPv6 socket can come to the same place, and is written down in another table."""
    here = door.server_address
    with socket.create_connection(here) as four, socket.socket(socket.AF_INET6) as six:
        six.connect((f"::ffff:{here[0]}", here[1]))
        for s in (four, six):
            assert web.whose(("127.0.0.1", s.getsockname()[1]), here) == os.getuid()
        name = "tcp6"
        (tmp_path / name).write_text(Path("/proc/net", name).read_text().replace(f" {os.getuid()} ", " 4321 "))
        assert web.whose(("127.0.0.1", six.getsockname()[1]), here, str(tmp_path)) == 4321
    assert web.whose(("127.0.0.1", 1), here) is None


@LINUX
def test_whoever_is_gone_already_is_nobody(computer, nothing):
    """A program that sends the code and closes at once: the system then writes its connection down as one of user 0. It gets no answer,
    and the code must still be there for the owner."""
    with web.Door(Desk(computer.home.folder, "admin", 900)) as door:           # which does not look yet
        s = socket.create_connection(door.server_address)
        from_ = s.getsockname()
        s.sendall(f"GET /{door.code} HTTP/1.1\r\nHost: 127.0.0.1:{door.server_address[1]}\r\n\r\n".encode())
        s.close()
        assert web.whose(from_, door.server_address) is None
        threading.Thread(target=door.serve_forever, args=(0.02,), daemon=True).start()
        time.sleep(0.3)
        assert not door.used and b"Set-Cookie" in Visitor(door).ask("GET", f"/{door.code}")
        door.shutdown()


@LINUX
def test_user_0_with_a_connection_that_is_there(door, tmp_path, monkeypatch):
    """That one may do everything anyway, and it is how a browser of Windows comes into WSL."""
    here = door.server_address
    for user, number, is_ in ((0, 0, None), (0, 7, 0), (4321, 7, 4321), (4321, 0, None)):
        (tmp_path / "tcp").write_text(f"  sl  local_address rem_address   st\n   0: {web._hex(('127.0.0.1', 5), False)} {web._hex(here, False)} 01 00000000:00000000 00:00000000 00000000 {user:5} 0 {number} 1 0\n")
        assert web.whose(("127.0.0.1", 5), here, str(tmp_path)) == is_
    monkeypatch.setattr(web, "whose", lambda *a: 0)
    assert Visitor(door).enter().ok("hello")


@LINUX
def test_whether_users_can_be_told_apart_is_tried_out(door, monkeypatch):
    assert web.tells_users(door.server_address)
    for says in (None, 0, os.getuid() + 1):
        monkeypatch.setattr(web, "whose", lambda *a, says=says: says)
        assert not web.tells_users(door.server_address)


def silent(door) -> socket.socket:
    s = socket.create_connection(door.server_address, 20)
    s.sendall(b"GET /")
    return s


def test_whoever_holds_connections_makes_room(door):
    """The owner always gets an answer, and there are never more than so many."""
    who = Visitor(door).enter()
    held = [silent(door) for _ in range(web.AT_ONCE)]
    until(lambda: len(door.waiting[True]) == web.AT_ONCE)
    for n in range(3):
        held[n].settimeout(3)                       # long before its time is up anyway
        assert who.ok("hello") and held[n].recv(1) == b"", "the oldest one had to go"
        held.append(silent(door))                   # the place that `who` had for a moment
        until(lambda: len(door.waiting[True]) == web.AT_ONCE)
    held += [silent(door) for _ in range(20)]
    held[22].settimeout(3)
    assert held[22].recv(1) == b""
    assert len(door.waiting[True]) <= web.AT_ONCE and who.ok("hello")
    for s in held:
        s.close()
    until(lambda: not door.waiting[True])


@LINUX
def test_other_users_make_room_only_for_each_other(door, monkeypatch):
    who, begun, whose = Visitor(door).enter(), silent(door), web.whose
    until(lambda: len(door.waiting[True]) == 1)
    monkeypatch.setattr(web, "whose", lambda *a: os.getuid() + 1)
    held = [silent(door) for _ in range(web.AT_ONCE + web.STRANGERS)]
    until(lambda: held[web.AT_ONCE - 1].recv(1) == b"")
    monkeypatch.setattr(web, "whose", whose)
    assert len(door.waiting[False]) <= web.STRANGERS and list(door.waiting[True]) and who.ok("hello")
    begun.sendall(f"{door.room}/ HTTP/1.1\r\nHost: 127.0.0.1:{who.port}\r\nCookie: {who.cookie}\r\n\r\n".encode())
    assert begun.recv(1 << 16).startswith(b"HTTP/1.1 200"), "what the owner had begun is still there"
    for s in (begun, *held):
        s.close()


def test_a_letter_now_and_then_is_not_a_request(door, monkeypatch):
    """There is a time for all of it, not one that begins again with every letter: before it is known who it is, for the body, and
    for what comes after there was nothing to have."""
    assert web.HEAD_SECONDS <= 10 and web.LINE_SECONDS <= 30 and web.LEAVE_SECONDS <= 2
    who = Visitor(door).enter()
    monkeypatch.setattr(web, "HEAD_SECONDS", 1)
    monkeypatch.setattr(web, "LINE_SECONDS", 1)
    monkeypatch.setattr(web, "LEAVE_SECONDS", 1)
    right = f"POST /{door.room}/api/hello HTTP/1.1\r\nHost: 127.0.0.1:{who.port}\r\nCookie: {who.cookie}\r\nOrigin: {door.origin}\r\nContent-Type: application/json\r\nContent-Length: 1000\r\n\r\n"
    for begin in ("GET /", right, "POST / HTTP/1.1\r\nContent-Length: 1000\r\n\r\n"):
        with socket.create_connection(door.server_address, 20) as s:
            s.sendall(begin.encode())
            began = time.monotonic()
            with pytest.raises(OSError):                       # it is closed, whatever still comes
                while time.monotonic() < began + 6:
                    s.sendall(b"a")
                    time.sleep(0.2)
            assert 0.5 < time.monotonic() - began < 4, begin[:5]
    until(lambda: not door.waiting[True] and not door.running)


def test_somebody_who_still_sends_gets_the_answer(door, nothing):
    """Closing with something unread would take it back from who has not read it yet."""
    with socket.create_connection(door.server_address, 20) as s:
        s.sendall(b"POST / HTTP/1.1\r\nContent-Length: 1000000\r\n\r\n")
        got = b""
        while part := s.recv(1 << 16):
            got += part
        assert got == nothing
        for _ in range(5):
            s.sendall(b"x" * 1000)
            time.sleep(0.05)


def test_a_broken_connection_is_written_nowhere(door, capfd):
    try:
        raise ConnectionResetError("of somebody")
    except OSError:
        door.handle_error(None, ("127.0.0.1", 5))
    s = silent(door)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh" if sys.platform == "win32" else "ii", 1, 0))
    s.close()
    until(lambda: not door.waiting[True])
    assert capfd.readouterr() == ("", "")


def test_where_nobody_can_tell_the_browser_is_not_opened(computer, monkeypatch):
    """Then the address must not be in the list of processes."""
    shown, said = [], []
    monkeypatch.setattr(web, "show", shown.append)
    monkeypatch.setenv("BROWSER", "a browser")
    for told in (True, False):
        monkeypatch.setattr(web, "tells_users", lambda ours, told=told: told)
        monkeypatch.setattr(sys, "platform", "linux")
        web.run(computer.home, "admin", True, said.append, ready=lambda door: (time.sleep(0.2), door.ending.set()))
    assert len(shown) == 1 and all(re.search(r"http://127\.0\.0\.1:\d+/[0-9a-f]{32}", " ".join(said[i:i + 3])) for i in (0, 3))


def test_the_address_is_not_an_argument_on_macos(monkeypatch):
    ran = []
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(web.subprocess, "run", lambda command, **how: ran.append((command, how)))
    web.show("http://127.0.0.1:1/secret")
    assert "secret" not in str(ran[0][0]) and b"secret" in ran[0][1]["input"]


# ------------------------------------------------------------------ what comes with every answer
def test_what_every_answer_says_to_the_browser(door, nothing):
    who = Visitor(door)
    first = who.ask("GET", f"/{door.code}")
    who.cookie = "=".join(door.cookie)
    for got in (nothing, first, who.ask("GET", f"/{door.room}/"), who.ask("GET", f"/{door.room}/page.js"), who.api("hello"), who.api("no such thing"), who.api("memory", id="x")):
        head = dict(x.split(": ", 1) for x in got.partition(b"\r\n\r\n")[0].decode().split("\r\n")[1:])
        policy = dict(x.strip().split(" ", 1) for x in head["Content-Security-Policy"].split(";"))
        assert policy == {"default-src": "'none'", **{f"{x}-src": "'self'" for x in ("script", "style", "img", "connect")}, **dict.fromkeys(("base-uri", "form-action", "frame-ancestors", "trusted-types"), "'none'"),
                          "require-trusted-types-for": "'script'"}
        assert (head["Cache-Control"], head["Referrer-Policy"], head["X-Content-Type-Options"], head["X-Frame-Options"]) == ("no-store", "no-referrer" if got is first else "same-origin", "nosniff", "DENY")
        assert (head["Cross-Origin-Opener-Policy"], head["Cross-Origin-Resource-Policy"]) == ("same-origin", "same-origin") and not {"Server", "Date", "Access-Control-Allow-Origin"} & set(head)
    assert b"Content-Type: application/json" in who.api("memory", id="x") and b"Content-Type: text/javascript" in who.ask("GET", f"/{door.room}/page.js")


def test_the_page_needs_nothing_from_outside_and_makes_no_html():
    """The policy would stop it; so that nobody finds out only in the browser."""
    files_ = [p for p in web.PAGE.iterdir() if p.is_file()]
    assert {p.name for p in files_} >= {"index.html", "page.js", "page.css"} and all(p.suffix in web.KINDS for p in files_)
    for p in files_:
        text = p.read_text(encoding="utf-8")
        assert not re.search(r"(?:src|href|url|import|fetch)\s*[=(]?\s*[\"'(]?\s*(?:https?:)?//", text), p.name
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function|DOMParser|srcdoc|createContextualFragment|setHTML", text), p.name
        if p.suffix == ".html":
            assert not re.search(r"<style|\sstyle=|\son\w+=|<script(?![^>]*\ssrc=)|javascript:", text)


def test_text_of_a_memory_comes_as_json(door):
    """Whatever it is: never as a page, and the browser is told not to guess."""
    who = Visitor(door).enter()
    who.begin()
    bad = "</script><script>alert(1)</script><img src=x onerror=alert(1)>"
    note = who.ok("save", text=bad, source_ref=bad, project="<b>", request_id="r")["id"]
    got = who.api("memory", id=note)
    assert b"Content-Type: application/json" in got and b"nosniff" in got and json.loads(got.partition(b"\r\n\r\n")[2])["ok"]["text"] == bad


# ------------------------------------------------------------------ how long it is there
def test_it_listens_on_this_computer_only(door):
    assert door.socket.getsockname()[0] == "127.0.0.1" and door.socket.family == socket.AF_INET
    assert not door.allow_reuse_address and not door.allow_reuse_port
    others = {i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET) if not i[4][0].startswith("127.")} if sys.platform == "linux" else set()
    for address in others:
        with pytest.raises(OSError):
            socket.create_connection((address, door.server_address[1]), 1)


def test_no_other_program_can_take_the_port(door):
    """While the page is there: whoever got it as well would be sent the cookie."""
    if sys.platform == "win32":
        assert door.socket.getsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE)
    for ways in ((), ("SO_REUSEADDR",), ("SO_REUSEPORT",), ("SO_REUSEADDR", "SO_REUSEPORT")):
        with socket.socket() as s:
            for way in ways:
                if hasattr(socket, way):
                    s.setsockopt(socket.SOL_SOCKET, getattr(socket, way), 1)
            with pytest.raises(OSError):
                s.bind(door.server_address)
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with contextlib.suppress(OSError):          # some systems give out the same number for all addresses together
            s.bind(("0.0.0.0", door.server_address[1]))
            s.listen()
        assert Visitor(door).enter().ok("hello"), "what comes to this address still comes to us"


@contextlib.contextmanager
def running(home: Home, idle: float):
    """web.run() on another thread: (door, is it over?)."""
    there: list[web.Door] = []
    t = threading.Thread(target=web.run, args=(home, "admin", False, lambda text: None, idle, there.append), daemon=True)
    t.start()
    until(lambda: there)
    yield there[0], lambda: not t.is_alive()
    there[0].ending.set()
    t.join(60)
    assert not t.is_alive()


def test_it_ends_when_nobody_uses_it(computer):
    """Neither a stranger nor a page that asks how a job is going keeps it."""
    with running(computer.home, 2.0) as (door, over):
        who, end = Visitor(door).enter(), time.monotonic() + 1.2
        while time.monotonic() < end:
            who.ok("hello")
            time.sleep(0.1)
        began = time.monotonic()
        while not over() and time.monotonic() < began + 20:
            with contextlib.suppress(OSError):
                Visitor(door).ask("GET", "/")
                who.ok("job")
            time.sleep(0.1)
        assert 1.5 < time.monotonic() - began < 8
        with pytest.raises(OSError):
            Visitor(door).ask("GET", "/")


def test_a_code_that_nobody_uses_ends_as_well(computer):
    with running(computer.home, 0.5) as (_, over):
        until(over, 20)


def test_it_stays_while_something_is_done(computer):
    with running(computer.home, 0.5) as (door, over):
        door.desk.job = Job("model", None, True)
        time.sleep(2)
        assert not over()
        door.desk.job.tell(state="done")
        until(over, 20)


def test_somebody_closes_it(computer):
    with running(computer.home, 900) as (door, over):
        Visitor(door).ask("POST", f"/{door.room}/api/bye", b"{}")
        time.sleep(0.5)
        assert not over()
        assert Visitor(door).enter().ok("bye") == {}
        until(over, 20)


def test_the_command_prints_the_address_and_ends(computer):
    """The whole of it, as one types it; Ctrl+C and the page itself end it."""
    import subprocess
    for command in (("web",), ("setup", "--web")):
        p = subprocess.Popen([sys.executable, "-P", "-u", "-m", "memdepot", *command, "--no-browser"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        try:
            while not (found := re.search(rb"http://127\.0\.0\.1:(\d+)/([0-9a-f]{32})", line := p.stdout.readline())):
                assert line, "it has ended"

            class There:
                server_address, code, room = ("127.0.0.1", int(found[1])), found[2].decode(), ""
            who = Visitor(There)
            got = who.ask("GET", f"/{There.code}")
            who.cookie, There.room = re.search(rb"Set-Cookie: ([^;]+);", got)[1].decode(), re.search(rb"url=/([0-9a-f]{32})/", got)[1].decode()
            assert who.ok("hello")["view"] == {"web": "admin", "setup": "setup"}[command[0]]
            who.ok("bye")
            assert p.wait(60) == 0 and b"closed" in p.stdout.read()
        finally:
            p.kill()
    assert "goes only together" in computer.memdepot("setup", "--web", "--yes", code=1) and "goes only together" in computer.memdepot("setup", "--no-browser", code=1)


def test_what_a_request_may_not_be(door, nothing):
    who = Visitor(door).enter()

    def reason(got: bytes) -> str:
        assert got.startswith(b"HTTP/1.1 400"), got
        return json.loads(got.partition(b"\r\n\r\n")[2])["error"]["reason"]
    room = f"/{door.room}/api/hello"
    for more in (("Transfer-Encoding", "chunked"), ("Transfer-Encoding", "identity"), ("Content-Length", "0000000002"), ("Content-Length", "+2")):
        assert who.ask("POST", room, b"{}", more) == nothing, more
    assert reason(who.api("dance")) == "no_such_request" and reason(who.api("memory")) == "argument_wrong" and reason(who.api("memory", id=5)) == "argument_wrong"
    assert reason(who.api("hello", more=1)) == "argument_wrong" and reason(who.api("search", question="x", k=True)) == "argument_wrong"
    for body in (b"{", b"[1]", b"\xff", b"[" * 100_000):
        assert reason(who.ask("POST", f"/{door.room}/api/hello", body)) in ("not_json", "no_such_request")
    assert reason(who.ask("POST", f"/{door.room}/api/hello", b"x" * (web.BODY_BYTES + 1))) == "too_large"


def test_a_mistake_of_ours_says_where_and_not_what(door, monkeypatch):
    who = Visitor(door).enter()
    monkeypatch.setattr(door.desk, "do_hello", lambda home: {}["a secret of somebody"], raising=False)
    got = who.api("hello")
    assert got.startswith(b"HTTP/1.1 500") and b"KeyError" in got and b"secret" not in got


def test_every_request_has_somebody_who_answers():
    assert all(callable(getattr(Desk, "do_" + n.replace(".", "_"), None)) for n in REQUESTS)
    assert {n[3:] for n in dir(Desk) if n.startswith("do_")} == {n.replace(".", "_") for n in REQUESTS}
    assert "web" in cli.COMMANDS
