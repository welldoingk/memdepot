"""What the page in the browser can ask for, by name. web.py lets nobody in who may not ask; here every request goes to the same
functions as the commands (tools.py, download.py, checker.py, check.py, backup.py) or to the server, and nothing is decided that they do
not decide.

Nothing is changed without `approval`: whoever wants a change asks for the plan first, and brings back what the plan calls itself. When it
would be another plan by now, the answer is `changed` and nothing has happened. Answers have no sentences the page has to show: they
have codes with values. `text` beside a `reason` is the English one, for who wants the details."""
from __future__ import annotations

import datetime as dt
import sys
import threading
import traceback
import uuid
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

from . import __version__, backup, check, checker, download, ids, steps, tools
from .client import Client
from .errors import MemdepotError, Said
from .home import Home
from .search import POOL
from .service import MAX_TEXT
from .store.base import TRASH_DAYS

WAIT = 20.0                # seconds that `job` waits for something new
SHOWN_AGAIN = 0.2          # seconds between two numbers of a download
STORAGES = ({"id": "personal", "available": True}, {"id": "team", "available": False, "reason": "not_built_yet"})
DECISIONS = {"newest": 10, "characters": 300}          # that a note at the start of a session hands out (server.py)
ANY = object()             # an argument that has to be there

# name -> its arguments: (kinds, what it is when it is left out)
TEXT, FLAG, NUMBER = (str,), (bool,), (int,)
PLAN_TOOL = {"tool": (TEXT, ANY), "on": (FLAG, True), "replace": (FLAG, False)}
PLAN_NOTE = {"tool": (TEXT, ANY), "on": (FLAG, True), "decisions": (FLAG, None)}
PLAN_MODEL = {"second": (FLAG, None)}
PLAN_CHECKER = {"on": (FLAG, ANY), "url": (TEXT, None), "model": (TEXT, None)}
PLAN_FORGET = {"id": (TEXT, ANY), "version": (FLAG, False)}
PLAN_RESTORE = {"name": (TEXT, ANY), "as_it_was": (FLAG, False)}
YES = {"approval": (TEXT, ANY)}
WHOLE = {"whole": (FLAG, False)}
REQUESTS = {
    "hello": {}, "bye": {}, "job": {"after": (NUMBER, -1), "wait": (FLAG, False)}, "job.cancel": {"id": (TEXT, ANY)},
    "setup": {}, "setup.mark": {"step": (TEXT, ANY), "as": (TEXT, ANY)},
    "database.plan": {"path": (TEXT, None)}, "database.use": {"path": (TEXT, ANY), **YES},
    "tools": {}, "tool.plan": PLAN_TOOL, "tool.do": PLAN_TOOL | YES, "note.plan": PLAN_NOTE, "note.do": PLAN_NOTE | YES,
    "model.plan": PLAN_MODEL, "model.get": PLAN_MODEL | YES,
    "checker.plan": PLAN_CHECKER, "checker.set": PLAN_CHECKER | YES | {"key": (TEXT, None)},
    "backups": {}, "restore.plan": PLAN_RESTORE, "restore": PLAN_RESTORE | YES, "check": {},
    "overview": {}, "groups": {},
    "browse": {**{n: (TEXT, None) for n in ("project", "made_by", "kind", "state", "since", "until", "before")}, "limit": (NUMBER, 50)},
    "search": {"question": (TEXT, ANY), "k": (NUMBER, 10), "as_of": (TEXT, None)},
    "memory": {"id": (TEXT, ANY), "before": (TEXT, None), "facts_from": (NUMBER, 0)},
    "save": {"text": (TEXT, ANY), "source_ref": (TEXT, ANY), "project": (TEXT, ""), "decision_key": (TEXT, None), "request_id": (TEXT, ANY)},
    "forget.plan": PLAN_FORGET | WHOLE, "forget": PLAN_FORGET | YES, "trash": WHOLE, "unforget": {"id": (TEXT, ANY)},
    "purge.plan": {"id": (TEXT, ANY)} | WHOLE, "purge": {"id": (TEXT, ANY), "for_good": (FLAG, False)} | YES}
