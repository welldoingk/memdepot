"""Random histories. Everything that can happen to a note is mixed, with restarts, clocks that
are set back, a file of removals that lost its end, databases put back or lost, backups of here and of somewhere else.

Beside the store lives a model that knows nothing of its code. It writes down itself which lines each event adds, what they
say about each note, and what time it is, from the clock of the test alone. After every step the store has to agree: the
notes, the trash, the decisions, the time, the lines in the database and in the file; and of what is gone, not a byte is left.

    uv run pytest tests/test_history.py                                  # a few short histories
    MEMDEPOT_HISTORIES=1000 uv run pytest tests/test_history.py -n 5     # many
    MEMDEPOT_WAYS=save,forget,... narrows down what happens"""
from __future__ import annotations

import datetime as dt
import itertools
import json
import os
import random
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from conftest import Clock
from helpers import Db, Person, index_is_right, owner, purge
from memdepot import backup
from memdepot.errors import MemdepotError
from memdepot.store import open_store

BOTH = {                   # how often
    "save": 6, "save_again": 1, "decide": 6, "decide_at": 5, "forget": 9, "restore": 4, "purge": 3, "expire": .7, "clean": 1, "copy": 5,
    "retry": 3, "restart": 2, "clock": 3, "file_torn": 2, "stopped_before_the_file": 1.5, "put_back": 2, "put_back_file_torn": 1.5}
ONE_FILE = {"backup_today": 1.5, "export": 1, "back_to_copy": 4, "back_as_it_was": 2.5, "database_lost": 2, "new_place": 1, "from_elsewhere": 1.2}
WAYS = {**BOTH, **ONE_FILE}
INSTANTS = [f"2026-12-{d:02d}T00:00:00.000000Z" for d in (1, 2, 24, 26)]
MOVES = [dict(hours=1), dict(hours=-1), dict(days=2), dict(days=-2), dict(minutes=5)]
NEAR = dt.timedelta(milliseconds=100)       # the store counts microseconds while its clock stands still; the clock here moves by minutes


@dataclass(frozen=True)
class Note:
    text: str
    key: str = ""
    at: str = ""                    # the instant that was given for a decision
    born: int = 0


@dataclass(frozen=True)
class Line:
    """What was said about a note, or (no note) about a history."""
    number: int
    action: str
    note: str
    name: int                       # of what went to the trash together, of a deletion, or of a history
    at: dt.datetime
    order: int = 0                  # which of all things that happened anywhere this was. Of a history that came with a copy: the last that is known of it


@dataclass
class Copy:
    path: str
    last: int                       # what was the last thing written, in the order of all that happened anywhere
    time: dt.datetime
    notes: dict[str, Note]
    lines: set[Line]
    answered: dict[int, tuple] = field(default_factory=dict)


