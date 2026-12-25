"""What a tool or a person can ask for, on top of the store: secrets out, text cut, models run, then one transaction.

Models run here, before the transaction and outside the line of waiting saves. Without them, or when one fails, saving
and searching go on with words and days.
"""
from __future__ import annotations

import datetime as dt
import itertools
import json
import logging
import threading
import uuid
from pathlib import Path

import numpy as np

from . import models, search, secret_filter
from .errors import MemdepotError
from .split import split
from .store import Access, Draft, Fact, Store
from .store.base import plain
from .text import index_text, instant

MAX_TEXT = 200_000         # characters: of a note, and of all facts a tool gives with it
MAX_FACTS = 1000           # facts, or replaced facts, a tool can give with one note
MAX_QUESTION = 4_000
SIMILAR = 0.85             # cosine from which another memory is mentioned after a save. Not measured yet
SIMILAR_SHOWN = 3
RETRY_AFTER = 60           # seconds until a model that failed is tried again
SOON = 400                 # characters: a short note waits for its vectors, some tenths of a second, and hears what is similar. A longer
                           # one is saved at once, and its vectors are made afterwards
FILL = 32                  # facts of one note embedded in one go
ROWS = 8 * FILL            # looked up at once
PAGE_BYTES = 4 << 20       # of a search answer. The best result is always in it
log = logging.getLogger("memdepot")


class LocalModels:
    """Loaded when first needed, so that a server that is only asked for its state stays small."""

    def __init__(self, root: str | Path, threads: int = 3, rerank: bool = False):
        self.root, self.threads = Path(root), threads
        self.spec = models.MEANING
        self._made: dict[type, object] = {}
        self._lock = threading.Lock()
        self.can_rank = rerank and models.installed(self.root, models.RERANK)

    def _get(self, kind):
        with self._lock:
            if kind not in self._made:
                try:
                    self._made[kind] = kind(self.root, self.threads)
                except MemdepotError:
                    raise
                except Exception as e:      # no memory was near it yet, so its words can be told
                    raise MemdepotError("unavailable", f"the local model cannot be read: {type(e).__name__}: {str(e)[:300]}", "model_unreadable", why=type(e).__name__) from e
            return self._made[kind]

    def _use(self, kind, what):
        try:
            return what(self._get(kind))
        except MemdepotError:               # its file was changed: the next try reads it from the beginning, and looks at it first
            with self._lock:
                self._made.pop(kind, None)
            raise

    @property
    def ready(self) -> bool:
        """Is it in memory? Reading it takes seconds, and a save does not wait for that."""
        return models.Meaning in self._made

    def embed(self, texts: list[str]):
        return self._use(models.Meaning, lambda m: m.embed(texts))

    def score(self, question: str, texts: list[str]) -> list[float]:
        return self._use(models.Rerank, lambda m: m.score(question, texts))


def find_models(root: str | Path, **options) -> LocalModels | None:
    return LocalModels(root, **options) if models.installed(root, models.MEANING) else None


