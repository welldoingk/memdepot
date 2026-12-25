"""The AI tools on this computer: find them, connect them, take them off again, and the note at the start of a session.

Like everything a setup page will use too, this prints nothing and asks nothing. plan_*() says what would
change and in which file; connect() and set_hint() do exactly that, or nothing when something else is there by now.

What is registered is read from the tools' own files, and changed by the tools' own commands. Only the hook has no command, so
there we change one entry of a JSON file and leave the rest as it is.

What is ours? Never what looks like it. The home writes down every entry it has made (tools.json), as it stands in the tool's
file. Only an entry that leads to this home, and is exactly this one or exactly what this home would make now, is changed or
taken away without asking for it by name.

Claude Code has no command that replaces an entry: it is taken out and the new one put in. So what was there is written down
first (replacing.json), together with what is to come. It is put back when the second step fails, or by the next command when
we were stopped in between. When something third is there by then, both stay, and it is said.

Whoever takes back a yes gets that first, before anything that can fail or be stopped, and whatever is in the files of the
tool: _changing(narrower=True)."""
from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import files, masked
from .errors import MemdepotError
from .home import Home
from .text import digest

NAME = "memdepot"                      # under which the tools know us
SECONDS = 60                           # for a command of a tool
OTHERS = ("memory",)                   # names under which another memory is often registered
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


@dataclass(frozen=True)
class Kind:
    id: str
    name: str
    command: str
    more_places: tuple[str, ...]       # where installers put it when it is not in the PATH of who asks
    add: tuple[str, ...]
    remove: tuple[str, ...]
    replaces: bool                     # does `add` replace, in one step, what is there?


KINDS = (
    Kind("claude-code", "Claude Code", "claude", ("~/.local/bin/claude", "~/.claude/local/claude"),
         ("mcp", "add", "--scope", "user", NAME, "--"), ("mcp", "remove", "--scope", "user", NAME), False),
    Kind("codex", "Codex", "codex", ("~/.local/bin/codex", "/opt/homebrew/bin/codex"), ("mcp", "add", NAME, "--"), ("mcp", "remove", NAME), True),
)


@dataclass(frozen=True)
class Tool:
    """One that is installed here, and what it knows about us."""
    id: str
    name: str
    program: str
    file: str                          # where its connections are
    there: tuple[str, ...] | None      # what is registered under our name: the command. For the screen: shown(there)
    state: str                         # none, ours, old (made by this home, but not as it would be now), taken (something else), unreadable
    exact: bool                        # ours or old, and nobody has added anything to it
    options: tuple[str, ...]           # what else its entry has: the names only
    others: tuple[str, ...]            # other memories it has
    hint: str                          # off, on, old, unreadable
    hint_file: str
    decisions: bool                    # does a note of this home hand out the text of the decisions? Home.told_decisions(), as for the note itself


@dataclass(frozen=True)
class Plan:
    tool: str
    action: str                        # nothing, add, replace, remove
    file: str
    command: tuple[str, ...]           # what would be registered, or is taken away
    there: tuple[str, ...] | None = None
    reason: str = ""                   # with "nothing": connected, not-connected, not-installed, taken, edited (ours, and somebody added to it), unreadable
    others: tuple[str, ...] = ()
    options: tuple[str, ...] = ()      # of what is there: they are lost when it is replaced
    run: tuple[tuple[str, ...], ...] = field(default=(), repr=False)       # the commands of the tool
    approval: str = ""


# ------------------------------------------------------------------ what is here
def _folder(kind: str) -> Path:
    if kind == "codex":
        return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def _file(kind: str) -> Path:
    if kind == "codex":
        return _folder(kind) / "config.toml"
    given = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(given) if given else Path.home()) / ".claude.json"


def hint_file(kind: str) -> Path:
    return _folder(kind) / ("hooks.json" if kind == "codex" else "settings.json")


def _program(kind: Kind) -> str | None:
    if found := shutil.which(kind.command):
        return str(Path(found).absolute())
    return next((str(p) for x in kind.more_places if (p := Path(x).expanduser()).is_file() and os.access(p, os.X_OK)), None)


def _registered(kind: str) -> dict[str, dict]:
    """Name: its entry, as it stands in the tool's file. ValueError when the file cannot be read."""
    path = _file(kind)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    data = tomllib.loads(text) if kind == "codex" else json.loads(text or "{}")
    servers = data.get("mcp_servers" if kind == "codex" else "mcpServers") or {}
    if not isinstance(servers.get(NAME, {}), dict):
        raise ValueError(f"{path} has something under our name that is no entry")
    return {str(n): s for n, s in servers.items() if isinstance(s, dict)}


