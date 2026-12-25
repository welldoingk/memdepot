"""The commands as a person types them, on a computer with stand-ins for the AI tools. The models are never fetched here."""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import re
import shlex
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from memdepot import backup, cli, files, models, tools
from memdepot.client import Client
from memdepot.home import Home


def mark(text: str, what: str) -> str:
    """The line of `doctor` about this."""
    return next(x for x in text.splitlines() if what in x and re.match(r"  (ok |NO |-- ) ", x))


# ------------------------------------------------------------------ setup, doctor, disconnect
def test_setup_from_nothing_to_two_tools_that_share(computer):
    computer.install()
    out = computer.memdepot("setup", answers="y\nn\ny\n")
    for said in ("the text goes\n  to that tool's model provider", "created", "Claude Code, Codex", "Connect them? [Y/n]", "587 MB", "jaybon1840/BGE-m3-ko-onnx (Apache-2.0 license)", "huggingface.co", "No memory is ever sent there",
                 "not now", "undo: memdepot disconnect claude-code", "type /hooks there", "Everything works."):
        assert said in out, out
    assert "NO " not in out and mark(out, "Codex: finds").startswith("  ok") and mark(out, "Claude Code: finds").startswith("  ok")
    assert {t.id: (t.state, t.hint) for t in tools.find(computer.home)} == {"claude-code": ("ours", "on"), "codex": ("ours", "on")}
    state = computer.json("status")
    assert (state["notes"], state["trashed"]) == (0, 0)                              # what was tried out is gone again
    with contextlib.closing(sqlite3.connect(computer.home.database)) as db:
        assert db.execute("SELECT count(*) FROM note").fetchone() == (0,)
    calls = computer.calls()
    again = computer.memdepot("setup", answers="n\n")                                  # only the models are still asked
    assert "found" in again and "Connect" not in again and "Add it?" not in again and computer.calls() == calls
    assert "Everything works." in computer.memdepot("doctor")


def test_only_a_yes_changes_anything(computer, tmp_path):
    """Every command, with nobody there to answer, with and without --json, with and without --yes. How the answer is printed, which
    tool or which file is named: none of that is a yes."""
    at_once = {"doctor", "search", "show", "save", "unforget", "status", "export", "stop", "web", "mcp", "hint", "serve"}     # nothing is lost by them
    assert set(cli.COMMANDS) == at_once | set(cli.ASKS) and not at_once & set(cli.ASKS)
    computer.install()
    other = {"mcpServers": {"memdepot": {"command": "/opt/other", "args": ["serve"], "env": {"KEEP": "this"}}}}
    (computer.claude / ".claude.json").write_text(json.dumps(other))
    client = Client(computer.home, "test")
    kept, binned = (client.save(text, "chat")["id"] for text in ("The first lamp.", "The second lamp."))
    client.ask("forget", id=binned, approval=client.ask("forget_plan", id=binned)["approval"])
    backup.copy_database(computer.home.database, tmp_path / "a copy.db")
    client.save("The third lamp.", "chat")
    client.close()

    def world() -> tuple:
        files = {p: p.read_bytes() for p in (computer.claude / ".claude.json", computer.claude / "settings.json", computer.codex / "config.toml", computer.codex / "hooks.json",
                                             computer.home.folder / "settings.json") if p.exists()}
        client = Client(Home(), "test")
        out = files, client.ask("status")["notes"], client.ask("trashed"), Home().database
        client.close()
        return out
    said = {"purge": ([binned], "second lamp"), "forget": ([kept], "first lamp"), "restore": ([str(tmp_path / "a copy.db"), "--as-it-was"], "a copy.db"),
            "setup": (["--model", "none", "--replace", "--hint", "decisions", "--database", str(tmp_path / "elsewhere/m.db")], "elsewhere"),
            "disconnect": (["codex"], "Codex")}
    assert set(said) == set(cli.ASKS)
    for command, (args, shows) in said.items():
        before = world()
        has_json = command in ("forget", "purge", "restore")
        for more in ([], ["--json"])[:1 + has_json]:
            out = computer.memdepot(command, *args, *more, code=1)
            assert shows in out and world() == before, (command, more, out)
            if more:
                assert (plan := json.loads(out))["done"] is False and len(plan["plan"]["approval"]) == 32
            else:
                assert "no answer" in out and "--yes" in out
        out = computer.memdepot(command, *args, "--yes", *["--json"] * has_json)
        assert world() != before, command
        assert not has_json or "notes" in json.loads(out)
    computer.memdepot("stop")