@dataclass
class World:
    db: Db
    rng: random.Random
    clock: Clock = field(default_factory=Clock)
    count: itertools.count = field(default_factory=lambda: itertools.count(1))
    notes: dict[str, Note] = field(default_factory=dict)          # in the database now, also those in the trash
    lines: set[Line] = field(default_factory=set)                 # that are known here
    copies: list[Copy] = field(default_factory=list)
    written: dt.datetime = dt.datetime.min.replace(tzinfo=dt.UTC)     # the last time that is in the database ...
    last: int = 0                                                 # ... and which of all things was written then
    answered: dict[int, tuple] = field(default_factory=dict)      # saves, by the number they were sent with: note, when, how
    done: list[str] = field(default_factory=list)
    ways: dict[str, float] = field(default_factory=dict)
    seen: dict[str, Note] = field(default_factory=dict)
    ids: dict[int, str] = field(default_factory=dict)             # what the store calls the things that have a name here
    which: dict[tuple, Line] = field(default_factory=dict)        # a line of the store: the line of the model
    by_hand: set[int] = field(default_factory=set)                # histories whose file somebody has put back by hand: they may have two ends

    def __post_init__(self):
        self.time = self.written
        self.open()
        if self.rng.random() < .5:                               # a copy from before the first memory
            self.copy()

    # ------------------------------------------------------------------ the store
    def open(self) -> None:
        self.store = open_store(self.db.where, removed_log=self.db.log, clock=self.clock)
        self.me = Person(self.store, owner(self.store))
        self.who = self.me.who
        self.time = max([self.written, *(x.at for x in self.lines)])

    def kept(self, path: str) -> Copy:
        """A copy of the database as it is, with all lines that are known here."""
        return Copy(path, max([self.last, *(x.order for x in self.lines)]), max([self.written, *(x.at for x in self.lines)]), dict(self.notes), set(self.lines), dict(self.answered))

    # ------------------------------------------------------------------ the model: time, lines, states
    def now(self) -> dt.datetime:
        self.time = max(self.time, self.clock.at)
        return self.time

    def wrote(self) -> dt.datetime:
        self.written, self.last = self.now(), next(self.count)
        return self.written

    def say(self, *said: tuple[str, str, int]) -> None:
        """(action, note, name) for each: one event, one number."""
        number, order = 1 + max((x.number for x in self.lines), default=0), next(self.count)
        self.lines |= {Line(number, action, note, name, self.now(), order) for action, note, name in said}

    def born(self) -> None:
        if not self.histories():
            name = next(self.count)
            self.lines.add(Line(0, "new", "", name, self.now(), name))

    def histories(self, lines=None) -> set[int]:
        lines = self.lines if lines is None else lines
        return {x.name for x in lines if x.action == "new"} - set(self.came(lines))

    def came(self, lines) -> dict[int, int]:
        """With a copy, and until when it is known."""
        return {x.name: max(y.order for y in lines if (y.action, y.note, y.name) == ("undo", "", x.name)) for x in lines if x.action == "undo" and not x.note}

    def about(self, note: str, lines: set[Line]) -> tuple:
        """live, gone, or trash with the group and the time. The same number twice: trash, and of two groups the one with the higher ID."""
        undone = {x.name for x in lines if x.note == note and x.action == "undo"}
        if any(x.note == note and x.action == "purge" and x.name not in undone for x in lines):
            return ("gone",)
        last = max((x for x in lines if x.note == note and x.action in ("trash", "restore")), key=lambda x: (x.number, x.action == "trash", self.ids.get(x.name, "")), default=None)
        return ("trash", last.name, last.at) if last and last.action == "trash" else ("live",)

    def state(self, note: str) -> tuple:
        return self.about(note, self.lines)

    def those(self, state: str) -> list[str]:
        return sorted((n for n in self.notes if self.state(n)[0] == state), key=lambda n: self.notes[n].born)

    def in_the_way(self, note: str) -> list[str]:
        """Live, the same decision at the same instant."""
        k = self.notes[note]
        return [n for n in self.those("live") if k.at and n != note and (self.notes[n].key, self.notes[n].at) == (k.key, k.at)]

    def settle(self, notes: dict[str, Note]) -> None:
        """These notes came from somewhere. What is gone goes, and of two versions for one instant the one that was spoken of
        last stays (the same number: the higher id); the others go to the trash, each for itself."""
        self.notes = {n: k for n, k in notes.items() if self.state(n)[0] != "gone"}
        spoken = {n: max((x.number for x in self.lines if x.note == n and x.action in ("trash", "restore")), default=0) for n in self.notes}
        losers = {min((n, o), key=lambda i: (spoken[i], i)) for n in self.those("live") for o in self.in_the_way(n)}
        for n in sorted(losers):
            self.say(("trash", n, next(self.count)))

    # ------------------------------------------------------------------ what can happen
    def added(self, saved: dict, note: Note, how: dict) -> None:
        self.born()
        self.notes[saved["id"]] = note
        self.answered[note.born] = (saved["id"], self.wrote(), saved, how)

    def retry(self):
        """A tool sends a save again that was answered already. It gets that answer, or hears that this is no longer so: nothing is
        saved, whatever way what it saved has gone meanwhile."""
        if known := [n for n, (_, at, *_) in self.answered.items() if self.now() - at < dt.timedelta(days=6, hours=20)]:
            note, _, saved, how = self.answered[self.rng.choice(known)]
            assert self.attempt(lambda: self.me.save(**how)) == (saved if note in self.notes and self.state(note)[0] == "live" else "changed")

    def save(self):
        n = next(self.count)
        how = {"text": f"thing number {n} is here", "source": f"s{n}", "request_id": f"r{n}"}
        self.added(self.me.save(**how), Note(how["text"], born=n), how)

    def save_again(self):
        """Nothing new, but it was answered at a time, and time does not go back behind that."""
        if plain := [n for n in self.those("live") if not self.notes[n].key]:
            note = self.rng.choice(plain)
            n = next(self.count)
            how = {"text": self.notes[note].text, "source": f"s{self.notes[note].born}", "request_id": f"r{n}"}
            facts = [f["id"] for f in self.store.read(self.who, note)["facts"]]
            saved = self.me.save(**how)
            assert facts and saved == {"id": note, "facts": facts, "created": False, "redacted": []}
            self.answered[n] = (note, self.wrote(), saved, how)

    def decide(self):
        n, key = next(self.count), f"auto{self.rng.randrange(2)}"
        how = {"text": f"decision number {n} is made", "decision_key": key, "request_id": f"r{n}"}
        self.added(self.me.save(**how), Note(how["text"], key, born=n), how)

    def decide_at(self):
        n = next(self.count)
        note = Note(f"decision number {n} is made", f"timed{self.rng.randrange(2)}", self.rng.choice(INSTANTS), n)
        taken = any((k.key, k.at) == (note.key, note.at) and self.state(i)[0] == "live" for i, k in self.notes.items())
        how = {"text": note.text, "decision_key": note.key, "valid_from": note.at, "request_id": f"r{n}"}
        made = self.attempt(lambda: self.me.save(**how))
        assert (made == "decision_conflict") == taken, made
        if not taken:
            self.added(made, note, how)

    def forget(self):
        if live := self.those("live"):
            note = self.rng.choice(live)
            version, key, group = self.rng.random() < .6, self.notes[note].key, next(self.count)
            self.me.forget(note, version=version)
            self.say(*[("trash", n, group) for n in live if n == note or (key and not version and self.notes[n].key == key)])
            self.wrote()

    def together(self) -> list[str]:
        """Of something in the trash: all that went there with it."""
        if not (there := self.those("trash")):
            return []
        group = self.state(self.rng.choice(there))[1]
        return [n for n in there if self.state(n)[1] == group]

    def restore(self):
        if group := self.together():
            out = self.attempt(lambda: self.store.restore(self.who, self.rng.choice(group)))
            if any(self.in_the_way(n) for n in group):
                assert out == "decision_conflict", out
            else:
                assert sorted(out["notes"]) == sorted(group), out
                self.say(*[("restore", n, 0) for n in group])
                self.wrote()

    def purge(self):
        if group := self.together():
            assert sorted(purge(self.store, self.who, self.rng.choice(group))["notes"]) == sorted(group)
            self.are_gone(group)

    def are_gone(self, notes):
        if notes:
            name = next(self.count)
            self.say(*[("purge", n, name) for n in notes])
            for n in notes:
                del self.notes[n]
            self.wrote()

    def clean(self):
        self.store.maintenance.clean_up()
        self.are_gone([n for n in self.those("trash") if self.state(n)[2] < self.now() - dt.timedelta(days=30)])

    def expire(self):
        self.clock.tick(days=31)
        self.clean()

    def copy(self):
        self.store.close()
        self.copies.append(self.kept(self.db.keep()))
        self.copies = self.copies[-6:]
        self.open()

    def backup_today(self):
        """The server's own, while it is at work. It is one more copy; and a day has one."""
        made, had = backup.daily(self.db, self.clock), {b["day"] for b in backup.listed(self.db) if b["why"] == "daily"}
        assert len(had) <= backup.KEEP and (made is None or made["day"] in had)
        if made:
            assert any(x.action == "new" for x in self.lines)
            self.copies.append(self.kept(made["path"]))
        self.copies = [c for c in self.copies if (self.db.folder / c.path).exists()]

    def a_copy(self) -> Copy | None:
        return self.rng.choice(self.copies) if self.copies else None

    # ------------------------------------------------------------------ the command: a new file, compared, put in the place
    def known_since(self, copy: Copy, there: bool = True) -> bool | None:
        """Does anybody here know all that was deleted after the copy was made?"""
        if not copy.lines:                                        # nothing is in it that could come back
            return there or bool(self.histories())
        came = self.came(self.lines)
        # One history has one time. Only when a file was put back by hand, and the clock was set back as well, two things that
        # do not know of each other can have been written in it, and the later one looks earlier
        earlier = {x.name for x in self.lines if x.action == "undo" and not x.note and x.at - copy.time > NEAR}
        unknown = {h for h in self.histories(copy.lines) if h not in self.histories() and not (h in came and (copy.last <= came[h] or h in earlier))}
        if unknown and unknown <= self.by_hand & came.keys() and all(abs(x.at - copy.time) <= NEAR for x in self.lines if x.action == "undo" and not x.note and x.name in unknown):
            return None                                           # the same, while the clock stood still: which was first only the store's microseconds say
        return not unknown

    def bring_back(self, copy: Copy, as_it_was: bool, there: bool = True):
        """`there`: the database of these notes is still there. If not, what is known is what the file says."""
        allowed, self.time = as_it_was or self.known_since(copy, there), max(self.time, self.written)
        out = self.attempt(lambda: self.db.restore(self.db.folder / copy.path, as_it_was, clock=self.clock))
        allowed = out != "bad_copy" if allowed is None else allowed
        assert (out == "bad_copy") != allowed, (out, allowed)
        if not allowed:
            return False
        self.answered = {**(self.answered if there else {}), **copy.answered}
        self.time = max([self.written, copy.time, *(x.at for x in self.lines | copy.lines)])
        known, self.lines = self.lines, self.lines | copy.lines
        if copy.lines:
            if as_it_was:
                if new := self.histories(copy.lines) - self.histories(known):
                    number = 1 + max(x.number for x in self.lines)
                    self.lines |= {Line(number, "undo", "", h, copy.time, copy.last) for h in new}
                again = []
                for n in copy.notes:
                    if (want := self.about(n, copy.lines)) != self.about(n, known | copy.lines):
                        again.append(("trash", n, want[1], want[2]) if want[0] == "trash" else ("restore", n, 0, self.now()))
                        undone = {x.name for x in self.lines if x.note == n and x.action == "undo"}
                        again += [("undo", n, x.name, self.now()) for x in self.lines if x.note == n and x.action == "purge" and x.name not in undone]
                number, order = 1 + max(x.number for x in self.lines), next(self.count)
                self.lines |= {Line(number, *x, order) for x in again}
            self.born()
            self.settle(copy.notes)
            self.wrote()
        else:
            self.notes, self.last = {}, copy.last
            self.written = max([copy.time, *(x.at for x in self.lines), *(at for _, at, *_ in self.answered.values())])
        self.open()
        assert not as_it_was or not copy.lines or {n: self.state(n) for n in copy.notes} == {n: self.about(n, copy.lines) for n in copy.notes}
        return True

    def back_to_copy(self):
        if copy := self.a_copy():
            self.store.close()
            if not self.bring_back(copy, False):
                self.open()

    def back_as_it_was(self):
        if copy := self.a_copy():
            self.store.close()
            self.bring_back(copy, True)

    def lost(self):
        """The database is gone. Perhaps a tool has already asked, and there is a new one, of somebody else."""
        self.store.close()
        self.db.put_back(None)
        self.notes, self.answered, self.written, self.last = {}, {}, dt.datetime.min.replace(tzinfo=dt.UTC), 0
        if (what := self.rng.random()) < .5:
            store = open_store(self.db.where, removed_log=self.db.log, clock=self.clock)
            if what < .3:                                         # and `memdepot setup` has tried it out: time has begun there
                new = Person(store, owner(store))
                purge(store, new.who, new.forget(new.save("does it work?")["id"])["notes"][0])
                self.written = self.clock.at
                if what < .15:
                    self.clock.tick(hours=-1)
            store.close()

    def database_lost(self):
        if copy := self.a_copy():
            self.lost()
            if not self.bring_back(copy, False, there=False):
                assert self.bring_back(copy, True, there=False)

    def new_place(self):
        """The file beside it is gone as well: another computer, and nothing but the backups."""
        if copy := self.a_copy():
            self.lost()
            self.db.log.unlink(missing_ok=True)
            self.lines = set()
            assert not self.bring_back(copy, False, there=False) and self.bring_back(copy, True, there=False)

    def from_elsewhere(self):
        """A backup went to another computer, life went on there, and now a backup comes from there."""
        if not (copy := self.a_copy()) or not copy.lines:
            return
        folder = self.db.folder / f"elsewhere{next(self.count)}"
        folder.mkdir()
        kept = self.db.folder / copy.path
        other = World(Db("sqlite", str(folder / "memory.db"), folder), self.rng, self.clock, self.count, ids=self.ids, which=self.which, by_hand=self.by_hand, copies=[Copy(str(kept), copy.last, copy.time, copy.notes, copy.lines, copy.answered)])
        other.store.close()
        other.copies = other.copies[:1]
        assert other.bring_back(other.copies[0], True)
        for _ in range(6):
            other.step({w: BOTH[w] for w in ("save", "decide_at", "forget", "restore", "purge", "restart")})
        other.copy()
        other.store.close()
        theirs = other.copies[-1]
        theirs.path = str(folder / theirs.path)
        self.store.close()
        assert not self.bring_back(theirs, False)
        self.bring_back(theirs, True)
        self.copies.append(theirs)

    # ------------------------------------------------------------------ files that somebody else puts back, or that are damaged
    def restart(self):
        self.store.close()
        self.open()

    def clock_(self):
        self.clock.tick(**self.rng.choice(MOVES))
        if self.rng.random() < .8:
            self.restart()

    def tear(self) -> list | None:
        """The end of the last line is lost; returns that line."""
        data = self.db.log.read_bytes() if self.db.log.exists() else b""
        if not data:
            return None
        last = data.rstrip(b"\n").rsplit(b"\n", 1)[-1]
        cut = self.rng.choice([0, 1, 2, self.rng.randint(1, len(last)), len(last) - 1])
        self.db.log.write_bytes(data.rstrip(b"\n")[:len(data.rstrip(b"\n")) - cut])
        try:
            return json.loads(last) if cut else None
        except ValueError:                   # it had lost its end before, and nobody has written since
            return None

    def file_torn(self):
        self.store.close()
        self.tear()
        self.open()

    def stopped_before_the_file(self):
        self.store._log_write = lambda rows: None
        self.rng.choice([self.forget, self.restore, self.purge])()
        self.restart()

    def older(self, copy: Copy) -> None:
        """Somebody has put the file of the database back by hand. That is the same as the command."""
        self.db.put_back(copy.path)
        self.by_hand |= self.histories(copy.lines) | self.histories()
        self.written, self.last, self.answered = copy.time, copy.last, dict(copy.answered)
        self.lines |= copy.lines
        self.time = max([self.written, *(x.at for x in self.lines)])
        self.born() if copy.lines or self.lines else None
        self.settle(copy.notes)
        self.open()

    def put_back(self):
        if copy := self.a_copy():
            self.store.close()
            if self.knows_all(copy):
                self.older(copy)
            else:
                self.open()

    def export(self):
        """Also from a file that was put back by hand, and that nobody has opened since: what it says is what a start would find."""
        copy, to = self.a_copy(), self.db.folder / f"export{next(self.count)}"
        self.store.close()
        by_hand = bool(copy and self.rng.random() < .7 and self.knows_all(copy))
        if by_hand:
            self.db.put_back(copy.path)
        before = self.db.bytes()
        backup.export(self.db, to)
        there = {json.loads(line)["id"] for line in to.read_text(encoding="utf-8").splitlines()}
        to.unlink()
        assert self.db.bytes() == before
        if by_hand:
            self.older(copy)
        else:
            self.open()
        assert there == set(self.those("live"))

    def knows_all(self, copy: Copy) -> bool:
        """A file from somewhere else put here by hand has another name than the list beside it, or a list nobody knows: not this test."""
        return bool(self.histories(copy.lines) & self.histories()) or not copy.lines and not self.came(self.lines)

    def put_back_file_torn(self):
        """The one case where something said is really lost: the last line, when the database that is put back is older."""
        copy = self.a_copy()
        if copy and self.knows_all(copy):
            self.store.close()
            if (lost := self.tear()) and lost[0] == self.who.write:       # it may be of the database that was only tried out
                self.lines.discard(self.which[tuple(lost[1:])])
            self.older(copy)

    @staticmethod
    def attempt(call):
        try:
            return call()
        except MemdepotError as e:
            return e.code

    # ------------------------------------------------------------------ both must agree
    def check(self) -> None:
        live, trash = self.those("live"), self.those("trash")
        assert sorted(n["id"] for n in self.store.export(self.who)) == sorted(live)
        now = self.store.now()
        assert self.near(now, self.now()), "the time"
        with self.store._read() as tx:
            rows = {r[0]: r[1:] for r in tx.run("SELECT id, trash_batch, trashed_at FROM note WHERE trashed_at IS NOT NULL", ())}
            lines = [tuple(r) for r in tx.run("SELECT r.seq, r.batch, r.note_id, r.action, r.at FROM removed r JOIN scope s ON s.n = r.scope WHERE s.id = ?", (self.who.write,))]
        assert sorted(rows) == sorted(trash)
        for n in trash:
            _, group, since = self.state(n)
            assert self.near(rows[n][1], since)
            assert {o for o in trash if rows[o][0] == rows[n][0]} == {o for o in trash if self.state(o)[1] == group}, "what went to the trash together"
        for key in ("auto0", "auto1", "timed0", "timed1"):
            line = [self.notes[n] for n in live if self.notes[n].key == key]
            line = [k for k in sorted(line, key=lambda k: (k.at, k.born)) if not k.at or dt.datetime.fromisoformat(k.at) <= self.time]
            assert self.me.answer(key, now) == (line[-1].text if line else None), key
        # the lines: what the model expects, in the database, and in the file beside it
        assert Counter((n, note, action) for n, _, note, action, _ in lines) == Counter((x.number, x.note, x.action) for x in self.lines)
        for line in sorted(set(lines) - self.which.keys()):
            there = [x for x in self.lines - set(self.which.values()) if (x.number, x.note, x.action) == (line[0], line[2], line[3]) and self.near(line[4], x.at)]
            assert there, "a line at another time"
            self.which[line] = there[0]
            self.ids[there[0].name] = line[1]
        in_file = Counter(tuple(x[1:]) for x in self.whole_lines() if x[0] == self.who.write)
        assert in_file == Counter(lines), "the file and the database say different things"
        self.nothing_is_left()

    def whole_lines(self) -> list:
        out = []
        for line in self.db.log.read_text().splitlines() if self.db.log.exists() else ():
            try:
                out.append(json.loads(line))
            except ValueError:               # the end that was torn off, until somebody writes again
                pass
        return out

    @staticmethod
    def near(at: str, expected: dt.datetime) -> bool:
        return abs(dt.datetime.fromisoformat(at) - expected) <= NEAR

    def nothing_is_left(self) -> None:
        """Of what is gone, or belongs to no note that is here. (The backups are files of their own.)"""
        self.store.maintenance.clean_up(daily=False)
        words = {k.text.encode() for k in self.texts.values()} - {k.text.encode() for k in self.notes.values()}
        if self.db.kind == "sqlite":
            found = b"".join(Path(self.db.where + end).read_bytes() for end in ("", "-wal") if Path(self.db.where + end).exists())
        else:
            with self.store._read() as tx:
                found = "\n".join(r[0] for t in ("note", "fact") for r in tx.run(f"SELECT text FROM {t}", ())).encode()
        assert [w for w in words if w in found] == []

    @property
    def texts(self) -> dict[str, Note]:
        """All that were ever seen."""
        self.seen.update(self.notes)
        for c in self.copies:
            self.seen.update(c.notes)
        return self.seen

    def step(self, ways: dict[str, float]) -> None:
        self.ways = ways
        way = self.rng.choices(list(ways), list(ways.values()))[0]
        self.done.append(way)
        assert self.texts is self.seen                  # remembers those that go
        getattr(self, way if way != "clock" else "clock_")()
        self.check()


