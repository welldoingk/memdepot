"""Backups of the one file, and putting one back.

A backup is the whole database as a file of its own. Putting one back never works on the database that is in use: the server
ends, a new file is made beside it, everything that was deleted since is deleted in it again, it is compared with the backup,
and only then takes the place of the old one, in one step. Until that step nothing has changed, whatever goes wrong; and a
stop in the middle leaves the old one or the new one, never something between.

A backup is one only when it can be put back: before a copy gets its name it goes through the same look(whole=True) that a
restore begins with. How it was then (length, SHA-256) lies beside it in a file `.sum`, and it has to be so still when it is
put back, when it is counted, and before it is deleted. The database itself has no such sums, and SQLite does not notice a
letter that has changed.

Only what is true is looked at and put back (TRUTH). The tables for searching and the vectors are made from it, so a restore
never takes them over as they are: whatever is wrong with them, nothing is lost.

Like everything a setup page will use, this prints nothing and asks nothing: plan_restore() says what would happen, and
restore() does exactly that."""
from __future__ import annotations

import contextlib
import datetime as dt
import glob
import hashlib
import json
import os
import re
import secrets
import shutil
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import apsw

from . import files
from .client import Client
from .errors import MemdepotError, Said
from .home import Home
from .store import Access, open_store
from .store.base import INDEXING, READS, SCHEMA, TABLES, TIMES, fact_ids, is_line, read_log
from .store.ledger import LIVE, Line, births, knows, states, too_many
from .store.sqlite import SqliteStore
from .text import digest, instant, same_form

KEEP = 7                   # days with a backup
NOT_OURS = "memdepot does not make backups of PostgreSQL; use those of the server"
TRUTH = ("meta", "scope", "note", "fact", "replacement", "request", "removed", "event")        # the other tables are made from these
AGAIN = dt.timedelta(hours=1)        # after a backup that failed
AHEAD = dt.timedelta(days=366)       # a copy from further in the future is refused: time here would stand still until then
NAME = re.compile(r"(\d{4}-\d{2}-\d{2})(?:-(\d{6})-(before-[a-z]+))?\.db")


# ------------------------------------------------------------------ making and keeping them
def folder(home: Home) -> Path:
    return Path(f"{home.database}.backups")


def listed(home: Home) -> list[dict]:
    """The newest first: name, day, why, bytes, path. `made_here`: it is, byte by byte, what was written here (all of it is read for
    that); only such a one is counted or ever deleted. `whole`: and it could be put back then. `wrong` says what is not right. What is
    wrong with one says nothing about the others."""
    out = []
    for path in folder(home).glob("*.db") if home.is_file else ():
        if found := NAME.fullmatch(path.name):
            size, wrong, ours = 0, Said(""), False
            try:
                size = path.stat().st_size
                if (said := record(path)) is None:
                    wrong = Said("nobody has written down how it was when it was made", "no_record")
                elif size != said["bytes"] or summary(path)["sha256"] != said["sha256"]:
                    wrong = Said("it is not what it was when it was made: damaged, or somebody has changed it", "copy_changed", name=path.name)
                else:
                    ours, wrong = True, Said("") if said["whole"] else Said("the database was damaged then", "was_damaged")
            except FileNotFoundError:                  # just now
                continue
            except (MemdepotError, OSError) as e:
                wrong = e.message if isinstance(e, MemdepotError) else Said(f"it cannot be read: {e.strerror}", "file_unreadable", file=str(path))
            out.append({"name": path.name, "day": found[1], "why": found[3] or "daily", "bytes": size, "path": str(path), "made_here": ours, "whole": ours and not wrong, "wrong": wrong})
    return sorted(out, key=lambda x: (x["day"], x["why"] == "daily", x["name"]), reverse=True)


def counted(there: list[dict]) -> tuple[list[str], list[str]]:
    """The days with a backup that can be put back, the newest first; and the names of the files that are not what was written here."""
    return [b["day"] for b in there if b["why"] == "daily" and b["whole"]], [b["name"] for b in there if not b["made_here"]]


def _sum(path: Path) -> Path:
    return path.with_name(f"{path.name}.sum")


def summary(path: Path) -> dict:
    with open(path, "rb") as f:
        return {"sha256": hashlib.file_digest(f, "sha256").hexdigest(), "bytes": f.tell()}


