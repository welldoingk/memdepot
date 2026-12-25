"""Choosing where the memories lie, and finding out whether all of it works: `memdepot setup` and `doctor` show
what these functions say, and a setup page would show the same. They print nothing and ask nothing."""
from __future__ import annotations

import contextlib
import json
import os
import queue
import subprocess
import sys
import threading
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path

from . import backup, files, models, tools
from .checker import a_trial, chosen
from .client import Client
from .errors import MemdepotError, Said
from .home import POSTGRES, Home
from .mcp import NOW, TOOLS
from .store.base import READS
from .text import digest

PATIENCE = 40                          # seconds for one answer of a connector, which may have to start the server
SYNCED = {"dropbox", "onedrive", "google drive", "googledrive", "mobile documents", "cloudstorage", "icloud drive", "icloud", "nextcloud", "pcloud drive", "box sync", "syncthing"}
REMOTE = {"nfs", "nfs4", "cifs", "smb", "smb2", "smb3", "smbfs", "afpfs", "webdav", "davfs", "9p", "fuse.sshfs", "fuse.rclone", "ceph", "glusterfs"}


# ------------------------------------------------------------------ where the memories lie
@dataclass(frozen=True)
class Place:
    path: str
    state: str                         # new, there (a database is there already), current (it is the one in use)
    leaves: str | None                 # the database that was in use until now: its memories stay where they are
    chosen: str | None = None          # what the settings say from then on; None: nothing, it is the usual place
    changes: bool = False              # do the settings say something else now?
    warning: str = ""
    approval: str = ""


def warning_about(path: Path) -> Said:
    """A database in a folder that another program copies, or on another computer, breaks sooner or later."""
    if hit := next((p for p in path.parts if p.lower() in SYNCED or p.lower().startswith("onedrive - ")), None):
        return Said(f"{hit} copies files while they are written. That can damage the database; choose a folder that is not synchronized", "synced_folder", folder=hit)
    if _is_remote(path):
        return Said("this folder is on another computer. Locks do not work reliably there, and that can damage the database; choose a local disk", "remote_folder")
    return Said("")


def _is_remote(path: Path) -> bool:
    with contextlib.suppress(OSError, ValueError, IndexError, subprocess.SubprocessError):
        if sys.platform == "win32":
            import ctypes
            return str(path).startswith("\\\\") or ctypes.windll.kernel32.GetDriveTypeW(path.anchor) == 4
        if sys.platform == "linux":
            lines = [x.split(" ") for x in Path("/proc/mounts").read_text().splitlines()]
            mounts = [(x[1].replace("\\040", " "), x[2]) for x in lines]
        else:                          # /dev/disk3s1 on /Volumes/x (smbfs, nodev)
            said = subprocess.run(["/sbin/mount"], capture_output=True, text=True, timeout=5).stdout.splitlines()
            mounts = [(x.partition(" on ")[2].rpartition(" (")[0], x.rpartition(" (")[2].partition(",")[0].rstrip(")")) for x in said]
        there = [(len(at), kind) for at, kind in mounts if path == Path(at) or Path(at) in path.parents]
        return max(there)[1] in REMOTE
    return False


def plan_database(home: Home, where: str | None = None) -> Place:
    """None: the one that is in use now, or the usual place."""
    if (where or home.database).startswith(POSTGRES):
        raise MemdepotError("bad_request", "setup is for a database file on this computer. A PostgreSQL server is only for trying out, through MEMDEPOT_DATABASE", "postgres_not_here")
    try:
        if "\0" in (where or ""):          # not every system says so by itself
            raise ValueError("a NUL")
        (where or "").encode()
        path = Path(where).expanduser().absolute() if where else Path(home.database)
        if path.is_dir():
            path = path / "memory.db"
        path = path.resolve()
        path.exists()
    except (ValueError, RuntimeError) as e:          # a NUL, half of a surrogate pair, the home of somebody who is not there
        raise MemdepotError("bad_request", "this cannot be the path of a file", "argument_wrong", argument="path") from e
    if os.environ.get("MEMDEPOT_DATABASE") and not (home.is_file and Path(home.database) == path):      # it goes before what the settings say
        raise MemdepotError("bad_request", f"MEMDEPOT_DATABASE is set here and names {home.shown}, so {path} would not be used. Take the variable away, or leave out --database", "environment_names_database", database=home.shown, path=str(path))
    if path.exists() and path.stat().st_size:
        there = backup.look(path)
        if there.schema not in READS:
            raise MemdepotError("bad_copy", f"{path} was written by a test version of memdepot and cannot be used", "old_test_database", path=str(path))
    else:
        there = None
    current = home.is_file and Path(home.database).resolve() == path
    leaves = home.database if home.is_file and not current and Path(home.database).exists() and not backup.look(home.database).bare else None
    chosen = None if path == (home.folder / "memory.db").resolve() else str(path)
    plan = Place(str(path), "current" if current and there else "there" if there else "new", leaves, chosen, home.settings().get("database") != chosen, warning_about(path))
    return replace(plan, approval=digest([plan.path, plan.state, plan.leaves, plan.changes])[:32])