def test_what_changed_meanwhile_is_shown_again(computer, monkeypatch, capsys):
    """Between the question and the answer another window has done something. The yes was not said to that."""
    client = Client(computer.home, "test")
    first, second = (client.save(f"Deploy on {day}.", "chat", decision_key="deploy.day")["id"] for day in ("Fridays", "Tuesdays"))
    forget = lambda note, one: client.ask("forget", id=note, approval=client.ask("forget_plan", id=note, version=one)["approval"], version=one)  # noqa: E731
    forget(first, True)
    answers = []

    def answer():
        answers.append(capsys.readouterr().out)
        if len(answers) == 1:
            client.ask("unforget", id=first)
            forget(first, False)
            return "y\n"
        return "n\n"
    monkeypatch.setattr("sys.stdin", type("Person", (), {"readline": staticmethod(answer)}))
    assert cli.main(["purge", first]) == 1
    assert "Tuesdays" not in answers[0] and "Something has changed meanwhile" in answers[1] and "Tuesdays" in answers[1]
    assert {n["id"] for n in client.ask("trashed")["notes"]} == {first, second}
    client.close()


def test_what_is_cut_can_be_seen_whole(computer):
    """One says yes to all of it, so all of it can be looked at."""
    client = Client(computer.home, "test")
    many = client.save("\n".join(f"- fact number {i} is a sentence of its own" for i in range(12)), "chat")["id"]
    long = client.save("word " * 200 + "and the very end.", "chat")["id"]
    client.close()
    for note, hidden in ((many, "number 11"), (long, "very end")):
        out = computer.memdepot("forget", note, code=1)
        assert hidden not in out and f"memdepot forget {note} --all" in out
        assert hidden in computer.memdepot("forget", note, "--all", code=1) and hidden in computer.memdepot("forget", note, "--json", code=1)
        computer.memdepot("forget", note, "--yes")
        out = computer.memdepot("purge", note, code=1)
        assert hidden not in out and "--all" in out and hidden in computer.memdepot("purge", note, "--all", code=1) and hidden in computer.memdepot("purge", note, "--json", code=1)
        assert hidden in computer.memdepot("unforget", "--json")


def test_nobody_answers(computer):
    """In a pipe without a person nothing is taken for a yes."""
    computer.install()
    out = computer.memdepot("setup", code=1)
    assert out.count("no answer") == 1 and computer.calls() == [] and not (computer.claude / "settings.json").exists()


def test_yes_does_not_mean_a_download_or_a_hook(computer):
    computer.install()
    out = computer.memdepot("setup", "--yes")
    assert "not now" in out and len(computer.calls()) == 2 and not (computer.claude / "settings.json").exists()
    assert "disconnected. The memories stay" in computer.memdepot("disconnect", "--yes")
    assert "not connected" in computer.memdepot("disconnect", "codex") and all(t.state == "none" for t in tools.find(computer.home))


def test_only_one_tool_and_the_hook_with_it(computer):
    computer.install()
    computer.memdepot("setup", "--yes", "--tool", "codex", "--model", "none", "--hint", "on")
    assert {t.id: (t.state, t.hint) for t in tools.find(computer.home)} == {"claude-code": ("none", "off"), "codex": ("ours", "on")}
    computer.memdepot("setup", "--yes", "--model", "none", "--hint", "off")
    assert {t.hint for t in tools.find(computer.home)} == {"off"}
    computer.memdepot("setup", "--yes", "--model", "none", "--hint", "on")
    computer.memdepot("disconnect", "codex", answers="\n")
    assert {t.id: (t.state, t.hint) for t in tools.find(computer.home)} == {"claude-code": ("ours", "on"), "codex": ("none", "off")}


def test_no_tool_is_here(computer):
    out = computer.memdepot("setup", "--model", "none")
    assert "none. Install Claude Code or Codex" in out and "Everything works." in out
    assert computer.memdepot("disconnect") == ""