def _command(entry: dict) -> tuple[str, ...]:
    """What it starts, or the address of one that is elsewhere."""
    return (str(entry["command"]), *map(str, entry.get("args") or ())) if "command" in entry else (str(entry.get("url", "")),)


def _options(entry: dict) -> tuple[str, ...]:
    """What it says besides that. (Claude Code writes the first two itself.)"""
    more = {k: v for k, v in entry.items() if k not in ("command", "args", "url") and (k, v) not in (("type", "stdio"), ("env", {}))}
    return tuple(sorted(x for k, v in more.items() for x in ([f"{k} {n}" for n in v] if isinstance(v, dict) and v else [k])))


def program() -> list[str]:
    """How a tool starts this memdepot: the whole path, because a tool may have another PATH than a terminal."""
    file = "memdepot.exe" if sys.platform == "win32" else "memdepot"
    here = Path(sys.argv[0]).absolute() if Path(sys.argv[0]).name.lower() in ("memdepot", "memdepot.exe") else None
    if here is not None and not here.exists() and here.with_name(file).exists():         # Windows leaves out the .exe
        here = here.with_name(file)
    for path in (here, Path(sys.executable).with_name(file), Path(shutil.which("memdepot") or file)):
        if path is not None and path.is_absolute() and path.is_file():
            for_a_moment = {"archive-v0", "builds-v0"} & set(path.resolve().parts) or ("pipx" in path.parts and ".cache" in path.parts)
            if for_a_moment:               # uvx and `pipx run` throw it away again
                raise MemdepotError("not_installed", "this memdepot was only started for a moment and will be gone. Install it first: uv tool install memdepot", "not_installed")
            return [str(path)]
    return [sys.executable, "-P", "-m", "memdepot"]


def command_for(home: Home, kind: str) -> tuple[str, ...]:
    """Always with the folder: a tool has another environment than a terminal. Codex gives its servers no XDG_DATA_HOME, and would
    have a memory of its own then."""
    return (*program(), "mcp", "--as", kind, "--home", str(home.folder))


def _as_now(what, home: Home, kind: str):
    """None when this memdepot cannot be connected at all: looking and disconnecting work all the same."""
    try:
        return what(home, kind)
    except MemdepotError:
        return None


def _leads_here(home: Home, entry) -> bool:
    """Does this entry, of a connection or of a hook, start a memdepot of this home? Whoever has a copy of our notes has not made it."""
    try:
        if "args" not in entry and sys.platform == "win32":    # an apostrophe is a letter there
            said = re.search(r'--home (?:"([^"]*)"|(\S+))', entry["command"])
            return said is not None and home.is_here(said[1] or said[2])
        words = entry["args"] if "args" in entry else shlex.split(entry["command"])
        return home.is_here(words[words.index("--home") + 1])
    except (KeyError, IndexError, ValueError, TypeError, AttributeError):
        return False


def _look(home: Home, kind: Kind) -> Tool:
    made, path = home.made(), str(_file(kind.id))
    there, others, state, exact, options = None, (), "none", False, ()
    try:
        servers = _registered(kind.id)
        others = tuple(n for n in OTHERS if n in servers)
        if (entry := servers.get(NAME)) is not None:
            there, options = _command(entry), _options(entry)
            now, same = there == _as_now(command_for, home, kind.id), entry == made.get(path) and _leads_here(home, entry)
            state, exact = "ours" if now else "old" if same else "taken", same or (now and not options)
    except (ValueError, OSError, AttributeError, TypeError):
        state = "unreadable"
    return Tool(kind.id, kind.name, _program(kind) or "", path, there, state, exact, options, others, _hint_state(home, kind.id, made), str(hint_file(kind.id)),
                kind.id in home.told_decisions())


def find(home: Home) -> list[Tool]:
    """Those that are installed here."""
    return [t for k in KINDS if (t := _look(home, k)).program]


def _find(home: Home, tool: str, installed: bool = True) -> tuple[Kind, Tool]:
    kind = next((k for k in KINDS if k.id == tool), None)
    if kind is None:
        raise MemdepotError("bad_request", f"there is no tool {tool}; known are {', '.join(k.id for k in KINDS)}", "no_such_tool", tool=str(tool))
    found = _look(home, kind)
    if installed and not found.program:
        raise MemdepotError("not_found", f"{kind.name} is not installed here: there is no command `{kind.command}`", "tool_not_installed", tool=kind.id, command=kind.command)
    return kind, found


