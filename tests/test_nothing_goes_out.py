"""memdepot opens no connection to anywhere, with the models and without. Only `setup` does, for the models,
after a yes: test_download.py. And a search does when somebody has turned the check of the results on: test_checker.py. Here it is off,
although there is a key, or even a key with a yes that was said to another home. Looked at in two ways: Python tells what it does
itself, and on Linux the system tells what every library in it does. The second one has found ONNX Runtime at it."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from memdepot import cli, files, models
from memdepot.checker import TYPESAFE
from test_web import Visitor

HERE = Path(__file__).parent
MODELS = os.environ.get("MEMDEPOT_TEST_MODELS")

WATCH = '''
import os, sys
def out(what):
    with open(os.environ["WATCHED"], "a", encoding="utf-8") as f:
        f.write(what + "\\n")
def hook(event, args):
    if event in ("socket.connect", "socket.bind", "socket.sendto", "socket.sendmsg"):
        if getattr(args[0], "family", None) != getattr(__import__("socket"), "AF_UNIX", -1):
            out(f"{event} {args[1:]}")
    elif event in ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr", "urllib.Request"):
        out(f"{event} {args[:2]}")
out("began " + " ".join(sys.orig_argv))
sys.addaudithook(hook)
'''


def put_models(folder: Path) -> None:
    there, here = models.folder(MODELS, models.MEANING), models.folder(folder, models.MEANING)
    here.parent.mkdir(parents=True, exist_ok=True)
    try:
        here.symlink_to(there.resolve(), target_is_directory=True)
    except OSError:                        # Windows, without the right
        shutil.copytree(there, here)


@pytest.mark.slow
@pytest.mark.parametrize("with_models", [False, pytest.param(True, marks=pytest.mark.skipif(not MODELS, reason="MEMDEPOT_TEST_MODELS is not set"))],
                         ids=["words only", "with the models"])
def test_a_day_opens_nothing(computer, tmp_path, monkeypatch, with_models):
    computer.install()
    if with_models:
        put_models(computer.home.models)
        computer.home.keep(check={**TYPESAFE.__dict__, "home": str(tmp_path / "another")})
    files.write_private(computer.home.folder / "check.key", json.dumps({"url": TYPESAFE.url, "key": "a-key-without-a-yes"}))
    (tmp_path / "watch").mkdir()
    (tmp_path / "watch/sitecustomize.py").write_text(WATCH)
    monkeypatch.setenv("WATCHED", str(tmp_path / "watched"))
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "watch"))
    system = tmp_path / "system"
    strace = ["strace", "-f", "--seccomp-bpf", "-qq", "-e", "trace=socket,connect,sendto,sendmsg,bind", "-e", "signal=none", "-o", str(system)] if shutil.which("strace") else []

    subprocess.run([*strace, sys.executable, "-c", "import socket; s = socket.socket(); s.settimeout(1); s.connect_ex(('127.0.0.1', 9))"], timeout=20)
    assert "127.0.0.1" in (tmp_path / "watched").read_text() and (not strace or "AF_INET" in system.read_text()), "the watcher sees nothing"
    (tmp_path / "watched").unlink()

    done = subprocess.run([*strace, sys.executable, str(HERE / "a_day.py"), str(tmp_path / "answer")], capture_output=True, timeout=110)
    assert done.returncode == 0, done.stderr.decode()
    assert json.loads((tmp_path / "answer").read_text()) == {"found": True, "found_by_meaning": with_models}

    seen = (tmp_path / "watched").read_text(encoding="utf-8").splitlines()
    assert [x for x in seen if not x.startswith("began ")] == []
    assert {w for w in cli.COMMANDS if any(f"memdepot {w} " in x + " " for x in seen)} == set(cli.COMMANDS) - {"web"}, "the README says: every command; and the page is below"
    if strace:                             # every process, every thread, every library: only sockets of the file system
        lines = system.read_text().splitlines()
        kinds = {m[1] for x in lines if (m := re.search(r"socket\((\w+)", x))}
        assert "AF_UNIX" in kinds and kinds <= {"AF_UNIX", "AF_NETLINK"} and not [x for x in lines if re.search(r"AF_INET|sin_port|sin6", x)], kinds
    ours = (computer.home.folder, computer.claude, computer.codex)                       # a library that numbers the computer leaves a file somewhere
    assert [p for p in computer.folder.rglob("*") if p.is_file() and not any(o in p.parents for o in ours)] == []


@pytest.mark.slow
@pytest.mark.parametrize("command", [("web",), ("setup", "--web")], ids=["web", "setup"])
def test_the_page_opens_one_port_of_this_computer_and_nothing_else(computer, tmp_path, monkeypatch, command):
    """It listens, at 127.0.0.1, and nobody in it asks anybody: no connection, no name that is looked up, whatever the page is used for."""
    computer.install()
    (tmp_path / "watch").mkdir()
    (tmp_path / "watch/sitecustomize.py").write_text(WATCH)
    system = tmp_path / "system"
    strace = ["strace", "-f", "--seccomp-bpf", "-qq", "-e", "trace=socket,connect,sendto,sendmsg,bind,listen", "-e", "signal=none", "-o", str(system)] if shutil.which("strace") else []
    env = {**os.environ, "WATCHED": str(tmp_path / "watched"), "PYTHONPATH": str(tmp_path / "watch")}
    p = subprocess.Popen([*strace, sys.executable, "-P", "-u", "-m", "memdepot", *command, "--no-browser"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
    try:
        while not (found := re.search(rb"http://127\.0\.0\.1:(\d+)/([0-9a-f]{32})", line := p.stdout.readline())):
            assert line, "it has ended"

        class There:
            server_address, code, room = ("127.0.0.1", int(found[1])), found[2].decode(), ""
        who = Visitor(There)
        got = who.ask("GET", f"/{There.code}")
        who.cookie, There.room = re.search(rb"Set-Cookie: ([^;]+);", got)[1].decode(), re.search(rb"url=/([0-9a-f]{32})/", got)[1].decode()

        def do(plan: str, act: str, **args) -> dict:
            return who.ok(act, **args, approval=who.ok(plan, **args)["approval"])
        assert who.ask("GET", f"/{There.room}/").startswith(b"HTTP/1.1 200")
        who.begin()
        for name in ("hello", "setup", "tools", "database.plan", "model.plan", "backups", "overview", "groups", "browse", "trash"):
            who.ok(name)
        who.ok("checker.plan", on=True)                 # what somebody would agree to: only shown
        do("tool.plan", "tool.do", tool="codex")
        note = who.ok("save", text="The lamp is green.", source_ref="chat", request_id="1")["id"]
        assert who.ok("search", question="lamp")["results"] and who.ok("memory", id=note)
        job = who.ok("check")["job"]
        while job["state"] == "running":
            job = who.ok("job", after=job["revision"], wait=True)["job"]
        assert job["result"]["ok"], job
        do("forget.plan", "forget", id=note)
        who.ok("purge", id=note, for_good=True, approval=who.ok("purge.plan", id=note)["approval"])
        who.ok("bye")
        computer.memdepot("stop")          # whoever watches waits for the last process
        assert p.wait(60) == 0
    finally:
        p.kill()
    seen = [x for x in (tmp_path / "watched").read_text(encoding="utf-8").splitlines() if not x.startswith("began ")]
    own = f"socket.connect (('127.0.0.1', {found[1].decode()}),)"            # it tries out whether the system says whose a connection is
    assert seen == ["socket.bind (('127.0.0.1', 0),)", *[own] * (sys.platform == "linux")], seen
    if strace:
        lines = [x for x in system.read_text().splitlines() if re.search(r"AF_INET|sin_port|sin6", x)]
        assert lines and all("127.0.0.1" in x or re.search(r"socket\(AF_INET, SOCK_STREAM", x) for x in lines), lines