def use_database(home: Home, plan: Place) -> dict:
    """From now on every tool uses it, also those that are running. Its server has to answer first, because a file can look right and still
    be refused: until then nothing is changed, and an error or a stop leaves every tool with what it had. Returns what the server says
    about it."""
    if plan_database(home, plan.path).approval != plan.approval:
        raise MemdepotError("changed", "this is not what was shown before; look again", "plan_changed")
    try:
        files.private_folder(Path(plan.path).parent)
        files.check_folder(Path(plan.path).parent)
    except PermissionError as e:
        raise MemdepotError("unavailable", f"{e.filename} cannot be used: {e.strerror}", "folder_refused", path=str(e.filename), why=str(e.strerror)) from e
    said = ask(Home(home.folder, database=plan.path), "status")
    if not home.is_file or Path(home.database).resolve() != Path(plan.path):
        with contextlib.suppress(MemdepotError):
            ask(home, "stop")
    if plan.changes:
        home.keep(database=plan.chosen)
    return said


def ask(home: Home, op: str, patience: float = PATIENCE, **args) -> dict:
    client = Client(home, "check", patience=patience)
    try:
        return client.ask(op, **args)
    finally:
        client.close()


# ------------------------------------------------------------------ does it work?
@dataclass(frozen=True)
class Step:
    what: str                          # database, tables, models, check, registered, starts, saves, finds, backup
    ok: bool | None                    # None: it works, but there is something to say
    tool: str = ""
    detail: str = ""                   # a Said: with its reason and values, for who says it in another language
    fix: str = ""


def check(home: Home) -> Iterator[Step]:
    """One step after the other. A memory is saved through one tool and looked for through the next, in the way the tools do it;
    then it is deleted for good."""
    try:
        ask(home, "status")
        warning = warning_about(Path(home.database)) if home.is_file else Said("")
        if os.environ.get("MEMDEPOT_DATABASE"):
            warning = Said(f"{home.shown}, because MEMDEPOT_DATABASE is set here. An AI tool that does not have it uses another one", "from_environment", database=home.shown)
        yield Step("database", None if warning else True, detail=warning or Said(home.shown, "database", database=home.shown))
    except MemdepotError as e:
        yield Step("database", False, detail=e.message, fix=f"look at the end of {home.log}")
        return
    try:                               # who has very many memories waits for some seconds here
        right = ask(home, "check_index", patience=600)["right"]
        yield Step("tables", True if right else None, detail=Said("") if right else Said("they did not say what the memories say, and were made again just now. No memory was lost", "made_again"))
    except MemdepotError as e:
        yield Step("tables", False, detail=Said(f"they could not be checked: {e.message}", e.message.reason, **e.message.values), fix="memdepot restore")
    yield _the_model(home)
    if chosen(home):
        yield _the_checker(home)
    found, connected = tools.find(home), []
    for t in found:
        if t.state in ("ours", "old"):
            assert t.there
            if missing := next((x for x in t.there[:1] if Path(x).is_absolute() and not Path(x).exists()), None):
                yield Step("registered", False, t.id, Said(f"{missing} is not there any more", "program_gone", program=missing), "memdepot setup")
                continue
            if t.state == "old":
                yield Step("registered", None, t.id, Said("connected, but in an older way", "connected_old"), "memdepot setup")
            else:
                yield Step("registered", True, t.id, Said("", "connected") if t.exact else Said(f"connected; somebody has added to it: {', '.join(t.options)}", "connected_edited", options=list(t.options)))
            connected.append((t.id, t.there, t.state == "ours"))
        else:
            why = {"none": Said("not connected", "not_connected"), "taken": Said(f"something else is registered under the name {tools.NAME}", "taken"),
                   "unreadable": Said(f"{t.file} cannot be read", "file_unreadable", file=t.file)}[t.state]
            yield Step("registered", False if t.state == "unreadable" else None, t.id, why, "memdepot setup" if t.state != "unreadable" else "")
    if not any(ours for *_, ours in connected):                    # then at least what a tool would start
        connected.append(("", tools.command_for(home, "check"), True))
    yield from _through_the_tools(home, connected)
    if home.is_file:
        days, others = backup.counted(backup.listed(home))
        if wrong := backup.trouble(home):
            yield Step("backup", False, detail=Said(f"{wrong['day']}: {wrong['why']}", wrong["why"].reason, **wrong["why"].values, day=wrong["day"]), fix=f"memdepot restore {days[0]}" if days else f"look at the end of {home.log}")
        else:
            detail = f"{len(days)}, the last one of {days[0]}" if days else "none yet; the first one is made after the first memory"
            yield Step("backup", True if days and not others else None, detail=Said(detail + (f". Not counted: {', '.join(others)}" if others else ""), "backups" if days else "no_backup_yet", count=len(days), last=days[0] if days else None, not_counted=others), fix="memdepot restore" if others else "")