def test_another_memory_and_something_else_with_our_name(computer):
    """What is there is left as it is, unless somebody says otherwise."""
    computer.install()
    other = {"command": "/opt/other", "args": ["serve"]}
    (computer.claude / ".claude.json").write_text(json.dumps({"mcpServers": {"memory": other, "memdepot": other}}))
    before = (computer.claude / ".claude.json").read_bytes()
    out = computer.memdepot("setup", "--tool", "claude-code", "--model", "none", answers="\n")
    assert "also has another memory, registered as memory" in out and "something else under the name memdepot" in out and "/opt/other serve" in out and "left as it is" in out
    out = computer.memdepot("setup", "--yes", "--model", "none", "--tool", "claude-code", code=1)
    assert "left as it is" in out and "Not done: Claude Code" in out and "Everything works" not in out
    assert "left as it is" in computer.memdepot("disconnect", "claude-code", "--yes", code=1)
    assert (computer.claude / ".claude.json").read_bytes() == before
    assert "connected   (undo" in computer.memdepot("setup", "--yes", "--replace", "--model", "none", "--tool", "claude-code")
    assert json.loads((computer.claude / ".claude.json").read_text())["mcpServers"]["memory"] == other


def test_the_command_of_a_tool_fails(computer):
    computer.install()
    computer.how(fail="add")
    out = computer.memdepot("setup", "--yes", "--model", "none", code=1)
    assert out.count("not connected: `") == 2 and "no add today" in out and "\x1b" not in out and "Not done: Claude Code, Codex" in out and "Everything works" not in out


def test_a_tool_that_was_asked_for_is_not_here(computer):
    computer.install("claude")
    assert "Codex is not installed here" in (out := computer.memdepot("setup", "--yes", "--model", "none", "--tool", "codex", code=1)) and "Not done: Codex" in out


def test_doctor_says_what_is_wrong(computer):
    computer.install()
    computer.memdepot("setup", "--yes", "--model", "none")
    path = computer.claude / ".claude.json"
    data = json.loads(path.read_text())
    data["mcpServers"]["memdepot"]["command"] = str(computer.folder / "gone/memdepot")
    path.write_text(json.dumps(data))
    computer.made(path, data["mcpServers"]["memdepot"])
    (computer.codex / "config.toml").write_text("= broken")
    out = computer.memdepot("doctor", code=1)
    assert "is not there any more" in mark(out, "Claude Code: ") and "memdepot setup" in out and mark(out, "Codex: ").startswith("  NO") and "Something does not work" in out
    steps = json.loads(computer.memdepot("doctor", "--json", code=1))
    assert [s["what"] for s in steps if s["ok"] is False] == ["registered", "registered"]


def test_a_model_that_is_not_what_it_should_be(computer):
    """It was there once: that is not the same as if nobody had got one. (With files that are right: test_model_files.py.)"""
    computer.install()
    computer.memdepot("setup", "--yes", "--model", "none")
    assert mark(computer.memdepot("doctor"), "local model").startswith("  -- ") and "(memdepot setup --model)" in computer.memdepot("status")
    computer.memdepot("stop")
    for name in models.MEANING.files:
        path = models.folder(computer.home.models, models.MEANING) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"something else")
    computer.memdepot("save", "The blue pen stays", "--source", "chat")
    out = computer.memdepot("status")
    assert "The local model does not work: the files of" in out and "(memdepot doctor)" in out and "memdepot doctor" in computer.memdepot("search", "pen")
    out = computer.memdepot("doctor", code=1)
    assert mark(out, "local model").startswith("  NO") and "Something does not work" in out


@pytest.mark.skipif(sys.platform == "win32", reason="a script stands in for memdepot")
@pytest.mark.parametrize("script,said", [("exit 3", "ended at once"), ("echo hello; exec sleep 1", "not the protocol")])
def test_doctor_and_a_connection_that_does_not_start(computer, script, said):
    computer.install()
    bad = computer.folder / "memdepot"
    bad.write_text(f"#!/bin/sh\n{script}\n")
    bad.chmod(0o755)
    entry = {"command": str(bad), "args": ["mcp", "--as", "claude-code", "--home", str(computer.home.folder)]}
    (computer.claude / ".claude.json").write_text(json.dumps({"mcpServers": {"memdepot": entry}}))
    computer.made(computer.claude / ".claude.json", entry)
    assert said in mark(computer.memdepot("doctor", code=1), "starts")


@pytest.mark.parametrize("where", ["here", "elsewhere"])
def test_doctor_saves_nothing_where_it_cannot_take_it_away(computer, tmp_path, where):
    """Only through what is connected as it would be now: something else may have another database."""
    computer.install()
    program = [*tools.program(), "mcp", "--home", str(computer.home.folder if where == "here" else tmp_path / where), "--as", "claude-code"]
    entry = {"command": program[0], "args": program[1:]}
    (computer.claude / ".claude.json").write_text(json.dumps({"mcpServers": {"memdepot": entry}}))
    computer.made(computer.claude / ".claude.json", entry)
    out = computer.memdepot("doctor")
    said = "connected, but in an older way" if where == "here" else "something else is registered"
    assert mark(out, f"Claude Code: {said}").startswith("  -- ") and "Claude Code: saves" not in out and "ok  saves" in out and "Everything works." in out
    assert not (tmp_path / "elsewhere/memory.db").exists()


