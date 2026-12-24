"""Connecting the AI tools: what is shown first is what happens, twice is like once, and nothing of the person is lost."""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import memdepot
from helpers import refused
from memdepot import cli, files, tools
from memdepot.client import Client
from memdepot.home import Home

OTHER = {"type": "stdio", "command": "/opt/other/memdepot-like", "args": ["serve"]}


def found(computer) -> dict[str, tools.Tool]:
    return {t.id: t for t in tools.find(computer.home)}


def claude_has(computer, **servers) -> Path:
    path = computer.claude / ".claude.json"
    path.write_text(json.dumps({"theme": "dark", "mcpServers": servers}))
    return path


def test_nothing_is_installed(computer):
    assert tools.find(computer.home) == []
    refused("not_found", tools.plan_connect, computer.home, "codex")
    refused("bad_request", tools.plan_connect, computer.home, "vim")


@pytest.mark.parametrize("tool", ["claude-code", "codex"])
def test_connect_twice_and_take_off_twice(computer, tool):
    computer.install()
    plan = tools.plan_connect(computer.home, tool)
    assert plan.action == "add" and plan.command[-5:-2] == ("mcp", "--as", tool) and Path(plan.command[0]).is_absolute() and plan.file.startswith(str(computer.folder))
    assert computer.calls() == [] and found(computer)[tool].state == "none"            # a plan changes nothing
    assert tools.connect(computer.home, plan) == "connected" and found(computer)[tool].there == plan.command
    calls = computer.calls()
    assert len(calls) == 1 and calls[0][1:3] == ["mcp", "add"]
    assert tools.connect(computer.home, plan) == "connected"                           # the same one again
    again = tools.plan_connect(computer.home, tool)
    assert (again.action, again.reason) == ("nothing", "connected") and tools.connect(computer.home, again) == "connected"
    assert computer.calls() == calls
    off = tools.plan_disconnect(computer.home, tool)
    assert off.action == "remove" and tools.connect(computer.home, off) == "not-connected" == tools.connect(computer.home, off)
    assert found(computer)[tool].state == "none" and len(computer.calls()) == 2
    assert tools.plan_disconnect(computer.home, tool).reason == "not-connected"


def test_the_other_things_in_the_files_stay(computer):
    computer.install()
    claude_has(computer, memory=OTHER, files={"command": "x"})
    (computer.codex / "config.toml").write_text('model = "x"\n[mcp_servers.memory]\nurl = "https://example.invalid/mcp"\n')
    for tool in ("claude-code", "codex"):
        plan = tools.plan_connect(computer.home, tool)
        assert plan.others == ("memory",) and tools.connect(computer.home, plan) == "connected"
        tools.connect(computer.home, tools.plan_disconnect(computer.home, tool))
        assert found(computer)[tool].others == ("memory",)
    assert json.loads((computer.claude / ".claude.json").read_text()) == {"theme": "dark", "mcpServers": {"memory": OTHER, "files": {"command": "x"}}}
    assert 'model = "x"' in (computer.codex / "config.toml").read_text()


def test_something_else_has_our_name(computer):
    """`codex mcp add` would overwrite it without a word."""
    computer.install()
    path = claude_has(computer, memdepot=OTHER)
    (computer.codex / "config.toml").write_text('[mcp_servers.memdepot]\nurl = "https://example.invalid/mcp"\n')
    before = path.read_bytes(), (computer.codex / "config.toml").read_bytes()
    for tool in ("claude-code", "codex"):
        plan = tools.plan_connect(computer.home, tool)
        assert (plan.action, plan.reason) == ("nothing", "taken") and tools.connect(computer.home, plan) == "taken"
        assert tools.plan_disconnect(computer.home, tool).reason == "taken"
    assert computer.calls() == [] and before == (path.read_bytes(), (computer.codex / "config.toml").read_bytes())
    for tool in ("claude-code", "codex"):
        plan = tools.plan_connect(computer.home, tool, replace_other=True)
        assert plan.action == "replace" and plan.there and tools.connect(computer.home, plan) == "connected"


