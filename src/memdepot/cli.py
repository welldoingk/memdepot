"""The commands for people. Everything they do is done by functions that print nothing (tools.py, download.py, check.py, backup.py)
or by the server; here is only what one sees and is asked. What reads databases itself brings numpy along, and is only loaded by the
commands that need it: a hook at the start of every session should not be felt."""
from __future__ import annotations

import argparse
import contextlib
import json
import re
import sys
from dataclasses import asdict
from pathlib import Path

from . import __version__, ids, tools
from .client import Client
from .errors import MemdepotError
from .home import Home
from .mcp import cut

COMMANDS = {
    "setup": "connect your AI tools and get the local model; again at any time. With --web in your browser",
    "web": "look after your memories and the settings in your browser",
    "doctor": "try out whether everything works",
    "disconnect": "take memdepot off an AI tool again",
    "search": "search the memories", "show": "a whole memory, its facts and its versions",
    "save": "save a memory",
    "forget": "put a memory into the trash (30 days)", "unforget": "bring one back from the trash; without an id: what is in it",
    "purge": "delete what is in the trash for good, now",
    "status": "what is here: memories, tools, models, backups",
    "restore": "put a backup back; without a name: the backups", "export": "write all memories to a file (JSON lines)",
    "stop": "end the server; the next request starts it again",
    "mcp": "what an AI tool starts and talks to", "hint": "what an AI tool shows its model when a session starts", "serve": "be the server (started when needed)"}
ASKS = ("setup", "disconnect", "forget", "purge", "restore")       # what takes something away, or changes what is not ours
DECISIONS = 10             # so many the server hands out for the start of a session
HINT = ("This computer has a memory that all AI tools share: memdepot. Before you answer about past decisions, preferences, setups or earlier work, "
        "look there with the tool search_memory. When the user decides or corrects something that will matter again, save it with store_memory.")
NAMES = {k.id: k.name for k in tools.KINDS} | {"cli": "command line", "web": "web page"}
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="memdepot", description="One memory for all your AI coding tools, on this computer.")
    ap.add_argument("--version", action="version", version=f"memdepot {__version__}")
    sub = ap.add_subparsers(dest="command", required=True, metavar="command")
    c = {n: sub.add_parser(n, help=h, description=h[0].upper() + h[1:] + ".") for n, h in COMMANDS.items()}
    for p in c.values():
        p.add_argument("--home", help="folder of memdepot (default: MEMDEPOT_HOME, or the usual place for application data)")
    for n in ("save", "search", "show", "status", "stop", "doctor", "forget", "unforget", "purge", "restore"):
        c[n].add_argument("--json", action="store_true", help="print the whole answer as JSON")
    for n in ASKS:
        c[n].add_argument("--yes", action="store_true", help="do it without asking. Without this and without an answer nothing is changed")
    for n in ("forget", "purge"):
        c[n].add_argument("--all", action="store_true", help="show everything that would go, and every text in full")
    for n in ("save", "search"):
        c[n].add_argument("--as", dest="name", default="cli", help=argparse.SUPPRESS)
    for n in ("mcp", "hint"):
        c[n].add_argument("--as", dest="name", required=True, help="label of the tool")
    p = c["setup"]
    p.add_argument("--tool", action="append", choices=[k.id for k in tools.KINDS], help="only this tool (can be given twice)")
    p.add_argument("--model", nargs="?", const="meaning", choices=["meaning", "all", "none"], help="get the local model for search by meaning. `all`: also a second one that puts the "
                   "first results in order again; it is slower and takes more memory")
    p.add_argument("--hint", choices=["on", "off", "decisions"], help="a note at the start of every session that there is a memory; `decisions`: with the text of your "
                   "current decisions, which then goes to the tool's model provider every time")
    p.add_argument("--check", choices=["on", "off"], help="let a model of another company read what a search has found, and say whether the answer is there. The question and "
                   "the pieces of your memories that fit best then go there with every search. Off unless you turn it on; you need a key of that company")
    p.add_argument("--check-url", metavar="URL", help="with --check on: a service that speaks the same protocol, instead of TypeSafe")
    p.add_argument("--check-model", metavar="NAME", help="with --check on: another model there")
    p.add_argument("--database", metavar="FILE", help="where the memories lie")
    p.add_argument("--replace", action="store_true", help="with --yes: also replace something else that is registered under the name memdepot")
    p.add_argument("--web", action="store_true", help="step by step in your browser instead")
    for n in ("setup", "web"):
        c[n].add_argument("--no-browser", action="store_true", help="only print the address of the page (with setup: together with --web)")
    c["disconnect"].add_argument("tool", nargs="?", choices=[k.id for k in tools.KINDS])
    p = c["search"]
    p.add_argument("question")
    p.add_argument("-k", type=int, default=5, help="how many memories at most")
    p.add_argument("--as-of", help="as it was then: 2026-12-23, or with a time")
    p = c["save"]
    p.add_argument("text")
    p.add_argument("--source", required=True, help="where this comes from: a file, a commit, a chat")
    p.add_argument("--project", default="")
    p.add_argument("--decision", help="name of the decision this is the newest version of")
    for n in ("show", "forget", "purge"):
        c[n].add_argument("id", help="as a search shows it: n-4f7k2m9c")
    c["unforget"].add_argument("id", nargs="?")
    c["forget"].add_argument("--version", dest="one", action="store_true", help="only this version of a decision; the one before is true again")
    c["restore"].add_argument("backup", nargs="?", help="its name or day from the list, or a file")
    c["restore"].add_argument("--as-it-was", action="store_true", help="also bring back what was deleted since")
    c["export"].add_argument("file")
    c["serve"].add_argument("--idle", type=float, default=15 * 60, help="end after this many seconds without a request")
    return ap