def record(path: Path) -> dict | None:
    """How this copy was when it was made. None: nobody has written that down (it was carried here alone, or is older than that)."""
    try:
        said = json.loads(_sum(path).read_bytes())
        return {"sha256": str(said["sha256"]), "bytes": int(said["bytes"]), "whole": said["whole"] is True}
    except FileNotFoundError:
        return None
    except (ValueError, KeyError, TypeError, OverflowError, RecursionError) as e:
        raise MemdepotError("bad_copy", f"{_sum(path)} cannot be read; without it nobody knows how the backup was. Take it away to try the backup all the same", "record_unreadable", file=str(_sum(path))) from e


def copy_database(source: str | Path, to: Path, whole: bool = False) -> None:
    """One consistent state, also while others write. A file that stands alone, with its record beside it, or nothing.
    `whole`: only when it is one that can be put back."""
    files.private_folder(to.parent)
    with scratch(to) as part:
        _copy(source, part)
        try:
            look(part, whole=True)
            fine = True
        except MemdepotError:
            if whole:
                raise
            fine = False
        _finish(part, to, whole=fine)


def _finish(part: Path, to: Path, whole: bool) -> None:
    files.write_private(_sum(to), json.dumps({**summary(part), "whole": whole}), last=True)      # first: a copy is never without
    files.replace(part, to)


def _copy(source: str | Path, part: Path) -> None:
    """Every page as it is, whatever is in it."""
    with contextlib.closing(apsw.Connection(str(source), flags=apsw.SQLITE_OPEN_READWRITE)) as db, contextlib.closing(apsw.Connection(str(part))) as new:
        db.set_busy_timeout(30_000)
        with new.backup("main", db, "main") as copying:
            copying.step(-1)
        new.execute("PRAGMA synchronous=FULL; PRAGMA journal_mode=DELETE").fetchall()


def _take_truth(source: str | Path, part: Path) -> None:
    """A new database with what is true in the source, at one moment. The rest is made again when it is opened as a store: `indexing`
    says that this was not done yet. Vectors come along when they can be ones; the server makes those that are missing."""
    with contextlib.closing(apsw.Connection(str(part))) as db:
        db.set_busy_timeout(30_000)
        db.execute("PRAGMA trusted_schema=OFF; PRAGMA synchronous=OFF; PRAGMA journal_mode=MEMORY").fetchall()        # files.replace() brings it to the disk
        db.execute(TABLES.format(**SqliteStore.types))
        db.execute("ATTACH ? AS old", (str(source),))
        db.execute("BEGIN")
        for t in TRUTH:
            db.execute(f"INSERT INTO main.{t} SELECT * FROM old.{t}")
        db.execute("UPDATE main.meta SET value = '0' WHERE name = 'indexing'")
        try:
            db.execute("""SAVEPOINT vectors; INSERT INTO main.vector_space SELECT * FROM old.vector_space;
                INSERT INTO main.fact_vector SELECT v.n, v.space, v.vector FROM old.fact_vector v JOIN main.vector_space s ON s.id = v.space
                 WHERE typeof(v.vector) = 'blob' AND length(v.vector) = 4 * s.dims AND EXISTS (SELECT 1 FROM main.fact f WHERE f.n = v.n)""")
        except apsw.Error:
            db.execute("ROLLBACK TO vectors")
        db.execute("COMMIT")


def remove(path: Path) -> None:
    for end in ("", "-wal", "-shm", "-journal"):
        files.patiently(lambda end=end: Path(f"{path}{end}").unlink(missing_ok=True))


# ------------------------------------------------------------------ files that are only there for a while
UNFINISHED = re.compile(r"(.+\.[0-9a-f]{16})\.unfinished")


@contextlib.contextmanager
def scratch(beside: Path) -> Iterator[Path]:
    """A new, empty, private file with a name nobody else has, gone afterwards if it was not moved. A file `.unfinished` says first that
    it is ours, and is locked as long as we live: so tidy() knows what a stop has left, and takes away nothing else."""
    base = beside.with_name(f"{beside.name}.{secrets.token_hex(8)}")
    part, says = Path(f"{base}.part"), Path(f"{base}.unfinished")
    fd = files.open_private(says, os.O_RDWR | os.O_CREAT | os.O_EXCL)
    try:
        files.try_lock(fd, files.FAR)
        os.write(fd, json.dumps(part.name).encode())
        os.fsync(fd)
        files.keep_name(says)
        os.close(files.open_private(part, os.O_RDWR | os.O_CREAT | os.O_EXCL))
        yield part
    finally:
        with contextlib.suppress(OSError):               # what cannot go now goes with the next tidy(): what was done is done
            _take_away(part, says, fd)


