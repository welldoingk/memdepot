"""The page in a real browser, and the made-up worlds that it is made with."""
from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import warnings
from pathlib import Path

import psutil
import pytest

from browser import CHROME, FIREFOX, Browser
from helpers import until
from memdepot import web
from memdepot.client import Client
from test_web import Visitor, opened

REAL = dict(os.environ)
A_MACHINE_OF_NOBODY = pytest.mark.skipif(not os.environ.get("GITHUB_ACTIONS"), reason="it opens a window, or makes a user, on the computer that it runs on")
SCRIPT = Path(__file__).parents[1] / "scripts/web_demo.py"
BAD = "<script>document.title='it ran'</script><img src=x onerror=\"document.title='it ran'\"></pre><h1>big</h1>"
STATES = {"fresh": ("setup", "database"), "no-tools": ("setup", "database"), "taken": ("setup", "database"), "half": ("setup", "model"), "loading": ("setup", "model"), "failed-tool": ("setup", "tools"),
          "failed-check": ("setup", "try"), "trouble": ("setup", "tools"), "empty": ("admin", None), "some": ("admin", None), "many": ("admin", None), "checked": ("admin", None)}


@pytest.mark.slow
@pytest.mark.skipif(CHROME is None, reason="there is no Chrome here")
def test_in_a_real_browser(computer, tmp_path):
    """From the address of the command to the end: it opens, the setup goes on, a text that would like to be a program stays a text."""
    computer.install()
    client = Client(computer.home, "test")
    note = client.save(BAD, "chat", project=BAD)["id"]
    client.close()
    with opened(computer.home, "setup") as door:
        chrome = Browser(tmp_path / "profile")
        try:
            chrome.tab("Page.navigate", url=door.address)
            chrome.until("document.getElementById('step-nav-try') !== null")
            assert chrome.js("location.href") == f"{door.origin}/{door.room}/" and chrome.js("document.cookie") == ""
            entries = [e["url"] for e in chrome.tab("Page.getNavigationHistory")["entries"]]
            assert entries[-1] == f"{door.origin}/{door.room}/" and not any(door.code in e for e in entries), "the address of the command is not in the history"
            asked = [e["params"] for e in chrome.events if e["method"] == "Network.requestWillBeSent"]
            assert asked and all(a["request"]["url"].startswith(door.origin) for a in asked) and not any(door.code in v for a in asked for v in a["request"]["headers"].values())
            heads = [e["params"]["headers"] for e in chrome.events if e["method"] == "Network.requestWillBeSentExtraInfo"]
            assert heads and not any(door.code in v for h in heads for k, v in h.items() if not k.startswith(":")), "not in the Referer either"

            chrome.js("document.getElementById('step-nav-tools').click()")
            chrome.until("document.querySelector('[data-action=\"tool-connect\"]') !== null")
            chrome.js("document.querySelector('[data-action=\"tool-connect\"]').click()")
            chrome.until("document.querySelector('[data-action=\"tool-confirm\"]') !== null")
            assert computer.calls() == []
            chrome.js("document.querySelector('[data-action=\"tool-confirm\"]').click()")
            chrome.until("document.querySelector('[data-action=\"tool-disconnect\"]') !== null")
            assert len(computer.calls()) == 1

            chrome.js("document.getElementById('nav-mode-admin').click()")
            chrome.until("document.getElementById('admin-nav-memories') !== null")
            chrome.js("document.getElementById('admin-nav-memories').click()")
            chrome.until(f"document.querySelector('[data-memory-id={json.dumps(note)}]') !== null")
            assert "it ran" in chrome.js(f"document.querySelector('[data-memory-id={json.dumps(note)}]').textContent")
            chrome.js(f"document.querySelector('[data-memory-id={json.dumps(note)}]').click()")
            chrome.until("document.getElementById('memory-detail-text') !== null")
            assert "it ran" in chrome.js("document.getElementById('memory-detail-text').textContent")
            assert chrome.js("document.title") == "memdepot" and chrome.js("document.querySelectorAll('img, h1').length") == 1
            for try_ in ("document.body.innerHTML = '<b>x</b>'", "eval('1')", "document.body.append(Object.assign(document.createElement('script'), {textContent: \"document.title = 'it ran'\"}))",
                         "fetch('https://example.com/').then(() => { document.title = 'it went out' })"):
                chrome.tab("Runtime.evaluate", expression=try_, awaitPromise=True, returnByValue=True)
            assert chrome.js("document.title") == "memdepot" and chrome.js("document.querySelectorAll('b').length") == 0, "the policy holds, also when the page has a mistake"

            stranger = chrome.ask("Target.createBrowserContext")["browserContextId"]                     # another browser with the same address
            other = chrome.ask("Target.attachToTarget", targetId=chrome.ask("Target.createTarget", url="about:blank", browserContextId=stranger)["targetId"], flatten=True)["sessionId"]
            for address in (door.address, f"{door.origin}/{door.room}/"):
                chrome.ask("Page.navigate", other, url=address)
                chrome.ask("Runtime.enable", other)
                assert "nothing here" in chrome.ask("Runtime.evaluate", other, expression="new Promise(r => setTimeout(() => r(document.body.innerText), 300))", awaitPromise=True)["result"]["value"]
            chrome.js("document.getElementById('nav-close-btn').click()")
            chrome.until("document.getElementById('mode-nav').children.length === 0 && document.querySelector('.closed-card') !== null")
            assert door.ending.is_set()
        finally:
            chrome.close()


