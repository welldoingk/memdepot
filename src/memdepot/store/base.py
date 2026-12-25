"""The store: every rule about saving, versions, trash and scopes, once, in SQL both databases understand.

sqlite.py and postgres.py add only what really differs: connections, locks, and how vectors are compared.

What is true and what is only fast:
  note, fact, replacement, removed, event   the truth. A note is never edited.
  fact_index, fact_word, fact_day           made from the truth, only for notes that are not in the trash.
                                            `starts` and `ends` say when a fact is the answer; rebuild_index() makes them again.
  fact_vector                               made by a model, one space per model
Whether the search tables are what the truth says is not assumed: Maintenance.check_index() makes the rows once more and compares.

Whether a note is live, in the trash or gone is said by the lines in `removed` and by nothing else (ledger.py). The same lines
are in a file beside the database. The two are joined at every start, and note.trashed_at, note.trash_batch and the search
tables are made to agree in one place, _settle(). So a database that was put back is where the lines say it is.

Every public method of Store takes an Access first. Work that belongs to no reader (vectors, clean-up) is in Maintenance.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import logging
import threading
import uuid
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .. import rank
from ..errors import MemdepotError
from ..files import append_lines, read_lines
from ..ids import beginning, check_id
from ..text import days_in, digest, index_text, instant, same_form, words
from . import ledger
from .ledger import LIVE, Line, State

SCHEMA = 5                 # another number whenever an older program must not open the database any more
READS = (4, 5)             # 4 has the same tables, but its program has another local model: the two would delete each other's vectors in turns
INDEXING = 2               # how words, days and the indexed line are made; another number rebuilds them on open
REQUEST_DAYS = 7
TRASH_DAYS = 30
PAGE = 1_000_000           # characters of facts, and of old versions, in one answer of read()
ROW = 200                  # what a fact or a version takes in an answer besides its text
ROWS = 20_000              # of the search tables, read at once by check_index()
log = logging.getLogger("memdepot")
FACT_IDS = uuid.UUID("5f0a7c0e-3a86-5c0b-9d55-6f1f6b1f7a10")

TABLES = """
CREATE TABLE IF NOT EXISTS meta(name {text} PRIMARY KEY, value {text} NOT NULL);
CREATE TABLE IF NOT EXISTS scope(n {serial}, id {text} NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS note(
  id {text} PRIMARY KEY, scope INTEGER NOT NULL REFERENCES scope(n), project {text} NOT NULL, text {text} NOT NULL,
  made_by {text} NOT NULL, person_id {text} NOT NULL, source_ref {text} NOT NULL, created_at {text} NOT NULL, day {text} NOT NULL,
  external_id {text}, extra {text}, trashed_at {text}, trash_batch {text}, decision_key {text}, valid_from {text}, same {text} NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS note_version ON note(scope, project, decision_key, valid_from)
  WHERE decision_key IS NOT NULL AND trashed_at IS NULL;
CREATE INDEX IF NOT EXISTS note_same ON note(scope, same);
CREATE INDEX IF NOT EXISTS note_trash ON note(scope, trashed_at) WHERE trashed_at IS NOT NULL;
CREATE TABLE IF NOT EXISTS fact(
  n {serial}, id {text} NOT NULL UNIQUE, note_id {text} NOT NULL REFERENCES note(id) ON DELETE CASCADE, seq INTEGER NOT NULL,
  context {text} NOT NULL, text {text} NOT NULL);
CREATE INDEX IF NOT EXISTS fact_note ON fact(note_id, seq);
CREATE TABLE IF NOT EXISTS replacement(
  old_fact_id {text} NOT NULL REFERENCES fact(id) ON DELETE CASCADE, new_note_id {text} NOT NULL REFERENCES note(id) ON DELETE CASCADE,
  PRIMARY KEY(old_fact_id, new_note_id));
CREATE INDEX IF NOT EXISTS replacement_new ON replacement(new_note_id);
CREATE TABLE IF NOT EXISTS request(
  scope INTEGER NOT NULL, caller {text} NOT NULL, request_id {text} NOT NULL, digest {text} NOT NULL, note_id {text} NOT NULL,
  answer {text} NOT NULL, at {text} NOT NULL, PRIMARY KEY(scope, caller, request_id));
CREATE INDEX IF NOT EXISTS request_at ON request(scope, at);
CREATE INDEX IF NOT EXISTS request_note ON request(note_id);
CREATE TABLE IF NOT EXISTS removed(scope INTEGER NOT NULL, seq BIGINT NOT NULL, batch {text} NOT NULL, note_id {text} NOT NULL,
  action {text} NOT NULL, at {text} NOT NULL, PRIMARY KEY(scope, seq, batch, note_id, action, at));
CREATE TABLE IF NOT EXISTS event(n {serial}, scope INTEGER NOT NULL, at {text} NOT NULL, actor {text} NOT NULL,
  action {text} NOT NULL, target {text} NOT NULL);
CREATE TABLE IF NOT EXISTS fact_index(
  n BIGINT PRIMARY KEY REFERENCES fact(n) ON DELETE CASCADE, id {text} NOT NULL, scope INTEGER NOT NULL, len INTEGER NOT NULL,
  starts {text} NOT NULL, ends {text}, same {text} NOT NULL);
CREATE INDEX IF NOT EXISTS fact_index_size ON fact_index(scope, len);
CREATE INDEX IF NOT EXISTS fact_index_starts ON fact_index(scope, starts, id);
CREATE INDEX IF NOT EXISTS fact_index_ends ON fact_index(scope, ends) WHERE ends IS NOT NULL;
CREATE INDEX IF NOT EXISTS fact_index_same ON fact_index(same);
CREATE TABLE IF NOT EXISTS fact_word(scope INTEGER NOT NULL, word {text} NOT NULL, n BIGINT NOT NULL, count INTEGER NOT NULL,
  PRIMARY KEY(scope, word, n)){clustered};
CREATE TABLE IF NOT EXISTS fact_day(scope INTEGER NOT NULL, day {text} NOT NULL, n BIGINT NOT NULL,
  PRIMARY KEY(scope, day, n)){clustered};
CREATE TABLE IF NOT EXISTS vector_space(id {serial}, model {text} NOT NULL, revision {text} NOT NULL, dims INTEGER NOT NULL,
  state {text} NOT NULL);
CREATE TABLE IF NOT EXISTS fact_vector(n BIGINT NOT NULL REFERENCES fact(n) ON DELETE CASCADE,
  space INTEGER NOT NULL REFERENCES vector_space(id) ON DELETE CASCADE, vector {vector} NOT NULL, PRIMARY KEY(n, space));
"""

TIMES = ("event", "request", "removed")          # wherever a time that was given out is written
VERSIONS = """note m JOIN note v ON v.scope = m.scope AND v.project = m.project AND v.decision_key = m.decision_key AND v.trashed_at IS NULL"""
VISIBLE = "i.starts <= ? AND (i.ends IS NULL OR i.ends > ?)"
NOTE_COLUMNS = ("id", "project", "text", "made_by", "person_id", "source_ref", "created_at", "day", "external_id", "extra",
                "trashed_at", "trash_batch", "decision_key", "valid_from")
# When a fact stops being the answer: the next live version of its decision, or the first live note that replaced it.
# The same words answer "and without these notes?" before somebody deletes them.
END_OF = """(SELECT min(x.t) FROM (
    SELECT min(v.valid_from) AS t FROM fact f JOIN note m ON m.id = f.note_id
      JOIN note v ON v.scope = m.scope AND v.project = m.project AND v.decision_key = m.decision_key
       AND v.trashed_at IS NULL AND v.valid_from > m.valid_from {but_v}
     WHERE f.n = {n}
    UNION ALL
    SELECT min(coalesce(w.valid_from, w.created_at)) FROM fact f JOIN replacement r ON r.old_fact_id = f.id
      JOIN note w ON w.id = r.new_note_id AND w.trashed_at IS NULL {but_w}
     WHERE f.n = {n}) x)"""
ENDS = f"UPDATE fact_index SET ends = {END_OF.format(n='fact_index.n', but_v='', but_w='')}"


@dataclass(frozen=True)
class Access:
    """Who asks, what they may read, and the one scope they write to. The server makes it from the login, never the
    tool: there is no default and no argument for it in any tool."""
    person: str
    client: str
    read: frozenset[str]
    write: str

    def __post_init__(self):
        if not self.person or not self.client or not isinstance(self.read, frozenset) or self.write not in self.read:
            raise MemdepotError("access_required", "an access needs a person, a client, scopes to read and one of them to write", "access_missing")


@dataclass(frozen=True)
class Fact:
    text: str
    context: str = ""


@dataclass(frozen=True)
class Draft:
    """One note to save, already checked for secrets and cut into facts."""
    text: str
    source_ref: str
    facts: tuple[Fact, ...]
    day: str                              # calendar day for the person who saved it
    project: str = ""
    decision_key: str | None = None
    valid_from: str | None = None         # instant(); None with a key: now
    replaces: tuple[str, ...] = ()        # fact ids
    created_at: str | None = None         # only for imports
    space: int | None = None              # the vectors below belong to this space
    vectors: tuple[np.ndarray, ...] = ()

    def digest(self) -> str:
        return digest(same_form(self.text), self.source_ref, self.project, self.decision_key, self.valid_from,
                      sorted(self.replaces), [[f.text, f.context] for f in self.facts])


class Tx:
    """A transaction and what it did to the vectors, for a store that keeps them in memory."""

    def __init__(self, run):
        self.run = run                                               # (sql, args) -> list of rows
        self.vectors: list[tuple[int, int, int, bytes]] = []         # (space, n, scope, vector)
        self.gone: list[int] = []
        self.reload = False
        self.log: list[tuple] = []                                   # removals, for the file beside the database

    def one(self, sql: str, args=()) -> tuple | None:
        rows = self.run(sql, args)
        return rows[0] if rows else None

    def many(self, sql: str, rows: Iterable[tuple]) -> None:
        for r in rows:
            self.run(sql, r)


def marks(values) -> str:
    """For IN. Nothing is in an empty list; the databases want that written as NULL."""
    return "(" + (",".join("?" * len(values)) or "NULL") + ")"


def plain(*values) -> bool:
    """Texts both databases can keep: PostgreSQL has no NUL, and neither takes half of a surrogate pair."""
    try:
        return all(isinstance(v, str) and "\0" not in v and v.encode() is not None for v in values if v is not None)
    except UnicodeEncodeError:
        return False


def chunks(values: list, size: int = 500) -> Iterator[list]:
    for i in range(0, len(values), size):
        yield values[i:i + size]


def fact_ids(note_id: str, texts: list[str]) -> list[str]:
    """Made from the note, the text and how often it came before in the note. Cutting a note again therefore keeps
    the id of every fact whose text is still there."""
    seen: Counter[str] = Counter()
    out = []
    for t in texts:
        out.append(str(uuid.uuid5(FACT_IDS, f"{note_id}\n{seen[t]}\n{t}")))
        seen[t] += 1
    return out


class Store:
    """The methods an answer needs. `at` is an instant(): what was true then."""

    name = ""
    types: dict[str, str] = {}
    scrub_at_once = True       # after a purge, or once a day by the server because it stops everybody

    def __init__(self, removed_log: str | Path | None = None, clock=None, own: float | None = None):
        """`own`: be the one server of this database, and wait so many seconds for it (hold()). Nothing that is in it is
        touched before that is sure, and when another server has it, MemdepotError "taken" says so."""
        self._clock = clock or (lambda: dt.datetime.now(dt.UTC))
        self._last = ""
        self._clock_lock = threading.Lock()
        self._scope_numbers: dict[str, int] = {}
        self.removed_log = Path(removed_log) if removed_log else None
        self._log_waiting: list[tuple] = []        # committed, not yet in the file
        self._log_turn = threading.Lock()
        self._person = ""
        self._generation = ""                      # of the server that this store works for; see hold()
        self.maintenance = Maintenance(self)
        self._open()
        if own is not None and not self.hold(own):
            self.close()
            raise MemdepotError("taken", "another memdepot server has this database open", "server_other_home")
        self._start()

    # -------------------------------------------------------------- what a database has to bring
    def _read(self) -> contextlib.AbstractContextManager[Tx]:
        """One consistent view."""
        raise NotImplementedError

    def _write(self, scope: int | None) -> contextlib.AbstractContextManager[Tx]:
        """One transaction. Writes to the same scope happen one after the other; None waits for all scopes."""
        raise NotImplementedError

    def _near(self, tx: Tx, scopes: list[int], space: int, vector: np.ndarray, at: str, limit: int) -> tuple[list[str], np.ndarray]:
        """Ids and vectors of the nearest facts, with every fact within rank.SLACK of the last place."""
        raise NotImplementedError

    def _to_db(self, vector: bytes):
        raise NotImplementedError

    def _from_db(self, value) -> bytes:
        raise NotImplementedError

    def _scrub(self) -> None:
        """Take what deleted rows left out of the files."""
        raise NotImplementedError

    def hold(self, wait: float = 0.0) -> bool:
        """Be the one server of this database, until close(). False: another one is. Whatever lock decided that can be lost
        without a word, so the database has the name of its server, too, and every write looks at it."""
        if not self._generation:
            self._take()
        with self._read() as tx:
            return self._ours(tx)

    def _take(self) -> None:
        mine, self._generation = str(uuid.uuid4()), ""
        with self._write(None) as tx:              # waits for every write that has begun
            tx.run("INSERT INTO meta(name, value) VALUES('server', ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value", (mine,))
        self._generation = mine

    def _ours(self, tx: Tx) -> bool:
        return not self._generation or tx.one("SELECT value FROM meta WHERE name = 'server'") == (self._generation,)

    def _fence(self, tx: Tx) -> None:
        """First in every write, when the line of writers has let it in."""
        if not self._ours(tx):
            raise MemdepotError("unavailable", "another memdepot server has taken over this database; ask again", "server_replaced")

    def _after_bulk(self) -> None:
        """Many rows at once came in."""

    def _by_index(self, tx: Tx) -> None:
        """What follows in this transaction looks up few rows by an index."""

    def close(self) -> None:
        raise NotImplementedError

    # -------------------------------------------------------------- opening
    def _open(self) -> None:
        with self._write(None) as tx:
            tx.run(TABLES.split(";\n")[0].strip().format(**self.types), ())
            have = dict(tx.run("SELECT name, value FROM meta", ()))
            if have and int(have.get("schema", 0)) not in READS:
                raise MemdepotError("unavailable", "this database was written by " + ("a newer memdepot" if int(have.get("schema", 0)) > SCHEMA
                                    else "a test version of memdepot from before the first release and cannot be opened any more"), "newer_database" if int(have.get("schema", 0)) > SCHEMA else "old_test_database")
            for statement in TABLES.format(**self.types).split(";\n"):
                if statement.strip():
                    tx.run(statement, ())
            if not have:
                self._tune(tx)
            for name, value in (("schema", SCHEMA), ("indexing", INDEXING), ("change", 0)):
                tx.run("INSERT INTO meta(name, value) VALUES(?, ?) ON CONFLICT(name) DO NOTHING", (name, str(value)))
            tx.run("UPDATE meta SET value = ? WHERE name = 'schema' AND value <> ?", (str(SCHEMA), str(SCHEMA)))

    def _start(self) -> None:
        """What is in the tables is made right: only by who may write (see `own`)."""
        with self._write(None) as tx:
            if tx.one("SELECT value FROM meta WHERE name = 'indexing'") != (str(INDEXING),):
                self._rebuild(tx)
                tx.run("UPDATE meta SET value = ? WHERE name = 'indexing'", (str(INDEXING),))
            self._heard(self._last_written(tx))
            self._join(tx)
        ahead = self._last and dt.datetime.fromisoformat(self._last) - self._clock()
        if ahead and ahead > dt.timedelta(hours=1):
            log.warning("the clock is %s behind the last memory; until it has caught up, time stands still here", ahead)

    @staticmethod
    def _last_written(tx: Tx) -> str:
        return max(tx.one(f"SELECT coalesce(max(at), '') FROM {t}")[0] for t in TIMES)

    def _tune(self, tx: Tx) -> None:
        """Once, after the tables were made."""

    def now(self) -> str:
        """Never the same instant twice and never before anything that was saved, whatever the computer's clock says, also after
        a restart. When the clock was set back, time stands still until it has caught up. So what was saved last is the last."""
        with self._clock_lock:
            now = instant(self._clock())
            if now <= self._last:
                now = instant(dt.datetime.fromisoformat(self._last) + dt.timedelta(microseconds=1))
            self._last = now
            return now

    def _heard(self, at: str | None) -> None:
        """A time this store has given out, in another life of it. Only about what is committed, or at the start: a time that was
        heard stays, also when a transaction is rolled back."""
        with self._clock_lock:
            self._last = max(self._last, at or "")

    # -------------------------------------------------------------- scopes
    def _scopes(self, tx: Tx, access: Access) -> list[int]:
        """The numbers of the scopes that can be read. None of them may have been used yet: then nothing can be found."""
        self._require(access)
        missing = [s for s in access.read if s not in self._scope_numbers]
        if missing:
            self._scope_numbers.update((i, n) for n, i in tx.run(f"SELECT n, id FROM scope WHERE id IN {marks(missing)}", missing))
        return sorted(self._scope_numbers[s] for s in access.read if s in self._scope_numbers)

    @staticmethod
    def _require(access) -> None:
        if not isinstance(access, Access):
            raise MemdepotError("access_required", "every store method needs to know who asks", "access_missing")

    def _own_scope(self, access: Access) -> int:
        self._require(access)
        if access.write not in self._scope_numbers:
            with self._write(None) as tx:
                there = tx.one("SELECT n FROM scope WHERE id = ?", (access.write,))
                if there is None:
                    tx.run("INSERT INTO scope(id) VALUES(?)", (access.write,))
                    there = tx.one("SELECT n FROM scope WHERE id = ?", (access.write,))
                    known = self._log_read(access.write)       # the database was lost, and the file was not
                    self._put_lines(tx, there[0], known)
                    self._born(tx, there[0], access, known)
            self._scope_numbers[access.write] = there[0]
        return self._scope_numbers[access.write]

    @staticmethod
    def _whole_id(tx: Tx, scopes: list[int], any_id: str) -> str:
        if not (short := beginning(any_id)):
            return check_id(any_id)
        what = "SELECT m.id FROM note m WHERE" if short[0] == "n" else "SELECT m.id FROM (SELECT f.id, o.scope FROM fact f JOIN note o ON o.id = f.note_id) m WHERE"
        found = tx.run(f"{what} m.id >= ? AND m.id < ? AND m.scope IN {marks(scopes)} LIMIT 2", (short[1], short[1] + "~", *scopes))
        if len(found) > 1:
            raise MemdepotError("bad_id", f"more than one memory has an id that begins like {any_id}; use the whole id (--json shows it)", "id_unclear", given=any_id)
        return found[0][0] if found else str(uuid.UUID(int=0))          # which nobody has: the same answer as for any other id

    def _find_note(self, tx: Tx, access: Access, any_id: str, *, trashed: bool, change: bool) -> str:
        """The note of a note id or fact id. What does not exist and what may not be seen get the same answer."""
        scopes = self._scopes(tx, access)
        any_id = self._whole_id(tx, scopes, any_id)
        row = tx.one(f"""SELECT m.id, m.scope FROM note m WHERE m.scope IN {marks(scopes)} AND m.trashed_at IS {'NOT' if trashed else ''} NULL
                         AND (m.id = ? OR m.id = (SELECT note_id FROM fact WHERE id = ?))""", (*scopes, any_id, any_id))
        if row is None:
            raise MemdepotError("not_found", "no such memory" + (" in the trash" if trashed else ""), "no_such_memory", in_trash=trashed)
        if change and row[1] != self._scope_numbers.get(access.write):
            raise MemdepotError("other_scope", "this memory belongs to another scope and cannot be changed from here", "other_scope")
        return row[0]

    # -------------------------------------------------------------- searching
    def words(self, access: Access, asked: dict[str, int], at: str, limit: int, min_coverage: float = 0.0, space: int | None = None) -> rank.Ranked:
        """Facts that hold the words, by BM25. Counts and averages come from the readable facts only. `min_coverage` is the part of
        the question a fact must hold; one that has no vector in `space` yet cannot be found in another way, and need not."""
        with self._read() as tx:
            scopes = self._scopes(tx, access)
            where = marks(scopes)
            facts, length = tx.one(f"SELECT count(*), sum(len) FROM fact_index WHERE scope IN {where}", scopes)
            if not facts or not asked:
                return []
            self._by_index(tx)
            stop = rank.common_from(facts)
            each = f"SELECT CAST(? AS text) AS word, count(*) AS c FROM (SELECT 1 FROM fact_word WHERE scope IN {where} AND word = ? LIMIT {stop + 1}) x"
            held = {w: c for w, c in tx.run(" UNION ALL ".join([each] * len(asked)), [a for w in asked for a in (w, *scopes, w)]) if c}
            rare = {w: q for w, q in asked.items() if held.get(w, 0) <= stop}
            if any(w in held for w in rare):
                return self._bm25(tx, scopes, rank.weights(rare, facts, held), length / facts, at, limit, min_coverage, space, {w for w in rare if w in held})
            common = [w for w in asked if w in held]
            if not common:
                return []
            newest = f"""newest AS (SELECT i.n, i.len FROM fact_index i WHERE i.scope IN {where} AND {VISIBLE}
                         ORDER BY i.starts DESC, i.id DESC LIMIT {rank.RECENT})"""
            head = (*scopes, at, at)
            facts, length = tx.one(f"WITH {newest} SELECT count(*), sum(len) FROM newest", head)
            if not facts:
                return []
            held = dict(tx.run(f"""WITH {newest} SELECT p.word, count(*) FROM newest i CROSS JOIN fact_word p
                                   WHERE p.scope IN {where} AND p.word IN {marks(common)} AND p.n = i.n GROUP BY p.word""", (*head, *scopes, *common)))
            if not held:
                return []
            return self._bm25(tx, scopes, rank.weights({w: asked[w] for w in common}, facts, held), length / facts, at, limit, min_coverage, space, set(held), newest)

    def _bm25(self, tx, scopes, weight, average, at, limit, min_coverage, space, known, newest=None) -> rank.Ranked:
        need = min_coverage * sum(weight.values()) - 1e-9
        real = "CAST(? AS double precision)"
        ask = [(w, weight[w]) for w in weight if w in known]
        sql = f"""
          WITH {newest + ',' if newest else ''} q(word, w) AS (VALUES {','.join([f"(CAST(? AS text), {real})"] * len(ask))}),
          s AS (SELECT p.n, sum(q.w * p.count * {real} / (p.count + {real} + {real} * i.len)) AS score
                FROM q CROSS JOIN {'newest r CROSS JOIN ' if newest else ''}fact_word p JOIN fact_index i ON i.n = p.n
                WHERE p.word = q.word AND p.scope IN {marks(scopes)} {'AND p.n = r.n' if newest else ''} AND {VISIBLE}
                GROUP BY p.n HAVING sum(q.w) >= {real} {'' if space is None else 'OR NOT EXISTS (SELECT 1 FROM fact_vector v WHERE v.n = p.n AND v.space = ?)'})
          SELECT i.id, s.score FROM s JOIN fact_index i ON i.n = s.n
          WHERE s.score >= coalesce((SELECT score FROM s ORDER BY score DESC LIMIT 1 OFFSET {int(limit) - 1}), 0) - {rank.SLACK}"""
        args = [*((*scopes, at, at) if newest else ()), *(a for pair in ask for a in pair),
                rank.K1 + 1, rank.K1 * (1 - rank.B), rank.K1 * rank.B / average, *scopes, at, at, need, *([] if space is None else [space])]
        return rank.cut([(i, float(s)) for i, s in tx.run(sql, args)], limit)

    def near(self, access: Access, space: int, vector: np.ndarray, at: str, limit: int) -> rank.Ranked:
        """The nearest facts by cosine, compared one by one: nothing near is missed."""
        with self._read() as tx:
            if not (scopes := self._scopes(tx, access)):
                return []
            ids, vectors = self._near(tx, scopes, space, np.asarray(vector, np.float32), at, limit)
        return rank.cut(list(zip(ids, rank.cosines(vector, vectors).tolist(), strict=True)), limit) if ids else []

    def on_days(self, access: Access, spans: list[tuple[str, str]], at: str, limit: int) -> rank.Ranked:
        """Facts that name a day in one of the spans (ISO days, both ends included), newest first."""
        if not spans:
            self._require(access)
            return []
        with self._read() as tx:
            scopes = self._scopes(tx, access)
            rows = tx.run(f"""SELECT DISTINCT i.starts, i.id FROM fact_day d JOIN fact_index i ON i.n = d.n
                WHERE d.scope IN {marks(scopes)} AND ({' OR '.join(['d.day BETWEEN ? AND ?'] * len(spans))}) AND {VISIBLE}
                ORDER BY i.starts DESC, i.id DESC LIMIT {int(limit)}""", [*scopes, *(x for s in spans for x in s), at, at])
        return [(i, 1.0) for _, i in rows]

    def facts(self, access: Access, ids: list[str], at: str) -> dict[str, dict]:
        """What a result shows, by fact id. Facts that went to the trash or stopped being true meanwhile are left out."""
        names = ("id", "note_id", "seq", "context", "text", "same", "since", "project", "decision_key", "day", "made_by", "source_ref", "created_at")
        with self._read() as tx:
            scopes = self._scopes(tx, access)
            rows = [r for part in chunks(ids) for r in tx.run(f"""
                WITH f AS MATERIALIZED (SELECT * FROM fact WHERE id IN {marks(part)})
                SELECT f.id, f.note_id, f.seq, f.context, f.text, i.same, i.starts, m.project, m.decision_key, m.day, m.made_by, m.source_ref, m.created_at
                FROM f CROSS JOIN fact_index i JOIN note m ON m.id = f.note_id
                WHERE i.n = f.n AND i.scope IN {marks(scopes)} AND {VISIBLE}""", (*part, *scopes, at, at))]
        return {r[0]: dict(zip(names, r, strict=True)) for r in rows}

    def around(self, access: Access, middle: dict[str, int], reach: int, at: str) -> dict[str, list[dict]]:
        """Of each of these notes the facts near one of its places, in their own order. What `facts` leaves out is not there."""
        self._require(access)
        with self._read() as tx:
            ids = [i for note, seq in middle.items() for i, in tx.run("SELECT id FROM fact WHERE note_id = ? AND seq BETWEEN ? AND ?", (note, seq - reach, seq + reach))]
        out: dict[str, list[dict]] = {}
        for f in sorted(self.facts(access, ids, at).values(), key=lambda f: f["seq"]):
            out.setdefault(f["note_id"], []).append(f)
        return out

    def twins(self, access: Access, same: list[str], at: str) -> dict[str, list[str]]:
        """Notes that hold the same sentence (same heading, project and decision), oldest first."""
        out: dict[str, list[str]] = {}
        with self._read() as tx:
            scopes = self._scopes(tx, access)
            for s, note in tx.run(f"""WITH i AS MATERIALIZED (SELECT * FROM fact_index WHERE same IN {marks(same)})
                    SELECT i.same, f.note_id FROM i CROSS JOIN fact f WHERE f.n = i.n AND i.scope IN {marks(scopes)} AND {VISIBLE}
                    ORDER BY i.starts, i.id""", (*same, *scopes, at, at)) if same else []:
                if note not in out.setdefault(s, []):
                    out[s].append(note)
        return out

    # -------------------------------------------------------------- reading
    def read(self, access: Access, any_id: str, before: str | None = None, facts_from: int = 0) -> dict:
        """The original text of a note, its facts and, for a decision, its versions. Takes a note id or a fact id.

        Whatever could be saved can be read: the facts and the versions come in pages. `more_facts` is what to give as
        `facts_from` to get the next ones, `older` what to give as `before` to get older versions."""
        try:
            before = before if before is None else instant(before)
            if type(facts_from) is not int or not 0 <= facts_from < 1 << 31:
                raise ValueError
        except (ValueError, OverflowError, TypeError) as e:
            raise MemdepotError("bad_request", "`before` is what `older` said, and `facts_from` what `more_facts` said", "place_wrong") from e
        with self._read() as tx:
            return self._note(tx, self._find_note(tx, access, any_id, trashed=False, change=False), PAGE, before, facts_from)

    def counts(self, access: Access) -> dict[str, int]:
        """What this access can find: neither the trash nor anything of others."""
        with self._read() as tx:
            facts, notes = tx.one(f"SELECT count(*), count(DISTINCT f.note_id) FROM fact_index i JOIN fact f ON f.n = i.n WHERE i.scope IN {marks(scopes := self._scopes(tx, access))}", scopes)
        return {"notes": notes, "facts": facts}

    def _note(self, tx: Tx, note_id: str, room: int = 1 << 60, before: str | None = None, facts_from: int = 0) -> dict:
        """The database adds up the sizes, so what does not fit is not even read."""
        row = dict(zip(NOTE_COLUMNS, tx.one(f"SELECT {', '.join(NOTE_COLUMNS)} FROM note WHERE id = ?", (note_id,)), strict=True))
        row["facts"] = [dict(zip(("id", "seq", "context", "text", "since", "until"), r, strict=True)) for r in tx.run(f"""
            WITH p AS (SELECT n, seq, sum(length(text) + length(context) + {ROW}) OVER (ORDER BY seq) AS size, row_number() OVER (ORDER BY seq) AS nr
                       FROM fact WHERE note_id = ? AND seq >= ?)
            SELECT f.id, f.seq, f.context, f.text, i.starts, i.ends FROM p JOIN fact f ON f.n = p.n LEFT JOIN fact_index i ON i.n = f.n
            WHERE p.size <= {int(room)} OR p.nr = 1 ORDER BY f.seq""", (note_id, facts_from))]
        if row["facts"] and tx.one("SELECT 1 FROM fact WHERE note_id = ? AND seq > ? LIMIT 1", (note_id, row["facts"][-1]["seq"])):
            row["more_facts"] = row["facts"][-1]["seq"] + 1
        row["replaces"] = [r[0] for r in tx.run("SELECT old_fact_id FROM replacement WHERE new_note_id = ? ORDER BY old_fact_id", (note_id,))]
        if row["decision_key"]:
            place = (note_id, before or "~")
            row["versions"] = [dict(zip(("id", "text", "since", "until"), r, strict=True)) for r in tx.run(f"""
                WITH p AS (SELECT v.id, sum(length(v.text) + {ROW}) OVER (ORDER BY v.valid_from DESC) AS size, row_number() OVER (ORDER BY v.valid_from DESC) AS nr
                           FROM {VERSIONS} WHERE m.id = ? AND v.valid_from < ?)
                SELECT v.id, v.text, i.starts, i.ends FROM p JOIN note v ON v.id = p.id JOIN fact f ON f.note_id = v.id JOIN fact_index i ON i.n = f.n
                WHERE p.size <= {int(room)} OR p.nr = 1 ORDER BY v.valid_from""", place)]
            if row["versions"] and tx.one(f"SELECT 1 FROM {VERSIONS} WHERE m.id = ? AND v.valid_from < ? LIMIT 1", (note_id, row["versions"][0]["since"])):
                row["older"] = row["versions"][0]["since"]
        return row

    def history(self, access: Access, project: str, decision_key: str) -> list[dict]:
        """All live versions of a decision, oldest first, in the scope this access writes to."""
        with self._read() as tx:
            self._scopes(tx, access)
            row = tx.one("SELECT id FROM note WHERE scope = ? AND project = ? AND decision_key = ? AND trashed_at IS NULL LIMIT 1",
                         (self._scope_numbers.get(access.write, -1), project, decision_key))
            return self._note(tx, row[0])["versions"] if row else []

    def decisions(self, access: Access, limit: int) -> list[dict]:
        """What is decided now, the newest first."""
        now = self.now()
        with self._read() as tx:
            scopes = self._scopes(tx, access)
            return [dict(zip(("id", "project", "decision_key", "text", "since"), r, strict=True)) for r in tx.run(f"""
                SELECT m.id, m.project, m.decision_key, m.text, i.starts FROM note m JOIN fact f ON f.note_id = m.id JOIN fact_index i ON i.n = f.n
                WHERE m.scope IN {marks(scopes)} AND m.decision_key IS NOT NULL AND i.starts <= ? AND (i.ends IS NULL OR i.ends > ?)
                ORDER BY i.starts DESC, m.id LIMIT ?""", (*scopes, now, now, limit))]

    def browse(self, access: Access, *, project: str | None = None, made_by: str | None = None, kind: str | None = None, state: str | None = None, since: str | None = None,
               until: str | None = None, before: str | None = None, limit: int = 50, shown: int = 300) -> dict:
        """Live notes, the newest first, a page at a time: `more` is what to give as `before`. Of a text only the beginning. For a person:
        no tool has this. `kind`: note or decision. `state`: current (some fact of it can be found now), replaced, or later (it begins in
        the future). `since` and `until` are days. `count`: how many there are on all pages."""
        try:
            last = tuple(before.split(" ")) if before else ("~", "~")
            days = [dt.date.fromisoformat(d).isoformat() for d in (since, until) if d is not None]
            texts = all(x is None or isinstance(x, str) for x in (project, made_by))
            if len(last) != 2 or not texts or days != [d for d in (since, until) if d is not None] or kind not in (None, "note", "decision") \
                    or state not in (None, "current", "replaced", "later") or type(limit) is not int or not 0 < limit <= 200:
                raise ValueError
        except (ValueError, TypeError, AttributeError) as e:
            raise MemdepotError("bad_request", "this is nothing one can browse by", "argument_wrong") from e
        now = self.now()
        facts = "FROM fact f JOIN fact_index i ON i.n = f.n WHERE f.note_id = m.id"
        is_now, is_later = f"EXISTS (SELECT 1 {facts} AND {VISIBLE})", f"NOT EXISTS (SELECT 1 {facts} AND i.starts <= ?)"
        want, given = ["m.trashed_at IS NULL"], []
        for condition, value in (("m.project = ?", project), ("m.made_by = ?", made_by), ("m.day >= ?", since), ("m.day <= ?", until)):
            if value is not None:
                want.append(condition)
                given.append(value)
        if kind:
            want.append(f"m.decision_key IS {'NOT' if kind == 'decision' else ''} NULL")
        if state == "current":
            want, given = [*want, is_now], [*given, now, now]
        elif state == "later":
            want, given = [*want, is_later], [*given, now]
        elif state == "replaced":
            want, given = [*want, f"NOT {is_now}", f"NOT {is_later}"], [*given, now, now, now]
        names = ("id", "project", "decision_key", "text", "length", "made_by", "source_ref", "created_at", "day", "valid_from", "facts", "state")
        with self._read() as tx:
            scopes = self._scopes(tx, access)
            here = f"FROM note m WHERE m.scope IN {marks(scopes)} AND {' AND '.join(want)}"
            count = tx.one(f"SELECT count(*) {here}", (*scopes, *given))[0]
            rows = tx.run(f"""
                WITH p AS MATERIALIZED (SELECT m.* {here} AND (m.created_at < ? OR (m.created_at = ? AND m.id < ?)) ORDER BY m.created_at DESC, m.id DESC LIMIT ?)
                SELECT m.id, m.project, m.decision_key, substr(m.text, 1, {int(shown) + 1}), length(m.text), m.made_by, m.source_ref, m.created_at, m.day, m.valid_from,
                       (SELECT count(*) FROM fact f WHERE f.note_id = m.id), CASE WHEN {is_now} THEN 'current' WHEN {is_later} THEN 'later' ELSE 'replaced' END
                FROM p m ORDER BY m.created_at DESC, m.id DESC""", (*scopes, *given, last[0], last[0], last[1], limit + 1, now, now, now))
        notes = [dict(zip(names, r, strict=True)) for r in rows[:limit]]
        return {"notes": notes, "count": count, **({"more": f"{notes[-1]['created_at']} {notes[-1]['id']}"} if len(rows) > limit else {})}

    def groups(self, access: Access) -> dict:
        """What one can browse by: the projects, who has saved, how many there are of each."""
        with self._read() as tx:
            here = f"FROM note m WHERE m.scope IN {marks(scopes := self._scopes(tx, access))} AND m.trashed_at IS NULL"
            out = {name: [{"name": n, "notes": c} for n, c in tx.run(f"SELECT m.{column}, count(*) {here} GROUP BY m.{column} ORDER BY count(*) DESC, m.{column}", scopes)]
                   for name, column in (("projects", "project"), ("made_by", "made_by"))}
            notes, decisions, first, last = tx.one(f"SELECT count(*), count(m.decision_key), min(m.day), max(m.day) {here}", scopes)
        return {**out, "notes": notes, "decisions": decisions, "first": first, "last": last}

    def trashed(self, access: Access) -> list[dict]:
        with self._read() as tx:
            self._scopes(tx, access)
            return [dict(zip(("id", "text", "decision_key", "valid_from", "trashed_at"), r, strict=True)) for r in tx.run(
                """SELECT m.id, m.text, m.decision_key, m.valid_from, m.trashed_at FROM note m WHERE m.scope = ? AND m.trashed_at IS NOT NULL
                   ORDER BY (SELECT max(r.seq) FROM removed r WHERE r.scope = m.scope AND r.batch = m.trash_batch) DESC, m.id""",
                (self._scope_numbers.get(access.write, -1),))]

    # -------------------------------------------------------------- saving
    def save(self, access: Access, request_id: str, draft: Draft) -> dict:
        """One transaction: the request is answered once, a decision gets a version, an ordinary note is kept once."""
        self._require(access)
        if not plain(request_id, access.person, access.client, draft.text, draft.source_ref, draft.project, draft.decision_key, *(x for f in draft.facts for x in (f.text, f.context))):
            raise MemdepotError("bad_request", "a text holds a character that cannot be kept (NUL, or half of a surrogate pair)", "bad_character", field="text")
        if not draft.facts or not draft.text.strip() or not draft.source_ref or not request_id:
            raise MemdepotError("bad_request", "a memory needs a text, a source and a request id", "draft_wrong")
        if draft.vectors and len(draft.vectors) != len(draft.facts):
            raise MemdepotError("bad_request", "one vector for each fact", "draft_wrong")
        scope, caller, asked = self._own_scope(access), f"{access.person}/{access.client}", draft.digest()
        with self._write(scope) as tx:
            now = self.now()
            before = instant(dt.datetime.fromisoformat(now) - dt.timedelta(days=REQUEST_DAYS))
            tx.run("DELETE FROM request WHERE scope = ? AND at < ?", (scope, before))
            seen = tx.one("SELECT digest, answer FROM request WHERE scope = ? AND caller = ? AND request_id = ?", (scope, caller, request_id))
            if seen:
                return self._again(tx, scope, asked, *seen)
            replaces = self._replaceable(tx, access, scope, draft.replaces)
            created_at = draft.created_at or now
            valid_from = (draft.valid_from or now) if draft.decision_key else None
            same = digest(draft.project, access.client, draft.source_ref, same_form(draft.text))
            note = self._already(tx, scope, draft, valid_from, same, replaces, now)
            created = note is None
            if created:
                note = str(uuid.uuid4())
                tx.run(f"INSERT INTO note({', '.join(NOTE_COLUMNS)}, scope, same) VALUES({','.join('?' * (len(NOTE_COLUMNS) + 2))})",
                       (note, draft.project, draft.text, access.client, access.person, draft.source_ref, created_at, draft.day,
                        None, None, None, None, draft.decision_key, valid_from, scope, same))
                tx.many("INSERT INTO fact(id, note_id, seq, context, text) VALUES(?,?,?,?,?)",
                        [(i, note, seq, f.context, f.text) for seq, (i, f) in enumerate(zip(fact_ids(note, [f.text for f in draft.facts]), draft.facts, strict=True))])
                tx.many("INSERT INTO replacement(old_fact_id, new_note_id) VALUES(?,?)", [(f, note) for f in replaces])
                if draft.vectors and tx.one("SELECT 1 FROM vector_space WHERE id = ?", (draft.space,)):
                    rows = tx.run("SELECT n FROM fact WHERE note_id = ? ORDER BY seq", (note,))
                    self._put_vectors(tx, draft.space, [(n, np.asarray(v, np.float32).tobytes()) for (n,), v in zip(rows, draft.vectors, strict=True)])
                self._index(tx, [note])
                self._event(tx, scope, access, "save", note, now)
            answer = {"id": note, "facts": [r[0] for r in tx.run("SELECT id FROM fact WHERE note_id = ? ORDER BY seq", (note,))], "created": created}
            tx.run("INSERT INTO request(scope, caller, request_id, digest, note_id, answer, at) VALUES(?,?,?,?,?,?,?)",
                   (scope, caller, request_id, asked, note, json.dumps(answer), now))
            return answer

    @staticmethod
    def _again(tx: Tx, scope: int, asked: str, digest_then: str, answer: str) -> dict:
        """The first answer once more, but only while all it names is there. That is looked up now, so no way of removing a
        note or a fact can forget to say so here. Without its digest (removed for good) nobody knows what was asked."""
        if digest_then not in (asked, ""):
            raise MemdepotError("request_conflict", "this request id was used for another text", "request_used")
        out = json.loads(answer)
        live = {r[0] for r in tx.run("""SELECT f.id FROM note m JOIN fact f ON f.note_id = m.id
                WHERE m.id = ? AND m.scope = ? AND m.trashed_at IS NULL""", (out["id"], scope))}
        if not digest_then or not live or not live.issuperset(out["facts"]):
            raise MemdepotError("changed", "this request was done before, and what it saved has been " + ("cut into other facts" if live and digest_then else "deleted")
                                + " since. Nothing was saved now; a new request id saves it again", "request_done_before")
        return out

    def _replaceable(self, tx: Tx, access: Access, scope: int, facts: tuple[str, ...]) -> list[str]:
        scopes = self._scopes(tx, access)
        out = sorted({self._whole_id(tx, scopes, f) for f in facts})
        for f in out:
            row = tx.one(f"SELECT i.scope FROM fact f JOIN fact_index i ON i.n = f.n WHERE f.id = ? AND i.scope IN {marks(scopes)}", (f, *scopes))
            if row is None:
                raise MemdepotError("not_found", "no such fact to replace", "no_such_fact")
            if row[0] != scope:
                raise MemdepotError("other_scope", "a memory can only replace facts of its own scope", "other_scope")
        return out

    def _already(self, tx: Tx, scope: int, draft: Draft, valid_from, same, replaces, now) -> str | None:
        if draft.decision_key:
            row = tx.one("""SELECT id, text FROM note WHERE scope = ? AND project = ? AND decision_key = ? AND valid_from = ?
                            AND trashed_at IS NULL""", (scope, draft.project, draft.decision_key, valid_from))
            if row is None:
                return None
            was = [r[0] for r in tx.run("SELECT old_fact_id FROM replacement WHERE new_note_id = ? ORDER BY old_fact_id", (row[0],))]
            if same_form(row[1]) != same_form(draft.text) or not set(replaces) <= set(was):
                raise MemdepotError("decision_conflict", f"decision {draft.decision_key!r} already has another text at {valid_from}", "decision_taken", decision=draft.decision_key, at=valid_from)
            return row[0]
        # A note that replaces something is always new. So is a text whose earlier note has been replaced in full: handing
        # that one back would leave the text saved but not findable.
        row = None if replaces else tx.one(f"""SELECT m.id FROM note m WHERE m.scope = ? AND m.same = ? AND m.trashed_at IS NULL
              AND m.decision_key IS NULL AND EXISTS (SELECT 1 FROM fact f JOIN fact_index i ON i.n = f.n WHERE f.note_id = m.id AND {VISIBLE})
              ORDER BY m.created_at, m.id LIMIT 1""", (scope, same, now, now))
        return row[0] if row else None

    @staticmethod
    def _event(tx: Tx, scope: int, access: Access, action: str, target: str, at: str) -> None:
        tx.run("INSERT INTO event(scope, at, actor, action, target) VALUES(?,?,?,?,?)", (scope, at, f"{access.person}/{access.client}", action, target))

    # -------------------------------------------------------------- the tables made from the truth
    @staticmethod
    def _search_rows(tx: Tx, notes: list[str]) -> tuple[list[tuple], list[tuple], list[tuple]]:
        """What fact_index (but for `ends`), fact_word and fact_day have to say about these notes."""
        facts, wordrows, dayrows = [], [], []
        for n, fid, context, text, scope, project, day, key, starts in tx.run(f"""
                SELECT f.n, f.id, f.context, f.text, m.scope, m.project, m.day, m.decision_key, coalesce(m.valid_from, m.created_at)
                FROM fact f JOIN note m ON m.id = f.note_id WHERE m.id IN {marks(notes)}""", notes):
            full = index_text(project, day, context, text)
            found = words(full)
            facts.append((n, fid, scope, len(found), starts, digest(project, key, context, same_form(text))[:16]))
            wordrows += [(scope, w, n, c) for w, c in sorted(Counter(found).items())]
            dayrows += [(scope, d, n) for d in sorted(days_in(full))]
        return facts, wordrows, dayrows

    def _index(self, tx: Tx, notes: list[str]) -> None:
        """Make the search rows of these live notes, and set right whom they end."""
        for part in chunks(notes):
            facts, wordrows, dayrows = self._search_rows(tx, part)
            tx.many("INSERT INTO fact_index(n, id, scope, len, starts, same) VALUES(?,?,?,?,?,?)", facts)
            tx.many("INSERT INTO fact_word(scope, word, n, count) VALUES(?,?,?,?)", wordrows)
            tx.many("INSERT INTO fact_day(scope, day, n) VALUES(?,?,?)", dayrows)
            scopes = {f[0]: f[2] for f in facts}
            for rows in chunks(list(scopes)):
                tx.vectors += [(s, n, scopes[n], self._from_db(v)) for s, n, v in tx.run(
                    f"SELECT space, n, {self.types['read_vector']} FROM fact_vector WHERE n IN {marks(rows)}", rows)]
        self._relink(tx, notes)

    def _unindex(self, tx: Tx, notes: list[str]) -> None:
        for part in chunks(notes):
            rows = tx.run(f"""SELECT f.n, f.context, f.text, m.scope, m.project, m.day FROM fact f JOIN note m ON m.id = f.note_id
                              WHERE m.id IN {marks(part)}""", part)
            for n, context, text, scope, project, day in rows:
                full = index_text(project, day, context, text)
                for some in chunks(sorted(set(words(full)))):
                    tx.run(f"DELETE FROM fact_word WHERE scope = ? AND word IN {marks(some)} AND n = ?", (scope, *some, n))
                for d in days_in(full):
                    tx.run("DELETE FROM fact_day WHERE scope = ? AND day = ? AND n = ?", (scope, d, n))
                tx.run("DELETE FROM fact_index WHERE n = ?", (n,))
                tx.gone.append(n)

    def _relink(self, tx: Tx, notes: list[str]) -> None:
        """`ends` again for the facts of these notes, of the version before each, and of the facts they replace."""
        for part in chunks(notes):
            touched = [r[0] for r in tx.run(f"""
                SELECT f.n FROM fact f WHERE f.note_id IN {marks(part)}
                UNION SELECT f.n FROM replacement r JOIN fact f ON f.id = r.old_fact_id WHERE r.new_note_id IN {marks(part)}
                UNION SELECT f.n FROM note m JOIN note v ON v.scope = m.scope AND v.project = m.project AND v.decision_key = m.decision_key
                        AND v.trashed_at IS NULL AND v.valid_from = (SELECT max(b.valid_from) FROM note b WHERE b.scope = m.scope AND b.project = m.project
                            AND b.decision_key = m.decision_key AND b.trashed_at IS NULL AND b.valid_from < m.valid_from)
                      JOIN fact f ON f.note_id = v.id WHERE m.id IN {marks(part)}""", part * 3)]
            for some in chunks(touched):
                tx.run(f"{ENDS} WHERE n IN {marks(some)}", some)

    def _rebuild(self, tx: Tx) -> None:
        for table in ("fact_index", "fact_word", "fact_day"):
            tx.run(f"DELETE FROM {table}", ())
        self._index(tx, [r[0] for r in tx.run("SELECT id FROM note WHERE trashed_at IS NULL ORDER BY created_at, id", ())])
        tx.reload = True

    def _index_is_right(self, tx: Tx) -> bool:
        """Are the search tables, row by row, what the live notes say? Both sides are added up, so nothing big is held in memory:
        two sums of hashes that agree by chance are not to be expected, and the hashes are others in every process."""
        made, there = [[0, 0] for _ in range(3)], [[0, 0] for _ in range(3)]

        def add(to: list[int], rows: list[tuple]) -> None:
            to[0] += len(rows)
            to[1] = (to[1] + sum(map(hash, rows))) & 0xFFFFFFFFFFFFFFFF
        for part in chunks([r[0] for r in tx.run("SELECT id FROM note WHERE trashed_at IS NULL")]):
            for to, rows in zip(made, self._search_rows(tx, part), strict=True):
                add(to, rows)
        for to, table, columns, key in zip(there, ("fact_index", "fact_word", "fact_day"), ("n, id, scope, len, starts, same", "scope, word, n, count", "scope, day, n"),
                                           (("n",), ("scope", "word", "n"), ("scope", "day", "n")), strict=True):
            names, last = [c.strip() for c in columns.split(",")], None
            while last is None or len(rows) == ROWS:
                after = f"WHERE ({', '.join(key)}) > {marks(key)}" if last else ""
                add(to, rows := tx.run(f"SELECT {columns} FROM {table} {after} ORDER BY {', '.join(key)} LIMIT {ROWS}", last or ()))
                last = tuple(rows[-1][names.index(k)] for k in key) if rows else ()
        return made == there and self._sound(tx) and not tx.one(f"""SELECT 1 FROM fact_index
            WHERE ends IS DISTINCT FROM {END_OF.format(n='fact_index.n', but_v='', but_w='')} LIMIT 1""")

    def _sound(self, tx: Tx) -> bool:
        """Do the indexes of the search tables have the rows of the tables?"""
        return True

    def _put_vectors(self, tx: Tx, space: int, rows: list[tuple[int, bytes]]) -> None:
        tx.many(f"INSERT INTO fact_vector(n, space, vector) VALUES(?, ?, {self.types['write_vector']}) ON CONFLICT(n, space) DO UPDATE SET vector = excluded.vector",
                [(n, space, self._to_db(v)) for n, v in rows])

    # -------------------------------------------------------------- trash: always whole notes
    def trash_plan(self, access: Access, any_id: str, version: bool = False) -> dict:
        """What would go to the trash, and what would be true afterwards. `approval` stands for exactly this plan.

        A decision goes with all its versions: without the newest one, an answer given up long ago would be true again.
        `version` takes a single version and says which one becomes the answer."""
        with self._read() as tx:
            return self._plan(tx, access, any_id, version)

    def _plan(self, tx: Tx, access: Access, any_id: str, version: bool) -> dict:
        note = self._find_note(tx, access, any_id, trashed=False, change=True)
        now = self.now()
        notes = [note] if version else [r[0] for r in tx.run(f"SELECT v.id FROM {VERSIONS} WHERE m.id = ? ORDER BY v.valid_from", (note,))] or [note]
        facts = tx.run(f"""SELECT f.id, f.text, f.note_id, i.same FROM fact f JOIN fact_index i ON i.n = f.n
                           WHERE f.note_id IN {marks(notes)} ORDER BY i.starts, f.note_id, f.seq""", notes)
        back = self._visible_without(tx, note, notes, now)
        current = next(({"id": n, "text": t} for _, _, n, t, version in back if version), None)
        same = sorted({f[3] for f in facts})
        scope = self._scope_numbers[access.write]
        also = sorted({r[0] for part in chunks(same) for r in tx.run(f"""SELECT f.note_id FROM fact_index i JOIN fact f ON f.n = i.n
                       WHERE i.scope = ? AND i.same IN {marks(part)}""", (scope, *part))} - set(notes))
        plan = {"notes": notes, "facts": [{"id": f[0], "text": f[1], "note_id": f[2]} for f in facts],
                "becomes_current": current, "facts_back": [{"id": f[0], "text": f[1]} for f in back if not f[4]], "also_in": also}
        return {**plan, "approval": digest(plan)[:32]}

    @staticmethod
    def _visible_without(tx: Tx, note: str, notes: list[str], now: str) -> list[tuple]:
        """What can not be found now and could be without these notes: (fact, its text, its note, the note's text, is it a version
        of the same decision). By the rule the search tables are made with, so what is shown is what happens."""
        touched = [r[0] for r in tx.run("""SELECT f.n FROM note m JOIN note v ON v.scope = m.scope AND v.project = m.project AND v.decision_key = m.decision_key
                   AND v.trashed_at IS NULL JOIN fact f ON f.note_id = v.id WHERE m.id = ?""", (note,))]
        for part in chunks(notes):
            touched += [r[0] for r in tx.run(f"SELECT f.n FROM replacement r JOIN fact f ON f.id = r.old_fact_id WHERE r.new_note_id IN {marks(part)}", part)]
        but = marks(notes)
        end = END_OF.format(n="i.n", but_v=f"AND v.id NOT IN {but}", but_w=f"AND w.id NOT IN {but}")
        out = {}
        for part in chunks(sorted(set(touched))):
            for fact, text, there, whole, ends, version in tx.run(f"""
                    SELECT o.id, o.text, o.note_id, m.text, {end}, CASE WHEN m.decision_key = k.decision_key AND m.project = k.project THEN 1 ELSE 0 END
                    FROM fact_index i JOIN fact o ON o.n = i.n JOIN note m ON m.id = o.note_id JOIN note k ON k.id = ?
                    WHERE i.n IN {marks(part)} AND i.starts <= ? AND i.ends <= ? AND o.note_id NOT IN {but}""", (*notes, *notes, note, *part, now, now, *notes)):
                if ends is None or ends > now:
                    out[fact] = (fact, text, there, whole, bool(version))
        return [out[f] for f in sorted(out)]

    def trash(self, access: Access, any_id: str, approval: str, version: bool = False) -> dict:
        """Do what trash_plan() showed. When something changed in between, nothing happens."""
        scope = self._own_scope(access)
        with self._write(scope) as tx:
            plan = self._plan(tx, access, any_id, version)
            if plan["approval"] != approval:
                raise MemdepotError("changed", "this is not what was shown before; look again", "plan_changed")
            now, batch = self.now(), str(uuid.uuid4())
            self._say(tx, scope, access, [(n, "trash", batch, now) for n in plan["notes"]])
            self._settle(tx, scope, access, plan["notes"])
            return {"notes": plan["notes"], "at": now}

    def _batch(self, tx: Tx, note: str) -> list[str]:
        """What went to the trash together: the versions of a decision, or the one note."""
        return [r[0] for r in tx.run("""SELECT v.id FROM note m JOIN note v ON v.scope = m.scope AND v.trash_batch = m.trash_batch
            WHERE m.id = ? ORDER BY v.valid_from, v.id""", (note,))]

    def restore(self, access: Access, any_id: str) -> dict:
        """Back from the trash, together with the versions it went with. All or nothing."""
        scope = self._own_scope(access)
        with self._write(scope) as tx:
            back = []
            for note in self._batch(tx, self._find_note(tx, access, any_id, trashed=True, change=True)):
                there = tx.one("""SELECT m.text, v.text FROM note m JOIN note v ON v.scope = m.scope AND v.project = m.project
                    AND v.decision_key = m.decision_key AND v.valid_from = m.valid_from AND v.trashed_at IS NULL WHERE m.id = ?""", (note,))
                if there and same_form(there[0]) != same_form(there[1]):
                    raise MemdepotError("decision_conflict", "another text was saved for this decision at the same instant; nothing was restored", "decision_taken_meanwhile")
                if not there:               # the same version was saved again meanwhile: that one stays
                    back.append(note)
            now, batch = self.now(), str(uuid.uuid4())
            self._say(tx, scope, access, [(n, "restore", batch, now) for n in back])
            self._settle(tx, scope, access, back)
            return {"notes": back, "at": now}

    def purge_plan(self, access: Access, any_id: str) -> dict:
        """What would be deleted for good: all that went to the trash together. `approval` stands for exactly these notes, in the
        trash since exactly then: who was brought back meanwhile and thrown away again may be there with others."""
        with self._read() as tx:
            return self._purge_plan(tx, access, any_id)

    def _purge_plan(self, tx: Tx, access: Access, any_id: str) -> dict:
        batch = self._batch(tx, self._find_note(tx, access, any_id, trashed=True, change=True))
        rows = {r[0]: r for part in chunks(batch) for r in tx.run(f"SELECT id, text, decision_key, trashed_at, trash_batch FROM note WHERE id IN {marks(part)}", part)}
        plan = {"notes": [dict(zip(("id", "text", "decision_key"), rows[n], strict=False)) for n in batch], "trashed_at": rows[batch[0]][3], "batch": rows[batch[0]][4]}
        return {**plan, "approval": digest(plan)[:32]}

    def purge(self, access: Access, any_id: str, approval: str) -> dict:
        """Delete for good what purge_plan() showed, or nothing. Only the ids stay, so that an old backup cannot bring it back.
        `cleaned` says whether its bytes are out of the files as well; if not, the server does that later."""
        scope = self._own_scope(access)
        with self._write(scope) as tx:
            plan = self._purge_plan(tx, access, any_id)
            if plan["approval"] != approval:
                raise MemdepotError("changed", "this is not what was shown before; look again", "plan_changed")
            notes, now = [n["id"] for n in plan["notes"]], self.now()
            self._purge(tx, scope, access, notes, now)
        return {"notes": notes, "at": now, "cleaned": self._scrub_now()}

    def _purge(self, tx: Tx, scope: int, access: Access, notes: list[str], now: str) -> None:
        batch = str(uuid.uuid4())
        self._say(tx, scope, access, [(n, "purge", batch, now) for n in notes])
        self._settle(tx, scope, access, notes)

    # -------------------------------------------------------------- what was said about notes, and making it so
    def _say(self, tx: Tx, scope: int, access: Access, said: list[tuple[str, str, str, str]]) -> list[Line]:
        """One event: (note, action, batch, at) for each note."""
        number = 1 + tx.one("SELECT coalesce(max(seq), 0) FROM removed WHERE scope = ?", (scope,))[0] if said and said[0][1] != "new" else 0
        lines = [(number, batch, note, action, at) for note, action, batch, at in said]
        self._put_lines(tx, scope, lines)
        tx.log += [(access.write, *x) for x in lines]
        now = self.now()
        for _, _, note, action, _ in lines:
            self._event(tx, scope, access, action, note, now)
        return lines

    def _born(self, tx: Tx, scope: int, access: Access, known: set[Line]) -> None:
        if not ledger.births(known):
            self._say(tx, scope, access, [("", "new", str(uuid.uuid4()), self.now())])

    @staticmethod
    def _put_lines(tx: Tx, scope: int, lines: Iterable[Line]) -> None:
        tx.many("INSERT INTO removed(scope, seq, batch, note_id, action, at) VALUES(?,?,?,?,?,?)", [(scope, *x) for x in lines])

    @staticmethod
    def _lines(tx: Tx, scope: int, notes: list[str] | None = None) -> set[Line]:
        what = "SELECT seq, batch, note_id, action, at FROM removed WHERE scope = ?"
        if notes is None:
            return set(tx.run(what, (scope,)))
        return {x for part in chunks(notes) for x in tx.run(f"{what} AND note_id IN {marks(part)}", (scope, *part))}

    def _settle(self, tx: Tx, scope: int, access: Access, notes: list[str]) -> None:
        """Make these notes what the lines say they are. The only place where a note that is there changes its state.

        What is gone is gone everywhere a text, or something made from it, is kept: the note and all that hangs on it (facts,
        vectors), its search rows, and the digest of its request."""
        have = {}
        for part in chunks(notes):
            have.update((r[0], r[1:]) for r in tx.run(f"SELECT id, trashed_at, trash_batch, project, decision_key, valid_from FROM note WHERE scope = ? AND id IN {marks(part)}", (scope, *part)))
        said = ledger.states(self._lines(tx, scope, list(have)))
        back = [n for n, r in have.items() if r[0] is not None and said.get(n, LIVE).kind == "live"]
        there = {}                             # live versions at the instants of those that come back
        for n in back:
            if have[n][3] is not None:
                there.update((r[0], r[1:]) for r in tx.run("""SELECT id, trashed_at, trash_batch, project, decision_key, valid_from FROM note
                    WHERE scope = ? AND project = ? AND decision_key = ? AND valid_from = ? AND trashed_at IS NULL""", (scope, *have[n][2:])))
        if there:
            said = {**ledger.states(self._lines(tx, scope, list(there))), **said}
            have = {**there, **have}
        said.update(self._one_for_an_instant(tx, scope, access, {n: r[2:] for n, r in have.items() if n in there or n in back}, said))
        leave = {n: s for n, r in have.items() if (s := said.get(n, LIVE)).kind != "live" and (r[0] is None or (s.kind == "trash" and (s.at, s.batch) != r[:2]))}
        seen = [n for n in leave if have[n][0] is None]
        self._unindex(tx, seen)
        tx.many("UPDATE note SET trashed_at = ?, trash_batch = ? WHERE id = ?", [(s.at, s.batch, n) for n, s in leave.items()])
        self._relink(tx, seen)
        gone = [n for n in have if said.get(n, LIVE).kind == "gone"]
        for part in chunks(gone):
            tx.run(f"UPDATE request SET digest = '' WHERE note_id IN {marks(part)}", part)
            tx.run(f"DELETE FROM note WHERE id IN {marks(part)}", part)
        if gone:
            self._unclean(tx)
        back = [n for n in back if said.get(n, LIVE).kind == "live"]
        for part in chunks(back):
            tx.run(f"UPDATE note SET trashed_at = NULL, trash_batch = NULL WHERE id IN {marks(part)}", part)
        self._index(tx, back)

    def _one_for_an_instant(self, tx: Tx, scope: int, access: Access, notes: dict[str, tuple], said: dict[str, State]) -> dict[str, State]:
        """Two histories can each have a version for the same instant. The other one goes to the trash, where it can be found."""
        live = {n: place for n, place in notes.items() if place[1] is not None and said.get(n, LIVE).kind == "live"}
        lines = []
        for n in ledger.too_many(live, said):
            lines += self._say(tx, scope, access, [(n, "trash", str(uuid.uuid4()), self.now())])
        return ledger.states(lines)

    # -------------------------------------------------------------- what deleted rows leave in the files
    @staticmethod
    def _unclean(tx: Tx) -> None:
        """Part of the transaction that deletes: a stop, a busy database or a day without a purge cannot lose it."""
        tx.run("INSERT INTO meta(name, value) VALUES('unclean', ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value", (str(uuid.uuid4()),))

    def _to_clean(self) -> str | None:
        with self._read() as tx:
            row = tx.one("SELECT value FROM meta WHERE name = 'unclean'")
        return row and row[0]

    def scrub(self) -> None:
        """Take what deleted rows left out of the files."""
        mark = self._to_clean()
        self._scrub()
        if mark:                             # something deleted meanwhile has left another mark
            with self._write(None) as tx:
                tx.run("DELETE FROM meta WHERE name = 'unclean' AND value = ?", (mark,))

    def _scrub_now(self) -> bool:
        """What was deleted is deleted, also when its bytes have to wait for the server's next round."""
        if not self.scrub_at_once:
            return False
        try:
            self.scrub()
            return True
        except Exception as e:
            log.warning("cleaning after a deletion is put off: %s", type(e).__name__)
            return False

    # -------------------------------------------------------------- cutting a note again
    def recut(self, access: Access, note_id: str, facts: list[Fact]) -> dict:
        """New facts for a note, after the rules for cutting changed. A fact whose text is still there keeps its id. When
        a fact that another note replaced would disappear, the note is left as it is and the fact is named."""
        scope = self._own_scope(access)
        with self._write(scope) as tx:
            note = self._find_note(tx, access, note_id, trashed=False, change=True)
            head = self._note(tx, note)
            if head["decision_key"]:
                raise MemdepotError("bad_request", "a decision is one fact", "facts_wrong")
            if not plain(*(x for f in facts for x in (f.text, f.context))):
                raise MemdepotError("bad_request", "a text holds a character that cannot be kept (NUL, or half of a surrogate pair)", "bad_character", field="text")
            old = {f["id"]: f for f in head["facts"]}
            new = dict(zip(fact_ids(note, [f.text for f in facts]), facts, strict=True))
            gone = [i for i in old if i not in new]
            held = [r[0] for part in chunks(gone) for r in tx.run(f"SELECT DISTINCT old_fact_id FROM replacement WHERE old_fact_id IN {marks(part)}", part)]
            if held or not new:
                return {"changed": False, "held": sorted(held), "kept": sorted(old), "added": [], "gone": []}
            self._unindex(tx, [note])
            for part in chunks(gone):
                tx.run(f"DELETE FROM fact WHERE id IN {marks(part)}", part)
            for seq, (i, f) in enumerate(new.items()):
                if i in old:
                    tx.run("UPDATE fact SET seq = ?, context = ? WHERE id = ?", (seq, f.context, i))
                    if f.context != old[i]["context"]:         # the model read another heading: its vector is no longer right
                        tx.run("DELETE FROM fact_vector WHERE n = (SELECT n FROM fact WHERE id = ?)", (i,))
                else:
                    tx.run("INSERT INTO fact(id, note_id, seq, context, text) VALUES(?,?,?,?,?)", (i, note, seq, f.context, f.text))
            self._index(tx, [note])
            self._unclean(tx)                # facts that a tool wrote itself were nowhere else
            self._event(tx, scope, access, "recut", note, self.now())
            return {"changed": True, "held": [], "kept": [i for i in new if i in old], "added": [i for i in new if i not in old], "gone": gone}

    def export(self, access: Access) -> list[dict]:
        """For people and other programs: live notes only."""
        with self._read() as tx:
            self._scopes(tx, access)
            rows = tx.run("SELECT id FROM note WHERE scope = ? AND trashed_at IS NULL ORDER BY created_at, id", (self._scope_numbers.get(access.write, -1),))
            return [self._note(tx, r[0]) for r in rows]

    # -------------------------------------------------------------- the list of removals beside the database
    # A database that is put back, or lost, loses its own lines, so they are also in a file. Only ids are in it.
    def _log_write(self, rows: list[tuple]) -> None:
        """After the commit. What cannot be written now is in the database, and is written with the next one or at the next start."""
        if self.removed_log and (rows or self._log_waiting):
            with self._log_turn:
                self._log_waiting += rows
                try:
                    append_lines(self.removed_log, self._log_waiting)
                except OSError as e:
                    log.error("the list of removals cannot be written: %s", type(e).__name__)
                    return
                self._log_waiting = []

    def _log_read(self, scope: str) -> set[Line]:
        return read_log(self.removed_log).get(scope, set())

    def _join(self, tx: Tx) -> None:
        """At every start: the database and the file learn what only the other one has. The file has less after a stop between
        the commit and the file, or in the middle of a line. The database has less when an older one was put in its place."""
        if not self.removed_log:
            return
        file = read_log(self.removed_log)
        person = tx.one("SELECT value FROM meta WHERE name = 'person'")
        if person and f"me:{person[0]}" in file:               # an older database, of before the first memory
            tx.run("INSERT INTO scope(id) VALUES(?) ON CONFLICT(id) DO NOTHING", (f"me:{person[0]}",))
        for n, name in tx.run("SELECT n, id FROM scope ORDER BY n"):
            here, there = self._lines(tx, n), file.get(name, set())
            tx.log += [(name, *x) for x in sorted(here - there)]
            if new := sorted(there - here):
                self._heard(max(x[4] for x in new))
                log.warning("the database is older than the list of removals: %s lines are applied", len(new))
                self._put_lines(tx, n, new)
                self._settle(tx, n, Access("system", "start", frozenset({name}), name), sorted({x[2] for x in new if x[2]}))
            self._born(tx, n, Access("system", "start", frozenset({name}), name), here | there)      # two that both learned from the other


def read_log(path: Path | None) -> dict[str, set[Line]]:
    """By scope. A line that is not one of ours says nothing."""
    out: dict[str, set[Line]] = {}
    for r in read_lines(path) if path else ():
        if isinstance(r, list) and r and isinstance(r[0], str) and is_line(r[1:]):
            out.setdefault(r[0], set()).add(tuple(r[1:]))
    return out


def is_line(x) -> bool:
    try:
        return [type(v) for v in x] == [int, str, str, str, str] and 0 <= x[0] < 1 << 40 and x[3] in ledger.ACTIONS and plain(*x[1:]) and x[4] == instant(x[4])
    except (ValueError, OverflowError):
        return False


class Maintenance:
    """Work for the server itself, over all scopes. Nothing here is reachable from a tool or a person's command."""

    def __init__(self, store: Store):
        self.store = store

    # ---------------------------------------------------------- vectors: one space for each model
    def spaces(self) -> list[dict]:
        with self.store._read() as tx:
            return [dict(zip(("id", "model", "revision", "dims", "state"), r, strict=True)) for r in tx.run("SELECT id, model, revision, dims, state FROM vector_space ORDER BY id", ())]

    def active_space(self) -> dict | None:
        return next((s for s in self.spaces() if s["state"] == "active"), None)

    def open_space(self, model: str, revision: str, dims: int) -> dict:
        """The space of this model. The first one is used at once; a later one is filled first (pending, put_vectors)
        and then takes over with activate()."""
        with self.store._write(None) as tx:
            row = tx.one("SELECT id FROM vector_space WHERE model = ? AND revision = ? AND dims = ?", (model, revision, dims))
            if row is None:
                state = "building" if tx.one("SELECT 1 FROM vector_space", ()) else "active"
                tx.run("INSERT INTO vector_space(model, revision, dims, state) VALUES(?,?,?,?)", (model, revision, dims, state))
                tx.reload = True
        return next(s for s in self.spaces() if (s["model"], s["revision"], s["dims"]) == (model, revision, dims))

    def pending(self, space: int, limit: int = 100) -> list[tuple[int, str, str]]:
        """Live facts without a vector in this space: (number, note, text the model reads)."""
        with self.store._read() as tx:
            return [(n, note, index_text(*rest)) for n, note, *rest in tx.run("""SELECT f.n, m.id, m.project, m.day, f.context, f.text FROM fact_index i
                JOIN fact f ON f.n = i.n JOIN note m ON m.id = f.note_id
                WHERE NOT EXISTS (SELECT 1 FROM fact_vector v WHERE v.n = i.n AND v.space = ?) ORDER BY i.n LIMIT ?""", (space, limit))]

    def missing(self, space: int) -> int:
        """How many live facts have no vector in this space."""
        with self.store._read() as tx:
            return tx.one("SELECT count(*) FROM fact_index i WHERE NOT EXISTS (SELECT 1 FROM fact_vector v WHERE v.n = i.n AND v.space = ?)", (space,))[0]

    def put_vectors(self, space: int, rows: list[tuple[int, np.ndarray]]) -> int:
        """Facts that are gone meanwhile are skipped."""
        with self.store._write(None) as tx:
            live = {n: s for part in chunks([n for n, _ in rows]) for n, s in tx.run(f"SELECT n, scope FROM fact_index WHERE n IN {marks(part)}", part)}
            keep = [(n, np.asarray(v, np.float32).tobytes()) for n, v in rows if n in live]
            self.store._put_vectors(tx, space, keep)
            tx.vectors += [(space, n, live[n], v) for n, v in keep]
        if len(keep) >= 1000:
            self.store._after_bulk()
        return len(keep)

    def activate(self, space: int) -> bool:
        """Switch to a filled space and drop the others. False while facts are still missing in it."""
        with self.store._write(None) as tx:
            if tx.one("SELECT 1 FROM fact_index i WHERE NOT EXISTS (SELECT 1 FROM fact_vector v WHERE v.n = i.n AND v.space = ?) LIMIT 1", (space,)):
                return False
            tx.run("DELETE FROM vector_space WHERE id <> ?", (space,))
            tx.run("UPDATE vector_space SET state = 'active' WHERE id = ?", (space,))
            tx.reload = True
        return True

    def person(self) -> str:
        """The one person of a personal store: an id made with the database, so that two stores never share a scope."""
        if not self.store._person:
            asked = "SELECT value FROM meta WHERE name = 'person'"
            with self.store._read() as tx:
                there = tx.one(asked)
            if there is None:
                with self.store._write(None) as tx:
                    tx.run("INSERT INTO meta(name, value) VALUES('person', ?) ON CONFLICT(name) DO NOTHING", (str(uuid.uuid4()),))
                    there = tx.one(asked)
            self.store._person = there[0]
        return self.store._person

    # ---------------------------------------------------------- a database made from a copy, before it is used (backup.py)
    def take_over(self, known: set[Line], heard: str, as_it_was: bool, requests: Iterable[tuple] = ()) -> None:
        """Everything in here is as the copy says. `known` is what the database that is replaced, and the file beside it, have
        said about the same notes, up to the time `heard`. Afterwards the notes are what all lines together say; `as_it_was`
        first says of every note once more what the copy says. `requests` are the rows (caller, request, digest, note, answer, at)
        of that database: what was answered there is not done a second time here."""
        s = self.store
        with s._write(None) as tx:
            s._heard(heard)
            row = tx.one("SELECT n, id FROM scope")
            if row is None:                          # from before the first memory: the lines come from the file, at the next start
                if requests:
                    tx.run("INSERT INTO scope(id) SELECT 'me:' || value FROM meta WHERE name = 'person'")
                    self._answered(tx, tx.one("SELECT n FROM scope")[0], requests)
                return
            scope, name = row
            who, now = Access(name[3:], "restore", frozenset({name}), name), s.now()
            notes, copied = [r[0] for r in tx.run("SELECT id FROM note")], s._lines(tx, scope)
            until = s._last_written(tx)
            s._put_lines(tx, scope, sorted(known - copied))
            if as_it_was:
                s._say(tx, scope, who, [("", "undo", b, until) for b in sorted(ledger.births(copied) - ledger.births(known))])
                was, said, purges = ledger.states(copied), ledger.states(known | copied), ledger.purges(known | copied)
                again, batch = [], str(uuid.uuid4())
                for n in notes:
                    if (want := was.get(n, LIVE)) != said.get(n, LIVE):
                        again.append((n, "trash", want.batch, want.at) if want.kind == "trash" else (n, "restore", batch, now))
                        again += [(n, "undo", b, now) for b in purges.get(n, ())]
                s._say(tx, scope, who, again)
            s._born(tx, scope, who, s._lines(tx, scope))
            s._settle(tx, scope, who, notes)
            self._answered(tx, scope, requests)      # last: their times are not of the copy
            s._event(tx, scope, who, "put_back", "", now)
            tx.reload = True

    @staticmethod
    def _answered(tx: Tx, scope: int, requests: Iterable[tuple]) -> None:
        """Of a note that is not in here only its id stays: neither its text nor a digest of it. A request id that was used again
        after some days means what it meant last, as in the database that is replaced."""
        copied = {(c, r): at for c, r, at in tx.run("SELECT caller, request_id, at FROM request WHERE scope = ?", (scope,))}
        notes = {r[0] for r in tx.run("SELECT id FROM note")}
        newer = [x for x in requests if x[5] > copied.get((x[0], x[1]), "")]
        tx.many("DELETE FROM request WHERE scope = ? AND caller = ? AND request_id = ?", [(scope, x[0], x[1]) for x in newer])
        tx.many("INSERT INTO request(scope, caller, request_id, digest, note_id, answer, at) VALUES(?,?,?,?,?,?,?)",
                [(scope, c, r, digest if note in notes else "", note, answer if note in notes else json.dumps({"id": note, "facts": []}), at)
                 for c, r, digest, note, answer, at in newer])

    # ---------------------------------------------------------- clean-up
    def rebuild_index(self) -> None:
        with self.store._write(None) as tx:
            self.store._rebuild(tx)

    def check_index(self) -> bool:
        """Were the tables for searching what the notes say? If not, they are now: they are made again."""
        with self.store._read() as tx:
            if self.store._index_is_right(tx):
                return True
        with self.store._write(None) as tx:         # while we waited for our turn, somebody else may have made them again
            if not self.store._index_is_right(tx):
                log.error("the tables for searching did not say what the memories say; they are made again")
                self.store._rebuild(tx)
        return False

    def check_daily(self, day: str) -> None:
        """The server's round. Once a day for a database, and not for every server: the day is written in it."""
        with self.store._read() as tx:
            if tx.one("SELECT value FROM meta WHERE name = 'checked'") == (day,):
                return
        self.check_index()
        with self.store._write(None) as tx:
            tx.run("INSERT INTO meta(name, value) VALUES('checked', ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value", (day,))

    def purge_expired(self) -> int:
        """Delete for good what has been in the trash for TRASH_DAYS."""
        now = self.store.now()
        before = instant(dt.datetime.fromisoformat(now) - dt.timedelta(days=TRASH_DAYS))
        with self.store._write(None) as tx:
            rows = tx.run("SELECT s.n, s.id, m.id FROM note m JOIN scope s ON s.n = m.scope WHERE m.trashed_at < ? ORDER BY m.id", (before,))
            for n, scope in sorted({(r[0], r[1]) for r in rows}):
                self.store._purge(tx, n, Access("system", "clean-up", frozenset({scope}), scope), [r[2] for r in rows if r[0] == n], now)
        return len(rows)

    def clean_up(self, daily: bool = True) -> bool:
        """The server's round. The trash once a day, and what an earlier round could not finish. True when
        nothing is left to do. Whatever fails is still written in the database and is done by the next round, of this server or another."""
        if daily:
            self.purge_expired()
        if self.store._to_clean() and (daily or self.store.scrub_at_once):
            self.store.scrub()
        return not self.store._to_clean()

    def scrub(self) -> None:
        self.store.scrub()

    def counts(self) -> dict[str, int]:
        with self.store._read() as tx:
            return {t: tx.one(f"SELECT count(*) FROM {t}", ())[0] for t in ("note", "fact", "replacement", "request", "removed", "fact_index", "fact_word", "fact_day", "fact_vector")}