def test_an_older_connection_of_ours_is_brought_up_to_date(computer):
    computer.install()
    entry = {"command": "/old/place/memdepot", "args": ["mcp", "--as", "claude-code", "--home", str(computer.home.folder)]}
    path = claude_has(computer, memdepot=entry)
    assert found(computer)["claude-code"].state == "taken"                              # it only looks like ours
    computer.made(path, entry)
    assert found(computer)["claude-code"].state == "old"
    plan = tools.plan_connect(computer.home, "claude-code")
    assert plan.action == "replace" and tools.connect(computer.home, plan) == "connected"


def test_stopped_between_removing_and_adding(computer):
    computer.install()
    claude_has(computer, memdepot=OTHER)
    computer.how(fail="add")
    plan = tools.plan_connect(computer.home, "claude-code", replace_other=True)
    e = refused("tool_failed", tools.connect, computer.home, plan)
    assert "no add today" in e.message and found(computer)["claude-code"].there == (OTHER["command"], "serve")
    computer.how()
    assert tools.connect(computer.home, plan) == "connected"


def test_what_was_shown_is_not_so_any_more(computer):
    computer.install()
    plan = tools.plan_connect(computer.home, "claude-code")
    claude_has(computer, memdepot=OTHER)
    refused("changed", tools.connect, computer.home, plan)
    refused("changed", tools.connect, computer.home, tools.replace(tools.plan_connect(computer.home, "codex"), run=(("rm", "-rf", "x"),)))
    refused("bad_request", tools.connect, computer.home, tools.replace(plan, action="dance"))
    assert computer.calls() == []


def test_a_tool_that_says_well_and_has_done_nothing(computer):
    computer.install()
    computer.how(nothing=True)
    refused("tool_failed", tools.connect, computer.home, tools.plan_connect(computer.home, "codex"))


@pytest.mark.parametrize("broken", ["{", "[]", '{"mcpServers": 5}', "\x00"])
def test_a_file_we_cannot_read_is_left_alone(computer, broken):
    computer.install()
    path = computer.claude / ".claude.json"
    path.write_text(broken)
    (computer.codex / "config.toml").write_text("= no toml")
    for tool in ("claude-code", "codex"):
        assert found(computer)[tool].state == "unreadable" and tools.plan_connect(computer.home, tool).reason == "unreadable"
    assert path.read_text() == broken and computer.calls() == []


def test_the_folder_is_always_named(computer):
    """Seen with the real Codex: it gives its servers no XDG_DATA_HOME, so they kept a memory of their own."""
    for tool in ("claude-code", "codex"):
        computer.install()
        assert tools.command_for(computer.home, tool)[-2:] == ("--home", str(computer.home.folder))
        tools.set_hint(computer.home, tools.plan_hint(computer.home, tool, on=True))
    assert str(computer.home.folder) in (computer.codex / "hooks.json").read_text().replace("\\\\", "\\")


@pytest.mark.skipif(sys.platform == "win32", reason="made with links")
def test_a_memdepot_that_is_there_only_for_a_moment(computer, tmp_path, monkeypatch):
    """uvx: the tool would start something that is gone tomorrow."""
    gone = tmp_path / "uv/archive-v0/x/bin/memdepot"
    gone.parent.mkdir(parents=True)
    gone.write_text("")
    monkeypatch.setattr(sys, "argv", [str(gone)])
    computer.install()
    old = {"command": "/x/memdepot", "args": ["mcp", "--home", str(computer.home.folder)]}
    computer.made(claude_has(computer, memdepot=old), old)
    assert "uv tool install" in refused("not_installed", tools.plan_connect, computer.home, "claude-code").message
    refused("not_installed", tools.plan_hint, computer.home, "claude-code", on=True)
    tools.connect(computer.home, tools.plan_disconnect(computer.home, "claude-code"))          # looking and taking off need no lasting one
    assert found(computer)["claude-code"].state == "none" and tools.plan_hint(computer.home, "claude-code", on=False).reason == "off"
    lasting = tmp_path / "bin2/memdepot"
    lasting.parent.mkdir()
    lasting.write_text("")
    monkeypatch.setattr(sys, "argv", [str(lasting)])
    assert tools.program() == [str(lasting)]


# ------------------------------------------------------------------ only what is ours, and never without a way back
KEEPS = {"command": "/other", "args": ["other"], "env": {"KEEP": "example"}, "timeout": 5}


