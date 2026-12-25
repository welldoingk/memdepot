"""The page in the browser: `memdepot web` and `memdepot setup --web`. It is there while somebody has typed the command, on this
computer only, for one browser only.

The command makes an address that works once. Whoever opens it first gets a cookie and a folder of its own; what they may ask
then is in desk.py. Everybody else gets one and the same answer to everything, which says nothing: not what this is, not its version, not
whether an address was right once.

127.0.0.1 is open to every user and every program of this computer, and every web page can send a browser there. So nothing is believed
that such a page could send: the host has to be the address itself (a name of somebody else can lead here), everything that is asked for
is a POST whose Origin is this page, and the cookie belongs to a folder that nobody else can guess, because a cookie does not
care about the port. On Linux it is also looked up which user is at the other end. Nobody can keep the owner out by holding connections
either: who has not shown the cookie yet has a few seconds, and gives way when there are too many."""
from __future__ import annotations

import contextlib
import hmac
import html
import io
import json
import os
import secrets
import socket
import socketserver
import subprocess
import sys
import threading
import time
import webbrowser
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from .desk import QUIET, Desk, trouble
from .errors import MemdepotError
from .home import Home

HOST = "127.0.0.1"
IDLE_SECONDS = 15 * 60
HEAD_SECONDS = 10          # for a request to say who sends it, all in all
LINE_SECONDS = 30          # for the rest of it to come, and for its answer to be taken
LEAVE_SECONDS = 2          # for what somebody still sends who gets nothing
AT_ONCE = 32               # connections of which nobody knows yet whose they are; the oldest one makes room for the next
STRANGERS = 8              # the same, of other users of this computer, where that can be told
BODY_BYTES = 2 << 20
PAGE = Path(__file__).with_name("page")
KINDS = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png"}
JSON = "application/json; charset=utf-8"
POLICY = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; "
          "require-trusted-types-for 'script'; trusted-types 'none'")
# With every answer. `same-origin` and not `no-referrer`: with that a browser may send "null" as the Origin of our own requests.
HEADERS = {"Cache-Control": "no-store", "Content-Security-Policy": POLICY, "Referrer-Policy": "same-origin", "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
           "Cross-Origin-Opener-Policy": "same-origin", "Cross-Origin-Resource-Policy": "same-origin", "Connection": "close"}
NOTHING = ("<!doctype html><meta charset=\"utf-8\"><title>-</title><p>There is nothing here. If you have opened an address from a command: it works only once, and only while the command runs."
           " Type the command again.<p lang=\"ko\">여기에는 아무것도 없습니다. 명령이 알려 준 주소는 한 번만, 그 명령이 도는 동안에만 열립니다. 명령을 다시 쳐 주세요.").encode()


# ------------------------------------------------------------------ who is at the other end
def _hex(address: tuple[str, int], six: bool) -> str:
    """As /proc/net/tcp writes it, on a computer with the usual order of bytes."""
    raw = socket.inet_aton(address[0])
    four = f"{int.from_bytes(raw, sys.byteorder):08X}"
    return (f"0000000000000000{int.from_bytes(bytes([0, 0, 255, 255]), sys.byteorder):08X}{four}" if six else four) + f":{address[1]:04X}"


def whose(theirs: tuple[str, int], ours: tuple[str, int], tables: str = "/proc/net") -> int | None:
    """The user of the program that has made this connection. None: the system does not say, or that program has let go of it: such a
    connection belongs to nobody, and is written down as if it were of user 0. An IPv6 socket can reach an IPv4 address and is in the
    other table."""
    for name, six in (("tcp", False), ("tcp6", True)):
        with contextlib.suppress(OSError, ValueError, IndexError):
            line = f" {_hex(theirs, six)} {_hex(ours, six)} "
            for row in Path(tables, name).read_text().splitlines():
                if line in row:
                    said = row.split()
                    return int(said[7]) if int(said[9]) else None          # its number among the open files: 0 when nobody has it open
    return None


def tells_users(ours: tuple[str, int]) -> bool:
    """Can somebody be told from somebody else here? Tried out with a connection of our own."""
    if not hasattr(os, "getuid"):
        return False
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:             # create_connection() would look up a name
            s.settimeout(2)
            s.connect(ours)
            return whose(s.getsockname(), ours) == os.getuid()
    except OSError:
        return False


