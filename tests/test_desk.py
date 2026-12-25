"""What the page can do: the setup step by step, and looking after the memories. Every request goes to a new Desk, as if the command had
been stopped and typed again in between; whatever is remembered has to be on the disk."""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from fake_service import FakeService
from helpers import Person, access, refused, until
from memdepot import acl, backup, check, checker, download, files, models, steps, tools
from memdepot.cli import ask
from memdepot.client import Client
from memdepot.desk import Desk, Job, trouble
from memdepot.errors import MemdepotError
from memdepot.home import Home
from test_download import ALL, BODY, hub  # noqa: F401 - a fixture

HALF = sum(map(len, BODY.values()))


class Page:
    def __init__(self, home: Home):
        self.folder = home.folder

    def __call__(self, name: str, desk: Desk | None = None, /, **args) -> dict:
        return json.loads(json.dumps((desk or Desk(self.folder, "setup", 900)).answer(name, args)))          # only what JSON can hold

    def do(self, plan: str, act: str, desk: Desk | None = None, /, **args) -> dict:
        return self(act, desk, **args, approval=self(plan, desk, **args)["approval"])

    def job(self, name: str, /, **args) -> dict:
        """Until it is over."""
        desk = Desk(self.folder, "setup", 900)
        plans = {"model.get": "model.plan", "restore": "restore.plan"}
        out = self.do(plans[name], name, desk, **args) if name in plans else self(name, desk, **args)
        return self.over(desk, out["job"])

    def over(self, desk: Desk, job: dict) -> dict:
        while job["state"] in ("running", "cancelling"):
            job = self("job", desk, after=job["revision"], wait=True)["job"]
        desk.end(60)
        return job

    def begin(self) -> Page:
        """The first step: until then there is nowhere to save."""
        self.do("database.plan", "database.use", path=str(self.folder / "memory.db"))
        return self

    def a_backup(self) -> None:
        """The server makes the one of the day when it starts."""
        ask(Home(self.folder), "stop")
        self("overview")
        until(lambda: self("backups")["days"])

    def states(self) -> dict[str, str]:
        return {s["step"]: s["state"] for s in self("setup")["steps"]}


@pytest.fixture
def page(computer):
    return Page(computer.home)


def files_of(computer) -> dict[str, bytes]:
    """All that could tell that something was changed: the settings of the tools, and ours."""
    ours = computer.home.folder
    return {str(p): p.read_bytes() for f in (computer.claude, computer.codex, ours) for p in f.rglob("*") if p.is_file() and not any(x in p.name for x in ("server.", ".sock", "-wal", "-shm", ".lock", ".unfinished", "removed"))}