def _take_away(part: Path, says: Path, fd: int) -> None:
    try:
        remove(part)
        _no_file(part).unlink(missing_ok=True)
    finally:
        os.close(fd)
    says.unlink(missing_ok=True)


def tidy(home: Home) -> None:
    """What a stop in the middle left. Also at every start of the server: a text that was deleted since may be in it."""
    if not home.is_file:
        return
    here = Path(home.database)
    for says in [*here.parent.glob(f"{glob.escape(here.name)}.*.unfinished"), *folder(home).glob("*.unfinished")]:
        if not (found := UNFINISHED.fullmatch(says.name)):
            continue
        with contextlib.suppress(OSError):
            fd = files.open_private(says, os.O_RDWR)
            name, ours = f"{found[1]}.part", files.try_lock(fd, files.FAR)          # not ours: an export is still at work
            if ours and os.read(fd, 10_000) in (b"", json.dumps(name).encode()):
                _take_away(says.with_name(name), says, fd)
            else:
                os.close(fd)


def today(clock=None) -> str:
    return (clock() if clock else dt.datetime.now(dt.UTC)).astimezone().date().isoformat()


def _trouble(home: Home) -> Path:
    return Path(f"{home.database}.no-backup.json")


def trouble(home: Home) -> dict | None:
    """What went wrong with the backup, and when: day, at, why. None: nothing has gone wrong. For status and doctor."""
    with contextlib.suppress(OSError, ValueError, TypeError, KeyError, RecursionError):
        said = json.loads(_trouble(home).read_bytes()) if home.is_file else None
        if said and dt.datetime.fromisoformat(said["at"]).tzinfo:
            return {"day": str(said["day"]), "at": str(said["at"]), "why": Said(str(said["why"]), str(said.get("reason", "")), **said.get("values", {}))}
    return None


def daily(home: Home, clock=None) -> dict | None:
    """The backup of today, if there is none and there is something to keep. Then the oldest go. For the server's round. What cannot
    be put back does not become a backup: then the others stay. Whatever goes wrong here, trouble() says so, and it is tried again
    after an hour."""
    now, day = (clock() if clock else dt.datetime.now(dt.UTC)), today(clock)
    path, made = folder(home) / f"{day}.db", False
    if not home.is_file:
        return None
    last = trouble(home)
    if last and last["day"] == day and dt.timedelta(0) <= now - dt.datetime.fromisoformat(last["at"]) < AGAIN:
        return None
    try:
        made = _seems_made(path)           # asked every minute, so not all of it is read
        if made and not last:
            return None
        if not made:
            if look(home.database).empty:
                return None
            if path.exists():
                raise MemdepotError("unavailable", f"{path} is there already, and is not what memdepot has written there. Move it to another place", "name_in_use", path=str(path))
            record(path)                   # an error when there is one that nobody can read: that is not ours either
            copy_database(home.database, path, whole=True)
            made = True
        prune(home, clock)
    except (MemdepotError, OSError, apsw.Error) as e:
        why = e.message if isinstance(e, MemdepotError) else " ".join(filter(None, [getattr(e, "strerror", None) or type(e).__name__, getattr(e, "filename", None)]))
        because = {"because": getattr(why, "reason", "") or "system"}
        why = Said(f"the backup was made, but the older ones could not be sorted out: {why}", "older_not_sorted", **because) if made else Said(f"the backup could not be made: {why}", "not_made", **because)
        with contextlib.suppress(OSError):
            files.write_private(_trouble(home), json.dumps({"day": day, "at": now.isoformat(), "why": why, "reason": why.reason, "values": why.values}))
        raise
    _trouble(home).unlink(missing_ok=True)
    return {"name": path.name, "day": day, "path": str(path)}


def _seems_made(path: Path) -> bool:
    try:
        said = record(path)
        return said is not None and said["whole"] and path.stat().st_size == said["bytes"]
    except (MemdepotError, FileNotFoundError):
        return False


