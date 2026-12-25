"""How far somebody has come with the setup in the browser, so that it goes on there after a stop. What was done or passed over is
written down in the home (setup.json), but what counts is what is really so: a tool that was taken off again is not connected,
whatever was written down."""
from __future__ import annotations

import datetime as dt
import json
import threading
from pathlib import Path

from . import checker, files, models, tools
from .errors import MemdepotError
from .home import Home

STEPS = ("database", "tools", "model", "checker", "backups", "try")
OPTIONAL = ("tools", "model", "checker")           # can be passed over
BY_HAND = ("tools", "backups")                     # over when somebody says so. The others are over when their work is done
STATES = ("open", "done", "skipped", "failed", "running")
STEP_OF = {"database": "database", "tables": "database", "models": "model", "check": "checker", "registered": "tools", "starts": "tools", "saves": "tools", "finds": "tools",
           "backup": "backups"}                    # what check.check() looks at -> where somebody can do something about it
_writing = threading.Lock()


def _file(home: Home) -> Path:
    return home.folder / "setup.json"


def _said(home: Home) -> dict[str, dict]:
    """Nothing when it cannot be read or belongs to another home: then somebody passes some steps again, and nothing is lost."""
    try:
        found = json.loads(files.read_private(_file(home)) or b"{}")
        steps = found["steps"] if home.is_here(found["home"]) else {}
        return {k: v for k, v in steps.items() if k in STEPS and v["state"] in STATES}
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError):
        return {}


def mark(home: Home, step: str, state: str, **more) -> None:
    """`more`: error, and for the last step what did not work and all that was tried out. Whatever changes before the last step, that one is to be done again."""
    with _writing:
        there = _said(home)
        if step in ("database", "tools", "model", "checker"):
            there.pop("try", None)
        there[step] = {"state": state, "at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), **more}
        files.write_private(_file(home), json.dumps({"home": str(home.folder), "steps": there}, ensure_ascii=False, indent=1))


def look(home: Home, running: dict[str, str] | None = None) -> dict:
    """`running`: step -> the job that is at it now."""
    said, connected = _said(home), any(t.state == "ours" for t in tools.find(home))
    there = {"database": home.is_file and Path(home.database).exists(), "tools": connected, "model": models.there(home.models, models.MEANING), "checker": checker.ready(home)}
    steps = []
    for name in STEPS:
        was = said.get(name, {"state": "open"})
        now = {"step": name, **was, "optional": name in OPTIONAL}
        if name in (running or {}):
            now |= {"state": "running", "job": running[name]}
        elif was["state"] == "failed":
            pass
        elif there.get(name) and not (name == "tools" and name in said and was["state"] == "open"):          # one is connected, and somebody is still at it
            now["state"] = "done"
        elif name in there and was["state"] == "done":             # it was, and is not any more
            now["state"] = "open"
        steps.append(now)
    first = next((s["step"] for s in steps if s["state"] not in ("done", "skipped")), None)
    return {"steps": steps, "next": first, "finished": first is None}


def by_hand(home: Home, step: str, state: str) -> None:
    """Somebody goes on to the next step."""
    if step not in STEPS or state not in ("done", "skipped"):
        raise MemdepotError("bad_request", f"there is no step {step} that could be {state}", "argument_wrong")
    if state == "skipped" and step not in OPTIONAL:
        raise MemdepotError("bad_request", f"the step {step} cannot be passed over", "cannot_skip", step=step)
    if state == "done" and (step not in BY_HAND or (step == "tools" and not any(t.state == "ours" for t in tools.find(home)))):
        raise MemdepotError("bad_request", f"the step {step} is not done yet", "not_done_yet", step=step)
    if _said(home).get(step, {}).get("state") != state:
        mark(home, step, state)


def last_check(home: Home) -> dict | None:
    """When all was tried out the last time, whether it was well, and what was found."""
    said = _said(home).get("try")
    return {"at": said.get("at"), "ok": said["state"] == "done", "wrong": said.get("wrong", []), "events": said.get("events", []), "error": said.get("error")} if said else None