# ------------------------------------------------------------------ the setup
def test_the_whole_setup_with_a_stop_after_every_step(computer, page, hub):  # noqa: F811
    computer.install()
    empty = files_of(computer)
    assert page("hello")["finished"] is False and page("setup")["next"] == "database" and set(page.states().values()) == {"open"}
    plan = page("database.plan")
    assert (plan["state"], plan["leaves"], plan["warning"]) == ("new", None, None) and {s["id"]: s["available"] for s in plan["storages"]} == {"personal": True, "team": False}
    seen = [page("tools"), page("tool.plan", tool="codex"), page("note.plan", tool="codex"), page("model.plan"), page("checker.plan", on=True), page("backups")]
    assert files_of(computer) == empty and not Path(computer.home.database).exists() and hub.asked == [] and computer.calls() == []            # all of it was only looking
    assert "mcp --as codex" in seen[1]["command"] and seen[1]["file"].endswith("config.toml") and seen[1]["undo"] == "memdepot disconnect codex"
    assert seen[3]["bytes"] == HALF and seen[3]["models"] == [{"name": "one/meaning", "license": "MIT"}] and seen[5]["keep"] == 7

    done = page("database.use", path=plan["path"], approval=plan["approval"])
    assert done["notes"] == 0 and Path(computer.home.database).exists() and page("setup")["next"] == "tools"
    first = page.do("tool.plan", "tool.do", tool="claude-code")
    assert {t["id"]: t["state"] for t in first["tools"]} == {"claude-code": "ours", "codex": "none"} and page("setup")["next"] == "tools", "somebody is still at it"
    page.do("tool.plan", "tool.do", tool="codex")
    note = page("note.plan", tool="codex", decisions=True)
    assert note["sends"] == {"newest": 10, "characters": 300} and note["to_trust"]
    page.do("note.plan", "note.do", tool="codex")
    assert {t["id"]: (t["note"], t["decisions"]) for t in page("tools")["tools"]} == {"claude-code": ("off", False), "codex": ("on", False)}
    page("setup.mark", step="tools", **{"as": "done"})
    assert page("setup")["next"] == "model" and hub.asked == []
    got = page.job("model.get")
    assert (got["state"], got["result"], got["progress"]) == ("done", {"models": ["one/meaning"]}, {"done": HALF, "all": HALF}) and page("setup")["next"] == "checker"
    page("setup.mark", step="checker", **{"as": "skipped"})
    page("setup.mark", step="backups", **{"as": "done"})
    (models.folder(computer.home.models, models.MEANING) / "tokenizer.json").write_bytes(b"spoiled")
    tried = page.job("check")                          # of the made-up model, whose files the real server does not know: words only
    assert tried["state"] == "done" and tried["result"] == {"ok": False, "back_to": "model", "wrong": ["model"]} and [e["said"]["reason"] for e in tried["events"] if e["what"] == "models"] == ["model_files_wrong"]
    assert page("setup")["next"] == "try" and page.states()["try"] == "failed"
    assert page("setup")["steps"][5]["events"] == tried["events"] == page("overview")["last_check"]["events"], "also after a stop one can see what it was"
    shutil.rmtree(computer.home.models)                # and without one it works
    page("setup.mark", step="model", **{"as": "skipped"})
    assert page.states()["try"] == "open"
    tried = page.job("check")
    assert tried["result"] == {"ok": True, "back_to": None, "wrong": []} and {(e["what"], e["tool"]) for e in tried["events"]} >= {("saves", "claude-code"), ("finds", "codex"), ("finds", "claude-code"), ("backup", None)}
    assert page("setup")["finished"] and page("hello")["finished"] and page("overview")["last_check"]["ok"] and page("overview")["memories"]["notes"] == 0
    page.do("tool.plan", "tool.do", tool="codex", on=False)
    assert page.states()["try"] == "open" and not page("setup")["finished"], "something else than what was tried out"


def test_nothing_happens_without_a_yes_to_exactly_this(computer, page, hub):  # noqa: F811
    computer.install()
    page.do("database.plan", "database.use", path=str(computer.home.folder / "memory.db"))
    note = page("save", text="The lamp.", source_ref="chat", request_id="1")["id"]
    page("save", text="The lamp again.", source_ref="chat", request_id="2")
    gone = page("save", text="The ladder.", source_ref="chat", request_id="3")["id"]
    page.do("forget.plan", "forget", id=gone)
    page.a_backup()
    name = page("backups")["backups"][0]["name"]
    before, memories = files_of(computer), page("browse")
    acts = {"database.use": {"path": str(computer.folder / "elsewhere.db")}, "tool.do": {"tool": "codex"}, "note.do": {"tool": "claude-code"}, "model.get": {}, "checker.set": {"on": True, "key": "k"},
            "forget": {"id": note}, "purge": {"id": gone, "for_good": True}, "restore": {"name": name}}
    for act, args in acts.items():
        assert refused("changed", page, act, **args, approval="0" * 32).message.reason == "plan_changed", act
        assert refused("bad_request", page, act, **args).message.reason == "argument_wrong", act
    assert refused("bad_request", page, "purge", id=gone, approval=page("purge.plan", id=gone)["approval"]).message.reason == "not_confirmed"
    assert files_of(computer) == before and page("browse") == memories and hub.asked == [] and computer.calls() == [] and [n["id"] for n in page("trash")["notes"]] == [gone]


def test_what_was_done_twice_is_done_once(computer, page):
    computer.install()
    for _ in range(2):
        page.do("database.plan", "database.use", path=str(computer.home.folder / "memory.db"))
        page.do("tool.plan", "tool.do", tool="codex")
        page.do("note.plan", "note.do", tool="codex")
        page("setup.mark", step="tools", **{"as": "done"})
    assert len(computer.calls()) == 1 and page("setup")["next"] == "model"