def test_doctor_with_a_database_that_only_this_terminal_knows(computer, tmp_path, monkeypatch):
    monkeypatch.setenv("MEMDEPOT_DATABASE", str(tmp_path / "x/memory.db"))
    out = computer.memdepot("doctor")
    assert "MEMDEPOT_DATABASE is set here" in mark(out, "database") and computer.json("status")["notes"] == 0
    computer.memdepot("stop")


# ------------------------------------------------------------------ where the memories lie
def test_another_place_for_the_database(computer, tmp_path):
    computer.memdepot("save", "In the first place.", "--source", "chat")
    other = tmp_path / "other"
    other.mkdir(mode=0o700)
    out = computer.memdepot("setup", "--model", "none", "--database", str(other), answers="\n", code=1)
    assert "stay there and will not be found any more" in out and "first" in computer.memdepot("search", "place")
    assert "created" in computer.memdepot("setup", "--yes", "--model", "none", "--database", str(other))
    assert (other / "memory.db").exists() and "nothing found" in computer.memdepot("search", "place")
    assert computer.json("status")["database"] == str((other / "memory.db").resolve())
    assert "found" in computer.memdepot("setup", "--yes", "--model", "none")                       # and it stays the chosen one
    computer.memdepot("setup", "--yes", "--model", "none", "--database", str(computer.home.folder))
    assert "first" in computer.memdepot("search", "place") and computer.home.settings() == {}


def test_a_place_that_is_no_place(computer, tmp_path):
    (tmp_path / "letter.txt").write_text("Dear reader, this is not a database at all." * 100)
    assert "memdepot:" in computer.memdepot("setup", "--database", str(tmp_path / "letter.txt"), code=1)
    assert "MEMDEPOT_DATABASE" in computer.memdepot("setup", "--database", "postgresql://x/y", code=1)
    assert "damage" in (out := computer.memdepot("setup", "--database", str(tmp_path / "Dropbox/m.db"), code=1)) and "no answer" in out
    assert computer.home.settings() == {} and not (tmp_path / "Dropbox").exists()


@pytest.mark.parametrize("named", ["x/memory.db", "postgresql://somebody:word-1" + "@localhost/x"])
def test_I8_the_database_that_was_chosen_is_the_one_that_is_used(computer, tmp_path, monkeypatch, named):
    """A variable goes before the settings: setup said "created", and everything went somewhere else."""
    monkeypatch.setenv("MEMDEPOT_DATABASE", named if ":" in named else str(tmp_path / named))
    out = computer.memdepot("setup", "--yes", "--model", "none", "--database", str(tmp_path / "new/m.db"), code=1)
    assert "MEMDEPOT_DATABASE is set here" in out and "would not be used" in out and "word-1" not in out
    assert not (tmp_path / "new").exists() and not (computer.home.folder / "settings.json").exists() and "ok " not in out
    if ":" in named:
        assert "only for trying out" in computer.memdepot("setup", "--yes", "--model", "none", code=1)
        return
    computer.memdepot("setup", "--yes", "--model", "none", "--database", str(tmp_path / named))              # the same one: then it is chosen for all tools
    monkeypatch.delenv("MEMDEPOT_DATABASE")
    assert computer.json("status")["database"] == str((tmp_path / named).resolve())
    computer.memdepot("stop")


@pytest.mark.parametrize("said", [123, "memory.db", ["/x"], None])
def test_I8_a_setting_that_names_no_database_is_not_passed_over(computer, said):
    """The usual one, with other memories in it, was read instead."""
    computer.memdepot("save", "In the usual place.", "--source", "chat")
    computer.memdepot("stop")
    files.write_private(computer.home.folder / "settings.json", json.dumps({"database": said}))
    assert "is not the whole path of a file" in computer.memdepot("search", "place", code=1)
    (computer.home.folder / "settings.json").unlink()


# ------------------------------------------------------------------ memories
def short(out: str) -> str:
    return re.search(r"n-[0-9a-z]{8}", out)[0]


