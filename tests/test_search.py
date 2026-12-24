"""The search contract: both databases give the answers of a plain reference written here, so they
also give each other's. The reference knows nothing of SQL or numpy tricks, and cuts texts into words by itself."""
from __future__ import annotations

import datetime as dt
import functools
import itertools
import math
import threading
import unicodedata
from collections import Counter
from types import SimpleNamespace

import numpy as np
import pytest

from corpus import Corpus
from helpers import DAY, FakeModel, Person, access, index_is_right, purge
from memdepot import models, rank, search, service
from memdepot.service import Memory
from memdepot.store import Draft, Fact
from memdepot.text import instant, words

ANN = access("ann")
AT = "2026-12-23T00:00:00.000000Z"


@functools.cache
def kind_of(c: str) -> str:
    name = unicodedata.name(c, "")
    return "a" if c.isascii() and c.isalnum() else "k" if name.startswith(("HANGUL SYLLABLE", "HIRAGANA", "KATAKANA", "CJK UNIFIED")) else ""


def plain_words(text: str) -> list[str]:
    """Letter by letter: runs of a-z and 0-9 are words, runs of Hangul, kana and Chinese signs give every pair
    of neighbours, everything else is a gap."""
    out, run, kind = [], "", ""
    for c in unicodedata.normalize("NFC", text) + "\n":
        now = kind_of(c)
        if now != kind:
            if kind == "a":
                out.append(run.lower())
            elif kind == "k":
                out += [run] if len(run) == 1 else [a + b for a, b in itertools.pairwise(run)]
            run, kind = "", now
        run += c
    return out


def test_the_words_of_the_product_are_these():
    for text in ("db-node Port:8080 x", "저장 서버의 IP 는 어디", "가", "ひらがなカタカナ漢字abc", "a\u0301e", "가나".encode().decode(), unicodedata.normalize("NFD", "한글과 English2"), "", "~~옛~~ 1.2.3"):
        assert words(text) == plain_words(text), text