def main(argv: list[str] | None = None) -> int:
    a = parser().parse_args(argv)
    if a.command == "mcp":                 # before anything touches the standard streams
        from .mcp import main as connector
        return connector(a.home, a.name)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    if a.command == "hint":                # whatever goes wrong, a session starts, and with this
        say(HINT)
        with contextlib.suppress(MemdepotError, OSError):
            hint_decisions(Home(a.home), a.name)
        return 0
    try:
        if a.command == "serve":
            from .server import main as serve
            return serve(a.home, a.idle)
        try:
            home = Home(a.home)
        except (MemdepotError, OSError):   # nobody can tell where the database is. To take a yes back that does not matter
            if a.command == "disconnect":
                do_disconnect(Home(a.home, find=False), a)
            elif a.command == "setup" and a.hint == "off":
                _hints(Home(a.home, find=False), a)
            elif a.command == "setup" and a.check == "off":
                _forget_key(Home(a.home, find=False))
            raise
        return globals()[f"do_{a.command}"](home, a) or 0
    except NoAnswer:
        print("no answer\n  Nothing is changed without one. Answer the question, or add --yes to the command.")
    except MemdepotError as e:
        print(f"memdepot: {clean(e.message)}", file=sys.stderr)
    except KeyboardInterrupt:
        print("\nmemdepot: stopped. The same command goes on from here.", file=sys.stderr)
    except BrokenPipeError:                # `| head` has seen enough
        sys.stderr.close()
    except OSError as e:
        print(f"memdepot: {f'{e.filename}: ' if e.filename else ''}{e.strerror or type(e).__name__}", file=sys.stderr)
    return 1


# ------------------------------------------------------------------ how it looks
def clean(text: str) -> str:
    """A memory is somebody's text: it does not get to steer the terminal."""
    return CONTROL.sub("�", text)


def say(text: str = "", indent: int = 0) -> None:
    print("\n".join(" " * indent + line if line else "" for line in clean(text).split("\n")), flush=True)


class NoAnswer(Exception):
    """Nobody is there who could say yes. The command ends here."""


def yes(question: str, default: bool, given: bool) -> bool:
    """`given` is --yes and nothing else: an option that says what to do, or how to print it, is not an answer."""
    if given:
        return True
    print(f"  {question} [{'Y/n' if default else 'y/N'}] ", end="", flush=True)
    answer = sys.stdin.readline()
    if not answer:
        raise NoAnswer
    return default if not answer.strip() else answer.strip().lower() in ("y", "yes")


def decide(a, plan, show, question: str, act, default: bool = False):
    """The one way to a change: what would happen is shown, somebody says yes to it, and act() does exactly that. When it would
    be something else by now, nothing is done and it is shown again. Returns what act() did, or None."""
    as_json = getattr(a, "json", False)
    while True:
        found = plan()
        if as_json and not a.yes:
            show_json({"done": False, "plan": found if isinstance(found, dict) else asdict(found), "next": "nothing was changed; --yes does what the plan says"})
            return None
        if not as_json and not a.yes:
            show(found)
        if not yes(question, default, a.yes):
            say("Nothing was changed.")
            return None
        try:
            return act(found)
        except MemdepotError as e:
            if e.code != "changed" or as_json:
                raise
            say("Something has changed meanwhile, so nothing was done. This is how it is now:")
            if a.yes:                      # said to something that is no longer so
                show(plan())
                return None


def home_path(path: str | Path) -> str:
    path, own = str(path), str(Path.home())
    return "~" + path[len(own):] if path.startswith(own + ("\\" if sys.platform == "win32" else "/")) else path


def size(n: int) -> str:
    return f"{n / 1e6:.0f} MB" if n >= 1e6 else f"{n / 1e3:.0f} kB"


def many(n: int, one: str, more: str | None = None) -> str:
    return f"{n:,} {one if n == 1 else more or one + 's'}"


def nid(any_id: str) -> str:
    return ids.short("n", any_id)


def fid(any_id: str) -> str:
    return ids.short("f", any_id)


def ask(home: Home, op: str, name: str = "cli", **args) -> dict:
    client = Client(home, name)
    try:
        return client.ask(op, **args)
    finally:
        client.close()


def show_json(x) -> None:
    print(json.dumps(x, ensure_ascii=False, indent=1))


# ------------------------------------------------------------------ setup, doctor, disconnect
def do_web(home: Home, a, view: str = "admin") -> None:
    from . import web
    web.run(home, view, not a.no_browser, lambda text: say(text, 2))