def _same(given: str, right: str) -> bool:
    """However much of it is right, it takes the same time."""
    return hmac.compare_digest(given.encode("utf-8", "replace"), right.encode())


# ------------------------------------------------------------------ the door
class Door(socketserver.ThreadingTCPServer):
    """Not http.server.HTTPServer: that one asks the network for the name of this computer when it starts."""
    daemon_threads, allow_reuse_address, allow_reuse_port, request_queue_size = True, False, False, AT_ONCE

    def __init__(self, desk: Desk):
        self.desk = desk
        self.code, self.room, self.cookie = secrets.token_hex(16), secrets.token_hex(16), (f"memdepot-{secrets.token_hex(4)}", secrets.token_hex(16))
        self.used, self.ending = False, threading.Event()
        self.running, self.last = 0, time.monotonic()
        self.lock = threading.Lock()
        self.waiting: dict[bool, dict[socket.socket, None]] = {True: {}, False: {}}          # ours, or of somebody else? The oldest first
        super().__init__((HOST, 0), Request)
        self.told = tells_users(self.server_address) if sys.platform == "linux" else None          # before anybody can ask: one that waits in the queue is enough

    def server_bind(self) -> None:
        if sys.platform == "win32":            # there another program could take the same port as well
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    @property
    def origin(self) -> str:
        return f"http://{HOST}:{self.server_address[1]}"

    @property
    def address(self) -> str:
        """Works once."""
        return f"{self.origin}/{self.code}"

    def process_request(self, request, client_address) -> None:
        """Whose it is is looked up before a single byte is read: later its sender can be gone. Nobody is turned away for want of
        room, or whoever holds enough connections would keep the owner out: the one that has said nothing for the longest time goes."""
        ours, oldest = self.of_ours(client_address), None
        with self.lock:
            here = self.waiting[ours]
            if len(here) >= (AT_ONCE if ours else STRANGERS):
                del here[oldest := next(iter(here))]
            here[request] = None
        if oldest:
            with contextlib.suppress(OSError):
                oldest.shutdown(socket.SHUT_RDWR)          # its thread wakes up and ends
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.gone(request)
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.gone(request)

    def gone(self, request: socket.socket) -> None:
        with self.lock:
            for here in self.waiting.values():
                here.pop(request, None)

    def known(self, request: socket.socket) -> bool:
        """It has shown the cookie: from here on it makes room for nobody. False: it is of somebody else, or had to go already."""
        with self.lock:
            return self.waiting[True].pop(request, self) is None

    def handle_error(self, request, client_address) -> None:
        """A connection that broke. Nothing about it is written anywhere."""

    def of_ours(self, theirs: tuple[str, int]) -> bool:
        """Where the system says whose a connection is, only ours count. 0 is who can do everything anyway; it is also what brings a
        browser of Windows into WSL."""
        return not self.told or whose(theirs, self.server_address) in (os.getuid(), 0)

    def enter(self, code: str, request: socket.socket) -> bool:
        """The first one only, and only over a connection of ours that is still there: nobody else can use the code up."""
        with self.lock:
            if self.used or not _same(code, self.code) or request not in self.waiting[True]:
                return False
            del self.waiting[True][request]
            self.used, self.last = True, time.monotonic()
            return True

    @contextlib.contextmanager
    def use(self, counts: bool):
        """Somebody is there. What a page asks by itself does not count."""
        with self.lock:
            self.running += counts
        try:
            yield
        finally:
            with self.lock:
                self.running -= counts
                if counts:
                    self.last = time.monotonic()

    def rest(self, idle: float) -> None:
        """Until it ends: nobody has asked for so long, or somebody has closed it."""
        while not self.ending.wait(min(1.0, idle / 4)):
            with self.lock:
                if self.running or self.desk.busy():
                    self.last = time.monotonic()
                elif time.monotonic() - self.last > idle:
                    return


    def finish(self, seconds: float = 35) -> None:
        """What was begun is answered."""
        end = time.monotonic() + seconds
        while self.running and time.monotonic() < end:
            time.sleep(0.05)