def test_replacing_that_fails_leaves_the_entry_with_all_its_options(computer):
    computer.install()
    path = claude_has(computer, memdepot=KEEPS, z={"command": "z"})
    toml = '# mine\n[mcp_servers.memdepot]\ncommand = "/other"\nstartup_timeout_sec = 20\n[mcp_servers.memdepot.env]\nKEEP = "example"\n'
    (computer.codex / "config.toml").write_text(toml)
    before = json.loads(path.read_text())
    computer.how(fail="add")
    for tool in ("claude-code", "codex"):
        plan = tools.plan_connect(computer.home, tool, replace_other=True)
        assert "env KEEP" in plan.options
        refused("tool_failed", tools.connect, computer.home, plan)
    assert json.loads(path.read_text()) == before and (computer.codex / "config.toml").read_text() == toml
    assert not (computer.home.folder / "replacing.json").exists() and tools.recover(computer.home) == ""


@pytest.mark.skipif(sys.platform == "win32", reason="nobody is killed like that there")
@pytest.mark.parametrize("at", ["before", "after"])
def test_killed_while_replacing(computer, at):
    """The next command puts back what was there; or, when the new one was in already, keeps that."""
    computer.install()
    path = claude_has(computer, memdepot=KEEPS)
    script = computer.bin / "claude"
    well = script.read_text()
    kill = 'if [ "$2" = add ]; then kill -KILL "$PPID"; exit 1; fi\n'
    first, run = well.split("\n", 1)
    script.write_text(f"{first}\n{kill}{run}" if at == "before" else f"{first}\n{run.replace('exec ', '')}{kill}")
    done = subprocess.run([sys.executable, "-P", "-m", "memdepot", "setup", "--yes", "--replace", "--model", "none", "--tool", "claude-code"], capture_output=True, timeout=60)
    assert done.returncode == -9
    script.write_text(well)
    there = json.loads(path.read_text())["mcpServers"]
    assert there == {} if at == "before" else there["memdepot"]["command"] != "/other"
    out = computer.memdepot("status")
    if at == "before":
        assert "stopped in the middle" in out and json.loads(path.read_text()) == {"theme": "dark", "mcpServers": {"memdepot": KEEPS}}
    else:
        assert "stopped" not in out and found(computer)["claude-code"].state == "ours"
    assert not (computer.home.folder / "replacing.json").exists() and "stopped in the middle" not in computer.memdepot("status")


def test_what_cannot_be_put_back_is_said(computer):
    computer.install()
    path = claude_has(computer, memdepot=KEEPS)
    computer.how(fail="add")
    path.write_text(path.read_text())
    real, tools._put = tools._put, lambda *a: (_ for _ in ()).throw(PermissionError(13, "no", str(path)))
    try:
        e = refused("tool_failed", tools.connect, computer.home, tools.plan_connect(computer.home, "claude-code", replace_other=True))
    finally:
        tools._put = real
    assert "replacing.json" in e.message and json.loads((computer.home.folder / "replacing.json").read_text())["entry"] == KEEPS
    assert tools.recover(computer.home) == "Claude Code" and json.loads(path.read_text())["mcpServers"]["memdepot"] == KEEPS


def test_another_home_does_not_take_ours_away(computer, tmp_path):
    computer.install()
    computer.memdepot("setup", "--yes", "--model", "none", "--hint", "on")
    before = {p: p.read_bytes() for p in (computer.claude / ".claude.json", computer.claude / "settings.json", computer.codex / "config.toml", computer.codex / "hooks.json")}
    out = computer.memdepot("disconnect", "--yes", "--home", str(tmp_path / "different"), code=1)
    assert "was not made by this memdepot" in out and "claude mcp remove" in out and "It stays" in out and all(p.read_bytes() == x for p, x in before.items())


def test_an_entry_somebody_has_added_to_stays(computer):
    computer.install()
    tools.connect(computer.home, tools.plan_connect(computer.home, "claude-code"))
    path = computer.claude / ".claude.json"
    data = json.loads(path.read_text())
    data["mcpServers"]["memdepot"]["env"] = {"MEMDEPOT_X": "mine"}
    path.write_text(json.dumps(data))
    assert tools.plan_connect(computer.home, "claude-code").reason == "connected"        # it works
    off = tools.plan_disconnect(computer.home, "claude-code")
    assert (off.action, off.reason, off.options) == ("nothing", "edited", ("env MEMDEPOT_X",)) and tools.connect(computer.home, off) == "connected"
    assert "somebody has added to the entry: env MEMDEPOT_X" in computer.memdepot("disconnect", "claude-code", "--yes", code=1) and json.loads(path.read_text()) == data