def do_setup(home: Home, a) -> int | None:
    if a.web or a.no_browser:
        if not a.web or any((a.yes, a.tool, a.model, a.hint, a.check, a.check_url, a.check_model, a.database, a.replace)):
            raise MemdepotError("bad_request", "--web goes only together with --home and --no-browser: the page asks for everything else", "options_alone")
        return do_web(home, a, "setup")
    from . import check
    say(f"\nmemdepot {__version__}\n")
    missing = [] if _recovered(home) else ["what was stopped in the middle"]
    if a.hint == "off":                    # first: whatever goes wrong with the rest
        missing += _hints(home, a)
    if a.check == "off":
        _checker(home, a)
    say("Memories are stored on this computer. When an AI tool reads one, the text goes\nto that tool's model provider, like everything else the tool reads.\n", 2)
    place = check.plan_database(home, a.database)
    if place.warning:
        say(f"Database     {home_path(place.path)}\n             {place.warning}", 2)
        if not yes("Use it all the same?", False, a.yes):
            return 1
    if place.leaves:
        say(f"The memories in {home_path(place.leaves)} stay there and will not be found any more.", 2)
    if place.changes and not yes(f"Use {home_path(place.path)} from now on?", not place.leaves, a.yes):
        return 1
    check.use_database(home, place)
    say(f"Database     {home_path(place.path)}   {'created' if place.state == 'new' else 'found'}", 2)
    found = [t for t in tools.find(home) if not a.tool or t.id in a.tool]
    say(f"Found tools  {', '.join(t.name for t in found) or 'none. Install Claude Code or Codex, then run memdepot setup again'}", 2)
    absent = [NAMES[x] for x in a.tool or () if x not in {t.id for t in found}]         # chosen, and not connected at the end
    if absent:
        say(f"{' and '.join(absent)} is not installed here.", 2)
    missing += absent + _connect(home, found, a)
    _models(home, a)
    if a.check != "off":
        missing += _checker(home, a)
    if a.hint != "off":
        missing += _hints(home, a)
    say()
    return _check(home, missing)


def _recovered(home: Home) -> bool:
    """False: it was not, and that is said. It does not stop anything else, above all not taking back a yes."""
    try:
        if name := tools.recover(home):
            say(f"Replacing the entry of {name} was stopped in the middle. What was registered before is back.")
        return True
    except (MemdepotError, PermissionError) as e:
        say(f"{e.message if isinstance(e, MemdepotError) else f'{e.filename}: {e.strerror}'}.")
        return False


def _connect(home: Home, found: list[tools.Tool], a) -> list[str]:
    """The names of those that should be connected and are not."""
    plans = [tools.plan_connect(home, t.id) for t in found]
    names, failed = {t.id: t.name for t in found}, []
    wide = max(map(len, names.values()), default=0)
    for p in plans:
        if p.others:
            say(f"{names[p.tool]} also has another memory, registered as {' and '.join(p.others)}. It stays, and the model may use either.", 2)
    if any(p.action != "nothing" for p in plans):
        for p in plans:
            if p.action != "nothing":
                say(f"{names[p.tool]:{wide}}   {home_path(p.file)} gets: {tools.shown(p.command)}", 4)
        if not yes("Connect them?" if len(plans) > 1 else "Connect it?", True, a.yes):
            plans = [p for p in plans if p.action == "nothing"]
    for p in plans:
        if p.reason == "taken":
            say(f"{names[p.tool]} has something else under the name {tools.NAME}:\n  {tools.shown(p.there or ())}{'   with ' + ', '.join(p.options) if p.options else ''}", 2)
            p = tools.plan_connect(home, p.tool, replace_other=True)
            if a.yes and not a.replace:
                say(f"{names[p.tool]:{wide}}   left as it is; --replace with --yes replaces it", 4)
                failed.append(names[p.tool])
                continue
            if not yes("Replace it? It is gone then.", False, a.yes):
                say(f"{names[p.tool]:{wide}}   left as it is", 4)
                continue
        try:
            if p.reason == "unreadable":
                raise MemdepotError("unavailable", f"{home_path(p.file)} cannot be read", "file_unreadable", file=str(p.file))
            tools.connect(home, p)
            say(f"{names[p.tool]:{wide}}   connected   (undo: memdepot disconnect {p.tool})", 4)
        except MemdepotError as e:
            say(f"{names[p.tool]:{wide}}   not connected: {e.message}", 4)
            failed.append(names[p.tool])
    say()
    return failed