def ways(kind: str, only: str = "") -> dict[str, float]:
    only = only or os.environ.get("MEMDEPOT_WAYS", "")
    all_ = WAYS if kind == "sqlite" else BOTH
    return {w: all_[w] for w in only.split(",") if w in all_} if only else all_


# seed, steps, ways ("" for all): what failed once, and what is needed to notice the rare mistakes in scripts/mutations.py
FOUND = [(289, 40, ""),
         (6, 40, "save,forget,purge,copy,back_as_it_was,back_to_copy,restart"),               # one undo counts for every deletion
         (3, 40, "save,save_again,copy,clock,back_to_copy,restart"),
         (0, 40, "save,copy,clock,database_lost,new_place,restart"),                       # the new database does not know the time
         (22, 40, "save,forget,restore,copy,from_elsewhere,back_to_copy,put_back"),               # the same number: live wins
         (27, 40, "save,forget,restore,from_elsewhere,copy")]                                 # the same number: live wins


@pytest.mark.parametrize("seed", range(int(os.environ.get("MEMDEPOT_HISTORIES", 12))))
def test_random_histories(db, seed):
    walk(db, seed, 40, ways(db.kind))


@pytest.mark.parametrize("seed,steps,only", FOUND)
def test_histories_that_are_kept(db, seed, steps, only):
    walk(db, seed, steps, ways(db.kind, only))


def walk(db, seed: int, steps: int, ways: dict[str, float]) -> None:
    world = World(db, random.Random(seed))
    try:
        for _ in range(steps):
            world.step(ways)
        index_is_right(world.store)
    except BaseException:
        print(f"seed {seed}, step {len(world.done)}: {' '.join(world.done)}")
        raise
    finally:
        world.store.close()
        db.drop_kept()
