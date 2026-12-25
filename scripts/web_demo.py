"""The page in the browser with made-up memories, in any state one wants to see. For whoever works on the page:

    uv run python scripts/web_demo.py some              open it in the browser
    uv run python scripts/web_demo.py half --no-browser --idle 3600 --page FOLDER

    fresh         nothing has been done yet; both AI tools are there
    no-tools      the same, and no AI tool is installed
    taken         the same, and one tool has something else under our name
    half          the database and one tool are done, and a part of the model has come
    loading       the model is on its way now, slowly
    failed-tool   connecting a tool has just failed; it works the next time
    failed-check  all is done, and trying it out has found that the model is damaged
    trouble       every tool refuses and every download breaks
    empty         all is done, and there is no memory yet
    some          all is done; some forty memories: decisions with versions, trash, backups, one of them damaged, and texts that would like to be HTML
    many          the same with thousands (--count)
    checked       as `some`, and a made-up model outside reads the results. Its key is: made-up-key

Everything is real but the world around it: the home, the settings of the tools, the tools themselves, the model, the place it
comes from and the model outside are made up and lie in a new folder that goes away at the end. Nothing of whoever runs this is
read or written, and nothing leaves the computer."""
from __future__ import annotations

import argparse
import datetime as dt
import functools
import hashlib
import json
import os
import random
import shutil
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tests"))
SETUP, READY = ("fresh", "no-tools", "taken", "half", "loading", "failed-tool", "failed-check", "trouble"), ("empty", "some", "many", "checked")
KEY = "made-up-key"
BLOCK = bytes(range(256)) * 256            # 64 kB
SIZES = {"onnx/model.onnx": 24 << 20, "tokenizer.json": 1 << 20}