# ------------------------------------------------------------------ other browsers: does the page open there, and does its program run?
@pytest.fixture
def asked(monkeypatch) -> dict[str, str]:
    """What the page has asked for, and in which browser it was."""
    seen, outcome = {}, web.Request.outcome

    def told(self, name, body):
        seen[name] = self.headers.get("User-Agent", "")
        return outcome(self, name, body)
    monkeypatch.setattr(web.Request, "outcome", told)
    return seen


def end(p: subprocess.Popen) -> None:
    """With all that it has started."""
    with contextlib.suppress(psutil.Error):
        for child in psutil.Process(p.pid).children(recursive=True):
            with contextlib.suppress(psutil.Error):
                child.kill()
    p.kill()
    p.wait()


@pytest.mark.slow
@pytest.mark.skipif(FIREFOX is None, reason="there is no Firefox here")
def test_firefox_opens_it(computer, tmp_path, asked):
    (tmp_path / "profile").mkdir()
    with opened(computer.home, "setup") as door:
        p = subprocess.Popen([FIREFOX, "--headless", "--no-remote", "--wait-for-browser", "--profile", str(tmp_path / "profile"), door.address], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            until(lambda: {"hello", "setup"} <= set(asked), 60)
        finally:
            end(p)
    assert "Firefox/" in asked["setup"]


def commands() -> str:
    """Every program that runs, with its arguments, as anybody can see them on macOS and as this user can see them on Windows."""
    if sys.platform != "win32":
        return subprocess.run(["/bin/ps", "-axww", "-o", "args="], capture_output=True, text=True, errors="replace").stdout
    return "\n".join(" ".join(p.info["cmdline"] or ()) for p in psutil.process_iter(["cmdline"]))


@A_MACHINE_OF_NOBODY
@pytest.mark.slow
@pytest.mark.skipif(sys.platform not in ("darwin", "win32"), reason="there is no desktop")
def test_the_usual_browser_opens_it(computer, asked, monkeypatch):
    """As the command does it. On macOS the address must not be among the arguments of any program, because every user can read those."""
    for name in ("HOME", "PATH", "USERPROFILE", "LOCALAPPDATA"):
        monkeypatch.setenv(name, REAL.get(name, ""))
    seen, late = False, time.monotonic() + 60
    with opened(computer.home, "setup") as door:
        assert door.told is None
        threading.Thread(target=web.show, args=(door.address,), daemon=True).start()
        while "setup" not in asked and time.monotonic() < late:
            seen = seen or door.code in commands()
            time.sleep(0.02)
        used = door.used
    warnings.warn(f"the usual browser: address used: {used}, asked: {asked}, address in the list of programs: {seen}", stacklevel=1)
    if sys.platform == "win32" and not used:
        pytest.skip("no browser came: this machine may have none that opens by itself")
    assert "setup" in asked and (sys.platform == "win32" or not seen)


@A_MACHINE_OF_NOBODY
@pytest.mark.slow
@pytest.mark.skipif(sys.platform != "win32", reason="Windows")
def test_windows_another_user_does_not_see_the_arguments_of_a_program(tmp_path):
    """There the browser gets the address as an argument, and nobody looks up whose a connection is."""
    secret, name, word = secrets.token_hex(16), "mdtest" + secrets.token_hex(3), "Aa1!" + secrets.token_hex(12)
    said = Path(os.environ["PUBLIC"], f"{name}.txt")
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", secret])

    def shell(text: str) -> str:
        done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", text], capture_output=True, text=True, errors="replace", timeout=60,
                              env={**{k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}, "MD_WORD": word})          # that one may be of a newer PowerShell
        return done.stdout + done.stderr
    look = f"$p = Get-CimInstance Win32_Process -Filter 'ProcessId={p.pid}'; Set-Content -Path '{said}' -Value ((whoami) + '|' + $p.Name + '|' + $p.CommandLine + '|end')"
    try:
        assert secret in shell(f"(Get-CimInstance Win32_Process -Filter 'ProcessId={p.pid}').CommandLine"), "this user does see them"
        out = shell("$ErrorActionPreference = 'Stop'; $w = ConvertTo-SecureString $env:MD_WORD -AsPlainText -Force; "
                    f"New-LocalUser -Name {name} -Password $w | Out-Null; Add-LocalGroupMember -SID S-1-5-32-545 -Member {name}; "
                    f"Start-Process powershell -Credential (New-Object PSCredential('{name}', $w)) -WorkingDirectory C:\\ -WindowStyle Hidden "
                    f"-ArgumentList '-NoProfile','-NonInteractive','-EncodedCommand','{encoded(look)}'")
        late = time.monotonic() + 40
        while not (said.exists() and "|end" in said.read_text(errors="replace")) and time.monotonic() < late:
            time.sleep(0.2)
        if not said.exists():
            pytest.skip(f"no program could be started as another user: {out.strip()[-300:]}")
        got = said.read_text(errors="replace")
        warnings.warn(f"another user sees: {got.replace(secret, 'THE SECRET')}", stacklevel=1)
        assert f"{name}|python" in got and secret not in got
    finally:
        end(p)
        shell(f"Remove-LocalUser -Name {name}")
        said.unlink(missing_ok=True)