LIKE = {"type": "command", "command": "echo memdepot hint --as example >> own.log"}


@pytest.mark.parametrize("ours", [True, False])
def test_a_hook_that_looks_like_ours_stays(computer, ours):
    computer.install()
    path = computer.codex / "hooks.json"
    if ours:
        tools.set_hint(computer.home, tools.plan_hint(computer.home, "codex", on=True))
        data = json.loads(path.read_text())
        data["hooks"]["SessionStart"].append({"matcher": "mine", "hooks": [LIKE]})
        path.write_text(json.dumps(data))
    else:
        path.write_text(json.dumps({"hooks": {"SessionStart": [{"matcher": "mine", "hooks": [LIKE]}]}}))
    off = tools.plan_hint(computer.home, "codex", on=False)
    assert off.action == ("remove" if ours else "nothing") and tools.set_hint(computer.home, off) == "off" and tools.other_notes(computer.home, "codex")
    assert json.loads(path.read_text()) == {"hooks": {"SessionStart": [{"matcher": "mine", "hooks": [LIKE]}]}}


def test_a_read_only_file_stays_as_it_is(computer):
    computer.install()
    files = [computer.codex / "hooks.json", computer.codex / "config.toml", computer.claude / ".claude.json"]
    for path, text in zip(files, ("{}", 'model = "x"\n', "{}"), strict=True):
        path.write_text(text)
        path.chmod(0o444)
    before = [(p.read_bytes(), p.stat().st_mode) for p in files]
    try:
        refused("unavailable", tools.set_hint, computer.home, tools.plan_hint(computer.home, "codex", on=True))
        for tool in ("codex", "claude-code"):
            assert "read-only" in refused("unavailable", tools.connect, computer.home, tools.plan_connect(computer.home, tool)).message
        assert [(p.read_bytes(), p.stat().st_mode) for p in files] == before and computer.calls() == []
    finally:
        for p in files:
            p.chmod(0o600)


def test_somebody_else_writes_the_file_just_then(computer, monkeypatch):
    computer.install()
    path = computer.claude / "settings.json"
    path.write_text('{"model": "1"}')
    plan, real = tools.plan_hint(computer.home, "claude-code", on=True), tools.os.fsync

    def meanwhile(fd):
        path.write_text('{"model": "2", "own": true}')
        real(fd)
    monkeypatch.setattr(tools.os, "fsync", meanwhile)
    refused("changed", tools.set_hint, computer.home, plan)
    assert path.read_text() == '{"model": "2", "own": true}' and [p.name for p in path.parent.iterdir()] == [path.name]


def test_a_command_is_shown_without_its_secrets():
    canary, header = "fictitious-canary", "Authorization"
    who = f"user:{canary}" + "@"           # in pieces, or what looks for secrets before a push finds these
    for command in ((f"https://example.invalid/?label={canary}",), (f"https://{who}example.invalid/mcp",), (f"https://example.invalid/s/{canary}/mcp",),
                    (f"https://u:p?{canary}" + "@example.invalid/",), ("/opt/x", "--api-key", canary), ("/opt/x", f"--token={canary}"), ("/opt/x", f"LABEL={canary}"), ("npx", "-H", f"X-Any: {canary}"),
                    ("npx", "--header", f"{header}: Bearer {canary}"), ("npx", f"{header}: Bearer {canary}"), ("npx", "-e", f"A={canary}"), ("npx", "--url", f"postgresql://{who}h/db?x={canary}"),
                    ("npx", "a1b2c3d4e5f6g7h8i9j0k1l2")):
        said = tools.shown(command)
        assert canary not in said and "a1b2c3" not in said and "***" in said or "…" in said, said
    assert tools.shown(("https://example.invalid/mcp?x=1",)) == "https://example.invalid/…?***"
    ours = ("/opt/a person/bin/memdepot", "mcp", "--as", "codex", "--home", "/opt/a person/share/memdepot")
    assert tools.shown(ours) == tools.typed(ours)


# ------------------------------------------------------------------ the note at the start of a session
MINE = {"hooks": [{"type": "command", "command": "echo hello"}], "matcher": "startup"}