def prune(home: Home, clock=None) -> None:
    """Seven days with a daily copy stay, and what was kept before a restore or an upgrade goes with the days it lies between.
    A name from the future is the work of a wrong clock and goes first. Only a copy that is still, byte by byte, what was written
    here counts as a day, or is taken away. Every other file stays, and listed() says why."""
    now, all_ = today(clock), [b for b in listed(home) if b["made_here"]]
    days = sorted((b["day"] for b in all_ if b["why"] == "daily" and b["whole"]), key=lambda d: (d <= now, d), reverse=True)
    if len(days) > KEEP:
        stay = set(days[:KEEP])
        for b in all_:
            if b["day"] not in stay and (b["why"] == "daily" or b["day"] < min(stay)):
                remove(Path(b["path"]))
                _sum(Path(b["path"])).unlink(missing_ok=True)


def before_upgrade(home: Home) -> None:
    """This program will change the tables, or how they are filled: keep what the last one left."""
    if home.is_file and Path(home.database).exists() and Path(home.database).stat().st_size:
        there = look(home.database)
        if (there.schema, there.indexing) != (SCHEMA, INDEXING) and not there.empty:
            before(home, "upgrade")


def before(home: Home, why: str, clock=None) -> Path:
    """Keep the database as it is now, whatever state it is in."""
    at = (clock() if clock else dt.datetime.now(dt.UTC)).astimezone()
    while (path := folder(home) / f"{at:%Y-%m-%d-%H%M%S}-before-{why}.db").exists() or _sum(path).exists():
        at += dt.timedelta(seconds=1)
    try:
        copy_database(home.database, path)
    except apsw.Error:                     # damaged: then its bytes, for somebody who can read them
        for end in ("-wal", ""):
            if Path(home.database + end).exists():
                with scratch(path) as part:
                    with open(home.database + end, "rb") as source, open(part, "wb") as new:
                        shutil.copyfileobj(source, new)
                    if end:
                        files.replace(part, Path(f"{path}{end}"))
                    else:
                        _finish(part, path, whole=False)
    return path


# ------------------------------------------------------------------ what is in a file
@dataclass
class Look:
    """A database, read without opening it as a store: nothing in it changes."""
    schema: int = 0
    indexing: int = 0
    person: str = ""
    scopes: list[tuple[int, str]] = field(default_factory=list)
    notes: dict[str, bool] = field(default_factory=dict)       # id: is it live?
    places: dict[str, tuple] = field(default_factory=dict)     # id of a version of a decision: project, decision, instant
    lines: set[Line] = field(default_factory=set)
    last: str = ""                                             # the last time it gave out
    requests: list[tuple] = field(default_factory=list)        # saves that were answered: caller, id, digest, note, answer, at

    @property
    def empty(self) -> bool:
        """Nothing was ever saved in it."""
        return not self.scopes

    @property
    def bare(self) -> bool:
        """Nothing is in it, neither to be found nor in the trash. (Trying out whether all works leaves such a one.)"""
        return not self.notes

    @property
    def scope(self) -> str:
        return f"me:{self.person}"


def shape(db: apsw.Connection) -> list[tuple]:
    return sorted(db.execute("SELECT type, name, tbl_name, sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'").fetchall())