def by_hand(tool: str) -> str:
    """What takes away an entry that is not ours to take away."""
    kind = next(k for k in KINDS if k.id == tool)
    return shown((kind.command, *kind.remove))


# ------------------------------------------------------------------ connect, disconnect
def _approved(plan: Plan, entry: dict | None) -> Plan:
    return replace(plan, approval=digest([plan.tool, plan.action, plan.file, plan.command, plan.there, plan.run, repr(entry)])[:32])


def _entry(kind: str) -> dict | None:
    with contextlib.suppress(ValueError, OSError, AttributeError):
        return _registered(kind).get(NAME)
    return None


def plan_connect(home: Home, tool: str, replace_other: bool = False) -> Plan:
    """What is registered under our name and is not ours stays, unless `replace_other` was asked for."""
    kind, found = _find(home, tool)
    command = command_for(home, tool)
    about = {"file": found.file, "command": command, "there": found.there, "others": found.others, "options": found.options}
    if found.state in ("ours", "unreadable") or (found.state == "taken" and not replace_other):
        return _approved(Plan(tool, "nothing", reason={"ours": "connected"}.get(found.state, found.state), **about), _entry(tool))
    add, remove = (found.program, *kind.add, *command), (found.program, *kind.remove)
    if found.state == "none":
        return _approved(Plan(tool, "add", run=(add,), **about), None)
    return _approved(Plan(tool, "replace", run=(add,) if kind.replaces else (remove, add), **about), _entry(tool))


def plan_disconnect(home: Home, tool: str) -> Plan:
    """Only what is exactly as this home has made it."""
    kind, found = _find(home, tool, installed=False)
    if not found.program and found.state != "none":
        return _approved(Plan(tool, "nothing", found.file, (), found.there, reason="not-installed"), _entry(tool))
    if found.state in ("ours", "old") and found.exact:
        return _approved(Plan(tool, "remove", found.file, found.there or (), found.there, run=((found.program, *kind.remove),)), _entry(tool))
    reason = {"none": "not-connected", "ours": "edited"}.get(found.state, found.state)
    return _approved(Plan(tool, "nothing", found.file, (), found.there, reason=reason, options=found.options), _entry(tool))


def connect(home: Home, plan: Plan) -> str:
    """Returns connected, or not-connected after a removal. Again after a stop: whatever was done already is not done twice."""
    if plan.action not in ("add", "replace", "remove", "nothing"):
        raise MemdepotError("bad_request", "there is no such plan", "no_such_plan")
    off = plan.action == "remove" or (plan.action == "nothing" and not plan.command)
    with _changing(home, plan.tool, narrower=off):
        _settle(home)
        now = plan_disconnect(home, plan.tool) if off else plan_connect(home, plan.tool, plan.action == "replace")
        if plan.action != "nothing" and now.action == "nothing" and now.reason in ("connected", "not-connected"):
            return _made(home, plan.tool)      # somebody has done it meanwhile
        if now != plan:
            raise MemdepotError("changed", "this is not what was shown before; look again", "plan_changed")
        if plan.action != "nothing":
            _may_write(Path(plan.file))        # `codex` would replace a file that is read-only
            before = _entry(plan.tool)
            if before is not None and plan.action == "replace":
                _write_down(home, plan, before)
            try:
                for command in plan.run:
                    _run(command, home)
                state = _find(home, plan.tool)[1].state
                if state != ("none" if plan.action == "remove" else "ours"):
                    raise MemdepotError("tool_failed", f"the command of the tool said that all is well, but {plan.file} does not say so", "tool_did_nothing", file=plan.file)
            except BaseException as e:
                try:
                    _settle(home)
                except MemdepotError as more:
                    if isinstance(e, MemdepotError):
                        raise MemdepotError(e.code, f"{e.message}. And {more.message}", e.message.reason, **e.message.values, and_then=more.message.reason) from e
                raise
            _journal(home).unlink(missing_ok=True)
        return _made(home, plan.tool)


def plan_off(home: Home, tool: str) -> tuple[Plan, HintPlan]:
    """Off a tool altogether: the connection, and the note at the start of a session with it."""
    return plan_disconnect(home, tool), plan_hint(home, tool, on=False)


def take_off(home: Home, plans: tuple[Plan, HintPlan]) -> None:
    try:
        connect(home, plans[0])
    finally:                               # one of the two is better than none
        if plans[1].action != "nothing":
            set_hint(home, plans[1])