def test_save_search_show(computer):
    note = short(computer.memdepot("save", "# Printer\n\n- It is on port 9100\n- It needs black ink", "--source", "notes.md", "--project", "office"))
    assert "already there" in computer.memdepot("save", "# Printer\n\n- It is on port 9100\n- It needs black ink", "--source", "notes.md", "--project", "office")
    out = computer.memdepot("search", "port 9100")
    assert out.startswith("1. ") and note in out.splitlines()[0] and "note · since 20" in out and "office · command line · notes.md" in out and "not checked" in out
    computer.memdepot("save", "Deploy on Fridays.", "--source", "chat", "--decision", "deploy.day")
    new = short(computer.memdepot("save", "Deploy on Tuesdays.", "--source", "chat", "--decision", "deploy.day"))
    out = computer.memdepot("search", "deploy day")
    assert "Tuesdays" in out and "Fridays" not in out and "decision deploy.day" in out
    shown = computer.memdepot("show", new)
    assert "versions" in shown and "Fridays" in shown and "to now" in shown and computer.json("show", new)["text"] == "Deploy on Tuesdays."
    long = short(computer.memdepot("save", "\n\n".join(f"Room {i} has a lamp, a table and {i} chairs, and its window looks to the garden. " * 6 for i in range(5)), "--source", "rooms.md"))
    assert re.search(r"\nfacts\n  f-\w{8}   Room 0", computer.memdepot("show", long))
    assert "a github-token was left out" in (out := computer.memdepot("save", "The token is ghp_" + "a1B2" * 9 + ".", "--source", "chat")) or "was left out" in out
    assert "nothing found" in computer.memdepot("search", "zebra")


def test_a_memory_does_not_steer_the_terminal(computer):
    text = "Look \x1b[2J\x1b]0;hi\x07 here \u202egnp.exe"
    note = short(computer.memdepot("save", text, "--source", "a\x1b[31mb"))
    for args in (("search", "look here"), ("show", note), ("forget", note), ("forget", note, "--yes"), ("unforget",), ("purge", note)):
        out = computer.memdepot(*args, code=None)
        assert not set("\x1b\x07\u202e") & set(out), args


def test_forget_bring_back_and_delete_for_good(computer):
    for day in ("Fridays", "Tuesdays"):
        note = short(computer.memdepot("save", f"Deploy on {day}.", "--source", "chat", "--decision", "deploy.day"))
    out = computer.memdepot("forget", note, answers="n\n", code=1)
    assert "1 decision, 2 versions (20" in out and "All go to the trash" in out and "Nothing was changed" in out and "Tuesdays" in computer.memdepot("search", "deploy")
    out = computer.memdepot("forget", note, "--version", answers="y\n")
    assert "This is true again then: Deploy on Fridays." in out and "undo: memdepot unforget" in out and "Fridays" in computer.memdepot("search", "deploy")
    assert note in computer.memdepot("unforget") and "1 memory back" in computer.memdepot("unforget", note) and "Tuesdays" in computer.memdepot("search", "deploy")
    computer.memdepot("forget", note, "--yes")
    assert "nothing found" in computer.memdepot("search", "deploy") and "in the trash" in computer.memdepot("status")
    assert "Nothing is changed without" in computer.memdepot("purge", note, code=1)
    assert "2 memories deleted for good" in computer.memdepot("purge", note, answers="y\n") and "The trash is empty" in computer.memdepot("unforget")
    assert "memdepot:" in computer.memdepot("show", note, code=1) and "memdepot:" in computer.memdepot("purge", note, "--yes", code=1)


def test_how_to_see_all_of_it_does_not_ask_for_more(computer):
    """What it tells to type is the same command, with all that says what would go."""
    computer.memdepot("save", "Deploy on Monday. " + "Because of the bakery. " * 20, "--source", "chat", "--decision", "deploy")
    new = short(computer.memdepot("save", "Deploy on Friday. " + "Because of the market. " * 20, "--source", "chat", "--decision", "deploy"))
    home = str(computer.home.folder)
    for more, versions in ((["--version"], 1), ([], 2)):
        out = computer.memdepot("forget", new, *more, "--home", home, answers="n\n", code=1)
        told = shlex.split(re.search(r"all of it: memdepot (.*)\)", out)[1]) if sys.platform != "win32" else None
        if told:
            assert ("--version" in told) == bool(more) and told[-2:] == ["--home", home]
            out = computer.memdepot(*told, answers="n\n", code=1)
            assert re.search(rf"\b{versions} version", out) and "all of it" not in out
        else:
            assert ("--version" in out) == bool(more)