QUIET = ("job",)           # asked again and again by a page that nobody looks at: does not count as use
WITHOUT_HOME = ("hello", "bye", "job", "job.cancel")          # answered also when nobody can read the settings any more
CHANGES = ("setup.mark", "database.use", "tool.do", "note.do", "checker.set")          # one after the other


class Cancelled(Exception):
    pass


class Job:
    """What takes longer than an answer: getting the model, trying everything out, putting a backup back. One at a time. Everything
    that happens gives it another `revision`."""

    def __init__(self, kind: str, step: str | None, can_cancel: bool):
        self.id, self.kind, self.step, self.can_cancel = uuid.uuid4().hex, kind, step, can_cancel
        self.state, self.events, self.progress, self.result, self.error, self.revision = "running", [], None, None, None, 0
        self.news, self.cancelled, self._said = threading.Condition(), threading.Event(), 0.0
        self.thread: threading.Thread | None = None

    def tell(self, event: dict | None = None, **changes) -> None:
        with self.news:
            if event is not None:
                self.events.append(event)
            for name, value in changes.items():
                setattr(self, name, value)
            self.revision += 1
            self.news.notify_all()

    def bytes(self, done: int, all_: int) -> None:
        """For get_models(). An error from here ends it, and what has come stays."""
        if self.cancelled.is_set():
            raise Cancelled
        now = dt.datetime.now().timestamp()
        if done == all_ or now - self._said > SHOWN_AGAIN:
            self._said = now
            self.tell(progress={"done": done, "all": all_})

    @property
    def over(self) -> bool:
        return self.state not in ("running", "cancelling")

    def shown(self) -> dict:
        return {"id": self.id, "kind": self.kind, "state": self.state, "can_cancel": self.can_cancel, "revision": self.revision, "progress": self.progress,
                "events": list(self.events), "result": self.result, "error": self.error}


def trouble(e: BaseException) -> dict:
    """An error as the page gets it. Of a mistake of ours only where it was: the rest could hold a memory."""
    if isinstance(e, MemdepotError):
        return {"code": e.code, **e.message.told()}
    if isinstance(e, OSError):
        return {"code": "unavailable", **Said(f"{e.filename or ''}: {e.strerror or type(e).__name__}", "system", path=str(e.filename or ""), why=e.strerror or type(e).__name__).told()}
    place = " < ".join(f"{Path(f.filename).name}:{f.lineno}" for f in list(reversed(traceback.extract_tb(e.__traceback__)))[:6])
    return {"code": "internal", **Said(f"memdepot made a mistake ({type(e).__name__})", "mistake", kind=type(e).__name__, place=place).told()}


def told(said) -> dict | None:
    """What a function says about something, or None when it has nothing to say."""
    return said.told() if isinstance(said, Said) and (said or said.reason) else None


def step_told(s: check.Step) -> dict:
    return {"what": s.what, "ok": s.ok, "tool": s.tool or None, "said": told(s.detail), "fix": s.fix or None, "step": steps.STEP_OF[s.what]}