def encoded(command: str) -> str:
    return base64.b64encode(command.encode("utf-16-le")).decode()


# ------------------------------------------------------------------ the made-up worlds
@pytest.mark.slow
@pytest.mark.parametrize("state", STATES)
def test_a_made_up_world_touches_nothing_real(tmp_path, state):
    """Every state can be opened, looks as it should, and goes away again. The home of whoever runs it stays as it is."""
    real = tmp_path / "a real person"
    for f in (".claude/settings.json", ".claude.json", ".codex/config.toml", "share/memdepot/settings.json"):
        (real / f).parent.mkdir(parents=True, exist_ok=True)
        (real / f).write_text("not yours")
    env = {**os.environ, "HOME": str(real), "USERPROFILE": str(real), "CLAUDE_CONFIG_DIR": str(real / ".claude"), "CODEX_HOME": str(real / ".codex"), "XDG_DATA_HOME": str(real / "share"),
           "LOCALAPPDATA": str(real / "share"), "MEMDEPOT_HOME": str(real / "share/memdepot"), "MEMDEPOT_DATABASE": str(real / "memory.db")}
    p = subprocess.Popen([sys.executable, "-u", str(SCRIPT), state, "--no-browser", "--count", "300"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
    try:
        said = b""
        while b"state: " not in said:
            line = p.stdout.readline()
            assert line, said.decode()
            said += line
        found = re.search(rb"http://127\.0\.0\.1:(\d+)/([0-9a-f]{32})", said)

        class There:
            server_address, code, room = ("127.0.0.1", int(found[1])), found[2].decode(), ""
        who = Visitor(There)
        got = who.ask("GET", f"/{There.code}")
        who.cookie, There.room = re.search(rb"Set-Cookie: ([^;]+);", got)[1].decode(), re.search(rb"url=/([0-9a-f]{32})/", got)[1].decode()
        hello, setup = who.ok("hello"), who.ok("setup")
        folder = Path(re.search(rf"state: {state}, in (.*)", said.decode())[1].strip())
        assert folder.is_dir() and real not in folder.parents
        assert (hello["view"], setup["next"]) == STATES[state] and "memdepot-demo-" in hello["home"]
        if state in ("some", "many", "checked"):
            whole = who.ok("overview")
            assert whole["memories"]["notes"] == {"some": 40, "many": 320, "checked": 40}[state] - 0 and whole["memories"]["trashed"] == 2 and whole["backups"]["not_counted"], whole
            assert any("<script>" in r["text"] for r in who.ok("browse", limit=200)["notes"]) and who.ok("groups")["decisions"] == 8
        if state == "checked":
            assert who.ok("search", question="when does the backup start")["results"][0]["support"] == "answers"
        if state == "taken":
            assert who.ok("tool.plan", tool="claude-code")["reason"] == "taken"
        if state == "loading":
            assert who.ok("job")["job"]["state"] == "running"
            who.ok("job.cancel", id=who.ok("job")["job"]["id"])
        who.ok("bye")
        rest = p.communicate(timeout=90)[0]
        assert p.returncode == 0, rest.decode()
    finally:
        p.kill()
    assert [q.read_text() for q in sorted(real.rglob("*")) if q.is_file()] == ["not yours"] * 4 and not folder.exists()


def test_the_files_of_the_page_come_along():
    """They are not Python: whoever builds the package could forget them."""
    assert web.PAGE == Path(web.__file__).parent / "page" and (web.PAGE / "index.html").is_file()