class Memory:
    def __init__(self, store: Store, local=None, timezone: dt.tzinfo | None = None, trouble: str = "", checker=None):
        """`local` has spec, ready, can_rank, embed() and score(). `timezone` says what "yesterday" is; default: this computer's.
        `trouble`: why there is no `local`, although somebody got one. `checker`: a Checker (checker.py)."""
        self.store, self.local, self.timezone, self.checker = store, local, timezone, checker
        self._why: dict[str, str | None] = {"meaning": trouble} if trouble else {}         # of each model that was tried: why it does not work, or None
        self.space = store.maintenance.open_space(local.spec.repo, local.spec.revision, local.spec.dims) if local else None
        self._broken_until: dict[str, dt.datetime] = {}
        self._filling, self._counting, self._waiting = threading.Lock(), threading.Lock(), threading.Lock()
        self._put_off, self._filled = 1, 0          # saves whose vectors come later, and up to which of them all are there

    # ------------------------------------------------------------------ models that may fail
    def _try(self, what: str, call, *args):
        """None when there is no such model or it does not work at the moment."""
        now = dt.datetime.now(dt.UTC)
        if self.local is None or now < self._broken_until.get(what, now):
            return None
        try:
            out = call(*args)
            self._why[what] = None
            return out
        except Exception as e:              # whatever a model does, words still work
            self._why[what] = e.message if isinstance(e, MemdepotError) else type(e).__name__
            log.warning("local model (%s) failed: %s", what, self._why[what])
            self._broken_until[what] = now + dt.timedelta(seconds=RETRY_AFTER)
            return None

    def _embed(self, texts: list[str]):
        return self._try("meaning", lambda: self.local.embed(texts))

    def _embed_soon(self, texts: list[str]):
        """None when somebody would have to wait long: for a long note, for the model to be read, for others who are before this one."""
        if self.local is None or not self.local.ready or sum(map(len, texts)) > SOON or self._filling.locked() or not self._waiting.acquire(blocking=False):
            return None
        try:
            return self._embed(texts)
        finally:
            self._waiting.release()

    def _day(self, at: str) -> str:
        return dt.datetime.fromisoformat(at).astimezone(self.timezone).date().isoformat()

    # ------------------------------------------------------------------ save
    def save(self, access: Access, *, text: str, source_ref: str, request_id: str | None = None, project: str = "",
             decision_key: str | None = None, valid_from: str | None = None, replaces: list[str] | None = None,
             facts: list[str] | None = None, created_at: str | None = None) -> dict:
        decision_key = None if decision_key == "" else decision_key          # tools send "" for what they leave out
        given = {"text": text, "source_ref": source_ref, "project": project, "decision_key": decision_key}
        self._check(given, request_id)
        if facts is not None and (decision_key or not facts or not isinstance(facts, list) or not all(isinstance(f, str) and f.strip() for f in facts)):
            raise MemdepotError("bad_request", "facts are texts, and a decision is one fact", "facts_wrong")
        if facts is not None and (len(facts) > MAX_FACTS or sum(map(len, facts)) > MAX_TEXT):
            raise MemdepotError("bad_request", f"more than {MAX_FACTS} facts, or facts of more than {MAX_TEXT} characters together", "too_many_facts", facts=MAX_FACTS, characters=MAX_TEXT)
        if replaces is not None and (not isinstance(replaces, list) or len(replaces) > MAX_FACTS):
            raise MemdepotError("bad_request", f"replaces is a list of at most {MAX_FACTS} fact ids", "replaces_wrong", facts=MAX_FACTS)
        if not plain(*(facts or ())):
            raise MemdepotError("bad_request", "facts hold a character that cannot be kept (NUL, or half of a surrogate pair)", "bad_character", field="facts")
        if valid_from and not decision_key:
            raise MemdepotError("bad_request", "valid_from needs a decision_key", "valid_from_alone")
        places: list[dict] = []

        def hide(field: str, value: str, **which) -> str:
            """What was left out is always said, wherever it was: field, kind and line, never the value."""
            value, found = secret_filter.redact(value)
            places.extend({"field": field, **which, "kind": f.kind, "line": f.line} for f in found)
            return value
        given = {name: value and hide(name, value) for name, value in given.items()}
        facts = facts and [hide("facts", f, fact=n) for n, f in enumerate(facts, 1)]
        self._check({**given, "text": "-"})             # the mark in the place of a secret can be longer than the secret
        clean, source_ref, project = given["text"], given["source_ref"], given["project"]
        decision_key = decision_key and given["decision_key"].strip()
        try:
            valid_from, created_at = valid_from and instant(valid_from), created_at and instant(created_at)
        except (ValueError, OverflowError, TypeError) as e:
            raise MemdepotError("bad_request", "a time looks like 2026-12-23T09:00:00+09:00", "not_a_time") from e
        if decision_key:
            cut = (Fact(clean.strip()),)
        elif facts is not None:
            cut = tuple(Fact(f.strip()) for f in facts)
        else:
            cut = split(clean)
        day = self._day(valid_from or created_at or self.store.now())
        vectors = self._embed_soon([index_text(project, day, f.context, f.text) for f in cut])       # or fill_vectors(), which a stop cannot lose
        answer = self.store.save(access, request_id or str(uuid.uuid4()), Draft(
            text=clean, source_ref=source_ref, facts=cut, day=day, project=project, decision_key=decision_key, valid_from=valid_from,
            replaces=tuple(replaces or ()), created_at=created_at, space=self.space and self.space["id"], vectors=tuple(vectors or ())))
        out = {**answer, "redacted": places}
        if self.local is not None:
            if vectors is None:
                with self._counting:             # after the commit: who filled up before it has not seen this one
                    self._put_off += 1
            out["meaning"] = "pending" if vectors is None else "ready"
            out["similar"] = self._similar(access, answer["id"], vectors) if vectors and answer["created"] else []
        return out

    @staticmethod
    def _check(given: dict[str, str | None], request_id: str | None = None) -> None:
        limits = {"text": MAX_TEXT, "source_ref": 1000, "project": 200, "decision_key": 200, "request_id": 200}
        for name, value in {**given, "request_id": request_id}.items():
            if value is None and name in ("decision_key", "request_id"):
                continue
            if not isinstance(value, str) or len(value) > limits[name] or (name != "project" and not value.strip()):
                raise MemdepotError("bad_request", f"{name} is missing or longer than {limits[name]} characters", "field_too_long" if isinstance(value, str) and len(value) > limits[name] else "field_missing", field=name, limit=limits[name])
            if not plain(value):
                raise MemdepotError("bad_request", f"{name} holds a character that cannot be kept (NUL, or half of a surrogate pair)", "bad_character", field=name)

    def _similar(self, access: Access, note: str, vectors) -> list[dict]:
        """Other memories that say nearly the same. They are named, never merged."""
        at, best = self.store.now(), {}
        for v in vectors[:20]:
            for fact, score in self.store.near(access, self.space["id"], v, at, SIMILAR_SHOWN + 1 + len(vectors)):
                if score >= SIMILAR:
                    best[fact] = max(score, best.get(fact, 0.0))
        shown = self.store.facts(access, list(best), at)
        out = [{"id": f, "note_id": shown[f]["note_id"], "text": shown[f]["text"], "score": s}
               for f, s in sorted(best.items(), key=lambda x: (-x[1], x[0])) if f in shown and shown[f]["note_id"] != note]
        return out[:SIMILAR_SHOWN]

    # ------------------------------------------------------------------ search
    def search(self, access: Access, question: str, *, k: int = 5, as_of: str | None = None, today: dt.date | None = None) -> dict:
        if not isinstance(question, str) or not question.strip():
            raise MemdepotError("bad_request", "the question is empty", "question_empty")
        if not isinstance(k, int):
            raise MemdepotError("bad_request", "k is a number", "argument_wrong")
        question, now = question[:MAX_QUESTION], self.store.now()
        try:
            at = instant(as_of) if as_of else now
        except (ValueError, OverflowError, TypeError) as e:
            raise MemdepotError("bad_request", "a time looks like 2026-12-23T09:00:00+09:00", "not_a_time") from e
        active = self.store.maintenance.active_space() if self.local else None
        ours = active is not None and active["id"] == self.space["id"]        # while another model's space is still in use: words
        vectors = self._embed([question]) if ours else None
        ranker = _Ranker(self) if self.local and self.local.can_rank else None
        check = self.checker.begin(question) if self.checker else None
        results = search.search(self.store, access, question, at, today or dt.date.fromisoformat(self._day(now)), k=max(1, min(k, 50)),
                                space=active and active["id"], vector=vectors[0] if vectors else None, unfilled=self._filled != self._put_off, reranker=ranker if vectors else None, check=check)
        room, shown = PAGE_BYTES, 0
        for r in results:
            room -= len(json.dumps(r).encode())
            if shown and room < 0:
                break
            shown += 1
        out = {"results": results[:shown], "search": "words" if vectors is None else "words+meaning"}
        if shown < len(results):
            out["left_out"] = len(results) - shown      # they did not fit; read them one by one or ask for something narrower
        degraded = (["meaning"] if (self.local or self._why.get("meaning")) and vectors is None else []) + (["rerank"] if ranker and ranker.failed else []) + (["check"] if check and check.failed else [])
        return {**out, "degraded": degraded} if degraded else out

    # ------------------------------------------------------------------ vectors that are missing
    def meaning(self) -> dict:
        """For status: does the model work, as far as anybody has tried (`model`: none, untried, works, fails), and how many facts has it not
        read yet? `words_only`: search does not use it before it has read all of them, because another model was here before."""
        why = self._why.get("meaning")
        model = "fails" if why else "none" if self.local is None else "works" if "meaning" in self._why else "untried"
        said = {"meaning": model in ("works", "untried"), "model": model, **({"why": why, "reason": getattr(why, "reason", "") or "model_error"} if why else {})}
        if self.local is None:
            return said
        active = self.store.maintenance.active_space()
        return {**said, "unread": self.store.maintenance.missing(self.space["id"]), "words_only": active is None or active["id"] != self.space["id"]}

    def try_model(self) -> dict:
        """For doctor: not what lies on the disk, but whether a sentence becomes a vector, now."""
        self._broken_until.clear()
        if self.local and (v := self._embed(["Does this become a vector?"])) and not np.isclose(np.linalg.norm(v[0]), 1, atol=1e-3):
            self._why["meaning"] = "what the model says is not a vector"
        if self.local and self.local.can_rank:
            self._try("rerank", lambda: self.local.score("Is it blue?", ["It is blue."]))
        return {**self.meaning(), **({"rerank": self._why.get("rerank") or "works"} if self.local and self.local.can_rank else {})}

    @property
    def filling(self) -> bool:
        return self._filling.locked()

    def unforget(self, access: Access, any_id: str) -> dict:
        """If it went into the trash before the model had read it, its vectors are still to be made: whoever calls wakes up fill_vectors()."""
        out = self.store.restore(access, any_id)
        with self._counting:
            self._put_off += 1
        return out

    def fill_vectors(self, stop=lambda: False) -> int:
        """Embed what was saved without the model, or before this model came; then switch to its space. Always the facts of one note
        together: what is read together changes a vector a little (models.py), and a note is to get the same ones whenever they are made."""
        done = 0
        if self.local is None or not self._filling.acquire(blocking=False):
            return 0
        try:
            while not stop():
                put_off = self._put_off
                if not (rows := self.store.maintenance.pending(self.space["id"], ROWS)):
                    self._filled = put_off
                    break
                notes = [list(facts) for _, facts in itertools.groupby(rows, key=lambda r: r[1])]
                if len(rows) == ROWS and len(notes) > 1:
                    notes.pop()                  # there may be more of it
                for some in (facts[i:i + FILL] for facts in notes for i in range(0, len(facts), FILL)):
                    if stop():
                        break
                    vectors = self._embed([t for *_, t in some])
                    if vectors is None:
                        return done
                    self.store.maintenance.put_vectors(self.space["id"], [(n, v) for (n, *_), v in zip(some, vectors, strict=True)])
                    done += len(some)
            active = self.store.maintenance.active_space()
            if not stop() and (active is None or active["id"] != self.space["id"]):
                self.store.maintenance.activate(self.space["id"])
            return done
        finally:
            self._filling.release()

    # ------------------------------------------------------------------ a person's commands
    def forget_plan(self, access: Access, any_id: str, version: bool = False) -> dict:
        return self.store.trash_plan(access, any_id, version)

    def forget(self, access: Access, any_id: str, approval: str, version: bool = False) -> dict:
        return self.store.trash(access, any_id, approval, version)


class _Ranker:
    """The rerank model for one search. When it fails the order stays as it was."""

    def __init__(self, memory: Memory):
        self.memory, self.failed = memory, False

    def score(self, question: str, texts: list[str]) -> list[float]:
        scores = self.memory._try("rerank", lambda: self.memory.local.score(question, texts))
        self.failed = scores is None
        return [0.0] * len(texts) if scores is None else scores