class Desk:
    def __init__(self, folder: str | Path, view: str, idle_seconds: float):
        self.folder, self.view, self.idle_seconds = str(folder), view, idle_seconds
        self.job: Job | None = None
        self._one, self._changing = threading.Lock(), threading.Lock()

    # ------------------------------------------------------------------ requests
    def answer(self, name: str, given) -> dict:
        if name not in REQUESTS or not isinstance(given, dict):
            raise MemdepotError("bad_request", "no such request", "no_such_request")
        wanted, args = REQUESTS[name], {}
        for n, (kinds, otherwise) in wanted.items():
            value = given.get(n)
            if (value is None and otherwise is ANY) or (value is not None and type(value) not in kinds):
                raise MemdepotError("bad_request", f"{n} is missing or of the wrong kind", "argument_wrong", argument=n)
            args[n] = otherwise if value is None else value
        if more := sorted(set(given) - set(wanted)):
            raise MemdepotError("bad_request", f"there is no argument {more[0][:40]}", "argument_wrong", argument=more[0][:40])
        if "as" in args:
            args["state"] = args.pop("as")
        act = getattr(self, "do_" + name.replace(".", "_"))
        # another Home each time: where the database is can change, and threads do not share one
        home = None if name in WITHOUT_HOME else Home(self.folder)
        if name in CHANGES:
            with self._changing:
                return act(home, **args)
        return act(home, **args)

    def busy(self) -> bool:
        return self.job is not None and not self.job.over

    def end(self, seconds: float) -> None:
        """The program ends. What can stop stops, and tidies up."""
        if (job := self.job) and not job.over:
            job.cancelled.set()
            job.thread.join(seconds)

    @staticmethod
    def _there(home: Home) -> None:
        """A server makes a database where there is none, and that is for the first step: somebody has to say yes to it."""
        if home.is_file and not Path(home.database).exists():
            raise MemdepotError("bad_request", "nobody has chosen yet where the memories lie", "not_done_yet", step="database")

    @staticmethod
    def _ask(home: Home, op: str, **args) -> dict:
        Desk._there(home)
        client = Client(home, "web", newest=True)
        try:
            return client.ask(op, **args)
        finally:
            client.close()

    def _start(self, kind: str, step: str | None, act: Callable[[Job], dict | None], can_cancel: bool = True) -> dict:
        with self._one:
            if self.busy():
                raise MemdepotError("busy", "something else is still being done", "job_running", kind=self.job.kind)
            job = self.job = Job(kind, step, can_cancel)

        def run() -> None:
            try:
                result = act(job)
                job.tell(state="done", result=result)
            except Cancelled:
                job.tell(state="cancelled")
            except BaseException as e:
                error = trouble(e)
                if step:
                    self._mark(step, "failed", error=error, **({"events": job.events} if job.events else {}))
                job.tell(state="failed", error=error)
        job.thread = threading.Thread(target=run, daemon=True)
        job.thread.start()
        return {"job": job.shown()}

    def _mark(self, step: str, state: str, **more) -> None:
        """In another home object than who is at work: a mark that cannot be written stops nothing."""
        try:
            steps.mark(Home(self.folder, find=False), step, state, **more)
        except (OSError, MemdepotError):
            pass

    def _doing(self, home: Home, step: str, act: Callable):
        """act(). When it fails, the step says so also after a stop."""
        try:
            return act()
        except (MemdepotError, OSError) as e:
            if not isinstance(e, MemdepotError) or e.code not in ("changed", "bad_request"):
                self._mark(step, "failed", error=trouble(e))
            raise

    @staticmethod
    def _same(plan, approval: str):
        """The plan as it is now, when it is the one that was shown."""
        if (plan["approval"] if isinstance(plan, dict) else plan.approval) != approval:
            raise MemdepotError("changed", "this is not what was shown before; look again", "plan_changed")
        return plan

    # ------------------------------------------------------------------ the page itself
    def do_hello(self, home: None) -> dict:
        finished, wrong = False, None
        try:
            finished = steps.look(Home(self.folder))["finished"]
        except (MemdepotError, OSError) as e:
            wrong = trouble(e)
        return {"version": __version__, "edition": "personal", "view": self.view, "home": str(Path(self.folder).absolute()), "system": sys.platform, "idle_seconds": self.idle_seconds,
                "finished": finished, "trouble": wrong, "limits": {"text": MAX_TEXT, "source_ref": 1000, "project": 200, "decision_key": 200}}

    def do_bye(self, home: None) -> dict:
        """web.py ends when this has been answered."""
        if self.busy() and not self.job.can_cancel:
            raise MemdepotError("busy", "something else is still being done", "job_running", kind=self.job.kind)
        return {}

    def do_job(self, home: None, after: int, wait: bool) -> dict:
        if (job := self.job) is None:
            return {"job": None}
        with job.news:
            if wait:
                job.news.wait_for(lambda: job.revision > after or job.over, WAIT)
            return {"job": job.shown()}

    def do_job_cancel(self, home: None, id: str) -> dict:
        job = self.job
        if job is None or job.id != id:
            raise MemdepotError("not_found", "there is no such job", "no_such_job")
        if not job.over:
            if not job.can_cancel:
                raise MemdepotError("bad_request", "this cannot be stopped in the middle", "cannot_cancel", kind=job.kind)
            job.cancelled.set()
            with job.news:
                if not job.over:
                    job.tell(state="cancelling")
        return {"job": job.shown()}

    # ------------------------------------------------------------------ the steps
    def do_setup(self, home: Home) -> dict:
        return {**steps.look(home, {self.job.step: self.job.id} if self.busy() and self.job.step else None), "storages": list(STORAGES)}

    def do_setup_mark(self, home: Home, step: str, state: str) -> dict:
        steps.by_hand(home, step, state)
        return self.do_setup(home)

    def do_database_plan(self, home: Home, path: str | None) -> dict:
        place = check.plan_database(home, path)
        return {"path": place.path, "state": place.state, "leaves": place.leaves, "changes": place.changes, "warning": told(place.warning), "usual": str(home.folder / "memory.db"),
                "approval": place.approval, "storages": list(STORAGES)}

    def do_database_use(self, home: Home, path: str, approval: str) -> dict:
        def act() -> dict:
            out = check.use_database(home, self._same(check.plan_database(home, path), approval))
            self._mark("database", "done")
            return {"path": home.database, "notes": out["notes"], "trashed": out["trashed"]}
        return self._doing(home, "database", act)

    def do_tools(self, home: Home) -> dict:
        back, wrong = "", None
        try:
            back = tools.recover(home)
        except (MemdepotError, OSError) as e:
            wrong = trouble(e)
        found = tools.find(home)
        return {"tools": [{"id": t.id, "name": t.name, "state": t.state, "file": t.file, "registered": tools.shown(t.there) if t.there else None, "added": list(t.options), "others": list(t.others),
                           "note": t.hint, "note_file": t.hint_file, "decisions": t.decisions, "other_note": tools.other_notes(home, t.id)} for t in found],
                "missing": [{"id": k.id, "name": k.name} for k in tools.KINDS if k.id not in {t.id for t in found}], "put_back": back or None, "trouble": wrong}

    @staticmethod
    def _note(home: Home, p: tools.HintPlan) -> dict:
        return {"tool": p.tool, "action": p.action, "reason": p.reason or None, "file": p.file, "there": p.there, "decisions": p.decisions, "sends": DECISIONS if p.decisions else None,
                "other_note": tools.other_notes(home, p.tool), "to_trust": p.tool == "codex" and p.action == "add", "approval": p.approval}

    def _tool(self, home: Home, tool: str, on: bool, replace: bool):
        if on:
            p = tools.plan_connect(home, tool, replace)
            return p, p.approval
        plans = tools.plan_off(home, tool)
        return plans, plans[0].approval + plans[1].approval

    def do_tool_plan(self, home: Home, tool: str, on: bool, replace: bool) -> dict:
        plan, approval = self._tool(home, tool, on, replace)
        p = plan if on else plan[0]
        return {"tool": tool, "on": on, "action": p.action, "reason": p.reason or None, "file": p.file, "command": tools.shown(p.command) if p.command else None,
                "registered": tools.shown(p.there) if p.there else None, "added": list(p.options), "others": list(p.others), "undo": f"memdepot disconnect {tool}" if on else f"memdepot setup --tool {tool}",
                "by_hand": tools.by_hand(tool) if p.reason in ("taken", "edited", "not-installed") else None, "note": None if on else self._note(home, plan[1]), "approval": approval}

    def do_tool_do(self, home: Home, tool: str, on: bool, replace: bool, approval: str) -> dict:
        def act() -> dict:
            plan, now = self._tool(home, tool, on, replace)
            if now != approval:
                raise MemdepotError("changed", "this is not what was shown before; look again", "plan_changed")
            if on and plan.reason in ("taken", "unreadable"):         # with nothing to do connect() would say that all is well
                raise MemdepotError("unavailable", f"{plan.file} stays as it is", "name_taken" if plan.reason == "taken" else "file_unreadable", file=plan.file)
            tools.connect(home, plan) if on else tools.take_off(home, plan)
            self._mark("tools", "open")
            return self.do_tools(home)
        return self._doing(home, "tools", act)

    def do_note_plan(self, home: Home, tool: str, on: bool, decisions: bool | None) -> dict:
        return self._note(home, tools.plan_hint(home, tool, on, decisions))

    def do_note_do(self, home: Home, tool: str, on: bool, decisions: bool | None, approval: str) -> dict:
        def act() -> dict:
            tools.set_hint(home, self._same(tools.plan_hint(home, tool, on, decisions), approval))
            return self.do_tools(home)
        return self._doing(home, "tools", act)

    @staticmethod
    def _models(home: Home, second: bool | None) -> download.Plan:
        """None: as it is now."""
        return download.plan_models(home, rerank=home.settings().get("rerank") is True if second is None else second)

    def do_model_plan(self, home: Home, second: bool | None) -> dict:
        p = self._models(home, second)
        return {"files": [{"model": f.model, "name": f.name, "bytes": f.bytes, "url": f.url} for f in p.files], "bytes": p.bytes, "all_bytes": sum(f.bytes for f in p.files), "there": list(p.there),
                "models": [{"name": n, "license": terms} for n, terms in p.licenses], "second": len(p.licenses) > 1, "from": p.host, "folder": p.folder, "approval": p.approval}

    def do_model_get(self, home: Home, second: bool | None, approval: str) -> dict:
        plan = self._same(self._models(home, second), approval)

        def act(job: Job) -> dict:
            there = download.get_models(home, plan, job.bytes)
            self._mark("model", "done")
            return {"models": there}
        return self._start("model", "model", act)

    def do_checker_plan(self, home: Home, on: bool, url: str | None, model: str | None) -> dict:
        p = checker.plan_checker(home, on, url, model)
        ours = (p.service.url, p.service.model) == (checker.TYPESAFE.url, checker.TYPESAFE.model)
        now = checker.chosen(home)
        return {"on": p.on, "now": {"name": now.name, "host": now.host, "model": now.model, "ready": checker.ready(home)} if now else None, "changes": p.changes, "key": p.key,
                "service": {"name": p.service.name, "host": p.service.host, "url": p.service.url, "model": p.service.model},
                "sends": {"pieces": POOL, "pieces_at_most": 3 * POOL, "memories_with_surroundings": checker.PARTS, "characters_of_one": checker.LENGTHS[0]},
                "cost": checker.COST if ours else None, "keys_at": checker.KEYS if ours else None, "approval": p.approval}

    def do_checker_set(self, home: Home, on: bool, url: str | None, model: str | None, approval: str, key: str | None) -> dict:
        def act() -> dict:
            checker.set_checker(home, self._same(checker.plan_checker(home, on, url, model), approval), key.strip() if key else None)
            self._mark("checker", "done" if on else "skipped")
            return self.do_checker_plan(Home(self.folder), on, None, None)
        return self._doing(home, "checker", act)

    # ------------------------------------------------------------------ trying out
    def do_check(self, home: Home) -> dict:
        self._there(home)

        def act(job: Job) -> dict:
            went, wrong = check.check(home), []
            try:
                for s in went:
                    job.tell(step_told(s))
                    wrong += [steps.STEP_OF[s.what]] if s.ok is False else []
                    if job.cancelled.is_set():
                        raise Cancelled
            finally:
                went.close()               # it takes away what it has saved
            back = [s for s in steps.STEPS if s in wrong]
            self._mark("try", "failed" if back else "done", wrong=back, events=job.events)
            return {"ok": not back, "back_to": back[0] if back else None, "wrong": back}
        return self._start("check", "try", act)

    # ------------------------------------------------------------------ backups
    def do_backups(self, home: Home) -> dict:
        there = backup.listed(home)
        days, others = backup.counted(there)
        wrong = backup.trouble(home)
        return {"folder": str(backup.folder(home)) if home.is_file else None, "keep": backup.KEEP, "days": days, "not_counted": others, "trouble": wrong and {"day": wrong["day"], "at": wrong["at"], **wrong["why"].told()},
                "backups": [{**{k: b[k] for k in ("name", "day", "why", "bytes", "made_here", "whole")}, "wrong": told(b["wrong"])} for b in there]}

    @staticmethod
    def _restore(home: Home, name: str, as_it_was: bool) -> backup.Plan:
        if not backup.NAME.fullmatch(name):            # a command takes any file; a page only what is in the list
            raise MemdepotError("not_found", f"there is no backup {name[:40]}", "no_such_backup", name=name[:40])
        return backup.plan_restore(home, str(backup.folder(home) / name), as_it_was)

    def do_restore_plan(self, home: Home, name: str, as_it_was: bool) -> dict:
        return {**{k: v for k, v in asdict(self._restore(home, name, as_it_was)).items() if k != "path"}, "name": name}

    def do_restore(self, home: Home, name: str, as_it_was: bool, approval: str) -> dict:
        plan = self._same(self._restore(home, name, as_it_was), approval)

        def act(job: Job) -> dict:
            out = backup.restore(home, plan, lambda step: job.tell({"what": step}))
            return {**out, "warning": told(out["warning"])}
        return self._start("restore", None, act, can_cancel=False)

    # ------------------------------------------------------------------ memories
    def do_overview(self, home: Home) -> dict:
        s, held = self._ask(home, "status"), sum(p.stat().st_size for end in ("", "-wal") if (p := Path(home.database + end)).exists()) if home.is_file else 0
        b = self.do_backups(home)
        return {"memories": {"notes": s["notes"], "facts": s["facts"], "trashed": s["trashed"]}, "database": {"path": home.shown, "bytes": held, "warning": told(check.warning_about(Path(home.database))) if home.is_file else None},
                "tools": self.do_tools(home), "model": {"state": s["model"], "why": s.get("why"), "reason": s.get("reason"), "unread": s.get("unread", 0), "words_only": s.get("words_only", s["model"] != "works")},
                "checker": s.get("check"), "backups": {"days": len(b["days"]), "last": b["days"][0] if b["days"] else None, "not_counted": b["not_counted"], "trouble": b["trouble"]},
                "server": {"version": s["version"], "pid": s["pid"]}, "last_check": steps.last_check(home)}

    def do_groups(self, home: Home) -> dict:
        return self._ask(home, "groups")

    @staticmethod
    def _shown(note: dict) -> dict:
        return {"short": ids.short("n", note["id"]), **note}

    def do_browse(self, home: Home, **given) -> dict:
        out = self._ask(home, "browse", **given)
        return {**out, "notes": [self._shown(n) for n in out["notes"]]}

    def do_search(self, home: Home, question: str, k: int, as_of: str | None) -> dict:
        out = self._ask(home, "search", question=question, k=k, as_of=as_of)
        return {**out, "results": [self._shown({k: v for k, v in r.items() if k != "next"}) for r in out["results"]]}

    def do_memory(self, home: Home, id: str, before: str | None, facts_from: int) -> dict:
        note = self._ask(home, "read", id=id, before=before, facts_from=facts_from)
        return self._shown({k: v for k, v in note.items() if k not in ("person_id", "trashed_at", "trash_batch", "external_id", "extra")})

    def do_save(self, home: Home, **given) -> dict:
        return self._shown(self._ask(home, "save", **{**given, "decision_key": given["decision_key"] or None}))

    def do_forget_plan(self, home: Home, id: str, version: bool, whole: bool) -> dict:
        return self._ask(home, "forget_plan", id=id, version=version, whole=whole)

    def do_forget(self, home: Home, id: str, version: bool, approval: str) -> dict:
        return self._ask(home, "forget", id=id, version=version, approval=approval)

    def do_trash(self, home: Home, whole: bool) -> dict:
        return {"notes": [self._shown(n) for n in self._ask(home, "trashed", whole=whole)["notes"]], "days": TRASH_DAYS}

    def do_unforget(self, home: Home, id: str) -> dict:
        return self._ask(home, "unforget", id=id)

    def do_purge_plan(self, home: Home, id: str, whole: bool) -> dict:
        return self._ask(home, "purge_plan", id=id, whole=whole)

    def do_purge(self, home: Home, id: str, for_good: bool, approval: str) -> dict:
        if not for_good:
            raise MemdepotError("bad_request", "nobody can bring it back: say for_good as well", "not_confirmed")
        return self._ask(home, "purge", id=id, approval=approval)