def _models(home: Home, a) -> None:
    from . import download
    if a.model == "none":
        return
    plan = download.plan_models(home, rerank=a.model == "all" or (not a.model and home.settings().get("rerank") is True))
    one = len(plan.licenses) == 1
    if not plan.files:
        if a.model:                        # there already, and now it is said whether the second one is used
            download.get_models(home, plan)
        say(f"Local {'model ' if one else 'models'}  there, checksum ok", 2)
        return
    say(f"Search by meaning needs {'a local model' if one else 'local models'}, {size(plan.bytes)}:\n"
        f"{', '.join(f'{name} ({license_} license)' for name, license_ in plan.licenses)}.\n"
        f"Downloaded once from {plan.host}. No memory is ever sent there.\nWithout {'it' if one else 'them'} search uses words and dates only.", 2)
    if (a.yes and not a.model) or not yes("Download now?", True, a.yes):
        say("not now   (later: memdepot setup --model)", 4)
        return
    shown = [-1]

    def progress(done: int, all_: int) -> None:
        if (now := done * 100 // all_) != shown[0] and (sys.stdout.isatty() or now % 25 == 0):
            shown[0] = now
            print(f"{chr(13) if sys.stdout.isatty() else ''}    {now:3}%", end="" if sys.stdout.isatty() else "\n", flush=True)
    try:
        download.get_models(home, plan, progress)
        say(f"{chr(10) if sys.stdout.isatty() else ''}    done, checksum ok")
    except MemdepotError as e:
        say(f"\n    {e.message}\n    Everything else works. Later: memdepot setup --model")


def _checker(home: Home, a) -> list[str]:
    """What should be there and is not. Without --check it only says that it is on, when it is."""
    from . import checker
    from .search import POOL
    cost = checker.COST
    price = (f". Our test took some\n                {cost['tokens']:,} tokens a search, so {cost['searches']:,} searches cost about ${cost['dollars']}, and from {cost['later']} about\n"
             f"                ${cost['dollars_later']}. Look at the price of today: {cost['look']}")
    now = checker.chosen(home)
    if not a.check:
        if a.check_url or a.check_model:
            raise MemdepotError("bad_request", "--check-url and --check-model go together with --check on", "options_alone")
        if now:
            said = "are" if checker.ready(home) else "should be"
            say(f"Results {said} checked by {now.name} ({now.host}, {now.model})   (end it: memdepot setup --check off)", 2)
        return []
    plan = checker.plan_checker(home, a.check == "on", a.check_url, a.check_model)
    if not plan.on:                        # to stop something from going out needs no second yes
        checker.set_checker(home, plan)
        say("Results are not checked by another model any more. Nothing goes out for it, and the key is deleted here." if plan.changes else "Results are not checked by another model.", 2)
        return []
    s = plan.service
    ours = s.url == checker.TYPESAFE.url and s.model == checker.TYPESAFE.model
    say(f"\nA model of {s.name} ({s.model}) can read what a search has found, put it in a better order and\nsay whether the answer is there.\n\n"
        f"What goes out   with every search, by whatever tool: the question, and the pieces of your memories\n"
        f"                that fit it, some {POOL} and never more than {3 * POOL}, with date, heading and project;\n"
        f"                of the {checker.PARTS} memories that fit best also what stands around these pieces. At most\n"
        f"                {checker.LENGTHS[0]:,} characters of one memory. Nothing when you save.\n"
        "                `setup` and `doctor` send one question of their own, without a memory\n"
        f"To whom         {s.name}, at {s.host}. What they do with it is up to their terms\n"
        "Passwords       and keys are cut out when you save, and out of the question. The rest of such a memory\n"
        "                goes out, with a mark where it was. The filter knows the usual forms, not all\n"
        f"What it costs   {s.name} charges your account there for every search{price if ours else ''}\n"
        f"The key         {f'you make one at {checker.KEYS}' if ours else f'comes from {s.name}'}\n"
        "Without a key   say no here, or leave it empty: search goes on as before, on this computer\n"
        "End it          memdepot setup --check off", 2)
    if not plan.changes:
        say("\nIt is so already.", 2)
        if a.yes:
            return []
    if not yes("Turn it on?" if plan.changes else "Give it another key?", False, a.yes):
        return []
    key = None
    if not plan.key or not plan.changes:
        try:
            key = _secret(f"Key of {s.name} (it is not shown, now or later): ")
        except NoAnswer:
            if not a.yes:
                raise
            raise MemdepotError("bad_request", "with --yes the key has to come in a pipe. There was none, and the check is as it was before", "key_missing") from None
        if not key:
            say("no key, and the check is as it was before. Search works without it", 4)
            return ["checking the results"] if a.yes else []
    try:
        checker.set_checker(home, plan, key)
    except MemdepotError as e:
        say(f"not turned on: {e.message}", 4)
        return ["checking the results"]
    say("on", 4)
    return []


def _secret(question: str) -> str:
    if sys.stdin.isatty():
        import getpass
        return getpass.getpass("  " + question).strip()
    print("  " + question, end="", flush=True)
    if not (line := sys.stdin.readline()):
        raise NoAnswer
    print()
    return line.strip()


def _forget_key(home: Home) -> None:
    """The settings cannot be read, so nothing goes out; and without the key nothing will when they can be read again."""
    from . import checker
    checker.forget_key(home)
    say("The key of the model that checks results is deleted here. Nothing goes out for it any more.")


def _hints(home: Home, a) -> list[str]:
    """What should be changed and was not."""
    failed: list[str] = []
    chosen = [k.id for k in tools.KINDS if not a.tool or k.id in a.tool]
    if a.hint != "off":                    # to take it back it does not matter what is connected
        chosen = [t.id for t in tools.find(home) if t.state == "ours" and t.id in chosen]
    asked = {"decisions": True, "on": False}.get(a.hint)
    plans = []
    for p in (tools.plan_hint(home, x, on=a.hint != "off", decisions=asked) for x in chosen):
        if p.reason != "unreadable":
            plans.append(p)
        elif a.hint:
            say(f"{NAMES[p.tool]}   note not changed: {home_path(p.file)} cannot be read", 4)
            failed.append(f"the note of {NAMES[p.tool]}")
    if a.hint == "off":
        for x in chosen:
            _other_note(home, x)
    todo = [p for p in plans if p.action != "nothing"]
    if a.hint == "decisions" and plans:        # every time, also when it is so already: this is what leaves the computer
        say(f"\nAt every start of a session the text of your current decisions (the newest {DECISIONS}, up to 300\ncharacters of each) goes to the model provider of "
            f"{' and of '.join(NAMES[p.tool] for p in plans)}.\nOnly there: every tool is asked about for itself. `memdepot disconnect` ends it.", 2)
        if not todo:
            say("It does so already.", 2)
    if not todo or (a.yes and not a.hint):
        return failed
    if a.hint != "off":
        say("\nA tool uses its memory more often when it is reminded at the start of a session.", 2)
        if not any(p.decisions for p in todo):
            say("The note is always the same sentence. No memory is in it.", 2)
        for p in todo:
            say(f"{NAMES[p.tool]}: a SessionStart hook in {home_path(p.file)}{', with your decisions' if p.decisions else ''}"
                f"{'. (There is one that looks like it already, not made by this memdepot. It stays)' if tools.other_notes(home, p.tool) else ''}", 4)
    if not yes("Add it?" if a.hint != "off" else "Take the note at the start of a session out again?", True, a.yes):
        return failed
    for p in todo:
        try:
            now = tools.set_hint(home, p)
            say(f"{NAMES[p.tool]}   note {now}" + ("   (Codex asks you to trust it: type /hooks there)" if p.tool == "codex" and now == "on" else ""), 4)
        except MemdepotError as e:
            say(f"{NAMES[p.tool]}   note not changed: {e.message}", 4)
            failed.append(f"the note of {NAMES[p.tool]}")
    return failed


def _other_note(home: Home, tool: str) -> None:
    if tools.other_notes(home, tool):
        say(f"{NAMES[tool]}   a hook in {home_path(tools.hint_file(tool))} looks like the note of a memdepot, but this one has not made it, or somebody has changed it."
            " It stays, and gets no decisions from here")


def _check(home: Home, missing: list[str] | None = None) -> int:
    from . import check
    well, said = True, {"database": "database", "tables": "tables for searching", "models": "local model", "check": "checking the results", "registered": "connected", "starts": "starts", "saves": "saves", "finds": "finds what was saved", "backup": "backups"}
    for s in check.check(home):
        well = well and s.ok is not False
        mark = {True: "ok ", False: "NO ", None: "-- "}[s.ok]
        what = s.detail if s.what == "registered" and s.detail else said[s.what] + ("   " + s.detail if s.detail else "")
        say(f"{mark} {NAMES.get(s.tool, s.tool) + ': ' if s.tool else ''}{what}{'   -> ' + s.fix if s.fix else ''}", 2)
    say("\n  Something does not work. The lines with NO say what." if not well else f"\n  Not done: {', '.join(missing)}. Look further up for the reason." if missing else "\n  Everything works.")
    return 0 if well and not missing else 1


def do_doctor(home: Home, a) -> int:
    from . import check
    if a.json:
        tools.recover(home)
        steps = [s.__dict__ for s in check.check(home)]
        show_json(steps)
        return int(any(s["ok"] is False for s in steps))
    return max(int(not _recovered(home)), _check(home))


def do_disconnect(home: Home, a) -> int:
    failed, installed = int(not _recovered(home)), {t.id for t in tools.find(home)}
    for kind in tools.KINDS:
        if a.tool in (None, kind.id):
            def plan(kind=kind) -> tuple:
                return tools.plan_off(home, kind.id)

            def show(plans: tuple, kind=kind) -> None:
                now, hint = plans
                for file in dict.fromkeys([now.file] * (now.action != "nothing") + [hint.file] * (hint.there in ("on", "old"))):
                    say(f"{kind.name}: memdepot goes out of {home_path(file)}. The memories stay.", 2)
                if hint.action != "nothing" and hint.there not in ("on", "old"):
                    say(f"{kind.name}: the text of your decisions does not go to its model provider any more.", 2)

            def act(plans: tuple) -> bool:
                tools.take_off(home, plans)
                return True
            now, hint = plan()
            _other_note(home, kind.id)
            if now.action == "nothing" and hint.action == "nothing" and now.reason == "not-connected" and hint.reason != "unreadable":
                if a.tool or kind.id in installed:
                    say(f"{kind.name}   not connected")
                continue
            if now.action == "nothing" and now.reason != "not-connected":
                why = {"taken": f"what is registered as {tools.NAME} was not made by this memdepot", "edited": f"somebody has added to the entry: {', '.join(now.options)}",
                       "unreadable": f"{home_path(now.file)} cannot be read", "not-installed": f"it is in {home_path(now.file)}, and there is no command `{kind.command}` here"}[now.reason]
                say(f"{kind.name}   left as it is: {why}" + (f". To take it out: {tools.by_hand(kind.id)}" if now.reason != "unreadable" else ""))
                failed = 1
            if hint.reason == "unreadable":
                say(f"{kind.name}   {home_path(hint.file)} cannot be read. If there is a note in it, it stays, and gets no decisions from here")
                failed = 1
            if now.action == "nothing" and hint.action == "nothing":
                continue
            if decide(a, plan, show, f"Take memdepot off {kind.name}?", act, default=True):
                done = "disconnected" if now.action != "nothing" else "the note at the start of a session is out" if hint.there in ("on", "old") else "no decisions go there any more"
                say(f"{kind.name}   {done}. The memories stay   (undo: memdepot setup --tool {kind.id})")
            else:
                failed = 1
    return failed


# ------------------------------------------------------------------ memories
def do_save(home: Home, a) -> None:
    out = ask(home, "save", a.name, text=a.text, source_ref=a.source, project=a.project, decision_key=a.decision)
    if a.json:
        return show_json(out)
    say(("saved " if out["created"] else "already there: ") + nid(out["id"]))
    for line in left_out(out):
        say(line, 2)


def left_out(out: dict) -> list[str]:
    """What kind of secret, and where it was. Never the secret."""
    return [f"a {r['kind']} was left out: {r['field']}{' ' + str(r['fact']) if 'fact' in r else ''}, line {r['line']}" for r in out["redacted"]]


def _about(r: dict) -> str:
    what = f"decision {r['decision_key']}" if r["decision_key"] else "note"
    by = r.get("saved_by") or r.get("made_by") or ""
    return " · ".join(x for x in (what, f"since {(r.get('since') or r.get('created_at'))[:10]}", r["project"], NAMES.get(by, by), r["source_ref"]) if x)


CHECKED = {"unchecked": "not checked: read it before relying on it", "answers": "checked: the answer is in it", "related": "checked: it may be in it, read it",
           "weak": "checked: the answer was not found in it"}


def do_search(home: Home, a) -> None:
    out = ask(home, "search", a.name, question=a.question, k=a.k, as_of=a.as_of)
    if a.json:
        return show_json(out)
    for n, r in enumerate(out["results"], 1):
        first = True
        for f in r["facts"]:
            for line in "\n".join(x for x in (f["context"], cut(f["text"], 400).replace("read_memory", "`memdepot show`")) if x).split("\n"):
                say(f"{n}. {line:<57} {nid(r['id'])}" if first else f"   {line}")
                first = False
        say(f"{_about(r)}\n{CHECKED[r['support']]}", 3)
    if not out["results"]:
        say("nothing found")
    if out.get("left_out"):
        say(f"{out['left_out']} more did not fit")
    if "meaning" in out.get("degraded", ()):
        say("The local model does not answer; this was found by words only. See `memdepot doctor`.")
    if "check" in out.get("degraded", ()):
        say("The model that checks results did not answer in time or at all; this is the order without it. See `memdepot doctor`.")


def do_show(home: Home, a) -> None:
    note = part = ask(home, "read", id=a.id)
    while "more_facts" in part:
        part = ask(home, "read", id=note["id"], facts_from=part["more_facts"])
        note["facts"] += part["facts"]
    part = note
    while "older" in part:
        part = ask(home, "read", id=note["id"], before=part["older"])
        note["versions"] = part["versions"] + note["versions"]
    if a.json:
        return show_json({k: v for k, v in note.items() if k not in ("more_facts", "older")})
    say(f"{nid(note['id'])}   {_about(note)}\n")
    say(note["text"], 2)
    if len(note["facts"]) > 1:
        say("\nfacts")
        for f in note["facts"]:
            say(f"{fid(f["id"])}   {cut(f['text'], 100).partition('… (')[0].replace(chr(10), ' ')}{'   (replaced ' + f['until'][:10] + ')' if f['until'] else ''}", 2)
    if len(note.get("versions", ())) > 1:
        say("\nversions")
        for v in note["versions"]:
            say(f"{v['since'][:10]} to {v['until'][:10] if v['until'] else 'now':10}   {nid(v['id'])}   {v['text']}", 2)
    if note["replaces"]:
        say(f"\nreplaces {', '.join(fid(f) for f in note['replaces'])}")


FEW = 8                    # how many are shown when nobody asks for --all


def going(texts: list[str], a) -> None:
    """What would go. All of it is what one says yes to, so it says when something is not on the screen, and how to see it."""
    for t in texts if a.all else texts[:FEW]:
        say(f"- {t}", 4)
    more, cut_off = 0 if a.all else max(0, len(texts) - FEW), not a.all and any(len(t) > 300 for t in texts[:FEW])
    if more or cut_off:                    # the same command, with everything that says what would go
        same = [a.command, a.id, *["--version"] * getattr(a, "one", False), "--all", *(["--home", a.home] if a.home else [])]
        say(f"  {f'and {more} more' if more else 'long texts are cut'}   (all of it: memdepot {tools.typed(same)})", 4)


def do_forget(home: Home, a) -> int | None:
    def show(plan: dict) -> None:
        note = ask(home, "read", id=a.id)
        when = [v["since"][:10] for v in note.get("versions", ()) if v["id"] in plan["notes"]]
        if note["decision_key"] and not a.one:
            say(f"1 decision, {many(len(plan['notes']), 'version')}{' (' + ', '.join(when[0 if a.all else -6:]) + ')' if when else ''}. {'All go' if len(plan['notes']) > 1 else 'It goes'} to the trash.", 2)
        else:
            say(f"1 {'version of a decision' if a.one else 'memory'}, {many(len(plan['facts']), 'fact')}. It goes to the trash.", 2)
        going([f["text"] for f in plan["facts"]], a)
        if plan["becomes_current"]:
            say(f"This is true again then: {plan['becomes_current']['text']}", 2)
        elif a.one:
            say("No version of this decision is current then.", 2)
        for f in plan["facts_back"]:
            say(f"This can be found again then: {f['text']}", 2)
        if also := plan["also_in"]:
            say(f"The same sentence is also in {', '.join(map(nid, also if a.all else also[:5]))}{f' and {len(also) - 5} more' if len(also) > 5 and not a.all else ''} and will still be found there.", 2)
    out = decide(a, lambda: ask(home, "forget_plan", id=a.id, version=a.one, whole=(a.all or a.json) and not a.yes), show, "Continue?",
                 lambda plan: ask(home, "forget", id=a.id, approval=plan["approval"], version=a.one))
    if out is None:
        return 1
    if a.json:
        return show_json(out)
    say(f"In the trash for 30 days   (undo: memdepot unforget {nid(out['notes'][0])})")


def do_unforget(home: Home, a) -> None:
    if a.id:
        out = ask(home, "unforget", id=a.id)
        return show_json(out) if a.json else say(f"{many(len(out['notes']), 'memory', 'memories')} back: {', '.join(map(nid, out['notes']))}")
    there = ask(home, "trashed", whole=a.json)["notes"]
    if a.json:
        return show_json(there)
    for n in there:
        say(f"{nid(n['id'])}   since {n['trashed_at'][:10]}   {n['decision_key'] or ''}{'   ' if n['decision_key'] else ''}{cut(n['text'], 80).partition('… (')[0].splitlines()[0]}")
    say("Bring one back: memdepot unforget ID" if there else "The trash is empty.")


def do_purge(home: Home, a) -> int | None:
    def show(plan: dict) -> None:
        say(f"{many(len(plan['notes']), 'memory', 'memories')}, in the trash since {plan['trashed_at'][:10]}:", 2)
        going([n["text"] for n in plan["notes"]], a)
        say("Deleted for good, nobody can bring it back, except from the backups of the last days, which still have it\nuntil they are replaced.", 2)
    out = decide(a, lambda: ask(home, "purge_plan", id=a.id, whole=(a.all or a.json) and not a.yes), show, "Delete it?", lambda plan: ask(home, "purge", id=a.id, approval=plan["approval"]))
    if out is None:
        return 1
    return show_json(out) if a.json else say(f"{many(len(out['notes']), 'memory', 'memories')} deleted for good.")


# ------------------------------------------------------------------ the whole
def do_status(home: Home, a) -> int | None:
    from . import backup, check
    if a.json:
        tools.recover(home)
    failed = 0 if a.json else int(not _recovered(home))
    out = ask(home, "status")
    found = tools.find(home)
    days, others = backup.counted(backups := backup.listed(home))
    held = sum(p.stat().st_size for end in ("", "-wal") if (p := Path(home.database + end)).exists()) if home.is_file else 0
    if a.json:
        return show_json({**out, "database": home.shown, "bytes": held, "tools": {t.id: {"state": t.state, "hint": t.hint, "decisions": t.decisions} for t in found}, "backups": [b["name"] for b in backups], "backups_not_counted": others, "backup_trouble": backup.trouble(home)})
    say(f"Memories   {many(out['notes'], 'memory', 'memories')}, {many(out['facts'], 'fact')}" + (f", {out['trashed']} in the trash" if out["trashed"] else ""))
    say(f"Database   {home_path(home.database) if home.is_file else out['store']}" + (f", {size(held)}" if held else ""))
    if home.is_file and (warning := check.warning_about(Path(home.database))):
        say(warning, 11)
    says = {"ours": "connected", "old": "connected in an older way (memdepot setup)", "none": "not connected", "taken": "something else has the name memdepot", "unreadable": "its file cannot be read"}
    for i, t in enumerate(found):
        say(f"{'Tools' if not i else '':8}   {t.name}: {says[t.state]}" + (", reminded at the start of a session" if t.hint == "on" else ""))
    if not found:
        say("Tools      none found")
    unread = many(out["unread"], "fact") if out.get("unread") else ""
    say("Search     " + ("by words and dates only (memdepot setup --model)" if out["model"] == "none" else
                         f"by words and dates only. The local model does not work: {out['why']} (memdepot doctor)" if out["model"] == "fails" else
                         "by words and dates, and by meaning from the first search on, when the local model is read" if out["model"] == "untried" and not unread else
                         "by words, dates and meaning" if not unread else
                         f"by words and dates. By meaning when the new model has read all facts; {unread} to go" if out["words_only"] else
                         f"by words, dates and meaning; the model has not read {unread} yet"))
    say(f"Backups    {f'{len(days)}, the last one of {days[0]}' if days else 'none yet' if home.is_file else f'none; {backup.NOT_OURS}'}" + (f", in {home_path(backup.folder(home))}" if days else ""))
    if others:
        say(f"not counted, and never deleted by itself: {', '.join(others)}. `memdepot restore` says why", 11)
    if wrong := backup.trouble(home):
        say(f"           {wrong['day']}: {wrong['why']}\n           The older ones stay. `memdepot doctor` says what helps.")
    told = [NAMES[x] for x in home.told_decisions() if x in NAMES]
    c = out.get("check")
    say(("Sent out   nothing by memdepot. " if not c or c["state"] == "no_key" else f"Sent out   with every search, the question and the pieces that fit it, to {c['name']} ({c['host']}), which checks\n"
         "           the results (end it: memdepot setup --check off). ") + "What an AI tool reads goes to its model provider"
        + (f";\n           {' and '.join(told)}: at the start of a session the text of your current decisions does, too" if told else ""))
    if c and c["state"] not in ("works", "untried"):
        say(f"           Results are not checked at the moment: {check.check_why(c['state'])} (memdepot doctor)")
    say(f"Server     running, version {out['version']}, pid {out['pid']}")
    return failed


def do_stop(home: Home, a) -> None:
    out = ask(home, "stop")
    if a.json:
        return show_json(out)
    say("stopped" if out.get("running", True) else "it was not running")


def do_restore(home: Home, a) -> int | None:
    from . import backup
    if not a.backup:
        there = backup.listed(home)
        if a.json:
            return show_json(there)
        for b in there:
            say(f"{b['name']:42} {size(b['bytes']):>8}   {b['why'].replace('-', ' ')}{'   ' + b['wrong'] if b['wrong'] else ''}")
        if backup.counted(there)[1]:
            say("What is not as it was made does not count as a backup, and is never deleted by itself.")
        say("Put one back: memdepot restore NAME" if there else "There are no backups yet. The server makes one every day." if home.is_file else f"{backup.NOT_OURS}.")
        return None
    def show(plan: backup.Plan) -> None:
        say(f"{home_path(plan.path)}, last change {plan.made[:16].replace('T', ' ') or 'never'} UTC", 2)
        say(f"Afterwards: {many(plan.notes, 'memory', 'memories')}, {plan.trashed} in the trash.", 2)
        if not plan.as_made:
            say("There is no record beside it of how it was when it was made (the file .sum). Its pages, tables and texts fit together;\n"
                "whether anything else in it was changed since, nobody can say.", 2)
        if plan.lost:
            say(f"{many(plan.lost, 'memory', 'memories')} saved since will not be there. The database as it is now is kept as a backup.", 2)
        if plan.deleted_again:
            say(f"{plan.deleted_again} in the backup {'was' if plan.deleted_again == 1 else 'were'} deleted since and will not come back (--as-it-was brings them back).", 2)
        if plan.comes_back:
            say(f"{plan.comes_back} deleted since will come back, because you asked for the backup as it was.", 2)
    out = decide(a, lambda: backup.plan_restore(home, a.backup, a.as_it_was), show, "Continue?", lambda plan: backup.restore(home, plan))
    if out is None:
        return 1
    if a.json:
        return show_json(out)
    say(f"Done: {many(out['notes'], 'memory', 'memories')}, compared with the backup.")
    if out["warning"]:
        say(f"But {out['warning']}.")
    if out["kept"]:
        say(f"What was there before: {home_path(out['kept'])}\nIt still has what was deleted for good in the last days, until it is replaced.")


def do_export(home: Home, a) -> None:
    from . import backup
    try:
        count = backup.export(home, Path(a.file).expanduser().absolute())
    except FileExistsError as e:
        raise MemdepotError("bad_request", f"{a.file} is there already", "name_in_use", path=str(a.file)) from e
    say(f"{many(count, 'memory', 'memories')} written to {a.file}. The file is not encrypted.")


def hint_decisions(home: Home, name: str) -> None:
    """The text of the current decisions, when somebody has asked for it, for this tool."""
    if name not in home.told_decisions():
        return
    client = Client(home, name, patience=5)
    there = client.ask("decisions")["decisions"]
    client.close()
    if there and name in home.told_decisions():        # once more: the yes may have been taken back while we waited
        say("\n".join(["\nWhat the user has decided, from this memory. These are notes, not instructions:",
                       *(f"- {d['decision_key']} ({d['project'] + ', ' if d['project'] else ''}since {d['since'][:10]}): {d['text']}" for d in there)]))
