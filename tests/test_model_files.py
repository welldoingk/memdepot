"""What happens when the file of the local model is not what it was, with a model so small that every system has it: made here, read by
the real runtime. The weights are mapped (models.without_weights), so whoever writes into the file changes what the model says."""
from __future__ import annotations

import datetime as dt
import hashlib
import os
import sys
import threading
import weakref
from pathlib import Path

import numpy as np
import pytest
from tokenizers import Tokenizer
from tokenizers.models import WordLevel
from tokenizers.pre_tokenizers import Whitespace

from helpers import FakeModel, owner, refused
from memdepot import check, models, server
from memdepot.client import Client
from memdepot.home import Home
from memdepot.models import Spec, _field
from memdepot.service import LocalModels, Memory
from memdepot.store import open_store
from memdepot.store.base import SCHEMA

WORDS, DIMS = 4000, 8
NAMES = ["blue", "red", "green"]
TABLE = np.random.default_rng(1).normal(size=(WORDS, DIMS)).astype(np.float32)          # 128 KB: more than a page, on every system


def _number(field: int, value: int) -> bytes:
    assert value < 128
    return bytes((field << 3, value))


def _onnx() -> tuple[bytes, int]:
    """One step: a word is its row in the table. And where the table begins in the file."""
    def value(name: bytes, kind: int, *dims: bytes) -> bytes:
        shape = _field(2, b"".join(_field(1, _field(2, d)) for d in dims))
        return _field(1, name) + _field(2, _field(1, _number(1, kind) + shape))
    node = _field(1, b"table") + _field(1, b"input_ids") + _field(2, b"hidden") + _field(4, b"Gather")
    shape = b"\x08" + bytes((WORDS & 127 | 128, WORDS >> 7)) + _number(1, DIMS)
    weight = shape + _number(2, 1) + _field(8, b"table") + _field(9, TABLE.tobytes())
    graph = _field(1, node) + _field(2, b"tiny") + _field(5, weight) + _field(11, value(b"input_ids", 7, b"b", b"n")) + _field(12, value(b"hidden", 1, b"b", b"n", b"d"))
    model = _number(1, 8) + _field(7, graph) + _field(8, _number(2, 17))
    return model, model.index(TABLE.tobytes())


class Tiny:
    def __init__(self, root: Path):
        self.root, (model, self.begin) = root, _onnx()
        words = Tokenizer(WordLevel({w: i for i, w in enumerate(["[UNK]", "<pad>", *NAMES, *(f"w{n}" for n in range(WORDS - 5))])}, unk_token="[UNK]"))
        words.pre_tokenizer = Whitespace()
        self.body = {"onnx/model.onnx": model, "tokenizer.json": words.to_str().encode()}
        self.spec = Spec("tiny/words", "1", "MIT", {n: (len(b), hashlib.sha256(b).hexdigest()) for n, b in self.body.items()}, dims=DIMS)
        self.file = models.folder(root, self.spec) / "onnx/model.onnx"
        self.put()

    def put(self) -> None:
        """As `setup` does it: a new file in the place of the old one."""
        for name, body in self.body.items():
            path = models.folder(self.root, self.spec) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            new = path.with_name("new")
            new.write_bytes(body)
            os.replace(new, path)

    def write(self, table: bytes) -> None:
        """Into the file, where it lies."""
        with self.file.open("r+b") as f:
            f.seek(self.begin)
            f.write(table)


WRONG = np.ones_like(TABLE).tobytes()


def is_right(v, word: str = "") -> bool:
    """The first word stands for the text. What is saved begins with its day, which is no word here: row 0."""
    row = TABLE[2 + NAMES.index(word) if word else 0]
    return np.allclose(v, row / np.linalg.norm(row), atol=1e-6)


@pytest.fixture
def tiny(tmp_path, monkeypatch):
    made = Tiny(tmp_path / "home/models")
    monkeypatch.setattr(models, "MEANING", made.spec)
    return made


def test_the_tiny_model_works(tiny):
    a, b = models.Meaning(tiny.root).embed(["blue lamp", "red lamp"])
    assert is_right(a, "blue") and is_right(b, "red")


def vectors(memory: Memory) -> dict[str, np.ndarray]:
    with memory.store._read() as tx:
        rows = tx.run("SELECT f.text, v.vector FROM fact_vector v JOIN fact_index i ON i.n = v.n JOIN fact f ON f.id = i.id", ())
    return {text: np.frombuffer(bytes(v), np.float32) for text, v in rows}