@functools.cache
def _sum(size: int) -> str:
    out = hashlib.sha256()
    for _ in range(size // len(BLOCK)):
        out.update(BLOCK)
    return out.hexdigest()


# ------------------------------------------------------------------ a made-up world
class Hub(BaseHTTPRequestHandler):
    """Gives out the made-up model."""
    slow, broken = 0.02, False

    def do_GET(self) -> None:
        size = next((s for n, s in SIZES.items() if self.path.endswith(n)), 0)
        begin = int(self.headers.get("Range", "bytes=0-")[6:-1])
        if not size or self.broken:
            return self.send_error(404 if not size else 503)
        self.send_response(206 if begin else 200)
        self.send_header("Content-Length", str(size - begin))
        self.end_headers()
        try:
            while begin < size:
                piece = BLOCK[begin % len(BLOCK):][:size - begin]
                self.wfile.write(piece)
                begin += len(piece)
                time.sleep(self.slow)
        except OSError:
            pass
        return None

    def log_message(self, *_) -> None:
        pass


def pretend() -> None:
    """In this program, and in every memdepot that it starts (sitecustomize.py): small made-up models, from here."""
    from helpers import FakeModel
    from memdepot import checker, download, models, server
    from memdepot.models import Spec
    files = {n: (s, _sum(s)) for n, s in SIZES.items()}
    models.MEANING, models.RERANK = Spec("made-up/meaning", "1", "MIT", files, dims=64), Spec("made-up/order", "1", "MIT", files)
    download.HOST = os.environ["PRETEND_HUB"]
    checker.TYPESAFE = checker.Service("TypeSafe (made up)", os.environ["PRETEND_CHECKER"], "made-up-model")
    server.find_models = lambda root, **_: FakeModel() if models.installed(root, models.MEANING) else None


def world(folder: Path, tools: bool = True):
    """Sets the environment of this program. From here on nothing here can find the real home. Returns the service that checks."""
    from fake_service import FakeService, Server
    hub = Server(("127.0.0.1", 0), Hub)
    threading.Thread(target=hub.serve_forever, daemon=True).start()
    service = FakeService()
    service.says = lambda text: 0.9 if "backup" in text.lower() or "백업" in text else 0.1
    usual = service.answer
    service.answer = lambda body, n: (401, {"error": "no"}, {}) if KEY not in service.sent[n - 1]["headers"].get("Authorization", "") else usual and usual(body, n)
    person, programs = folder / "a person", folder / "programs"
    for f in (programs, person / ".claude", person / ".codex", folder / "python"):
        f.mkdir(parents=True)
    (folder / "python/sitecustomize.py").write_text(f"import sys\nif 'memdepot' in sys.orig_argv:\n    sys.path.insert(0, {str(HERE)!r})\n    import web_demo\n    web_demo.pretend()\n    sys.path.remove({str(HERE)!r})\n")
    for name in list(os.environ):
        if name.startswith("MEMDEPOT_") or name in ("PYTHONPATH", "XDG_CONFIG_HOME"):
            del os.environ[name]
    os.environ |= {"HOME": str(person), "USERPROFILE": str(person), "CLAUDE_CONFIG_DIR": str(person / ".claude"), "CODEX_HOME": str(person / ".codex"), "XDG_DATA_HOME": str(person / "share"),
                   "LOCALAPPDATA": str(person / "share"), "MEMDEPOT_HOME": str(person / "share/memdepot"), "FAKE_TOOLS": str(programs), "PYTHONPATH": str(folder / "python"),
                   "PRETEND_HUB": f"http://127.0.0.1:{hub.server_port}", "PRETEND_CHECKER": service.url,
                   "PATH": os.pathsep.join([str(programs), *(["/usr/bin", "/bin", "/usr/local/bin"] if sys.platform != "win32" else [os.environ["SYSTEMROOT"] + "\\System32"])])}
    from fake_tool import __file__ as script
    for name in ("claude", "codex") if tools else ():
        if sys.platform == "win32":
            (programs / f"{name}.cmd").write_text(f'@"{sys.executable}" "{script}" {name} %*\n')
        else:
            (programs / name).write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" {name} "$@"\n')
            (programs / name).chmod(0o755)
    pretend()
    return service


# ------------------------------------------------------------------ made-up memories
PROJECTS = ("", "garden", "website", "집안일", "photo-library")
DECISIONS = {("garden", "watering.time"): ("Water the tomatoes in the evening.", "Water the tomatoes at noon.", "Water the tomatoes before 8 in the morning; at noon the leaves burn."),
             ("website", "deploy.day"): ("Deploy on Fridays.", "Deploy on Tuesdays, never on a Friday."), ("photo-library", "backup.time"): ("The backup of the photos starts at 04:15.",),
             ("집안일", "분리수거"): ("분리수거는 수요일 밤에 내놓는다.", "분리수거는 목요일 아침 7시 전에 내놓는다.")}
NOTES = ("The lamp in the hall needs a bulb with a small socket.", "정원 창고 열쇠는 부엌 서랍 왼쪽 칸에 있다.", "## Website\n\n- The pictures are resized to 1600 pixels.\n- The font is the one of the system.\n- `make site` builds everything.",
         "사진 백업은 새벽 4시 15분에 시작하고, 끝나면 불빛이 초록색으로 바뀐다.", "I prefer short answers with the command first.", "커밋 메시지는 한국어로 쓰고, 제목은 50자를 넘기지 않는다.")
BAD = ("<script>document.title = 'it ran'</script> This memory would like to be a program.", "<img src=x onerror=\"document.title='it ran'\"> and </pre></body><h1>big</h1>", "A line that turns \u202e around, and [a link](javascript:document.title='it ran').",
       "x" * 400 + " a word without an end", "Long: " + "This sentence stands here many times. " * 300)


def memories(home, count: int) -> None:
    """Put in without the server, with days in the past."""
    from helpers import FakeModel
    from memdepot import models
    from memdepot.service import Memory
    from memdepot.store import Access, open_store
    dice, now = random.Random(7), dt.datetime.now(dt.UTC)
    store = open_store(home.database)
    try:
        person = store.maintenance.person()
        memory = Memory(store, FakeModel() if models.installed(home.models, models.MEANING) else None)

        def save(text: str, days: float, **more) -> str:
            at, tool = (now - dt.timedelta(days=days)).isoformat(), dice.choice(("claude-code", "codex", "cli", "web"))
            return memory.save(Access(person, tool, frozenset({f"me:{person}"}), f"me:{person}"), text=text, source_ref=dice.choice(("chat 12", "notes.md", "commit 1a2b3c4")), created_at=at, **more)["id"]
        for (project, key), versions in DECISIONS.items():
            for n, text in enumerate(versions):
                at = (now - dt.timedelta(days=90 - 25 * n)).isoformat()
                save(text, 90 - 25 * n, project=project, decision_key=key, valid_from=at)
        for n, text in enumerate((*NOTES, *BAD, f"The {'pass' + 'word'}: {'hunter' + '2hunter2'} was in this line.")):
            save(text, 60 - n, project=PROJECTS[n % len(PROJECTS)])
        for n in range(count):
            thing, place = dice.choice(("lamp", "ladder", "hose", "사다리", "화분", "camera")), dice.choice(("hall", "shed", "창고", "attic", "거실"))
            save(f"No. {n}: the {thing} is in the {place}, on shelf {dice.randint(1, 9)}.", dice.uniform(0, 700), project=dice.choice(PROJECTS))
        me = Access(person, "web", frozenset({f"me:{person}"}), f"me:{person}")
        for text in ("This one is in the trash.", "이것도 휴지통에 있다."):
            gone = save(text, 5)
            memory.forget(me, gone, memory.forget_plan(me, gone)["approval"])
    finally:
        store.close()


def backups(home) -> None:
    from memdepot import backup
    for days in (1, 2, 3):
        backup.copy_database(home.database, backup.folder(home) / f"{dt.date.today() - dt.timedelta(days=days)}.db", whole=True)
    with open(backup.folder(home) / f"{dt.date.today() - dt.timedelta(days=3)}.db", "r+b") as f:
        f.seek(5000)
        f.write(b"somebody was here")


# ------------------------------------------------------------------ the states
def finish(desk, job: dict) -> dict:
    while job["state"] not in ("done", "failed", "cancelled"):
        job = desk.answer("job", {"after": job["revision"], "wait": True})["job"]
    return job


def do(desk, plan: str, act: str, **args) -> dict:
    """As the page does it: the plan, and the yes to it."""
    return desk.answer(act, {**args, "approval": desk.answer(plan, args)["approval"]})


def make(state: str, folder: Path, count: int) -> None:
    from memdepot import models, steps
    from memdepot.desk import Desk
    from memdepot.errors import MemdepotError
    from memdepot.home import Home
    home, desk, programs = Home(), Desk(Home().folder, "setup", 900), folder / "programs"
    assert folder in home.folder.parents, "this is not the made-up home"
    if state in ("fresh", "no-tools"):
        return
    if state == "taken":
        (folder / "a person/.claude/.claude.json").write_text(json.dumps({"mcpServers": {"memdepot": {"command": "/opt/other/memory", "args": ["serve"], "env": {"A_NAME": "value"}}}}))
        return
    path = desk.answer("database.plan", {})
    desk.answer("database.use", {"path": path["path"], "approval": path["approval"]})
    if state in ("trouble", "failed-tool"):
        (programs / "how.json").write_text(json.dumps({"fail": "add"}))
        Hub.broken = state == "trouble"
    if state == "trouble":
        return
    try:
        do(desk, "tool.plan", "tool.do", tool="claude-code")
    except MemdepotError:
        assert state == "failed-tool"
        (programs / "how.json").unlink()
        return
    if state in ("half", "loading"):
        desk.answer("setup.mark", {"step": "tools", "as": "done"})
        job = do(desk, "model.plan", "model.get")["job"]
        while not (job["progress"] or {}).get("done", 0) > 8 << 20:
            job = desk.answer("job", {"after": job["revision"], "wait": True})["job"]
        desk.answer("job.cancel", {"id": job["id"]})
        finish(desk, job)
        return
    do(desk, "tool.plan", "tool.do", tool="codex")
    do(desk, "note.plan", "note.do", tool="codex", decisions=False)
    desk.answer("setup.mark", {"step": "tools", "as": "done"})
    Hub.slow = 0
    assert finish(desk, do(desk, "model.plan", "model.get")["job"])["state"] == "done"
    if state == "checked":
        desk.answer("checker.set", {"on": True, "key": KEY, "approval": desk.answer("checker.plan", {"on": True})["approval"]})
    else:
        desk.answer("setup.mark", {"step": "checker", "as": "skipped"})
    desk.answer("setup.mark", {"step": "backups", "as": "done"})
    if state == "failed-check":
        (models.folder(home.models, models.MEANING) / "tokenizer.json").write_bytes(b"x" * SIZES["tokenizer.json"])
    found = finish(desk, desk.answer("check", {})["job"])
    assert steps.look(home)["finished"] == (state != "failed-check"), found
    Hub.slow = 0.02
    if state in ("some", "many", "checked"):
        desk._ask(home, "stop")
        with home.lock(wait=30) as free:
            assert free
            memories(home, count if state == "many" else 20)
            backups(home)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("state", choices=SETUP + READY)
    ap.add_argument("--view", choices=["setup", "admin"], help="what the page shows first (default: what fits the state)")
    ap.add_argument("--count", type=int, default=3000, help="memories, for `many`")
    ap.add_argument("--no-browser", action="store_true", help="only print the address")
    ap.add_argument("--idle", type=float, default=15 * 60, help="seconds without use after which it ends")
    ap.add_argument("--page", type=Path, help="another folder with the files of the page, instead of src/memdepot/page. They are read again with every request")
    a = ap.parse_args()
    folder = Path(tempfile.mkdtemp(prefix="memdepot-demo-")).resolve()
    try:
        world(folder, tools=a.state != "no-tools")
        from memdepot import cli, web
        from memdepot.home import Home
        make(a.state, folder, a.count)
        if a.page:
            web.PAGE = a.page.resolve()

        def ready(door) -> None:
            print(f"  state: {a.state}, in {folder}", flush=True)
            if a.state == "loading":
                Hub.slow = 0.2
                do(door.desk, "model.plan", "model.get")
        web.run(Home(), a.view or ("setup" if a.state in SETUP else "admin"), not a.no_browser, lambda text: cli.say(text, 2), a.idle, ready)
    except KeyboardInterrupt:
        pass
    finally:
        if "MEMDEPOT_HOME" in os.environ and str(folder) in os.environ["MEMDEPOT_HOME"]:
            from memdepot.cli import ask
            from memdepot.home import Home
            ask(Home(), "stop")
            with Home().lock(wait=30):
                pass
        for _ in range(100):               # Windows keeps a file that a program which is just ending still has open
            shutil.rmtree(folder, ignore_errors=True)
            if not folder.exists():
                break
            time.sleep(0.1)


if __name__ == "__main__":
    main()