def look(path: str | Path, whole: bool = False) -> Look:
    """`whole`: also check every page of what is true, that it has our tables and nothing else that could do something by itself, and
    that notes and facts are still what their own digests and ids were made from. For a copy that stands alone."""
    try:
        with contextlib.closing(apsw.Connection(str(path), flags=apsw.SQLITE_OPEN_READWRITE)) as db:
            db.set_busy_timeout(30_000)
            db.execute("PRAGMA trusted_schema=OFF; BEGIN")
            meta = dict(db.execute("SELECT name, value FROM meta").fetchall())
            if int(meta["schema"]) > SCHEMA:
                raise MemdepotError("bad_copy", "this database was written by a newer memdepot", "newer_database")
            if whole:
                if db.execute("PRAGMA page_count").fetchone()[0] * db.execute("PRAGMA page_size").fetchone()[0] != Path(path).stat().st_size:
                    raise MemdepotError("bad_copy", "this backup is not whole: it has lost its end, or something was added to it", "copy_not_whole")
                for t in ("sqlite_schema", *TRUTH):
                    if db.execute(f"PRAGMA integrity_check({t})").fetchall() != [("ok",)] or db.execute(f"PRAGMA foreign_key_check({t})").fetchall():
                        raise MemdepotError("bad_copy", "this backup is damaged", "copy_damaged")
                with contextlib.closing(apsw.Connection(":memory:")) as ours:
                    ours.execute(TABLES.format(**SqliteStore.types))
                    if shape(db) != shape(ours):
                        raise MemdepotError("bad_copy", "this is not a memdepot backup, or one of a test version", "not_a_backup")
            out = Look(int(meta["schema"]), int(meta["indexing"]), meta.get("person", ""), db.execute("SELECT n, id FROM scope ORDER BY n").fetchall())
            out.notes = {i: at is None for i, at in db.execute("SELECT id, trashed_at FROM note")}
            out.places = {i: tuple(place) for i, *place in db.execute("SELECT id, project, decision_key, valid_from FROM note WHERE decision_key IS NOT NULL")}
            out.lines = set(db.execute("SELECT seq, batch, note_id, action, at FROM removed").fetchall())
            if whole:
                said = states(out.lines)
                if not all(is_line(x) for x in out.lines) or any((s.kind, s.at, s.batch) != (("live", "", "") if at is None else ("trash", at, batch))
                       for i, at, batch in db.execute("SELECT id, trashed_at, trash_batch FROM note") for s in (said.get(i, LIVE),)):
                    raise MemdepotError("bad_copy", "this backup is damaged", "copy_damaged")
                if not _as_written(db):
                    raise MemdepotError("bad_copy", "this backup is damaged: a text in it is not the one that was saved", "copy_text_changed")
            out.requests = db.execute("SELECT caller, request_id, digest, note_id, answer, at FROM request").fetchall()
            out.last = max(db.execute(f"SELECT coalesce(max(at), '') FROM {t}").fetchone()[0] for t in TIMES)
            return out
    except (apsw.Error, KeyError, ValueError, TypeError) as e:
        raise MemdepotError("bad_copy", f"{path} cannot be read as a memdepot database", "copy_unreadable", path=str(path)) from e


def _as_written(db: apsw.Connection) -> bool:
    """Every note has a digest of its text, project, source and tool, every fact an id made from its text."""
    facts: dict[str, list] = {}
    for note, fact, text in db.execute("SELECT note_id, id, text FROM fact ORDER BY note_id, seq"):
        facts.setdefault(note, []).append((fact, text))
    for note, project, made_by, source, text, same in db.execute("SELECT id, project, made_by, source_ref, text, same FROM note"):
        theirs = facts.get(note, [])
        if digest(project, made_by, source, same_form(text)) != same or not theirs or fact_ids(note, [t for _, t in theirs]) != [f for f, _ in theirs]:
            return False
    return True


# ------------------------------------------------------------------ putting one back
@dataclass(frozen=True)
class Plan:
    """What restore() would do. `approval` stands for exactly this."""
    path: str
    as_it_was: bool
    made: str                 # the last change in the copy
    notes: int                # that can be found afterwards
    trashed: int              # that are in the trash afterwards
    deleted_again: int        # live in the copy, deleted since, and deleted again
    comes_back: int           # only as it was: deleted since, and live again
    lost: int                 # saved since, also when it is in the trash by now: not there afterwards
    other_memory: bool        # a copy of another database, into this new one
    as_made: bool             # it is, byte by byte, what was written when it was made. False: nobody has written that down
    approval: str = ""


def find(home: Home, name: str) -> Path:
    """A name or a day from the list, or a path. The list is not made for it: another backup may be the one that cannot be read."""
    path = folder(home) / (name if name.endswith(".db") else f"{name}.db")
    if not NAME.fullmatch(path.name) or path.parent != folder(home) or not path.is_file():
        path = Path(name).absolute()
    if not path.is_file():
        raise MemdepotError("not_found", f"there is no backup {name}", "no_such_backup", name=str(name))
    return path