class Reference:
    """BM25, cosine and fusion, straight from their definitions."""

    def __init__(self, c: Corpus):
        self.c, self.wide = c, c.vectors.astype(np.float64)
        self.docs = {f: Counter(plain_words(f"[{d.isoformat()}]\n{t}")) for f, t, d in zip(c.facts, c.texts, c.days, strict=True)}
        self.size = {f: sum(d.values()) for f, d in self.docs.items()}
        self.average = sum(self.size.values()) / len(self.size)
        self.holders: dict[str, list[str]] = {}
        for f, d in self.docs.items():
            for w in d:
                self.holders.setdefault(w, []).append(f)

    def words(self, question: str, limit: int, cover: float) -> list[tuple[str, float]]:
        n = len(self.docs)
        asked = {w: q for w, q in Counter(plain_words(question)).items() if len(self.holders.get(w, ())) <= max(200, n // 10)}
        weight = {w: q * math.log(1 + (n - len(self.holders.get(w, ())) + .5) / (len(self.holders.get(w, ())) + .5)) for w, q in asked.items()}
        score, held = Counter(), Counter()
        for w, x in weight.items():
            for f in self.holders.get(w, ()):
                tf = self.docs[f][w]
                score[f] += x * tf * 2.2 / (tf + 1.2 * (.25 + .75 * self.size[f] / self.average))
                held[f] += x
        good = [(f, round(s, 6)) for f, s in score.items() if held[f] >= cover * sum(weight.values()) - 1e-9]
        return sorted(good, key=lambda x: (-x[1], x[0]))[:limit]

    def near(self, v: np.ndarray, limit: int) -> list[tuple[str, float]]:
        s = np.round(self.wide @ v.astype(np.float64), 6)
        return [(self.c.facts[i], float(s[i])) for i in np.lexsort((self.c.facts, -s))[:limit]]

    def join(self, legs: list[list[tuple[str, float]]], k: int = 5) -> list[tuple[str, float]]:
        score, best = Counter(), {}
        for leg in legs:
            for place, (f, _) in enumerate(leg, 1):
                score[f] += 1 / (60 + place)
                best[f] = min(best.get(f, 99), place)
        return [(f, round(score[f], 9)) for f in sorted(score, key=lambda f: (-round(score[f], 9), best[f], f))[:k]]


@pytest.fixture(scope="module")
def big():
    c = Corpus(10_000)
    return c, c.questions(150), Reference(c)


@pytest.mark.slow
def test_ten_thousand_facts_give_the_reference_answers(db, big):
    corpus, questions, reference = big
    store = db.open()
    space = corpus.load(store, ANN)

    def ask(q, v):
        return [(r["facts"][0]["id"], r["score"]) for r in search.search(store, ANN, q, AT, DAY, space=space if v is not None else None, vector=v)]
    found = 0
    for q, v in questions:
        by_words, near = reference.words(q, 60, .5), reference.near(v, 60)
        assert store.words(ANN, rank.question_words(q), AT, 60, .5) == by_words
        assert store.near(ANN, space, v, AT, 60) == near
        expected = reference.join([by_words, near])
        assert len(expected) == 5 and ask(q, v) == expected
        assert ask(q, None) == reference.join([reference.words(q, 60, 0)])
        found += bool(expected)
    assert found == 150
    assert ask("qqqqqqqqqqqq", None) == [] == reference.words("qqqqqqqqqqqq", 60, 0)          # empty where it has to be empty


@pytest.fixture
def small(db, clock):
    return Person(db.open(clock), ANN, FakeModel())


def put(store, texts, vectors=None, space=None):
    return [store.save(ANN, f"r{i}", Draft(text=t, source_ref="s", facts=(Fact(t),), day="2026-12-01", space=space, vectors=() if vectors is None else (vectors[i],)))
            for i, t in enumerate(texts)]


def test_ties_at_the_edge_are_decided_by_the_id(db, clock):
    """61 facts with the same score where 50 are asked for. One of them is nearer by less than the sixth digit."""
    store = db.open(clock)
    space = store.maintenance.open_space("t", "1", 2)["id"]
    v = np.array([1, 0], np.float32)
    almost = np.array([1, .0005], np.float32)
    saved = put(store, [f"deploy {'abcdefghijklmnopqrstuvwxyz'[i % 26]}{i:02d}" for i in range(61)], [almost / np.linalg.norm(almost) if i == 0 else v for i in range(61)], space)
    ids = sorted(s["facts"][0] for s in saved)
    at = store.now()
    assert store.near(ANN, space, v, at, 50) == [(i, 1.0) for i in ids[:50]]
    found = store.words(ANN, {"deploy": 1}, at, 50)
    assert [i for i, _ in found] == ids[:50] and len({s for _, s in found}) == 1


def test_no_vectors_at_all(db, clock):
    store = db.open(clock)
    space = store.maintenance.open_space("t", "1", 4)["id"]
    v = np.ones(4, np.float32) / 2
    assert store.near(ANN, space, v, store.now(), 5) == []
    put(store, ["the fence is green"])
    assert store.near(ANN, space, v, store.now(), 5) == [] and store.near(ANN, 99, v, store.now(), 5) == []


@pytest.mark.slow
@pytest.mark.parametrize("count", [150, 250, 1300])
def test_a_word_that_is_in_every_fact(small, count):
    """It says nothing about which one, but the answer is not 'nothing'."""
    c = [f"deploy step {i}" for i in range(count)]
    space = small.memory.space["id"]
    facts = [s["facts"][0] for s in put(small.store, c, small.memory.local.embed(c), space)] if count < 300 else None
    if facts is None:
        put(small.store, c)
    out = small.store.words(ANN, {"deploy": 1}, small.store.now(), 10)
    assert len(out) == 10 and small.store.words(ANN, {"deploy": 1, "unheardof": 1}, small.store.now(), 10)
    if count > 1000:          # looked up in the newest 1,000 only
        old = {r["id"] for r in small.store.export(ANN)[:300]}
        shown = small.store.facts(ANN, [i for i, _ in small.store.words(ANN, {"deploy": 1}, small.store.now(), 1000)], small.store.now())
        assert len(shown) == 1000 and not old & {f["note_id"] for f in shown.values()}


def test_days(small):
    small.save("the gate was painted on 2026-12-03")
    small.save("the fence was painted on 2026년 12월 4일")
    assert small.texts("what happened on 12월 3일?")[0] == "the gate was painted on 2026-12-03"
    assert small.texts("2026-12-04")[0] == "the fence was painted on 2026년 12월 4일"
    small.save("nothing written about the day", created_at="2026-11-02T10:00:00Z")
    assert small.texts("2026-11-02")[0] == "nothing written about the day"


def test_as_of_does_not_know_what_came_later(small, clock):
    small.save("the fence is green")
    at = small.store.now()
    clock.tick(days=1)
    small.save("the fence is still green and wet")
    assert small.texts("fence", as_of=at) == ["the fence is green"] and len(small.texts("fence")) == 2


def test_a_result_shows_two_facts_of_a_note_and_where_they_come_from(small):
    saved = small.save("- red paint for the fence\n- green paint for the fence\n- blue paint for the fence", source="colours.md", project="garden")
    result, = small.search("paint for the fence")
    assert result["id"] == saved["id"] and len(result["facts"]) == 2 and result["source_ref"] == "colours.md" and result["saved_by"] == "claude-code"
    assert result["support"] == "unchecked" and "if it is not, say so" in result["next"].lower()


def test_struck_through_text_counts_less(small):
    small.save("~~the fence paint is red~~")
    small.save("the fence paint is not decided yet by anybody")
    assert small.texts("fence paint")[0].startswith("the fence")


# ------------------------------------------------------------------ models that are missing, late or broken
def test_without_a_model(db):
    me = Person(db.open(), ANN)
    saved = me.save("the fence is green")
    assert "meaning" not in saved
    out = me.memory.search(ANN, "fence")
    assert out["search"] == "words" and "degraded" not in out and len(out["results"]) == 1


def test_a_broken_model_does_not_stop_saving_or_searching(small):
    small.memory.local.broken = True
    assert small.save("the fence is green")["meaning"] == "pending"
    out = small.memory.search(ANN, "fence")
    assert out["search"] == "words" and out["degraded"] == ["meaning"] and len(out["results"]) == 1
    small.memory.local.broken, small.memory._broken_until = False, {}
    assert small.memory.fill_vectors() == 1
    out = small.memory.search(ANN, "fence")
    assert out["search"] == "words+meaning" and "degraded" not in out


def test_another_model_takes_over_when_its_space_is_full(small):
    for i in range(40):
        small.save(f"fence number {i}")
    old = small.memory.space["id"]
    new = Memory(small.store, FakeModel(dims=32, revision="2"), timezone=dt.UTC)
    assert not small.store.maintenance.activate(new.space["id"]) and small.store.maintenance.active_space()["id"] == old
    assert small.memory.search(ANN, "fence number 7")["search"] == "words+meaning"      # the old one still answers
    small.save("saved in between")
    assert new.fill_vectors() == 41
    assert [s["id"] for s in small.store.maintenance.spaces()] == [new.space["id"]]
    assert new.search(ANN, "fence number 7")["search"] == "words+meaning"
    assert small.memory.search(ANN, "fence number 7")["degraded"] == ["meaning"]        # and the old one knows that it is over


def test_the_facts_of_a_note_are_always_read_together(small, monkeypatch):
    """What is read together changes a vector a little. A note gets the same ones when it is saved, when they are made later, and for
    another model."""
    model, together = small.memory.local, []
    embed = model.embed
    monkeypatch.setattr(model, "embed", lambda texts: together.append(len(texts)) or embed(texts))
    monkeypatch.setattr(service, "ROWS", 2 * service.FILL)           # so that notes lie across what is looked up at once
    assert small.save("a short note", facts=[f"lamp {i} is red" for i in range(3)])["meaning"] == "ready" and together == [3]
    for n, size in enumerate((40, 30, 20, 3 * service.FILL, 25)):
        assert small.save(f"note {n}", facts=[f"{n}: the fence {i} is green" for i in range(size)])["meaning"] == "pending"
    small.memory.fill_vectors()
    parts = [32, 8, 30, 20, 32, 32, 32, 25]
    assert together == [3, *parts]
    together.clear()
    new = FakeModel(dims=32, revision="2")
    others = new.embed
    new.embed = lambda texts: together.append(len(texts)) or others(texts)
    Memory(small.store, new, timezone=dt.UTC).fill_vectors()
    assert together == [3, *parts]


def test_one_save_at_a_time_waits_for_the_model(small, monkeypatch):
    """Eight tools at once: one of them hears what is similar, and nobody stands in a line for the model."""
    model, begun, go, out = small.memory.local, threading.Event(), threading.Event(), []
    embed = model.embed
    small.save("the fence is green and old")
    monkeypatch.setattr(model, "embed", lambda texts: begun.set() or go.wait(20) and embed(texts))
    first = threading.Thread(target=lambda: out.append(small.save("the fence is green and tall and old")))
    first.start()
    assert begun.wait(20) and small.save("the gate is red")["meaning"] == "pending"
    go.set()
    first.join(20)
    assert out[0]["meaning"] == "ready" and [x["text"] for x in out[0]["similar"]] == ["the fence is green and old"] and small.memory.fill_vectors() == 1
    with small.memory._filling:            # nor behind thousands of older ones
        assert small.save("the wall is white")["meaning"] == "pending"


def test_another_model_goes_on_after_a_stop_and_words_answer_meanwhile(small, clock):
    """What an update to another model means for somebody with many memories: it takes long, and servers end in the middle."""
    for i in range(17):
        small.save(f"fence number {i}")
    dims, left = {"dims": 32, "revision": "2"}, []

    def next_server() -> Memory:
        return Memory(small.store, FakeModel(**dims), timezone=dt.UTC)
    new = next_server()
    for _ in range(3):                     # each of them gets one step further
        asked = itertools.chain(itertools.repeat(False, 6), itertools.repeat(True))
        assert new.fill_vectors(stop=lambda asked=asked: next(asked)) == 5
        left.append(len(small.store.maintenance.pending(new.space["id"], 1000)))
        out = new.search(ANN, "fence number 7")
        assert (out["search"], out["degraded"]) == ("words", ["meaning"]) and out["results"][0]["facts"][0]["text"] == "fence number 7"
        new = next_server()
    assert new.meaning() == {"meaning": True, "model": "untried", "unread": 2, "words_only": True}
    assert left == [12, 7, 2] and len(small.store.maintenance.spaces()) == 2
    assert new.save(ANN, text="saved in between", source_ref="chat")["created"]
    assert new.fill_vectors() in (2, 3) and [s["model"] for s in small.store.maintenance.spaces()] == [new.space["model"]]
    out = new.search(ANN, "fence number 7")
    assert out["search"] == "words+meaning" and "degraded" not in out and out["results"][0]["facts"][0]["text"] == "fence number 7"


def test_the_vectors_in_memory_follow_every_change(small, clock):
    """Save, trash, restore, purge, cut again, copy back, and a second program writing to the same database."""
    space, model = small.memory.space["id"], small.memory.local
    v = model.embed(["fence"])[0]
    second = Person(type(small.store)(small.store.path if small.store.name == "sqlite" else small.store.dsn, clock=clock), ANN, FakeModel())

    def check(live):
        clock.tick(seconds=1)          # each program counts on from its own last instant while the clock stands still
        for s in (small.store, second.store):
            got = s.near(ANN, space, v, s.now(), 2000)
            assert sorted(i for i, _ in got) == sorted(live) and got == rank.cut(got, 2000)
    ids = []
    for i in range(30):
        clock.tick(seconds=1)
        ids.append((small if i % 2 else second).save(f"fence number {i}"))
        if i in (0, 1, 7, 29):
            check([s["facts"][0] for s in ids])
    clock.tick(seconds=1)
    small.forget(ids[3]["id"])
    check([s["facts"][0] for s in ids if s is not ids[3]])
    second.store.restore(ANN, ids[3]["id"])
    check([s["facts"][0] for s in ids])
    small.forget(ids[5]["id"])
    purge(small.store, ANN, ids[5]["id"])
    live = [s["facts"][0] for s in ids if s is not ids[5]]
    check(live)
    index_is_right(small.store)
    check(live)
    second.store.close()


def test_the_reference_date_form():
    assert instant("2026-12-23") == AT


def test_a_batch_has_a_limit_also_for_one_text():
    """With a tokenizer that forgets to cut (the real one: test_models.py)."""
    model, shapes = object.__new__(models._Model), []
    model.tokens = SimpleNamespace(encode_batch=lambda texts: [SimpleNamespace(ids=[1] * len(t)) for t in texts])
    model.shrink, model.session = None, SimpleNamespace(run=lambda _, feed, how: shapes.append(feed["input_ids"].shape) or [None])
    model.pad, model.inputs = 0, {"input_ids"}
    seen = [i for some, _ in model._run(["x" * n for n in (5000, 3, 700, 1024, 400, 2)]) for i in some]
    assert sorted(seen) == list(range(6)) and all(a * b <= models.BATCH_TOKENS for a, b in shapes), shapes


def test_a_model_without_its_weights_says_where_they_are(tmp_path):
    """The same file but for the big weights: for each, its place in the file. What is made is read here by the same rules as ONNX's."""
    field, big, small = models._field, bytes(range(256)) * 40, b"12345678"
    node, name = field(1, field(1, b"in") + field(4, b"MatMul")), field(8, b"weight")
    own = field(5, b"\x08\x03" + name + field(4, b"7" * 2000))                       # its numbers are not raw bytes: it stays as it is
    path = tmp_path / "the model.onnx"
    path.write_bytes(b"\x08\x08" + field(7, node + field(5, b"\x10\x01" + name + field(9, big)) + field(5, name + field(9, small)) + own + field(2, b"g")) + field(8, b"opset"))
    out = models.without_weights(path)

    def read(b, start=0, end=None):
        return [(n, b[i:e]) for n, _, i, e in models._fields(b, start, len(b) if end is None else end)]
    (_, version), (_, opset), (_, graph) = read(out)                                 # their order says nothing
    parts = read(graph)
    assert (version, opset, [n for n, _ in parts]) == (b"\x08", b"opset", [1, 5, 5, 5, 2]) and field(*parts[0]) == node and field(*parts[3]) == own
    assert parts[2][1] == name + field(9, small) and len(out) < len(path.read_bytes()) - len(big) + 200
    weight = read(parts[1][1])
    place = dict(tuple(text.decode() for _, text in read(entry)) for n, entry in weight if n == 13)
    assert weight[:2] == [(2, b"\x01"), (8, b"weight")] and weight[-1] == (14, b"\x01") and place.pop("location") == path.name
    assert path.read_bytes()[int(place["offset"]):][:int(place["length"])] == big
    path.write_bytes(path.read_bytes()[:-1000])
    with pytest.raises((ValueError, IndexError)):
        models.without_weights(path)


def test_the_database_is_not_mapped_into_memory(db):
    """Every connection had a map of its own, and the system counted the same pages as memory of the server up to five times."""
    if db.kind != "sqlite":
        pytest.skip("SQLite's own")
    store = db.open()
    with store._read() as reader:
        assert reader.db.execute("PRAGMA mmap_size").fetchall() in ([], [(0,)])
    assert store._writer.execute("PRAGMA mmap_size").fetchall() in ([], [(0,)])