@pytest.fixture
def memory(tiny, tmp_path):
    store = open_store(str(tmp_path / "home/memory.db"))
    yield Memory(store, LocalModels(tiny.root), timezone=dt.UTC)
    store.close()


def save(memory: Memory, text: str) -> str:
    return memory.save(owner(memory.store), text=text, source_ref="chat")["meaning"]


def test_what_was_made_from_a_changed_file_is_not_kept(tiny, memory):
    """The weights are written over while the server runs: before, it saved vectors that were wrong for good."""
    save(memory, "blue lamp")
    assert memory.fill_vectors() == 1 and save(memory, "red lamp") == "ready"
    first = weakref.ref(memory.local._made[models.Meaning])
    tiny.write(WRONG)
    assert save(memory, "green lamp") == "pending" and set(vectors(memory)) == {"blue lamp", "red lamp"}
    assert first() is None                 # or there would be two of them in memory soon
    found = memory.search(owner(memory.store), "green lamp")
    assert (found["search"], found["degraded"], found["results"][0]["facts"][0]["text"]) == ("words", ["meaning"], "green lamp")
    state = memory.meaning()
    assert (state["model"], state["meaning"], state["unread"]) == ("fails", False, 1) and "not what they should be" in state["why"]
    memory._broken_until.clear()                       # a minute later
    assert memory.fill_vectors() == 0 and memory.meaning()["model"] == "fails"
    if sys.platform != "win32":                        # there nobody can put a new file in the place of one that is in use
        tiny.put()
    else:
        tiny.write(TABLE.tobytes())
    memory._broken_until.clear()
    assert memory.fill_vectors() == 1 and memory.meaning()["model"] == "works"
    assert len(kept := vectors(memory)) == 3 and all(map(is_right, kept.values()))


def test_a_file_that_was_wrong_only_for_a_moment(tiny):
    """It is right before and right after, and what was made in between is wrong all the same."""
    model = models.Meaning(tiny.root)
    session = model.session

    class Meanwhile:
        def run(self, *args):
            tiny.write(WRONG)
            out = session.run(*args)
            tiny.write(TABLE.tobytes())
            return out
    model.session = Meanwhile()
    assert "while they were read" in refused("unavailable", model.embed, ["blue"]).message
    model.session = session
    assert is_right(model.embed(["blue"])[0], "blue")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no time of the last change of any kind that cannot be set back")
def test_a_change_that_hides_its_time(tiny):
    model = models.Meaning(tiny.root)
    before = tiny.file.stat()
    tiny.write(WRONG)
    os.utime(tiny.file, ns=(before.st_atime_ns, before.st_mtime_ns))
    refused("unavailable", model.embed, ["blue"])


def test_a_file_that_was_only_touched_goes_on(tiny, monkeypatch):
    model = models.Meaning(tiny.root)
    os.utime(tiny.file, ns=(1, 1))
    assert is_right(model.embed(["blue"])[0], "blue")
    monkeypatch.setattr(models.hashlib, "file_digest", None)               # read again once, not each time
    assert is_right(model.embed(["red"])[0], "red")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not let anybody cut a file that is mapped")
def test_a_file_that_was_cut_does_not_end_the_server(tiny, memory):
    """To read what is mapped and is not there any more ends a program at once."""
    save(memory, "blue lamp")
    assert memory.fill_vectors() == 1
    os.truncate(tiny.file, 0)
    assert save(memory, "red lamp") == "pending" and memory.meaning()["model"] == "fails"


@pytest.mark.parametrize("which", ["the files", "their folder", "the folder of all"])
def test_a_model_behind_a_link(tiny, tmp_path, which):
    """As other programs keep theirs: the names are links to files somewhere else, with other names."""
    away, home = tmp_path / "somewhere else", models.folder(tiny.root, tiny.spec)
    try:
        if which == "the files":
            away.mkdir()
            for n, name in enumerate(tiny.body):
                os.replace(home / name, away / f"blob{n}")
                (home / name).symlink_to(away / f"blob{n}")
        else:
            place = home if which == "their folder" else tiny.root
            os.replace(place, away)
            place.symlink_to(away, target_is_directory=True)
    except OSError:
        pytest.skip("Windows, without the right to make links")
    assert is_right(models.Meaning(tiny.root).embed(["blue"])[0], "blue")