def test_a_step_cannot_be_said_to_be_done(computer, page):
    for step in ("database", "model", "checker", "try", "tools"):
        assert refused("bad_request", page, "setup.mark", step=step, **{"as": "done"}).message.reason == "not_done_yet"
    for step in ("database", "backups", "try"):
        assert refused("bad_request", page, "setup.mark", step=step, **{"as": "skipped"}).message.reason == "cannot_skip"
    assert refused("bad_request", page, "setup.mark", step="else", **{"as": "done"}) and refused("bad_request", page, "setup.mark", step="tools", **{"as": "running"})


def test_what_is_written_down_is_not_believed(computer, page):
    computer.install()
    page.do("database.plan", "database.use", path=str(computer.home.folder / "memory.db"))
    page.do("tool.plan", "tool.do", tool="codex")
    page("setup.mark", step="tools", **{"as": "done"})
    computer.memdepot("disconnect", "--yes")
    assert page.states()["tools"] == "open" and page("setup")["next"] == "tools"
    computer.memdepot("stop")
    until(lambda: not files.patiently(lambda: Path(computer.home.database).unlink(missing_ok=True)) and not Path(computer.home.database).exists())
    assert page("setup")["next"] == "database"
    file = computer.home.folder / "setup.json"
    for text in ("{", "[]", '{"home": 5}', json.dumps({"home": str(computer.home.folder), "steps": {"model": 5, "x": {}}}), json.dumps({"home": "/another", "steps": {"model": {"state": "skipped"}}})):
        file.write_text(text)
        assert page.states()["model"] == "open", text


def test_a_tool_that_fails_is_still_said_after_a_stop(computer, page):
    computer.install()
    page.do("database.plan", "database.use", path=str(computer.home.folder / "memory.db"))
    computer.how(fail="add")
    assert refused("tool_failed", page.do, "tool.plan", "tool.do", tool="codex").message.reason == "tool_refused"
    step = next(s for s in page("setup")["steps"] if s["step"] == "tools")
    assert (step["state"], step["error"]["reason"]) == ("failed", "tool_refused") and "no add today" in step["error"]["values"]["said"]
    computer.how()
    page.do("tool.plan", "tool.do", tool="codex")
    assert page.states()["tools"] == "open"
    page("setup.mark", step="tools", **{"as": "done"})
    assert page.states()["tools"] == "done"


def test_what_is_not_ours_is_only_replaced_after_its_own_yes(computer, page):
    computer.install()
    other = {"mcpServers": {"memdepot": {"command": "/opt/other", "args": ["--token", "a-secret-of-theirs"]}}}
    (computer.claude / ".claude.json").write_text(json.dumps(other))
    plan = page("tool.plan", tool="claude-code")
    assert (plan["action"], plan["reason"]) == ("nothing", "taken") and "/opt/other" in plan["registered"] and "a-secret" not in json.dumps([plan, page("tools")])
    assert refused("unavailable", page, "tool.do", tool="claude-code", approval=plan["approval"]).message.reason == "name_taken"
    assert json.loads((computer.claude / ".claude.json").read_text()) == other
    page.do("tool.plan", "tool.do", tool="claude-code", replace=True)
    assert tools.find(computer.home)[0].state == "ours"


def test_the_team_version_and_dangerous_places(computer, page, tmp_path):
    assert refused("bad_request", page, "database.plan", path="postgresql://somewhere/x").message.reason == "postgres_not_here"
    (tmp_path / "Dropbox").mkdir()
    plan = page("database.plan", path=str(tmp_path / "Dropbox"))
    assert plan["warning"]["reason"] == "synced_folder" and plan["warning"]["values"] == {"folder": "Dropbox"} and plan["path"].endswith("memory.db") and list((tmp_path / "Dropbox").iterdir()) == []
    page("database.use", path=plan["path"], approval=plan["approval"])
    page("save", text="Here.", source_ref="chat", request_id="1")
    back = page("database.plan", path=str(computer.home.folder / "memory.db"))
    assert back["leaves"] == plan["path"] and back["changes"]


def settings_of(computer) -> bytes | None:
    path = computer.home.folder / "settings.json"
    return path.read_bytes() if path.exists() else None