def plan_restore(home: Home, name: str, as_it_was: bool = False, clock=None) -> Plan:
    if not home.is_file:
        raise MemdepotError("bad_request", NOT_OURS, "not_a_file_database")
    path = find(home, name)
    if Path(home.database).exists() and os.path.samefile(path, home.database):
        raise MemdepotError("bad_request", "this is the database that is in use", "database_in_use")
    made = _as_made(path)                  # before it is opened: a copy that has changed is none, whatever is in it
    return _judge(path, made, look(path, whole=True), _here(home), _file(home), as_it_was, clock)


def _as_made(path: Path) -> tuple[str, bool]:
    """The SHA-256 of the file, and whether that is what it was when it was made. A copy that has changed since is none."""
    now, then = summary(path), record(path)
    if then and (now["sha256"], now["bytes"]) != (then["sha256"], then["bytes"]):
        raise MemdepotError("bad_copy", f"{path.name} is not what it was when it was made ({_sum(path).name} says so): it is damaged, or somebody has changed it", "copy_changed", name=path.name)
    return now["sha256"], then is not None


def _here(home: Home) -> Look | None:
    """What is in use now. None: there is nothing, or nothing that can be read."""
    if not Path(home.database).exists():
        return None
    try:
        return look(home.database)
    except MemdepotError as e:
        if "newer" in e.message:
            raise MemdepotError("unavailable", "the database here was written by a newer memdepot", "newer_database") from e
        return None


def _file(home: Home) -> dict[str, set[Line]]:
    return read_log(home.removed_log or Path(f"{home.database}.removed.jsonl"))


def _judge(path: Path, made: tuple[str, bool], copy: Look, here: Look | None, file: dict[str, set[Line]], as_it_was: bool, clock) -> Plan:
    if len(copy.scopes) > 1 or (copy.scopes and copy.scopes[0][1] != copy.scope):
        raise MemdepotError("bad_copy", "this is not the memory of one person", "not_one_person")
    other = here is not None and here.scope != copy.scope
    if other and not here.bare:            # its notes would go, and nobody could say what was deleted of these
        raise MemdepotError("bad_copy", f"this is a backup of another memory, and the one here is not empty. Put {path.name} back into a new one"
                            " (memdepot setup --database), or set the database here aside first", "another_memory", name=path.name)
    now = (clock() if clock else dt.datetime.now(dt.UTC)) + AHEAD
    if copy.last > instant(now) and copy.last > (here.last if here else ""):
        raise MemdepotError("bad_copy", f"this copy says it was made at {copy.last}, and here it is much earlier. Check the clock of this computer", "clock_behind", made=copy.last)
    known = file.get(copy.scope, set()) | (here.lines if here and not other else set())
    if not as_it_was and not (knows(known, copy.lines, copy.last) if copy.scopes else births(known) or (here is not None and not other)):
        raise MemdepotError("bad_copy", "nobody here knows what was deleted after this copy was made: the list of removals beside the"
                            " database is not the one this copy belongs to. It can only be put back as it was (--as-it-was)", "removals_unknown")
    was, then = states(copy.lines), states(copy.lines if as_it_was else known | copy.lines)
    after = {n: then.get(n, LIVE).kind for n in copy.notes}
    after |= dict.fromkeys(too_many({n: p for n, p in copy.places.items() if after[n] == "live"}, then), "trash")
    said = states(known | copy.lines)
    plan = {"path": str(path), "as_it_was": as_it_was, "made": copy.last,
            "notes": sum(k == "live" for k in after.values()), "trashed": sum(k == "trash" for k in after.values()),
            "deleted_again": sum(was.get(n, LIVE).kind == "live" and k != "live" for n, k in after.items()),
            "comes_back": sum(k == "live" and said.get(n, LIVE).kind != "live" for n, k in after.items()),
            "lost": sum(n not in copy.notes for n in here.notes) if here else 0, "other_memory": other}
    content, plan["as_made"] = made
    in_use = here and [here.scope, sorted(here.notes.items())]                       # whose it is, and which notes would go: not only how many
    return Plan(**plan, approval=digest([plan, content, sorted(copy.notes), sorted(known | copy.lines), in_use])[:32])