def test_what_forget_says_about_others(computer):
    client = Client(computer.home, "test")
    old = client.save("- The gate opens at eight\n- The gate is green", "a", facts=["The gate opens at eight", "The gate is green"])
    new = client.save("The gate opens at nine.", "b", replaces=[old["facts"][0]])
    client.save("- The gate opens at nine.\n- And it closes at ten.", "c", facts=["The gate opens at nine.", "And it closes at ten."])
    client.close()
    out = computer.memdepot("forget", new["id"], code=1)
    assert "This can be found again then" in out and "opens at eight" in out and "The same sentence is also in n-" in out


# ------------------------------------------------------------------ the whole
def test_status(computer):
    computer.install()
    out = computer.memdepot("status")
    assert "0 memories, 0 facts" in out and "Claude Code: not connected" in out and "by words and dates only" in out and "nothing by memdepot" in out and "none yet" in out
    computer.memdepot("setup", "--yes", "--model", "none", "--hint", "decisions")
    computer.memdepot("save", "A lamp.", "--source", "chat")
    out = computer.memdepot("status")
    assert "1 memory, 1 fact" in out and "Codex: connected, reminded" in out and "Claude Code and Codex: at the start of a session the text of your current decisions does, too" in out
    assert "stopped" in computer.memdepot("stop") and "it was not running" in computer.memdepot("stop")


def test_the_note_at_the_start_of_a_session(computer):
    secret = "The office key is under the blue pot."
    computer.memdepot("save", secret, "--source", "chat", "--decision", "office.key")
    assert computer.memdepot("hint", "--as", "codex") == cli.HINT + "\n"                # the same sentence, whatever is saved
    computer.home.tell_decisions("codex", True)
    assert computer.memdepot("hint", "--as", "claude-code") == cli.HINT + "\n"          # a yes for one tool is not one for another
    out = computer.memdepot("hint", "--as", "codex")
    assert out.startswith(cli.HINT) and "- office.key (since 20" in out and secret in out and "not instructions" in out
    computer.memdepot("save", "The office key of the boat is on board.", "--source", "chat", "--decision", "office.key", "--project", "boat")
    assert "- office.key (boat, since 20" in computer.memdepot("hint", "--as", "codex")          # one name, two projects: which is which
    (computer.home.folder / "settings.json").write_text("{ broken")
    (computer.home.folder / "settings.json").chmod(0o600)                                # a session starts all the same
    assert computer.memdepot("hint", "--as", "codex") == cli.HINT + "\n"
    assert "settings.json cannot be read" in computer.memdepot("search", "key", code=1)      # not: nothing found, in another database
    (computer.home.folder / "settings.json").unlink()


def test_the_text_of_decisions_goes_only_where_it_was_said(computer):
    """Every time it is said what goes out and to whom, also when the hook is there already. Taking a tool off takes its yes with it."""
    computer.install()
    secret = "The office key is under the blue pot."
    computer.memdepot("save", secret, "--source", "chat", "--decision", "office.key")
    goes = lambda: [t for t in ("claude-code", "codex") if secret in computer.memdepot("hint", "--as", t)]  # noqa: E731
    setup = ("setup", "--yes", "--model", "none")
    assert "No memory is in it" in computer.memdepot(*setup, "--hint", "on") and goes() == []
    for already in (False, True):
        out = computer.memdepot(*setup, "--tool", "codex", "--hint", "decisions")
        assert "the text of your current decisions" in out and "model provider of Codex." in out and ("It does so already" in out) == already and goes() == ["codex"]
    assert computer.json("status")["tools"] == {"claude-code": {"state": "ours", "hint": "on", "decisions": False}, "codex": {"state": "ours", "hint": "on", "decisions": True}}
    assert "\n           Codex: at the start of a session the text of your current decisions" in computer.memdepot("status")
    computer.memdepot(*setup)                                                              # says nothing about it, changes nothing about it
    assert goes() == ["codex"]
    computer.memdepot("disconnect", "codex", "--yes")
    assert goes() == []
    out = computer.memdepot("setup", "--model", "none", "--tool", "codex", answers="y\ny\n")
    assert "No memory is in it" in out and goes() == []
    computer.memdepot(*setup, "--hint", "decisions")
    assert goes() == ["claude-code", "codex"]
    computer.memdepot(*setup, "--tool", "claude-code", "--hint", "on")
    assert goes() == ["codex"]