def _the_model(home: Home) -> Step:
    """Its files are read to the end, and then the server that all tools ask makes a vector with it."""
    get = "memdepot setup --model"
    if not models.there(home.models, models.MEANING):
        return Step("models", None, detail=Said("not there: search uses words and dates only", "words_only"), fix=get)
    if not models.installed(home.models, models.MEANING, again=True):
        return Step("models", False, detail=Said(f"{models.WRONG.format(models.MEANING.repo)}: search uses words and dates only", "model_files_wrong", model=models.MEANING.repo), fix=get)
    try:
        said = ask(home, "try_model", patience=300)
    except MemdepotError as e:
        said = {"model": "fails", "why": e.message}
    if said["model"] == "none":
        return Step("models", None, detail=Said("there, but the server started before it was: search uses words and dates only", "server_older_than_model"), fix="memdepot stop")
    if said["model"] != "works":
        return Step("models", False, detail=Said(f"it does not work, so search uses words and dates only: {said.get('why', '')}", "model_fails", why=said.get("reason", "")), fix=f"memdepot stop, or look at the end of {home.log}")
    if said.get("rerank", "works") != "works":
        return Step("models", None, detail=Said(f"{models.MEANING.repo}. {models.RERANK.repo} does not work: {said['rerank']}", "second_model_fails", model=models.RERANK.repo), fix=get + " all")
    return Step("models", True, detail=Said(", ".join(there := [s.repo for s in (models.MEANING, *((models.RERANK,) if "rerank" in said else ()))]), "models", models=there))


CHECK_WHY = {"no_key": "there is no key for this address, or other users could read the file with it", "timeout": "it does not answer in time", "network": "it cannot be reached", "http_401": "it does not accept the key",
             "http_403": "it does not accept the key", "http_402": "the account there has nothing left", "http_429": "it has had too many requests from this account",
             "bad_answer": "it says something that is not an answer", "too_long": "what is sent is too long for it"}


def check_why(state: str) -> str:
    if state.startswith("mistake"):
        return f"a mistake of memdepot itself ({state})"
    return CHECK_WHY.get(state, f"it answers with an error ({state.removeprefix('http_')})")


def _the_checker(home: Home) -> Step:
    """Only when somebody has turned it on. The server asks it one question in which no memory is, and nothing else goes out for `doctor`."""
    try:
        said = ask(home, "try_check")["check"]
    except MemdepotError as e:
        return Step("check", False, detail=e.message)
    if said is None:                   # turned off just now
        return Step("check", None, detail=Said("off", "off"))
    what, who = f"{said['name']}, {said['model']}", {"name": said["name"], "model": said["model"]}
    if said["state"] == "works":
        return Step("check", None, detail=Said(f"{what}. It answers now, but the last search was not checked: {check_why(said['missed'])}", "last_search_unchecked", **who, state=said["missed"])) if "missed" in said \
            else Step("check", True, detail=Said(what, "checker_works", **who))
    if said["state"] == "http_429" and said.get("paused"):
        return Step("check", False, detail=Said(f"{what}: {check_why(said['state'])} and wants to be left alone for a while. Search works without it", "checker_fails", **who, state=said["state"], paused=True))
    return Step("check", False, detail=Said(f"{what}: {check_why(said['state'])}. Search works without it", "checker_fails", **who, state=said["state"], paused=False), fix="memdepot setup --check on" if said["state"] in ("no_key", "http_401", "http_403") else "")