@contextlib.contextmanager
def alone(home: Home) -> Iterator[None]:
    """No server, and none can start: every request waits, or gets an error, until this is over."""
    client = Client(home, "restore")
    try:
        for _ in range(20):                # a tool may start one again before we are there
            with contextlib.suppress(MemdepotError):
                client.ask("stop")
            client.close()
            with home.lock(wait=2) as ours:
                if ours:
                    yield
                    return
        raise MemdepotError("unavailable", "the memdepot server does not end; close your AI tools and try again", "server_stays")
    finally:
        client.close()


def restore(home: Home, plan: Plan, progress: Callable[[str], None] = lambda step: None, clock=None) -> dict:
    """`progress` hears: stopping, unpacked, compared, kept, done. Whoever calls this again after a stop starts from the beginning."""
    progress("stopping")
    with alone(home):
        return put_back(home, plan, progress, clock)


def put_back(home: Home, plan: Plan, progress=lambda step: None, clock=None) -> dict:
    """Only by who has the database alone. An error says that nothing has changed. What goes wrong after the new file has taken its
    place is no error any more: it is said in `warning`."""
    tidy(home)
    path, here, file = Path(plan.path), _here(home), _file(home)
    with scratch(Path(home.database)) as aside:
        copy = look(path, whole=True)      # first: what is taken from it is what was looked at, or it has changed
        _take_truth(path, aside)
        made = _as_made(path)
        if _judge(path, made, copy, here, file, plan.as_it_was, clock) != plan:
            raise MemdepotError("changed", "this is not what was shown before; look again", "plan_changed")
        same = here is not None and here.scope == copy.scope
        known = file.get(copy.scope, set()) | (here.lines if same else set())
        heard = max([here.last if here else "", *(x[4] for x in known)])
        store = SqliteStore(aside, removed_log=_no_file(aside), clock=clock)
        try:
            store.maintenance.take_over(known, heard, plan.as_it_was, here.requests if same else [])
            store.maintenance.scrub()
            progress("unpacked")
            found = compare(path, copy, store, plan)
        finally:
            store.close()
        progress("compared")
        kept = before(home, "restore", clock) if Path(home.database).exists() and not (here and here.bare) else None
        sure = kept is None or files.keep_name(kept)
        progress("kept")
        if here and Path(home.database + "-wal").exists():
            raise MemdepotError("unavailable", "another program has the database open; close it and try again", "database_open_elsewhere")
        for end in ("-wal", "-shm"):       # of a damaged database: it is in the backup now
            files.patiently(lambda end=end: Path(home.database + end).unlink(missing_ok=True))
        sure = files.replace(aside, Path(home.database)) and sure
    warning = Said("") if sure else Said("the system does not say whether this would outlast a power cut in the next moments", "not_sure_on_disk")
    try:
        open_store(home.database, removed_log=home.removed_log, clock=clock).close()   # the file learns what was said here
    except Exception as e:
        warning = Said(f"the new database is in its place, but opening it gave an error ({type(e).__name__}); try memdepot doctor", "opening_failed", why=type(e).__name__)
    progress("done")
    return {**found, "database": home.database, "kept": str(kept) if kept else None, "warning": warning}


def _no_file(aside: Path) -> Path:
    return Path(f"{aside}.removed.jsonl")