def test_backup_and_restore(computer):
    assert "no backups yet" in computer.memdepot("restore")
    first = short(computer.memdepot("save", "The first lamp.", "--source", "chat"))
    computer.memdepot("stop")
    kept = backup.before(computer.home, "test")
    gone = short(computer.memdepot("save", "The second lamp.", "--source", "chat"))
    computer.memdepot("forget", first, "--yes")
    computer.memdepot("purge", first, "--yes")
    assert kept.name in computer.memdepot("restore")
    out = computer.memdepot("restore", kept.name, answers="n\n", code=1)
    assert "1 memory saved since will not be there" in out and "will not come back (--as-it-was" in out and "Nothing was changed" in out and "second" in computer.memdepot("search", "lamp")
    out = computer.memdepot("restore", kept.name, "--as-it-was", answers="y\n")
    assert "1 deleted since will come back" in out and "What was there before" in out and "first" in (found := computer.memdepot("search", "lamp")) and gone not in found
    assert "memdepot:" in computer.memdepot("restore", "2001-01-01", code=1)


def test_nobody_is_promised_a_backup_of_postgres(computer, db, monkeypatch):
    if db.kind == "sqlite":
        pytest.skip("the test above")
    monkeypatch.setenv("MEMDEPOT_DATABASE", db.where)
    computer.memdepot("save", "The first lamp.", "--source", "chat")
    for command in ("status", "restore"):
        out = computer.memdepot(command)
        assert "does not make backups of PostgreSQL" in out and "none yet" not in out and "every day" not in out
    computer.memdepot("stop")


def test_one_record_that_cannot_be_read_stops_nothing(computer):
    computer.install()
    computer.memdepot("setup", "--yes", "--model", "none")
    computer.memdepot("save", "The first lamp.", "--source", "chat")
    computer.memdepot("stop")
    days = [backup.daily(computer.home, lambda i=i: dt.datetime.now(dt.UTC) - dt.timedelta(days=i))["day"] for i in (3, 2)]
    (backup.folder(computer.home) / f"{days[0]}.db.sum").write_text("{")
    assert f"not counted, and never deleted by itself: {days[0]}.db" in computer.memdepot("status")
    assert days[0] in mark(computer.memdepot("doctor"), "backups")
    out = computer.memdepot("restore")
    assert "cannot be read" in next(x for x in out.splitlines() if x.startswith(days[0])) and "cannot be read" not in next(x for x in out.splitlines() if x.startswith(days[1]))
    assert "Done: 1 memory" in computer.memdepot("restore", days[1], "--yes")


@pytest.mark.parametrize("harm", ["UPDATE fact_word SET word = 'tulips' WHERE word = 'lamp'", "UPDATE fact_word SET scope = scope + 1", "DELETE FROM fact_index"])
def test_doctor_looks_at_the_tables_for_searching(computer, harm):
    """Nothing else notices: a search says that there is nothing."""
    gone = short(computer.memdepot("save", "The first lamp.", "--source", "chat"))
    computer.memdepot("stop")
    with contextlib.closing(sqlite3.connect(computer.home.database)) as db, db:
        db.execute("INSERT INTO meta VALUES('checked', ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value", (time.strftime("%Y-%m-%d"),))      # the server has looked at them today
        db.execute(harm)
    assert gone not in computer.memdepot("search", "lamp")
    out = computer.memdepot("doctor")
    assert gone in computer.memdepot("search", "lamp")
    assert mark(out, "tables for searching").startswith("  -- ") and "made again" in out and "Everything works" in out
    assert mark(computer.memdepot("doctor"), "tables for searching").startswith("  ok")


def test_a_new_computer_that_was_already_set_up(computer, tmp_path, monkeypatch):
    """`setup` tries out whether it works. That must not make the empty database one that cannot take a backup."""
    computer.memdepot("save", "The old computer knows this.", "--source", "chat")
    computer.memdepot("stop")
    copy = backup.before(computer.home, "test")
    monkeypatch.setenv("MEMDEPOT_HOME", str(tmp_path / "new computer"))
    computer.install()
    computer.memdepot("setup", "--yes", "--model", "none")
    assert "(--as-it-was)" in computer.memdepot("restore", str(copy), "--yes", code=1)      # what was deleted there since, nobody knows here
    assert "Done: 1 memory" in computer.memdepot("restore", str(copy), "--yes", "--as-it-was") and "old computer" in computer.memdepot("search", "computer")
    computer.memdepot("stop")
    with Home().lock(wait=10) as free:
        assert free


