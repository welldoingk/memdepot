"""A real Chrome (or Edge) without a window, steered through its DevTools protocol: the same way on Linux, macOS and Windows. Only what the
tests of the page need. And where other browsers are, for the tests that only see whether they open the page."""
from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path


def _found(names: tuple[str, ...], apps: tuple[str, ...], programs: tuple[str, ...]) -> str | None:
    """By name in the PATH, as an app of macOS, or under one of the folders of programs of Windows."""
    there = [Path("/Applications", a) for a in apps] if sys.platform == "darwin" else []
    if sys.platform == "win32":
        there = [Path(os.environ[v], p) for p in programs for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA") if v in os.environ]
    return next((p for n in names if (p := shutil.which(n))), None) or next((str(p) for p in there if p.is_file()), None)


CHROME = _found(("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"), ("Google Chrome.app/Contents/MacOS/Google Chrome",),
                ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe"))
FIREFOX = _found(("firefox",), ("Firefox.app/Contents/MacOS/firefox",), ("Mozilla Firefox/firefox.exe",))


REAL = dict(os.environ)          # before a test makes up a person


class Browser:
    broken = ""                  # it did not start once: the next tests need not wait for that again

    def __init__(self, folder: Path):
        assert not Browser.broken, Browser.broken
        # On Windows with the folders of the real person: with those of a made-up one Chrome ran there and never opened its port. Whether that was the
        # reason has not been seen yet. It writes only into the folder it is given.
        env = {**(REAL if sys.platform == "win32" else os.environ), "DBUS_SESSION_BUS_ADDRESS": "disabled:"}          # without the last it waits 25 seconds for a desktop
        folder.mkdir(exist_ok=True)
        self.said = folder / "said.txt"
        more = ["--no-sandbox"] if os.environ.get("CI") else []
        with self.said.open("wb") as said:
            self.process = subprocess.Popen([CHROME, "--headless=new", "--remote-debugging-port=0", f"--user-data-dir={folder}", "--no-first-run", "--disable-background-networking", "--disable-gpu",
                                             "--disable-component-update", "--disable-sync", "--use-mock-keychain", "--enable-logging=stderr", *more, "about:blank"], stdout=subprocess.DEVNULL, stderr=said, env=env)
        try:
            self.line = self._reach(Path(folder, "DevToolsActivePort"))
            self.last, self.left, self.events = 0, b"", []
            page = next(t for t in self.ask("Target.getTargets")["targetInfos"] if t["type"] == "page")
            self.session = self.ask("Target.attachToTarget", targetId=page["targetId"], flatten=True)["sessionId"]
            for part in ("Page", "Runtime", "Network", "Log"):
                self.tab(f"{part}.enable")
        except BaseException:
            self.process.kill()
            self.process.wait()
            raise

    def _reach(self, said: Path) -> socket.socket:
        """A WebSocket (RFC 6455), to the port that the browser has written down in its folder."""
        end = time.monotonic() + 40
        while True:
            try:
                port, path = said.read_text().split()
                line = socket.create_connection(("127.0.0.1", int(port)), 5)
                break
            except (OSError, ValueError):
                if time.monotonic() > end or self.process.poll() is not None:
                    Browser.broken = (f"{CHROME} does not start (it ended with: {self.process.poll()}). In its folder: {sorted(p.name for p in said.parent.iterdir())}. "
                                      f"It says: {self.said.read_text(errors='replace')[-3000:]}")
                    raise AssertionError(Browser.broken) from None
                time.sleep(0.05)
        line.settimeout(60)
        line.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                     f"Sec-WebSocket-Key: {base64.b64encode(os.urandom(16)).decode()}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
        head = b""
        while not head.endswith(b"\r\n\r\n"):
            assert (one := line.recv(1)), head
            head += one
        assert head.startswith(b"HTTP/1.1 101"), head
        return line

    def _send(self, text: bytes, kind: int = 1) -> None:
        """One frame. What a client sends has to be masked; with zeros it stays as it is."""
        n = len(text)
        size = bytes([0x80 | n]) if n < 126 else b"\xfe" + n.to_bytes(2) if n < 1 << 16 else b"\xff" + n.to_bytes(8)
        self.line.sendall(bytes([0x80 | kind]) + size + bytes(4) + text)

    def _take(self, n: int) -> bytes:
        while len(self.left) < n:
            assert (part := self.line.recv(1 << 16)), "the browser has ended"
            self.left += part
        out, self.left = self.left[:n], self.left[n:]
        return out

    def _message(self) -> dict:
        whole = b""
        while True:
            first, size = self._take(2)
            data = self._take(size if size < 126 else int.from_bytes(self._take(2 if size == 126 else 8)))
            if (kind := first & 15) == 9:
                self._send(data, 10)
            elif kind < 3:
                whole += data
                if first & 0x80:
                    return json.loads(whole)
            else:
                assert kind != 8, "the browser has ended"

    def ask(self, method: str, session: str | None = None, **params) -> dict:
        self.last += 1
        self._send(json.dumps({"id": self.last, "method": method, "params": params, **({"sessionId": session} if session else {})}).encode())
        while True:
            message = self._message()
            if message.get("id") == self.last:
                assert "error" not in message, message
                return message["result"]
            self.events.append(message)

    def tab(self, method: str, **params) -> dict:
        return self.ask(method, self.session, **params)

    def js(self, code: str):
        got = self.tab("Runtime.evaluate", expression=code, awaitPromise=True, returnByValue=True)
        assert "exceptionDetails" not in got, got["exceptionDetails"]
        return got["result"].get("value")

    def until(self, code: str, seconds: float = 30):
        end = time.monotonic() + seconds
        while not (got := self.js(code)):
            assert time.monotonic() < end, (code, self.js("document.body.innerText")[:2000])
            time.sleep(0.05)
        return got

    def close(self) -> None:
        self.process.kill()
        self.process.wait()
        self.line.close()