def _made(home: Home, tool: str) -> str:
    """Write down what is there now, when it is ours."""
    found = _find(home, tool, installed=False)[1]
    if found.state == "ours" and found.exact:
        home.keep_made(found.file, _entry(tool))
    elif found.state == "none":
        home.keep_made(found.file, None)
    return {"ours": "connected", "none": "not-connected"}.get(found.state, found.state)


# ------------------------------------------------------------------ one at a time, and a replacement that was not finished
@contextlib.contextmanager
def _alone(home: Home):
    """Yields whether nobody else changes the tools for this home."""
    fd = files.open_private(home.folder / "tools.lock", os.O_RDWR | os.O_CREAT)
    try:
        yield files.try_lock(fd)
    finally:
        os.close(fd)


@contextlib.contextmanager
def _changing(home: Home, tool: str, narrower: bool):
    """`narrower`: from now on the text of the decisions does not go to this tool. That comes first, whatever happens to the rest;
    and once more when nobody else is at work, because somebody may just have finished allowing it."""
    if narrower:
        home.tell_decisions(tool, False)
    with _alone(home) as alone:
        if not alone:
            raise MemdepotError("unavailable", "another memdepot command changes the tools just now; try again", "tools_busy")
        if narrower:
            home.tell_decisions(tool, False)
        yield


def _journal(home: Home) -> Path:
    return home.folder / "replacing.json"


def _plain(entry):
    """As it comes back from JSON: TOML has dates."""
    return json.loads(json.dumps(entry, default=str))


def _is_entry(x) -> bool:
    """Something that a tool could have under a name."""
    texts = lambda v, kind: isinstance(v, kind) and all(isinstance(t, str) for t in (v.values() if kind is dict else v))  # noqa: E731
    return isinstance(x, dict) and ("command" in x or "url" in x) and all(isinstance(x.get(k, ""), str) for k in ("command", "url")) \
        and texts(x.get("args", []), list) and texts(x.get("env", {}), dict)


def _write_down(home: Home, plan: Plan, before: dict) -> None:
    if not _is_entry(before):              # then nobody could promise to put it back
        raise MemdepotError("unavailable", f"what is registered in {plan.file} has a form that memdepot does not know. To take it out: {by_hand(plan.tool)}", "entry_unknown", file=plan.file, by_hand=by_hand(plan.tool))
    files.write_private(_journal(home), json.dumps({"home": str(home.folder), "tool": plan.tool, "file": plan.file, "entry": _plain(before), "new": list(plan.command)}), last=True)


def recover(home: Home) -> str:
    """The name of the tool whose old entry was put back, because a replacement was stopped in the middle. Before anything else is
    looked at: setup, disconnect, doctor and status do it."""
    if not _journal(home).exists():
        return ""
    with _alone(home) as alone:
        return _settle(home) if alone else ""                  # else it is not over yet