@pytest.mark.parametrize("tool,file", [("claude-code", ".claude/settings.json"), ("codex", ".codex/hooks.json")])
def test_the_hook_comes_and_goes_and_the_rest_stays(computer, tool, file):
    computer.install()
    path = computer.folder / file
    before = {"model": "x", "hooks": {"SessionStart": [MINE], "Stop": [MINE]}, "이름": "값"}
    path.write_text(json.dumps(before, ensure_ascii=False), encoding="utf-8")
    if sys.platform != "win32":
        path.chmod(0o644)
    on = tools.plan_hint(computer.home, tool, on=True)
    assert on.action == "add" and json.loads(path.read_text(encoding="utf-8")) == before
    assert tools.set_hint(computer.home, on) == "on" == tools.set_hint(computer.home, on) and found(computer)[tool].hint == "on"
    now = json.loads(path.read_text(encoding="utf-8"))
    assert now["hooks"]["SessionStart"] == [MINE, {"hooks": [on.entry]}] and {k: v for k, v in now.items() if k != "hooks"} == {"model": "x", "이름": "값"}
    assert tools.plan_hint(computer.home, tool, on=True).action == "nothing"
    if sys.platform != "win32":
        assert path.stat().st_mode & 0o777 == 0o644
    off = tools.plan_hint(computer.home, tool, on=False)
    assert tools.set_hint(computer.home, off) == "off" == tools.set_hint(computer.home, off)
    assert json.loads(path.read_text(encoding="utf-8")) == before and [p.name for p in path.parent.iterdir()] == [path.name]


def test_the_hook_in_a_file_that_was_not_there(computer):
    computer.install()
    tools.set_hint(computer.home, tools.plan_hint(computer.home, "codex", on=True))
    tools.set_hint(computer.home, tools.plan_hint(computer.home, "codex", on=False))
    assert json.loads((computer.codex / "hooks.json").read_text()) == {}


@pytest.mark.parametrize("broken", ["{", "[]", '{"hooks": []}', '{"hooks": {"SessionStart": {}}}', '{"hooks": {"SessionStart": ["x"]}}'])
def test_a_hook_file_we_do_not_understand(computer, broken):
    computer.install()
    (computer.claude / "settings.json").write_text(broken)
    plan = tools.plan_hint(computer.home, "claude-code", on=True)
    assert (plan.action, plan.reason) == ("nothing", "unreadable") and tools.set_hint(computer.home, plan) == "unreadable"
    assert (computer.claude / "settings.json").read_text() == broken


@pytest.mark.skipif(sys.platform == "win32", reason="links need a right there")
def test_the_file_is_a_link(computer):
    """Many keep their settings in a repository."""
    computer.install()
    real = computer.folder / "dotfiles.json"
    real.write_text("{}")
    (computer.claude / "settings.json").symlink_to(real)
    tools.set_hint(computer.home, tools.plan_hint(computer.home, "claude-code", on=True))
    assert (computer.claude / "settings.json").is_symlink() and "SessionStart" in real.read_text()


def test_the_hook_changed_meanwhile(computer):
    computer.install()
    plan = tools.plan_hint(computer.home, "claude-code", on=True)
    old = {"type": "command", "command": tools.typed(["/old/memdepot", "hint", "--as", "claude-code", "--home", str(computer.home.folder)])}
    computer.made(computer.claude / "settings.json", old)
    (computer.claude / "settings.json").write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [old]}]}}))
    refused("changed", tools.set_hint, computer.home, plan)
    tools.set_hint(computer.home, tools.plan_hint(computer.home, "claude-code", on=True))        # the old one does not stay beside it
    assert (computer.claude / "settings.json").read_text().count("hint --as") + (computer.claude / "settings.json").read_text().count('"hint"') == 1


def test_the_hook_as_a_shell_starts_it(computer):
    entry = tools.plan_hint
    computer.install()
    entry = entry(computer.home, "claude-code", on=True).entry
    command = [entry["command"], *entry["args"]] if "args" in entry else entry["command"]
    said = subprocess.run(command, shell=isinstance(command, str), capture_output=True, timeout=30, check=True).stdout.decode()
    assert "search_memory" in said and "store_memory" in said and not computer.home.log.exists()       # no server for a sentence