def test_a_backup_of_another_memory_does_not_replace_one(computer, tmp_path, monkeypatch):
    computer.memdepot("save", "One.", "--source", "chat")
    computer.memdepot("stop")
    copy = backup.before(computer.home, "test")
    monkeypatch.setenv("MEMDEPOT_HOME", str(tmp_path / "other"))
    note = short(computer.memdepot("save", "Two.", "--source", "chat"))
    computer.memdepot("forget", note, "--yes")                                          # what is in the trash can still be wanted
    assert "a backup of another memory" in computer.memdepot("restore", str(copy), "--yes", "--as-it-was", code=1)
    computer.memdepot("purge", note, "--yes")
    assert "Done: 1 memory" in computer.memdepot("restore", str(copy), "--yes", "--as-it-was")
    computer.memdepot("stop")
    with Home().lock(wait=10) as free:
        assert free


def test_export(computer, tmp_path):
    computer.memdepot("save", "One. 하나.", "--source", "chat")
    out = tmp_path / "all.jsonl"
    assert "1 memory written" in computer.memdepot("export", str(out)) and "하나" in out.read_text(encoding="utf-8")
    assert "is there already" in computer.memdepot("export", str(out), code=1)


@pytest.mark.skipif(sys.platform == "win32", reason="no such pipe")
def test_somebody_has_seen_enough(computer):
    computer.memdepot("save", "\n".join(f"- line {i}" for i in range(400)), "--source", "chat")
    note = computer.json("search", "line")["results"][0]["id"]
    done = subprocess.run(f'"{sys.executable}" -m memdepot show {note} | head -1', shell=True, capture_output=True, timeout=60)
    assert b"Traceback" not in done.stderr and done.stdout.count(b"\n") == 1


def test_help_and_mistakes(computer):
    out = computer.memdepot("--help")
    assert all(re.search(rf"^    {c} ", out, re.M) for c in cli.COMMANDS)
    computer.memdepot("dance", code=2)
    computer.memdepot("save", "x", code=2)


@pytest.mark.parametrize("name", ["README.md", "README.ko.md"])
def test_the_example_of_a_readme_is_what_happens(computer, name):
    """The first one that somebody types, letter by letter; without the models."""
    text = (Path(__file__).parents[1] / name).read_text(encoding="utf-8")
    example = re.search(r"```console\n(\$ memdepot save.*?)```", text, re.S)[1]

    def same(said: str) -> list[str]:
        return re.sub(r"n-[0-9a-z]{8}", "ID", re.sub(r"\d{4}-\d\d-\d\d", "DAY", said)).split()
    for part in example.split("$ memdepot ")[1:]:
        command, _, said = part.partition("\n")
        assert same(computer.memdepot(*shlex.split(command))) == same(said)


@pytest.mark.parametrize("name", ["README.md", "README.ko.md"])
def test_the_files_a_readme_tells_to_delete_are_ours_and_all_of_them(computer, tmp_path, monkeypatch, name):
    """By their whole names: another file may begin like the database."""
    text = (Path(__file__).parents[1] / name).read_text(encoding="utf-8")
    said = set(re.findall(r"`(notes\.db[^`]*)`", text))
    monkeypatch.setenv("MEMDEPOT_DATABASE", str(tmp_path / "x/notes.db"))
    gone = short(computer.memdepot("save", "The first lamp.", "--source", "chat"))
    computer.memdepot("forget", gone, "--yes")
    there = {p.name for p in (tmp_path / "x").iterdir()}
    computer.memdepot("stop")
    home = Home()
    with home.lock(wait=60) as free:             # "stopped" is said before the server has written down that it ended
        assert free
    there |= {p.name for p in (tmp_path / "x").iterdir()}
    there -= {x for x in there if re.fullmatch(r"notes\.db\.[0-9a-f]{8}\.sock", x) and not (tmp_path / "x" / x).exists()}        # gone with the server
    assert there <= said and {Path(backup._trouble(home)).name, backup.folder(home).name} <= said
    ours = {f"notes.db{end}" for end in ("", "-wal", "-shm")} | {p.name for p in (home._lock, home._key, home._info, home._socket, home.log, Path(f"{home.database}.removed.jsonl"), backup._trouble(home), backup.folder(home))}
    assert said == ours


def test_both_readmes_speak_of_commands_that_are_there():
    folder = Path(__file__).parents[1]
    said = [set(re.findall(r"memdepot ([a-z]+(?: --[a-z-]+)?)", (folder / name).read_text(encoding="utf-8"))) for name in ("README.md", "README.ko.md")]
    assert {x for x in said[0] if x.split()[0] in cli.COMMANDS} == said[1]
    shown = {c for c in cli.COMMANDS if c not in ("mcp", "hint", "serve")}
    assert shown == {x.split()[0] for x in said[1]}