class Line(io.RawIOBase):
    """What comes over a connection, up to a moment. The standard library has a limit for every single byte, and none for all."""

    def __init__(self, connection: socket.socket, seconds: float):
        self.connection = connection
        self.give(seconds)

    def give(self, seconds: float) -> None:
        self.until = time.monotonic() + seconds

    def readable(self) -> bool:
        return True

    def readinto(self, room) -> int:
        if (left := self.until - time.monotonic()) <= 0:
            raise TimeoutError
        self.connection.settimeout(left)
        return self.connection.recv_into(room)


class Request(BaseHTTPRequestHandler):
    """One request on each connection."""
    protocol_version, timeout, server = "HTTP/1.1", LINE_SECONDS, None

    def setup(self) -> None:
        super().setup()
        self.rfile.close()
        self.line = Line(self.connection, HEAD_SECONDS)
        self.rfile = io.BufferedReader(self.line)

    # ------------------------------------------------------------------ answers
    def reply(self, status: str, kind: str, body: bytes, *more: tuple[str, str]) -> None:
        self.close_connection = True
        self.connection.settimeout(LINE_SECONDS)
        head = "".join(f"{k}: {v}\r\n" for k, v in {"Content-Type": kind, "Content-Length": str(len(body)), **HEADERS, **dict(more)}.items())
        self.wfile.write(f"HTTP/1.1 {status}\r\n{head}\r\n".encode() + body)

    def nothing(self) -> None:
        """The one answer to whatever is not allowed, not there, or not understood."""
        self.reply("404 Not Found", KINDS[".html"], NOTHING)
        self.leave()

    def leave(self) -> None:
        """What was not read is thrown away, or closing would take the answer back."""
        with contextlib.suppress(OSError):
            self.connection.shutdown(socket.SHUT_WR)
            self.line.give(LEAVE_SECONDS)
            left = BODY_BYTES
            while left > 0 and (read := self.rfile.read1(1 << 16)):
                left -= len(read)

    def send_error(self, *_, **__) -> None:        # the standard library would say which Python this is
        self.nothing()

    def handle_expect_100(self) -> bool:
        self.nothing()
        return False

    def log_message(self, *_) -> None:
        pass

    def parse_request(self) -> bool:
        if not super().parse_request():
            return False
        if self.request_version == "HTTP/0.9":     # it has no headers, and none of ours would be understood
            self.nothing()
            return False
        return True

    # ------------------------------------------------------------------ who may
    def one(self, name: str) -> str | None:
        """The header, when it is there exactly once."""
        found = self.headers.get_all(name) or []
        return found[0] if len(found) == 1 else None

    def is_here(self) -> bool:
        """The browser believes to talk to this address and not to a name."""
        return self.one("Host") == f"{HOST}:{self.server.server_address[1]}"

    def has_cookie(self) -> bool:
        name, value = self.server.cookie
        said = [v for part in (self.one("Cookie") or "").split(";") for k, _, v in [part.strip().partition("=")] if k == name]
        return len(said) == 1 and _same(said[0], value)

    def sent_from(self, *places: str) -> bool:
        """What browsers say about who sends this. Old ones do not."""
        return "Sec-Fetch-Site" not in self.headers or self.one("Sec-Fetch-Site") in places

    # ------------------------------------------------------------------ requests
    def do_GET(self) -> None:
        room, _, name = self.path.removeprefix("/").partition("/")
        if not self.is_here():
            self.nothing()
        elif self.path == f"/{room}" and room and self.headers.get("Sec-Fetch-Dest", "document") == "document" and self.server.enter(room, self.connection):
            self.first()
        elif _same(room, self.server.room) and self.has_cookie() and self.sent_from("same-origin", "none") and self.server.known(self.connection):
            self.file(name or "index.html")
        else:
            self.nothing()

    def first(self) -> None:
        """The cookie, and on to the folder. Not by a redirect: that would still belong to who has opened the address, and a browser would
        keep a strict cookie back when that was another page. A refresh at once also takes the place of this address in the history."""
        name, value = self.server.cookie
        there = f"/{self.server.room}/"
        self.reply("200 OK", KINDS[".html"], f'<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="0;url={there}"><title>-</title><a href="{html.escape(there)}">…</a>'.encode(),
                   ("Set-Cookie", f"{name}={value}; Path={there}; HttpOnly; SameSite=Strict"), ("Referrer-Policy", "no-referrer"))

    def file(self, name: str) -> None:
        there = {p.name: p for p in PAGE.iterdir() if p.is_file() and p.suffix in KINDS}
        if name not in there:
            return self.nothing()
        with self.server.use(True):
            self.reply("200 OK", KINDS[there[name].suffix], there[name].read_bytes())

    def do_POST(self) -> None:
        room, _, name = self.path.removeprefix("/").partition("/")
        length = self.one("Content-Length") or ""
        if not (self.is_here() and _same(room, self.server.room) and self.has_cookie() and name.startswith("api/")
                and self.one("Origin") == self.server.origin and self.sent_from("same-origin") and (self.one("Content-Type") or "").partition(";")[0].strip().lower() == "application/json"
                and "Transfer-Encoding" not in self.headers and length.isascii() and length.isdigit() and len(length) < 10
                and self.server.known(self.connection)):
            return self.nothing()
        self.line.give(LINE_SECONDS)
        name = name.removeprefix("api/")
        with self.server.use(name not in QUIET):
            body = self.rfile.read(int(length)) if int(length) <= BODY_BYTES else None
            status, out = self.outcome(name, body)
            self.reply(status, JSON, json.dumps(out, ensure_ascii=False).encode("utf-8", "replace"))
        if status != "200 OK":
            self.leave()
        elif name == "bye":
            self.server.ending.set()
        return None

    def outcome(self, name: str, body: bytes | None) -> tuple[str, dict]:
        try:
            if body is None:
                raise MemdepotError("bad_request", f"this is larger than {BODY_BYTES >> 20} MB", "too_large", megabytes=BODY_BYTES >> 20)
            try:
                given = json.loads(body or b"{}")
            except (ValueError, RecursionError) as e:
                raise MemdepotError("bad_request", "this is not JSON", "not_json") from e
            return "200 OK", {"ok": self.server.desk.answer(name, given)}
        except Exception as e:
            error = trouble(e)
            return "500 Internal Server Error" if error["code"] == "internal" else "400 Bad Request", {"error": error}