def _settle(home: Home) -> str:
    """What replacing.json says is over when the old entry or the approved one is there. When there is none, the old one comes
    back; then this returns the name of the tool. In every other case nothing is changed, and an error says what to do."""
    where = _journal(home)
    if (raw := files.read_private(where)) is None:
        return ""

    def by_a_person(code: str, why: str):
        raise MemdepotError("tool_failed", f"replacing an entry was stopped in the middle, and what was there before could not be put back: {why}."
                            f" It is written down in {where}. Put it back by hand if you want it, then delete that file", "not_put_back", why=code, file=str(where))
    try:
        said = json.loads(raw)
        kind = next(k for k in KINDS if k.id == said["tool"])
        if not _is_entry(said["entry"]) or not isinstance(said["new"], list) or not isinstance(said["file"], str):
            raise ValueError
    except (ValueError, KeyError, TypeError, StopIteration, RecursionError):
        by_a_person("form", "the file does not have the form that memdepot gives it")
    if not home.is_here(said.get("home")) or Path(said["file"]) != _file(kind.id):
        by_a_person("elsewhere", "it belongs to another home of memdepot, or to another configuration of the tool")
    path, back = Path(said["file"]), ""
    try:
        now = _registered(kind.id).get(NAME)
        if now is None:
            if kind.id == "codex":         # it replaces in one step, so this should never be; and we do not write its kind of file
                by_a_person("not_ours_to_write", "memdepot does not write that file itself")
            text = path.read_bytes() if path.exists() else None
            data = json.loads(text or b"{}")
            data["mcpServers"] = {**(data.get("mcpServers") or {}), NAME: said["entry"]}
            try:
                _put(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n", text)
            except MemdepotError as e:
                by_a_person(e.message.reason, e.message)
            back = kind.name
        elif list(_command(now)) == said["new"]:
            if not _options(now):
                home.keep_made(str(path), now)
        elif _plain(now) != said["entry"]:
            by_a_person("something_else", f"something else has been registered in {path} meanwhile, and that stays")
    except (ValueError, TypeError, AttributeError):
        by_a_person("file_unreadable", f"{path} cannot be read")
    except OSError as e:
        by_a_person("system", f"{path}: {e.strerror}")
    where.unlink(missing_ok=True)
    return back


def _run(command: tuple[str, ...], home: Home) -> None:
    try:
        done = subprocess.run(command, cwd=home.folder, stdin=subprocess.DEVNULL, capture_output=True, timeout=SECONDS)
    except subprocess.TimeoutExpired as e:
        raise MemdepotError("tool_failed", f"`{shown(command)}` did not end in {SECONDS} seconds", "tool_too_slow", command=shown(command), seconds=SECONDS) from e
    except OSError as e:
        raise MemdepotError("tool_failed", f"`{shown(command)}` could not be started: {e.strerror}", "tool_not_started", command=shown(command), why=str(e.strerror)) from e
    if done.returncode:
        raw = ANSI.sub("", (done.stderr or done.stdout).decode("utf-8", "replace"))
        said = raw.strip().splitlines()
        cleaned = masked.text(" ".join(said[-3:]))[:500]
        raise MemdepotError("tool_failed", f"`{shown(command)}` failed: {cleaned or 'it said nothing'}", "tool_refused", command=shown(command), said=cleaned)


def typed(command) -> str:
    """As one would type it. Only for our own command: somebody else's can hold a secret."""
    return subprocess.list2cmdline(command) if sys.platform == "win32" else shlex.join(command)


def shown(command) -> str:
    """For the screen."""
    return " ".join(x if masked.HIDDEN in x or "://" in x else typed([x]) for x in masked.words(command))


# ------------------------------------------------------------------ a note at the start of a session
@dataclass(frozen=True)
class HintPlan:
    tool: str
    action: str                        # nothing, add, remove
    file: str
    entry: dict = field(hash=False)
    decisions: bool = False            # afterwards: does the text of the decisions go along?
    reason: str = ""                   # with "nothing": on, off, unreadable
    there: str = ""                    # what is in the file now, as Tool.hint. "remove" also takes back the yes for the decisions: that may be all there is to do
    approval: str = ""


def _hint_entry(home: Home, kind: str) -> dict:
    command = (*program(), "hint", "--as", kind, "--home", str(home.folder))
    if sys.platform == "win32" and kind == "claude-code":        # which shell it would be is not known there: without one
        return {"type": "command", "command": command[0], "args": list(command[1:]), "timeout": 10}
    return {"type": "command", "command": typed(command), "timeout": 10}


def _hooks(path: Path) -> tuple[dict, list, bytes | None]:
    """The whole file, its groups for the start of a session, and its bytes. ValueError when it is not what we know."""
    raw = path.read_bytes() if path.exists() else None
    data = json.loads((raw or b"").decode("utf-8") or "{}")
    if not isinstance(data, dict) or not isinstance(hooks := data.get("hooks", {}), dict) or not isinstance(groups := hooks.get("SessionStart", []), list) \
            or not all(isinstance(g, dict) and isinstance(g.get("hooks", []), list) for g in groups):
        raise ValueError(path)
    return data, groups, raw


def _our_hints(home: Home, kind: str, made: dict) -> list[dict]:
    """The entries that are exactly what we have made for this home, or would make now."""
    return [x for x in (made.get(str(hint_file(kind))), _as_now(_hint_entry, home, kind)) if x and _leads_here(home, x)]


def _hint_state(home: Home, kind: str, made: dict) -> str:
    ours = _our_hints(home, kind, made)
    try:
        there = [h for g in _hooks(hint_file(kind))[1] for h in g.get("hooks", []) if h in ours]
    except (ValueError, OSError):
        return "unreadable"
    return "off" if not there else "on" if there == [_as_now(_hint_entry, home, kind)] else "old"


def other_notes(home: Home, tool: str) -> bool:
    """Is there a note of a memdepot that this home has not made, or that somebody has changed? To say so: it is left alone."""
    try:
        there = [h for g in _hooks(hint_file(tool))[1] for h in g.get("hooks", []) if h not in _our_hints(home, tool, home.made())]
    except (ValueError, OSError):
        return False
    return any("memdepot" in (words := json.dumps(h)) and "hint" in words for h in there)


def plan_hint(home: Home, tool: str, on: bool, decisions: bool | None = None) -> HintPlan:
    """A fixed sentence that says that there is a memory. No memory is in it, unless `decisions` was asked for: then the text of the
    current decisions goes along, for this tool alone. None: as it is now, and no when the note is new."""
    _, found = _find(home, tool, installed=on)
    if found.hint == "unreadable":         # nothing can be put in or taken out. What goes along can be taken back all the same
        on = on and not (found.decisions and decisions is False)
        there, told = on or not found.decisions, False
    else:
        told = on and (found.decisions and found.hint != "off" if decisions is None else decisions)
        there = found.hint == ("on" if on else "off") and told == found.decisions
    action = "nothing" if there else "add" if on else "remove"
    entry = _hint_entry(home, tool) if action == "add" else {}
    plan = HintPlan(tool, action, found.hint_file, entry, told, found.hint if action == "nothing" else "", found.hint)
    return replace(plan, approval=digest([tool, action, plan.file, entry, found.hint, told])[:32])


def set_hint(home: Home, plan: HintPlan) -> str:
    """Returns on or off."""
    with _changing(home, plan.tool, narrower=plan.action != "nothing" and not plan.decisions):
        return _set_hint(home, plan)


def _set_hint(home: Home, plan: HintPlan) -> str:
    now = _find(home, plan.tool, installed=False)[1]
    if plan.action != "nothing" and now.hint == "unreadable":
        raise MemdepotError("unavailable", f"{plan.file} cannot be read, so what is in it stays" + ("" if now.decisions else ". The text of your decisions does not go along any more"), "file_unreadable", file=plan.file)
    unread = plan.reason == "unreadable"
    if plan_hint(home, plan.tool, plan.action == "add" or plan.reason == "on" or unread, None if unread else plan.decisions) != plan:
        if (now.hint, now.decisions) == ({"add": "on", "remove": "off"}.get(plan.action), plan.decisions):
            return now.hint
        raise MemdepotError("changed", "this is not what was shown before; look again", "plan_changed")
    if plan.action == "nothing":
        return plan.reason
    path = Path(plan.file)
    data, groups, raw = _hooks(path)
    ours = _our_hints(home, plan.tool, home.made())
    if [h for g in groups for h in g.get("hooks", []) if h in ours] != ([plan.entry] if plan.action == "add" else []):
        kept = [{**g, "hooks": left} for g in groups if (left := [h for h in g.get("hooks", []) if h not in ours]) or not g.get("hooks") or set(g) != {"hooks"}]
        if plan.action == "add":
            kept.append({"hooks": [plan.entry]})
        hooks = {**data.get("hooks", {}), "SessionStart": kept}
        data["hooks"] = {k: v for k, v in hooks.items() if v or k != "SessionStart"}
        if not data["hooks"]:
            del data["hooks"]
        _put(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n", raw)
    home.keep_made(plan.file, plan.entry or None)
    if plan.decisions:
        home.tell_decisions(plan.tool, True)
    return "on" if plan.action == "add" else "off"


def _may_write(path: Path) -> None:
    """Somebody has said that this file stays as it is. Replacing it would not ask."""
    if path.exists() and (not path.stat().st_mode & 0o222 or not os.access(path, os.W_OK)):
        raise MemdepotError("unavailable", f"{path} is read-only and stays as it is. Make it writable, or change it yourself", "file_read_only", file=str(path))


def _put(path: Path, text: str, was: bytes | None) -> None:
    """In one step, at the end of a link, and with the mode it had. It is not our file, so it keeps the rights of its folder.
    `was` is what the new text was made from: when somebody else has written since, theirs stays."""
    path = path.resolve()
    _may_write(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    new = path.with_name(f"{path.name}.{secrets.token_hex(4)}")
    try:
        with open(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if path.exists():
            new.chmod(stat.S_IMODE(path.stat().st_mode))
        if (path.read_bytes() if path.exists() else None) != was:
            raise MemdepotError("changed", f"{path} was changed by another program just now; nothing was written. Look again", "file_changed_meanwhile", file=str(path))
        files.patiently(lambda: os.replace(new, path))
    except (OSError, MemdepotError):
        new.unlink(missing_ok=True)
        raise