def test_a_database_that_cannot_be_opened_changes_nothing(computer, page, monkeypatch):
    """It looks like one, and its server refuses it. The tools go on with the one they have, and it is said why."""
    page.begin()
    page("save", text="The lamp.", source_ref="chat", request_id="1")
    ask(computer.home, "stop")
    other = computer.folder / "other"
    other.mkdir(mode=0o700)
    backup.copy_database(computer.home.database, other / "memory.db")
    (other / "a second name.db").hardlink_to(other / "memory.db")
    plan, before, began = page("database.plan", path=str(other)), settings_of(computer), time.monotonic()
    assert plan["state"] == "there"
    e = refused("unavailable", page, "database.use", path=plan["path"], approval=plan["approval"])
    assert e.message.reason == "hard_link" and e.message.values["path"] == plan["path"] and time.monotonic() - began < 20
    assert settings_of(computer) == before and page("setup")["steps"][0]["error"]["reason"] == "hard_link"
    assert "hard link" in computer.memdepot("setup", "--database", str(other), "--yes", "--model", "none", code=1) and settings_of(computer) == before, "the command does the same"
    tool = Client(Home(), "codex")
    assert tool.search("lamp")["results"] and tool.save("The ladder.", "chat")["created"]
    tool.close()
    (other / "a second name.db").unlink()
    assert page.do("database.plan", "database.use", path=str(other))["notes"] == 1 and Home().database == plan["path"]