# ------------------------------------------------------------------ the command
def has_browser() -> bool:
    return sys.platform in ("win32", "darwin") or any(os.environ.get(x) for x in ("DISPLAY", "WAYLAND_DISPLAY", "BROWSER"))


def show(address: str) -> None:
    """In the browser of whoever has typed the command. The address is a secret until it was used: on macOS it goes into the input of the
    program and not into its arguments, which every user of the computer can read."""
    with contextlib.suppress(OSError, webbrowser.Error, subprocess.SubprocessError):
        if sys.platform == "darwin":
            subprocess.run(["/usr/bin/osascript"], input=f'open location "{address}"\n'.encode(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        else:
            webbrowser.open(address, new=2)


def run(home: Home, view: str, browser: bool, say: Callable[[str], None], idle: float = IDLE_SECONDS, ready: Callable[[Door], None] = lambda door: None) -> None:
    """Until somebody closes it: on the page, with Ctrl+C, or by doing nothing for long enough."""
    desk = Desk(home.folder, view, idle)
    with Door(desk) as door:
        threading.Thread(target=door.serve_forever, args=(0.1,), daemon=True).start()
        port = door.server_address[1]
        opens = browser and has_browser() and door.told is not False
        say(f"\n{'Your browser opens a page of memdepot. If it does not, open' if opens else 'Open'} this address in {'it' if opens else 'a browser on this computer'}. It works once:\n\n  {door.address}\n")
        if os.environ.get("SSH_CONNECTION"):
            say(f"From another computer, with the same number twice:  ssh -L {port}:{HOST}:{port} THIS-COMPUTER\n")
        say(f"The page is only there for you, and only as long as this command runs. It ends after {idle / 60:g} minutes\nwithout use, or with Ctrl+C.")
        if opens:
            threading.Thread(target=show, args=(door.address,), daemon=True).start()          # some browsers in a terminal come back only at their end
        ready(door)
        try:
            door.rest(idle)
        finally:
            door.shutdown()
            door.finish()
            desk.end(45)
        say("\nThe page is closed." if door.ending.is_set() else "\nNobody has used the page for a while. It is closed.")