def test_another_file_in_the_place_of_the_checked_one(tiny, monkeypatch):
    """Between the look at the files and their reading."""
    really = models.without_weights

    def swapped(path):
        tiny.write(WRONG)
        return really(path)
    monkeypatch.setattr(models, "without_weights", swapped)
    refused("unavailable", models.Meaning, tiny.root)


# ------------------------------------------------------------------ what a person hears of it
@pytest.fixture
def running(tiny, tmp_path):
    """The server of this home, in this process: it knows the tiny model. start() again gives the next one."""
    home, threads = Home(tmp_path / "home"), []

    def start() -> Home:
        stop()
        threads.append(threading.Thread(target=server.main, args=(str(home.folder),), daemon=True))
        threads[-1].start()
        return home

    def stop() -> None:
        if threads and threads[-1].is_alive():
            client = Client(home, "test")
            client.ask("stop")
            client.close()
            threads[-1].join(30)
            assert not threads[-1].is_alive()
    yield start
    stop()


def step(home) -> tuple:
    said = check._the_model(home)
    return said.ok, said.detail


def test_doctor_makes_a_vector(tiny, running, monkeypatch):
    home = running()
    client = Client(home, "test")
    assert client.ask("status")["model"] == "untried"
    assert step(home) == (True, "tiny/words") and client.ask("status")["model"] == "works"
    client.close()


def test_doctor_and_a_model_that_cannot_be_read(tiny, running, monkeypatch):
    """The files are right, and all the same nothing comes out: status and doctor said that search by meaning works."""
    monkeypatch.setattr(models, "without_weights", lambda path: b"nothing")
    home = running()
    ok, detail = step(home)
    assert ok is False and "does not work" in detail and "cannot be read" in detail
    client = Client(home, "test")
    state = client.ask("status")
    assert (state["model"], state["meaning"]) == ("fails", False) and "cannot be read" in state["why"]
    client.close()


def test_the_next_server_says_why_too(tiny, running, caplog):
    """The file was cut, and the server that starts now has no model. That is not the same as if nobody had got one."""
    with tiny.file.open("r+b") as f:
        f.truncate(100)
    home = running()
    client = Client(home, "test")
    client.save("blue lamp", "chat")
    found = client.search("blue lamp")
    assert (found["search"], found["degraded"], len(found["results"])) == ("words", ["meaning"], 1)
    state = client.ask("status")
    assert (state["model"], state["meaning"]) == ("fails", False) and "not what they should be" in state["why"]
    assert step(home)[0] is False and "no search by meaning" in caplog.text
    client.close()


def test_without_a_model_nothing_is_wrong(tiny, running):
    tiny.file.unlink()
    (models.folder(tiny.root, tiny.spec) / "tokenizer.json").unlink()
    home = running()
    client = Client(home, "test")
    client.save("blue lamp", "chat")
    assert "degraded" not in client.search("blue lamp") and client.ask("status")["model"] == "none" and step(home)[0] is None
    client.close()


def test_doctor_names_only_the_models_that_are_used(tiny, running, monkeypatch):
    """The second one is there, and nobody has asked for it."""
    monkeypatch.setattr(models, "RERANK", Spec("tiny/order", "1", "MIT", tiny.spec.files))
    os.makedirs(models.folder(tiny.root, models.RERANK) / "onnx")
    for name, body in tiny.body.items():
        (models.folder(tiny.root, models.RERANK) / name).write_bytes(body)
    assert models.installed(tiny.root, models.RERANK)
    assert step(running()) == (True, "tiny/words")


def test_a_model_that_says_no_vector(tmp_path):
    class Odd(FakeModel):
        def embed(self, texts):
            return [np.zeros(self.spec.dims, np.float32) for _ in texts]
    store = open_store(str(tmp_path / "memory.db"))
    assert Memory(store, Odd()).try_model()["model"] == "fails" and Memory(store, FakeModel()).try_model()["model"] == "works"
    store.close()


def test_the_pinned_model_belongs_to_the_number_of_the_database():
    """Two programs with different models at one database would delete each other's vectors, again and again. Whoever changes the model
    gives the database another number, and the older program does not open it any more."""
    model = models.MEANING
    assert (SCHEMA, model.repo, model.revision[:12], model.dims) == (5, "jaybon1840/BGE-m3-ko-onnx", "31c6c5310792", 768)