def _through_the_tools(home: Home, connected: list[tuple[str, tuple[str, ...], bool]]) -> Iterator[Step]:
    """Nothing is saved through an older connection: it may lead to another database, where nobody would take it away again."""
    lines, note = {}, None
    word = a_trial()
    try:
        for tool, command, _ in connected:
            line = lines[tool] = Connection(command)
            try:
                here = {t["name"] for t in line.ask("tools/list")["tools"]}
                wrong = {t["name"] for t in TOOLS} - here
                yield Step("starts", not wrong, tool, Said(f"{', '.join(sorted(wrong))} missing", "tools_missing", missing=sorted(wrong)) if wrong else "")
            except MemdepotError as e:
                yield Step("starts", False, tool, e.message, "memdepot setup")
                lines.pop(tool).close()
        names = [tool for tool, _, ours in connected if ours and tool in lines]
        for i, tool in enumerate(names):
            if note is None:
                try:
                    note = lines[tool].call("store_memory", text=f"memdepot tries out whether it works: {word}. This goes away again at once.", source_ref="memdepot doctor")["id"]
                    yield Step("saves", True, tool)
                except MemdepotError as e:
                    yield Step("saves", False, tool, e.message)
                    continue
            other = names[(i + 1) % len(names)]
            try:
                hits = [r["id"] for r in lines[other].call("search_memory", query=word)["results"]]
                yield Step("finds", note in hits, other, "" if note in hits else Said("what another tool has just saved is not found", "not_found_again"))
            except MemdepotError as e:
                yield Step("finds", False, other, e.message)
            if i + 2 > len(names):
                break
    finally:
        for line in lines.values():
            line.close()
        if note:
            with contextlib.suppress(MemdepotError):
                ask(home, "forget", id=note, approval=ask(home, "forget_plan", id=note)["approval"])
                ask(home, "purge", id=note, approval=ask(home, "purge_plan", id=note)["approval"])


class Connection:
    """The other end of mcp.py: what an AI tool does, as far as it is needed here."""

    def __init__(self, command: tuple[str, ...], cwd: str | None = None, env: dict[str, str] | None = None):
        env = {k: v for k, v in (env or os.environ).items() if k not in ("MEMDEPOT_HOME", "XDG_DATA_HOME")}        # a tool does not have them either
        try:
            self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, cwd=cwd,
                                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as e:
            raise MemdepotError("unavailable", f"{command[0]} cannot be started: {e.strerror}", "cannot_start", program=command[0], why=str(e.strerror)) from e
        self._answers: queue.Queue = queue.Queue()
        self._last = 0
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.process.stdout:
            self._answers.put(line)
        self._answers.put(None)

    def ask(self, method: str, **params) -> dict:
        self._last += 1
        meta = {"io.modelcontextprotocol/protocolVersion": NOW, "io.modelcontextprotocol/clientCapabilities": {}}
        with contextlib.suppress(OSError):
            self.process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self._last, "method": method, "params": {**params, "_meta": meta}}).encode() + b"\n")
            self.process.stdin.flush()
        while True:
            try:
                line = self._answers.get(timeout=PATIENCE)
            except queue.Empty:
                raise MemdepotError("unavailable", f"no answer in {PATIENCE} seconds", "no_answer", seconds=PATIENCE) from None
            if line is None:
                raise MemdepotError("unavailable", "it ended at once", "ended_at_once")
            try:
                answer = json.loads(line)
            except ValueError:
                raise MemdepotError("unavailable", "it says something that is not the protocol", "not_the_protocol") from None
            if answer.get("id") == self._last:
                break
        if "error" in answer:
            raise MemdepotError("unavailable", str(answer["error"].get("message"))[:300], "tool_says")
        return answer["result"]

    def call(self, tool: str, **args) -> dict:
        answer = self.ask("tools/call", name=tool, arguments=args)
        text = answer["content"][0]["text"]
        if answer.get("isError"):
            raise MemdepotError("unavailable", text[:300], "tool_says")
        return json.loads(text)

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.process.stdin.close()
        try:
            self.process.wait(15)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.process.stdout.close()