@pytest.mark.parametrize("where", ["status", "stop", "keep"])
def test_a_stop_while_the_database_is_changed(computer, page, monkeypatch, where):
    """Wherever it comes: the settings name the old one until the new one has answered, and then the new one."""
    page.begin()
    page("save", text="The lamp.", source_ref="chat", request_id="1")
    before, asked, there = settings_of(computer), check.ask, []

    def stopped(home, op, *a, **more):
        there.append((op, settings_of(computer)))
        if op == where:
            raise KeyboardInterrupt
        return asked(home, op, *a, **more)
    with monkeypatch.context() as m:
        m.setattr(check, "ask", stopped)
        if where == "keep":
            m.setattr(Home, "keep", lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            page.do("database.plan", "database.use", path=str(computer.folder / "new.db"))
    assert there[0] == ("status", before) and settings_of(computer) == before and page("search", question="lamp")["results"]
    ask(Home(computer.home.folder, database=str(computer.folder / "new.db")), "stop")


def test_nobody_gets_a_database_without_having_said_so(computer, page):
    """Looking at the memories is not a yes to where they lie."""
    for name, args in {"overview": {}, "groups": {}, "browse": {}, "search": {"question": "x"}, "trash": {}, "save": {"text": "x", "source_ref": "x", "request_id": "1"}, "check": {}}.items():
        e = refused("bad_request", page, name, **args)
        assert (e.message.reason, e.message.values) == ("not_done_yet", {"step": "database"}), name
    assert not Path(computer.home.database).exists() and page("setup")["next"] == "database"


def test_what_cannot_be_a_path(page):
    for path in ("a\x00b", "a\ud800b", "~nobody-has-this-name/x"):
        e = refused("bad_request", page, "database.plan", path=path)
        assert (e.message.reason, e.message.values) == ("argument_wrong", {"argument": "path"}), ascii(path)


# ------------------------------------------------------------------ getting the model
def test_a_download_is_stopped_and_goes_on(computer, page, hub, monkeypatch):  # noqa: F811
    monkeypatch.setattr(download, "BLOCK", 1 << 16)
    desk, seen = Desk(page.folder, "setup", 900), []
    told = Job.bytes

    def slowly(self, done, all_):
        seen.append(done)
        if len(seen) == 5:
            assert page("setup", desk)["steps"][2]["state"] == "running" and page("job.cancel", desk, id=self.id)["job"]["state"] == "cancelling"
        told(self, done, all_)
    monkeypatch.setattr(Job, "bytes", slowly)
    job = page.over(desk, page.do("model.plan", "model.get", desk)["job"])
    assert (job["state"], job["error"]) == ("cancelled", None) and page.states()["model"] == "open"
    left = page("model.plan")
    assert 0 < left["bytes"] < HALF and left["all_bytes"] == HALF
    monkeypatch.setattr(Job, "bytes", told)
    hub.asked.clear()
    assert page.job("model.get")["state"] == "done"
    assert any("Range" in h for _, h in hub.asked) and models.installed(computer.home.models, models.MEANING, again=True)


def test_a_line_that_breaks_and_the_program_ends(computer, page, hub):  # noqa: F811
    hub.code = 503
    job = page.job("model.get")
    assert (job["state"], job["error"]["code"], job["error"]["reason"]) == ("failed", "download_failed", "line_breaks")
    step = page("setup")["steps"][2]
    assert (step["state"], step["error"]["reason"]) == ("failed", "line_breaks")
    hub.code = 0
    assert page.job("model.get", second=True)["result"] == {"models": ["one/meaning", "two/order"]} and page.states()["model"] == "done" and page("model.plan")["second"] and ALL == 2 * HALF


def test_the_yes_is_for_one_model_or_for_two(computer, page, hub, monkeypatch):  # noqa: F811
    """Also when both are there and nothing is left to get."""
    page.job("model.get", second=True)
    page.job("model.get", second=False)
    one, two = page("model.plan", second=False), page("model.plan", second=True)
    assert one["files"] == two["files"] == [] and one["approval"] != two["approval"]
    before = settings_of(computer)
    refused("changed", page, "model.get", second=True, approval=one["approval"])

    def fails(home):
        raise MemdepotError("unavailable", "no", "server_no_answer")
    monkeypatch.setattr(download, "_stop", fails)
    assert page.job("model.get", second=True)["state"] == "failed" and settings_of(computer) == before and "rerank" not in Home().settings()


def test_one_thing_at_a_time(computer, page):
    page.begin()
    desk = Desk(page.folder, "setup", 900)
    desk.job = Job("restore", None, False)
    e = refused("busy", page, "check", desk)
    assert (e.message.reason, e.message.values) == ("job_running", {"kind": "restore"})
    assert refused("bad_request", page, "job.cancel", desk, id=desk.job.id).message.reason == "cannot_cancel" and refused("busy", page, "bye", desk)
    assert refused("not_found", page, "job.cancel", desk, id="another")
    began = time.monotonic()
    assert page("job", desk, after=0)["job"]["state"] == "running" and time.monotonic() - began < 2


# ------------------------------------------------------------------ the model outside
def test_the_key_is_nowhere(computer, page):
    """It goes in, and never comes out: no answer, no file but its own, also when something goes wrong with it."""
    page.begin()
    service, key = FakeService(), "a-Key-that-nobody-may-see-99"
    try:
        plan = page("checker.plan", on=True)
        assert plan["now"] is None and plan["cost"]["dollars"] and plan["keys_at"].startswith("https://") and plan["service"]["host"] == "api.typesafe.ai" and plan["sends"]["pieces"] == 60
        assert page("checker.plan", on=True, url=service.url)["cost"] is None, "nobody knows what that one costs"
        said = [refused("bad_request", page, "checker.set", on=True, url=service.url, key=key + " x", approval=page("checker.plan", on=True, url=service.url)["approval"])]
        assert said[0].message.reason == "not_a_key" and page.states()["checker"] == "open" and refused("bad_request", page.do, "checker.plan", "checker.set", on=True, url=service.url).message.reason == "key_missing"
        out = [trouble(said[0]), page("checker.set", on=True, url=service.url, key=f" {key}\n", approval=page("checker.plan", on=True, url=service.url)["approval"])]
        assert out[1]["now"]["ready"] and out[1]["now"]["host"] == service.url.split("/")[2] and page.states()["checker"] == "done" and service.sent == []
        page("save", text="The lamp is green.", source_ref="chat", request_id="1")
        found = page("search", question="lamp")
        assert key in str(service.sent[0]["headers"]) and found["results"][0]["support"] != "unchecked"
        service.answer = lambda body, n: (401, {"error": key}, {})
        out += [found, page.job("check"), page("overview"), page("setup"), page("checker.plan", on=True), page("tools")]
        assert out[3]["result"]["back_to"] == "checker" and key not in json.dumps(out)
        assert [str(p) for p in computer.folder.rglob("*") if p.is_file() and not p.name.endswith((".lock", "-shm")) and key.encode() in p.read_bytes()] == [str(computer.home.folder / "check.key")]
        off = page.do("checker.plan", "checker.set", on=False)
        assert off["now"] is None and not (computer.home.folder / "check.key").exists() and page.states()["checker"] == "skipped" and checker.chosen(Home()) is None
    finally:
        service.close()


def test_a_key_that_cannot_be_written_changes_nothing(computer, page, monkeypatch):
    first = "http://127.0.0.1:9/one"
    page("checker.set", on=True, url=first, key="the-first", approval=page("checker.plan", on=True, url=first)["approval"])
    before, write = files_of(computer), files.write_private

    def fails(path, *a, **more):
        if Path(path).name == "check.key":
            raise OSError(28, "No space left on device", str(path))
        return write(path, *a, **more)
    monkeypatch.setattr(files, "write_private", fails)
    plan = page("checker.plan", on=True, url="http://127.0.0.1:9/two")
    with pytest.raises(OSError):
        page("checker.set", on=True, url="http://127.0.0.1:9/two", key="the-second", approval=plan["approval"])
    now = files_of(computer)
    assert {k: v for k, v in now.items() if not k.endswith("setup.json")} == {k: v for k, v in before.items() if not k.endswith("setup.json")} and checker.ready(Home())


def test_what_the_page_writes_is_for_this_user_only(computer, page, hub):  # noqa: F811
    """Also in a folder that everybody may open."""
    computer.install()
    was = os.umask(0)
    try:
        if not files.POSIX:
            subprocess.run(["icacls", str(computer.folder), "/grant", "*S-1-5-32-545:(OI)(CI)F"], check=True, capture_output=True)          # all users
            assert acl.strangers(acl.windows().read(computer.folder), acl.windows().mine)
        page.begin()
        page.do("tool.plan", "tool.do", tool="codex")
        page.job("model.get")
        page("checker.set", on=True, url="http://127.0.0.1:9/one", key="a-key", approval=page("checker.plan", on=True, url="http://127.0.0.1:9/one")["approval"])
        page("save", text="The lamp.", source_ref="chat", request_id="1")
        page.a_backup()
        page("setup.mark", step="backups", **{"as": "done"})
    finally:
        os.umask(was)
    there = [computer.home.folder, *computer.home.folder.rglob("*")]
    assert {"setup.json", "settings.json", "tools.json", "check.key", "memory.db", "memory.db.backups"} <= {p.name for p in there}
    for path in there:
        assert not (path.lstat().st_mode & 0o077 if files.POSIX else acl.strangers(acl.windows().read(path), acl.windows().mine)), path


# ------------------------------------------------------------------ memories
def test_from_saving_to_deleting_for_good(computer, page):
    page.begin()
    first = page("save", text="Deploy on Fridays.", source_ref="chat", project="site", decision_key="deploy.day", request_id="1")
    assert first == page("save", text="Deploy on Fridays.", source_ref="chat", project="site", decision_key="deploy.day", request_id="1"), "sent twice, saved once"
    page("save", text="Deploy on Tuesdays.", source_ref="chat", project="site", decision_key="deploy.day", request_id="2")
    secret = page("save", text="pass" + "word: hunter2hunter2", source_ref="chat", request_id="3")
    assert secret["redacted"][0]["field"] == "text" and "hunter2hunter2" not in page("memory", id=secret["id"])["text"]
    note = page("memory", id=first["short"])
    assert [v["text"] for v in note["versions"]] == ["Deploy on Fridays.", "Deploy on Tuesdays."] and note["made_by"] == "web" and not {"person_id", "extra"} & set(note)
    assert [(n["text"], n["state"]) for n in page("browse", kind="decision")["notes"]] == [("Deploy on Tuesdays.", "current"), ("Deploy on Fridays.", "replaced")]
    assert page("groups")["projects"] == [{"name": "site", "notes": 2}, {"name": "", "notes": 1}] and [r["short"] for r in page("search", question="Tuesdays")["results"]]
    newest = note["versions"][1]["id"]
    one = page("forget.plan", id=newest, version=True)
    assert one["becomes_current"]["text"] == "Deploy on Fridays." and len(page("forget.plan", id=newest)["notes"]) == 2
    page.do("forget.plan", "forget", id=newest, version=True)
    assert [n["text"] for n in page("trash")["notes"]] == ["Deploy on Tuesdays."] and page("trash")["days"] == 30
    page("unforget", id=newest)
    page.do("forget.plan", "forget", id=newest)
    plan = page("purge.plan", id=newest)
    assert len(plan["notes"]) == 2 and page("purge", id=newest, approval=plan["approval"], for_good=True)["cleaned"]
    assert page("trash")["notes"] == [] and refused("not_found", page, "memory", id=newest).message.values == {"in_trash": False} and page("overview")["memories"]["notes"] == 1


def test_a_backup_is_put_back(computer, page):
    page.begin()
    page("save", text="The first lamp.", source_ref="chat", request_id="1")
    page.a_backup()
    there = page("backups")
    name = there["backups"][0]["name"]
    assert there["folder"] == str(backup.folder(computer.home)) and there["backups"][0]["wrong"] is None
    page("save", text="The second lamp.", source_ref="chat", request_id="2")
    plan = page("restore.plan", name=name)
    assert plan["lost"] >= 0 and str(computer.folder) not in json.dumps(plan)
    job = page.job("restore", name=name)
    assert job["state"] == "done" and [e["what"] for e in job["events"]] == ["stopping", "unpacked", "compared", "kept", "done"] and not job["can_cancel"] and job["result"]["warning"] is None
    assert len(page("browse")["notes"]) == plan["notes"] and any(b["why"] == "before-restore" for b in page("backups")["backups"])
    outside = computer.folder / "a copy.db"
    shutil.copy(backup.folder(computer.home) / name, outside)
    for other in (str(outside), f"../{name}", f"/{name}", "2020-01-01.db"):
        assert refused("not_found", page, "restore.plan", name=other).message.reason == "no_such_backup", "a page takes none but those of the list"


def test_the_commands_and_the_page_show_the_same_plan(computer, page):
    page.begin()
    note = page("save", text="The first lamp.", source_ref="chat", request_id="1")["id"]
    typed = json.loads(computer.memdepot("forget", note, "--json", code=1))["plan"]
    assert page("forget.plan", id=note, whole=True) == typed
    computer.memdepot("forget", note, "--yes")
    assert page("purge.plan", id=note, whole=True) == json.loads(computer.memdepot("purge", note, "--json", code=1))["plan"]


def test_what_goes_wrong_with_the_system_is_said(computer, page):
    files.write_private(computer.home.folder / "settings.json", "{")
    e, hello = refused("unavailable", page, "overview"), page("hello")
    assert (hello["trouble"]["reason"], hello["finished"], page("bye"), page("job")) == ("file_unreadable", False, {}, {"job": None}), "one can still see it, and close the page"
    (computer.home.folder / "settings.json").unlink()
    assert page("hello")["trouble"] is None
    assert e.message.reason == "file_unreadable" and e.message.values["file"].endswith("settings.json")
    assert trouble(PermissionError(13, "Permission denied", "/a/file")) == {"code": "unavailable", "reason": "system", "values": {"path": "/a/file", "why": "Permission denied"}, "text": "/a/file: Permission denied"}


# ------------------------------------------------------------------ browsing, on both stores
def test_browsing(db, clock):
    store = db.open(clock)
    me, other = Person(store, access("kim")), Person(store, access("lee"))
    other.save("Not of kim.")
    made = []
    for i in range(7):
        clock.tick(hours=1)
        made.append(me.save(f"Note {i} " + "x" * 400, project="b" if i % 2 else "a", who=access("kim", client="codex" if i < 3 else "cli"))["id"])
    clock.tick(days=1)
    old = me.save("Tea.", decision_key="drink")["id"]
    clock.tick(days=1)
    new = me.save("Coffee.", decision_key="drink")["id"]
    later = me.save("Water.", decision_key="food", valid_from="2030-01-01T00:00:00Z")["id"]
    gone = me.save("Gone.")["id"]
    me.forget(gone)

    def ids_(**by) -> list[str]:
        return [n["id"] for n in store.browse(me.who, **by)["notes"]]
    whole = ids_()
    assert set(whole) == {*made, old, new, later} and whole[-7:] == made[::-1] and whole[-8] == old
    counts = {name: store.browse(me.who, limit=2, **by)["count"] for name, by in {"all": {}, "a": {"project": "a"}, "old": {"state": "replaced"}, "later": {"state": "later"}, "cli": {"made_by": "cli", "kind": "note"}, "none": {"project": "z"}}.items()}
    assert counts == {"all": 10, "a": 4, "old": 1, "later": 1, "cli": 4, "none": 0}
    assert store.browse(me.who, limit=2, before=store.browse(me.who, limit=2)["more"])["count"] == 10, "of all pages, on every page"
    pages, more = [], None
    while True:
        part = store.browse(me.who, limit=3, before=more)
        pages += [n["id"] for n in part["notes"]]
        if not (more := part.get("more")):
            break
    assert pages == whole
    assert ids_(project="a") == made[::-1][::2] and ids_(made_by="codex") == made[2::-1] and ids_(project="b", made_by="codex") == [made[1]]
    assert set(ids_(kind="decision")) == {old, new, later} and ids_(kind="note") == made[::-1]
    assert ids_(state="replaced") == [old] and ids_(state="later") == [later] and set(ids_(state="current")) == {*made, new}
    assert ids_(until="2026-12-23") == made[::-1] and set(ids_(since="2026-12-24")) == {old, new, later} and ids_(since="2026-12-24", until="2026-12-24") == [old]
    first = store.browse(me.who, project="a", limit=1)["notes"][0]
    assert (len(first["text"]), first["length"], first["facts"], first["state"], first["project"]) == (301, 407, 1, "current", "a")
    assert {n["state"] for n in store.browse(me.who)["notes"]} == {"current", "replaced", "later"}
    assert store.groups(me.who) == {"projects": [{"name": "a", "notes": 4}, {"name": "", "notes": 3}, {"name": "b", "notes": 3}], "made_by": [{"name": "cli", "notes": 4}, {"name": "claude-code", "notes": 3}, {"name": "codex", "notes": 3}],
                                    "notes": 10, "decisions": 3, "first": "2026-12-23", "last": "2030-01-01"}
    for wrong in ({"limit": 0}, {"limit": 201}, {"limit": True}, {"since": "yesterday"}, {"until": "20261224"}, {"kind": "x"}, {"state": "x"}, {"before": "x"}, {"before": 5}, {"project": 5}):
        refused("bad_request", store.browse, me.who, **wrong)
    refused("access_required", store.browse, None)
    refused("access_required", store.groups, None)


@pytest.mark.slow
def test_a_page_of_ten_thousand_is_there_at_once(tmp_path):
    from fresh import new_database  # noqa: F401 - the database of a test is its own
    from memdepot.store import open_store
    store = open_store(str(tmp_path / "m.db"))
    who = access(store.maintenance.person())
    me = Person(store, who)
    me.save("The first.")
    with store._write(None) as tx:             # not one after the other: what is measured is reading
        tx.run("""WITH RECURSIVE i(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM i WHERE x < 10000)
                  INSERT INTO note(id, scope, project, text, made_by, person_id, source_ref, created_at, day, same)
                  SELECT printf('%08x-0000-4000-8000-000000000000', x), scope, 'p' || (x % 7), 'Note ' || x, made_by, person_id, source_ref, printf('2026-01-01T00:00:%09.6fZ', x / 1000.0), day, same || x
                  FROM i, (SELECT * FROM note LIMIT 1)""", ())
    for by in ({}, {"project": "p3"}, {"state": "replaced", "kind": "decision"}, {"state": "current"}, {"state": "later"}, {"before": "2026-01-01T00:00:05.000000Z ~"}):
        took = []
        for _ in range(3):
            began = time.perf_counter()
            store.browse(who, **by)
            store.groups(who)
            took.append(time.perf_counter() - began)
        assert min(took) < 0.2, (by, took)
    store.close()


def test_an_ai_tool_cannot_browse_or_delete(computer):
    """The page has got new ways; the tools have the three that they had."""
    from memdepot import mcp, server
    assert {t["name"] for t in mcp.TOOLS} == {"search_memory", "store_memory", "read_memory"}
    text = Path(mcp.__file__).read_text(encoding="utf-8")
    asked = {op for op in server.ARGUMENTS if f'"{op}"' in text}
    assert asked <= {"search", "save", "read", "status"} and not {"browse", "groups", "forget", "purge"} & asked


def test_an_older_server_gives_way_to_the_page(computer):
    """It would not know what `browse` is. A tool from before goes on with the new one."""
    from memdepot import wire
    old = Client(computer.home, "tool", command=[sys.executable, str(Path(__file__).with_name("odd_server.py")), str(computer.home.folder), '{"protocol": [5, 5]}'])
    pid = old.ask("status")["pid"]
    assert Page(computer.home)("browse") == {"notes": [], "count": 0}
    with contextlib.suppress(MemdepotError):
        assert old.ask("status")["pid"] != pid
    assert wire.common([5, 5]) == 5
    old.close()


def test_steps_and_what_is_tried_out_belong_together():
    assert set(steps.STEP_OF.values()) == set(steps.STEPS) - {"try"} and set(steps.OPTIONAL) | set(steps.BY_HAND) < set(steps.STEPS)