def compare(path: Path, copy: Look, store: SqliteStore, plan: Plan) -> dict:
    """The new database against the backup, read in another way than it was made: every text, every line of decisions, the
    trash, and one search. Raises when something is not as it has to be."""
    def wrong(what: str):
        raise MemdepotError("bad_copy", f"the backup was not put back: {what} did not come out right. Nothing was changed", "restore_differs", what=what)
    columns = "id, project, text, made_by, source_ref, created_at, day, decision_key, valid_from"
    with contextlib.closing(apsw.Connection(str(path), flags=apsw.SQLITE_OPEN_READWRITE)) as db:
        notes = {r[0]: r for r in db.execute(f"SELECT {columns} FROM note")}
        facts = set(db.execute("SELECT id, note_id, seq, context, text FROM fact"))
        links = set(db.execute("SELECT old_fact_id, new_note_id FROM replacement"))
    with store._read() as tx:
        lines = set(tx.run("SELECT seq, batch, note_id, action, at FROM removed"))
        new = {r[0]: r for r in tx.run(f"SELECT {columns} FROM note")}
        there = {n: (at, batch) for n, at, batch in tx.run("SELECT id, trashed_at, trash_batch FROM note")}
        new_facts, new_links = set(tx.run("SELECT id, note_id, seq, context, text FROM fact")), set(tx.run("SELECT old_fact_id, new_note_id FROM replacement"))
    said = states(lines)
    stay = {n for n in notes if said.get(n, LIVE).kind != "gone"}
    if new != {n: notes[n] for n in stay} or new_facts != (kept := {f for f in facts if f[1] in stay}):
        wrong("a text")
    if new_links != {x for x in links if x[1] in stay and x[0] in {f[0] for f in kept}}:
        wrong("what replaced what")
    if not copy.lines <= lines or {n: (s.at, s.batch) if (s := said.get(n, LIVE)).kind == "trash" else (None, None) for n in stay} != there:
        wrong("the trash")
    if plan.as_it_was and {n: said.get(n, LIVE) for n in notes} != {n: states(copy.lines).get(n, LIVE) for n in notes}:
        wrong("the trash")
    if store.maintenance.person() != copy.person and copy.person:
        wrong("the owner")
    who = Access(copy.person or "x", "restore", frozenset({copy.scope}), copy.scope)
    decisions: dict[tuple, list] = {}
    live = [notes[n] for n in stay if there[n][0] is None]
    for r in live:
        if r[7] is not None:
            decisions.setdefault((r[1], r[7]), []).append((r[8], r[0]))
    for (project, key), versions in decisions.items():
        if [(v["since"], v["id"]) for v in store.history(who, project, key)] != sorted(versions):
            wrong("the versions of a decision")
    searched = _one_search(store, who)
    if searched is False:
        wrong("a search")
    return {"notes": len(live), "trashed": len(stay) - len(live), "decisions": len(decisions), "searched": bool(searched)}


def _one_search(store: SqliteStore, who: Access) -> bool | None:
    """Is a fact found by its rarest word (each has one, at least its day)? None: there is nothing to look for."""
    at = store.now()
    with store._read() as tx:
        row = tx.one("SELECT n, id FROM fact_index WHERE starts <= ? AND (ends IS NULL OR ends > ?) ORDER BY starts DESC, id LIMIT 1", (at, at))
        word = row and tx.one("""SELECT w.word FROM fact_word w WHERE w.n = ? ORDER BY (SELECT count(*) FROM fact_word o WHERE o.scope = w.scope AND o.word = w.word), w.word LIMIT 1""", (row[0],))
        if tx.one("SELECT count(*) FROM fact_index") != tx.one("SELECT count(*) FROM fact f JOIN note n ON n.id = f.note_id WHERE n.trashed_at IS NULL"):
            return False
    if not row:
        return None
    return bool(word) and row[1] in [i for i, _ in store.words(who, {word[0]: 1}, at, 100_000)]


# ------------------------------------------------------------------ for people and other programs
def export(home: Home, to: Path) -> int:
    """Every live memory as one line of JSON: the text, its facts, versions and where it came from. Returns how many."""
    if not home.is_file:
        raise MemdepotError("bad_request", "export is only there for the database on this computer", "not_a_file_database")
    if not Path(home.database).exists():
        raise MemdepotError("not_found", "nothing has been saved yet", "nothing_saved")
    if (there := look(home.database)).schema not in READS:
        raise MemdepotError("unavailable", "this database was written by a test version of memdepot and cannot be read any more", "old_test_database")
    with scratch(Path(home.database)) as aside:            # the server goes on
        _take_truth(home.database, aside)                  # since when something was true is in the tables for searching: they are made again
        person = there.person
        log = home.removed_log or Path(f"{home.database}.removed.jsonl")
        if log.exists():                                   # after the database: what is said meanwhile counts as well
            files.write_private(_no_file(aside), files.patiently(log.read_bytes).decode("utf-8", "replace"))
        store = SqliteStore(aside, removed_log=_no_file(aside))        # opening it joins the two, as every start does
        try:
            notes = store.export(Access(person, "export", frozenset({f"me:{person}"}), f"me:{person}")) if person else []
        finally:
            store.close()
        with os.fdopen(files.open_private(to, os.O_WRONLY | os.O_CREAT | os.O_EXCL), "w", encoding="utf-8") as f:
            for n in notes:
                f.write(json.dumps({k: v for k, v in n.items() if v not in (None, "", [])}, ensure_ascii=False) + "\n")
        return len(notes)