# ------------------------------------------------------------------ a setup page will call the same functions
def test_what_a_page_will_use_prints_nothing_and_asks_nothing():
    for name in ("tools", "download", "check", "backup", "home", "files", "client"):
        tree = ast.parse((Path(memdepot.__file__).parent / f"{name}.py").read_text(encoding="utf-8"))
        called = {ast.unparse(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
        assert not called & {"print", "input", "exit", "quit", "sys.exit", "os._exit", "sys.stdout.write", "sys.stderr.write"}, name
        assert not any(isinstance(n, ast.Name) and n.id == "SystemExit" for n in ast.walk(tree)), name


def test_nothing_of_the_person_who_runs_the_tests(computer):
    assert all(str(computer.folder) in str(p) for p in (tools._file("codex"), tools._file("claude-code"), tools.hint_file("codex"), tools.hint_file("claude-code")))
    assert os.environ["HOME"] == str(computer.folder)


# ------------------------------------------------------------------ a yes that is taken back, notes of another home, somebody in between
def hook_with(computer, tool: str = "codex", **changes) -> Path:
    """The note is in the file, with the decisions, and then somebody has changed the entry."""
    tools.set_hint(computer.home, tools.plan_hint(computer.home, tool, on=True, decisions=True))
    path = tools.hint_file(tool)
    data = json.loads(path.read_text())
    data["hooks"]["SessionStart"][0]["hooks"][0].update(changes)
    path.write_text(json.dumps(data))
    return path


@pytest.mark.parametrize("args", [("setup", "--tool", "codex", "--hint", "off", "--model", "none"), ("disconnect", "codex"), ("disconnect",)])
def test_a_yes_can_be_taken_back_whatever_the_hook_is(computer, args):
    """It is not ours any more, so it stays. What it hands out is ours to say."""
    computer.install()
    secret = "The office key is under the blue pot."
    computer.memdepot("save", secret, "--source", "chat", "--decision", "office.key")
    computer.memdepot("setup", "--yes", "--model", "none")
    path = hook_with(computer, timeout=20)
    before = path.read_bytes()
    assert secret in computer.memdepot("hint", "--as", "codex")
    computer.memdepot(*args, "--yes", code=None)
    assert secret not in computer.memdepot("hint", "--as", "codex") and path.read_bytes() == before
    assert computer.home.told_decisions() == [] and "nothing by memdepot" in (out := computer.memdepot("status")) and "your current decisions" not in out


def test_what_status_says_goes_out_is_what_goes_out(computer):
    computer.install()
    secret = "The office key is under the blue pot."
    computer.memdepot("save", secret, "--source", "chat", "--decision", "office.key")
    computer.memdepot("setup", "--yes", "--model", "none")
    hook_with(computer, timeout=20)
    assert computer.json("status")["tools"]["codex"]["decisions"] is (secret in computer.memdepot("hint", "--as", "codex")) is True


@pytest.mark.parametrize("args", [("setup", "--tool", "codex", "--hint", "off", "--model", "none"), ("disconnect", "codex")])
def test_a_yes_can_be_taken_back_when_the_hook_cannot_be_read(computer, args):
    computer.install()
    hook_with(computer).write_text("{ broken")
    computer.memdepot(*args, "--yes", code=1)
    assert computer.home.told_decisions() == [] and (computer.codex / "hooks.json").read_text() == "{ broken"


@pytest.mark.parametrize("args", [("setup", "--tool", "codex", "--hint", "off", "--model", "none"), ("disconnect", "codex"), ("disconnect",)])
@pytest.mark.parametrize("wrong", ["no folder", "no whole path", "in the environment"])
def test_a_yes_can_be_taken_back_when_nobody_can_tell_where_the_database_is(computer, monkeypatch, args, wrong):
    computer.install()
    hook_with(computer)
    (computer.folder / "a file").touch()
    nowhere = str(computer.folder / "a file" / "deeper" / "memory.db")
    if wrong == "in the environment":
        monkeypatch.setenv("MEMDEPOT_DATABASE", nowhere)
    else:
        files.write_private(computer.home.folder / "settings.json", json.dumps({"database": nowhere if wrong == "no folder" else "memory.db"}))
    last = computer.memdepot("status", code=1).splitlines()[-1]
    assert last.startswith("memdepot: ") and computer.home.told_decisions() == ["codex"]
    assert computer.memdepot(*args, "--yes", code=1).splitlines()[-1] == last          # what is wrong is still said, and nothing is lost
    assert computer.home.told_decisions() == [] and "hint" not in (computer.codex / "hooks.json").read_text()
    assert computer.memdepot("serve", code=1).splitlines()[-1] == last
    (computer.home.folder / "settings.json").unlink(missing_ok=True)
    monkeypatch.delenv("MEMDEPOT_DATABASE", raising=False)


@pytest.mark.parametrize("meanwhile", [False, True])
def test_a_yes_that_is_taken_back_while_the_hook_waits(computer, monkeypatch, capsys, meanwhile):
    """The hook has begun, and the server takes its time. What it says then is asked for once more."""
    secret = "The office key is under the blue pot."
    computer.memdepot("save", secret, "--source", "chat", "--decision", "office.key")
    computer.home.tell_decisions("codex", True)
    ask = Client.ask

    def slowly(self, op, **args):
        out = ask(self, op, **args)
        assert secret in json.dumps(out)
        if meanwhile:
            computer.home.tell_decisions("codex", False)
        return out
    with monkeypatch.context() as m:
        m.setattr(Client, "ask", slowly)
        cli.hint_decisions(computer.home, "codex")
    assert (secret in capsys.readouterr().out) is not meanwhile


@pytest.mark.parametrize("args", [("setup", "--hint", "off", "--model", "none"), ("disconnect",)])
@pytest.mark.parametrize("wrong", ["{", "a database"])
def test_a_yes_can_be_taken_back_whatever_else_is_wrong(computer, args, wrong):
    """A replacement that nobody can finish, or a database that cannot be used: both are none of its business."""
    computer.install()
    hook_with(computer)
    if wrong == "{":
        files.write_private(computer.home.folder / "replacing.json", wrong)
    else:
        files.write_private(Path(computer.home.database), wrong)
    out = computer.memdepot(*args, "--yes", code=None)
    assert computer.home.told_decisions() == [] and "hint" not in (computer.codex / "hooks.json").read_text()
    assert wrong != "{" or "replacing.json" in out
    if wrong != "{":                       # else a server has it open
        Path(computer.home.database).unlink()


def test_a_yes_can_be_taken_back_when_the_tool_is_gone(computer):
    computer.install()
    hook_with(computer)
    for file in computer.bin.glob("codex*"):
        file.unlink()
    computer.memdepot("disconnect", "--yes", code=None)
    assert computer.home.told_decisions() == []


@pytest.mark.skipif(sys.platform == "win32", reason="nobody is killed like that there")
def test_killed_while_taking_off(computer):
    """The first thing that is gone is the yes. So a stop cannot leave a tool that is off and still gets the text when it comes back."""
    computer.install()
    computer.memdepot("setup", "--yes", "--model", "none", "--tool", "codex", "--hint", "decisions")
    script = computer.bin / "codex"
    well = script.read_text()
    first, run = well.split("\n", 1)
    script.write_text(f"{first}\n{run.replace('exec ', '')}if [ \"$2\" = remove ]; then kill -KILL \"$PPID\"; fi\n")
    done = subprocess.run([sys.executable, "-P", "-m", "memdepot", "disconnect", "codex", "--yes"], capture_output=True, timeout=60)
    script.write_text(well)
    assert done.returncode == -9 and found(computer)["codex"].state == "none"
    computer.memdepot("setup", "--yes", "--model", "none", "--tool", "codex")
    assert computer.home.told_decisions() == []


def test_two_at_once_do_not_bring_back_what_one_has_taken_away(computer, monkeypatch):
    """One has read the list and is slow to write it. The other one takes a yes back just then."""
    home, slow = computer.home, threading.Event()
    home.tell_decisions("codex", True)
    write = files.write_private

    def slowly(path, *args, **more):
        if threading.current_thread() is not threading.main_thread():
            slow.set()
            time.sleep(0.5)
        return write(path, *args, **more)
    monkeypatch.setattr(files, "write_private", slowly)
    other = threading.Thread(target=home.tell_decisions, args=("claude-code", True))
    other.start()
    assert slow.wait(10)
    home.tell_decisions("codex", False)
    other.join()
    assert home.told_decisions() == ["claude-code"]


def test_a_copy_of_the_notes_of_another_home_gives_no_right(computer, tmp_path):
    computer.install()
    computer.memdepot("setup", "--yes", "--model", "none", "--hint", "decisions")
    names = (computer.claude / ".claude.json", computer.claude / "settings.json", computer.codex / "config.toml", computer.codex / "hooks.json")
    before = [p.read_bytes() for p in names]
    other = Home(tmp_path / "b")
    files.write_private(other.folder / "tools.json", (computer.home.folder / "tools.json").read_text())
    assert other.told_decisions() == [] and {t.state for t in tools.find(other)} == {"taken"}
    out = computer.memdepot("disconnect", "--yes", "--home", str(other.folder), code=1)
    assert [p.read_bytes() for p in names] == before and "was not made by this memdepot" in out
    # the folder has moved, and a link leads there: it is the same home
    if sys.platform != "win32":
        (tmp_path / "way").symlink_to(computer.home.folder)
        assert Home(tmp_path / "way").told_decisions() == ["claude-code", "codex"]


def stopped(computer, **changes) -> Path:
    """An entry was taken out to be replaced, and nobody came to put in the new one."""
    claude_has(computer)
    plan = tools.plan_connect(computer.home, "claude-code")
    said = {"home": str(computer.home.folder), "tool": "claude-code", "file": plan.file, "entry": KEEPS, "new": list(plan.command), **changes}
    path = computer.home.folder / "replacing.json"
    files.write_private(path, json.dumps(said))
    return path


@pytest.mark.skipif(sys.platform == "win32", reason="nobody is killed like that there")
def test_another_home_connects_where_one_was_stopped(computer, tmp_path):
    """Its entry stays, and so does the only place where the old one is written down."""
    computer.install()
    path = claude_has(computer, memdepot=KEEPS)
    script = computer.bin / "claude"
    well = script.read_text()
    script.write_text(well.replace("\n", '\nif [ "$2" = add ]; then kill -KILL "$PPID"; exit 1; fi\n', 1))
    assert subprocess.run([sys.executable, "-P", "-m", "memdepot", "setup", "--yes", "--replace", "--model", "none", "--tool", "claude-code"], capture_output=True, timeout=60).returncode == -9
    script.write_text(well)
    other = Home(tmp_path / "b")
    tools.connect(other, tools.plan_connect(other, "claude-code"))
    there, kept = path.read_bytes(), computer.home.folder / "replacing.json"
    for _ in range(2):
        out = computer.memdepot("status", code=1)
        assert "something else has been registered" in out and "replacing.json" in out
        assert path.read_bytes() == there and json.loads(kept.read_text())["entry"] == KEEPS
    refused("tool_failed", tools.connect, computer.home, tools.plan_connect(computer.home, "claude-code", replace_other=True))
    assert json.loads(kept.read_text())["entry"] == KEEPS                       # nor is it written over
    kept.unlink()
    computer.memdepot("status")


@pytest.mark.parametrize("changes", [{"entry": "wrong"}, {"entry": {}}, {"entry": {"command": 5}}, {"entry": {"command": "x", "args": "y"}}, {"entry": {"command": "x", "env": {"A": 1}}},
                                     {"new": None}, {"tool": "vim"}, {"file": 5}, {"home": "/another"}, {"file": "/another"}])
def test_a_note_about_a_replacement_that_is_not_right(computer, changes):
    computer.install()
    note = stopped(computer, **changes)
    path = computer.claude / ".claude.json"
    before = path.read_bytes(), note.read_bytes()
    assert "replacing.json" in refused("tool_failed", tools.recover, computer.home).message
    assert (path.read_bytes(), note.read_bytes()) == before


def test_a_replacement_is_over_when_one_of_the_two_is_there(computer):
    computer.install()
    note = stopped(computer)
    assert tools.recover(computer.home) == "Claude Code" and not note.exists()
    note = stopped(computer)
    claude_has(computer, memdepot=KEEPS)
    assert tools.recover(computer.home) == "" and not note.exists()
    note = stopped(computer)
    tools_new = json.loads(note.read_text())["new"]
    path = claude_has(computer, memdepot={"type": "stdio", "command": tools_new[0], "args": tools_new[1:], "env": {}})
    assert tools.recover(computer.home) == "" and not note.exists() and computer.home.made()[str(path)]["command"] == tools_new[0]
