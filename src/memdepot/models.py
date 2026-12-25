"""The local models, on the CPU: one for search by meaning, and one that puts the first results in order again, which is off unless
somebody asks for it. They only run here: files are downloaded by `setup`, after the person agreed. A file that is
missing or is not exactly the pinned one is not used, and search goes on with words."""
from __future__ import annotations

import contextlib
import ctypes
import functools
import hashlib
import json
import mmap
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import files
from .errors import MemdepotError


@dataclass(frozen=True)
class Spec:
    repo: str
    revision: str
    license: str
    files: dict[str, tuple[int, str]]          # name -> bytes, SHA-256
    dims: int = 0
    max_tokens: int = 2048


MEANING = Spec("jaybon1840/BGE-m3-ko-onnx", "31c6c5310792a84cc9a7e5db29f258565c3a53fa", "Apache-2.0", {
    "onnx/model_quantized.onnx": (569_715_197, "9c962234cd0cd3a292a3d52d59f506de60655f0e079d6cf260e733763535194e"),
    "tokenizer.json": (17_083_053, "6e3b8957de04e3a4ed42b1a11381556f9adad8d0d502b9dd071c75f626b28f40")}, dims=768)
RERANK = Spec("hindsight-ai/hs-rerank-1", "6bc7caf42bfcd5873ed76309cd0785cb1f550f51", "MIT", {
    "onnx/model.onnx": (160_582_339, "c866580692c6bf274b11ca622db4329f4cbfd6f08f96af964badc31d748ef243"),
    "tokenizer.json": (34_363_188, "609d8f4c067cd3950f88594c5a802616cea245823836ef5848ee4fc40aab5b6f")}, max_tokens=160)
WRONG = "the files of {} are not what they should be"
CHANGED = "the files of {} were changed while they were read"
SMALL_WEIGHT = 1024        # bytes. ONNX Runtime wants such weights with the model: it reads shapes from them
LARGE = 512                # tokens in a batch, from which its room is given back
BATCH, BATCH_TOKENS = 8, 1024        # texts, and tokens with padding, that a model reads at once. A longer text is read up to there
# One batch at a time, of both models, and always on the same thread. The memory of a batch is then the memory of the server:
# malloc keeps what a thread has used for that thread, so eight connections that ran it themselves held eight times as much.
WORKER = ThreadPoolExecutor(1, thread_name_prefix="memdepot-model")


def runtime():
    """ONNX Runtime, with its reports to its maker switched off. The official builds (seen in 1.32) send some at every start, on
    all three systems, and number the computer in a file of its own, unless this is set before they are loaded (its Privacy.md).
    test_nothing_goes_out.py looks at what really happens."""
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"
    import onnxruntime
    onnxruntime.disable_telemetry_events()             # builds that go by the older switch
    return onnxruntime


@functools.cache
def one_room() -> None:
    """The room all models of this process calculate in. It grows by what is asked for (1), not to the next power of two (0)."""
    ort = runtime()
    ort.create_and_register_allocator(ort.OrtMemoryInfo("Cpu", ort.OrtAllocatorType.ORT_ARENA_ALLOCATOR, 0, ort.OrtMemType.DEFAULT),
                                      ort.OrtArenaCfg({"arena_extend_strategy": 1}))


def one_heap() -> None:
    """For the server, before it has threads. glibc gives every thread a heap of its own and keeps in each what was used once:
    1.9 GB with eight tools at work. With one heap it is what one batch needs. Other systems have no such switch."""
    if sys.platform == "linux":
        with contextlib.suppress(OSError, AttributeError):                # another libc
            libc = ctypes.CDLL(None)
            for what, value in ((-8, 1), (-1, 256 << 20), (-3, 32 << 20)):       # M_ARENA_MAX; keep the room of a batch for the next one
                libc.mallopt(what, value)


def _give_back() -> None:
    """What was freed goes back to the system. Memories that are saved while a model works lie behind its room and would hold it there."""
    if sys.platform == "linux":
        with contextlib.suppress(OSError, AttributeError):
            ctypes.CDLL(None).malloc_trim(0)


def folder(root: str | Path, spec: Spec) -> Path:
    return Path(root) / spec.repo.replace("/", "--")


def there(root: str | Path, spec: Spec) -> bool:
    """Somebody got this model, whether its files are right or not. What is still being downloaded has another name."""
    return any((folder(root, spec) / name).exists() for name in spec.files)


def _stamp(info: os.stat_result) -> str:
    return f"{info.st_size}-{info.st_mtime_ns}-{info.st_ctime_ns}-{info.st_ino}"


def installed(root: str | Path, spec: Spec, again: bool = False) -> bool:
    """Are the files there, and exactly the pinned ones? To read 587 MB at every start would hold up the first search, so what was
    read once is kept beside them with what the system says of the file: size, both times and its number. Whoever changes a file
    changes one of them. (On Windows both times can be set back, by somebody who may write here anyway.) `again`: read them whatever
    is kept, for setup and doctor."""
    home, known = folder(root, spec), {}
    notes = home / "checked.json"
    if notes.exists():
        try:
            known = json.loads(notes.read_text())
        except (ValueError, OSError):
            pass
    known = known if isinstance(known, dict) else {}
    fresh = {}
    for name, (_, wanted) in spec.files.items():
        path = home / name
        if not path.exists():
            return False
        stamp = _stamp(path.stat())
        if again or known.get(name) != [stamp, wanted]:
            with path.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != wanted:
                    return False
        fresh[name] = [stamp, wanted]
    if fresh != known:
        with contextlib.suppress(OSError):                 # then they are read again the next time
            files.write_private(notes, json.dumps(fresh))
    return True


def _varint(b, i: int) -> tuple[int, int]:
    n = shift = 0
    while True:
        n, shift, i = n | (b[i] & 127) << shift, shift + 7, i + 1
        if b[i - 1] < 128:
            return n, i


def _field(number: int, data: bytes) -> bytes:
    out, n = bytearray(), len(data)
    for x in (number << 3 | 2, n):
        while x > 127:
            out.append(x & 127 | 128)
            x >>= 7
        out.append(x)
    return bytes(out) + data


def _fields(b, i: int, end: int):
    """Yields (number, where it begins, where its content begins, where it ends) of a protobuf message."""
    while i < end:
        start = i
        key, i = _varint(b, i)
        if key & 7 == 2:
            n, i = _varint(b, i)
        elif key & 7 == 0:
            n = _varint(b, i)[1] - i
        else:
            n = {1: 8, 5: 4}[key & 7]
        if i + n > end:
            raise ValueError("this is not an ONNX file")
        yield key >> 3, start, i, i + n
        i += n


def _outside(b, start: int, end: int, name: str) -> bytes:
    """A weight (TensorProto) with the place of its bytes in the file `name` instead of the bytes. As it is, if it has none of its own."""
    rest, place = bytearray(), None
    for number, begin, content, stop in _fields(b, start, end):
        if number == 9:                                    # raw_data
            place = {"location": name, "offset": str(content), "length": str(stop - content)}
        else:
            rest += b[begin:stop]
    if place is None:
        return b[start:end]
    for item in place.items():                             # external_data; then data_location = EXTERNAL
        rest += _field(13, b"".join(_field(n, x.encode()) for n, x in enumerate(item, 1)))
    return bytes(rest) + bytes((14 << 3, 1))


def without_weights(path: Path) -> bytes:
    """The model in this file without its big weights: in the place of each is where it lies in the file, as ONNX allows for weights in
    a file of their own ("external data"). ONNX Runtime then maps them. Reading the whole file instead takes twice its size for a
    moment, and keeps the table of all words, of which a text needs a few hundred rows. What comes out is the same, bit by bit."""
    model, graph = bytearray(), bytearray()
    with path.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as b:
        for number, begin, content, stop in _fields(b, 0, len(b)):                 # ModelProto
            if number != 7:                                # the graph
                model += b[begin:stop]
                continue
            for part, start, inside, end in _fields(b, content, stop):             # GraphProto
                graph += _field(5, _outside(b, inside, end, path.name)) if part == 5 and end - inside > SMALL_WEIGHT else b[start:end]
    return bytes(model) + _field(7, bytes(graph))


class _Model:
    def __init__(self, root: str | Path, spec: Spec, threads: int):
        from tokenizers import Tokenizer

        ort = runtime()
        home = folder(root, spec)
        name = next(name for name in spec.files if name.endswith(".onnx"))
        # The file itself: ONNX Runtime does not follow a link out of the folder it is given.
        self.spec, graph, self.wanted = spec, (home / name).resolve(), spec.files[name][1]
        if not graph.exists():
            raise MemdepotError("unavailable", WRONG.format(spec.repo), "model_files_wrong", model=spec.repo)
        named = _stamp(graph.stat())                       # Windows says other things of a name than of an open file
        self.file, self.looking = open(graph, "rb"), threading.Lock()          # this file, whatever has its name later
        self.stamp = _stamp(os.fstat(self.file.fileno()))
        if not installed(root, spec):                      # a server looks when it starts, and reads them when somebody asks
            raise MemdepotError("unavailable", WRONG.format(spec.repo), "model_files_wrong", model=spec.repo)
        self.tokens = Tokenizer.from_file(str(home / "tokenizer.json"))
        self.tokens.enable_truncation(min(spec.max_tokens, BATCH_TOKENS), strategy="longest_first" if spec.dims else "only_second")
        self.tokens.no_padding()
        self.pad = next((i for p in ("<pad>", "[PAD]", "<|endoftext|>") if (i := self.tokens.token_to_id(p)) is not None), 0)
        options = ort.SessionOptions()
        options.intra_op_num_threads, options.inter_op_num_threads = threads, 1
        one_room()
        options.add_session_config_entry("session.use_env_allocators", "1")
        options.add_session_config_entry("session.use_device_allocator_for_initializers", "1")          # weights stay; they are not for that room
        self.shrink = ort.RunOptions()
        self.shrink.add_run_config_entry("memory.enable_memory_arena_shrinkage", "cpu:0")
        options.add_session_config_entry("session.model_external_initializers_file_folder_path", str(graph.parent))
        self.session = WORKER.submit(ort.InferenceSession, without_weights(graph), options, providers=["CPUExecutionProvider"]).result()
        _give_back()
        if (_stamp(graph.stat()), _stamp(os.fstat(self.file.fileno()))) != (named, self.stamp) or not installed(root, spec):
            raise MemdepotError("unavailable", CHANGED.format(spec.repo), "model_changed", model=spec.repo)
        self.inputs = {i.name for i in self.session.get_inputs()}

    @contextlib.contextmanager
    def _unchanged(self):
        """The weights are not read but mapped, so whoever writes into the file changes what the model says. What the system says of the
        file costs nothing. Before: a file that got shorter would end the server; when it is another one than before, it is read again.
        After: nothing is kept that was made while the file changed, even if it is right again by now."""
        with self.looking:
            if (stamp := _stamp(os.fstat(self.file.fileno()))) != self.stamp:
                self.file.seek(0)
                if hashlib.file_digest(self.file, "sha256").hexdigest() != self.wanted:
                    raise MemdepotError("unavailable", WRONG.format(self.spec.repo), "model_files_wrong", model=self.spec.repo)
                self.stamp = stamp
        yield
        if _stamp(os.fstat(self.file.fileno())) != stamp:
            raise MemdepotError("unavailable", CHANGED.format(self.spec.repo), "model_changed", model=self.spec.repo)

    def _run(self, texts: list):
        """Yields (places in the list, what the model says). Memory grows with the texts of a batch times the longest
        of them, so a batch is limited by its tokens; longest first keeps the padding small."""
        ids = [e.ids[:BATCH_TOKENS] for e in self.tokens.encode_batch(texts)]
        order = sorted(range(len(ids)), key=lambda i: -len(ids[i]))
        while order:
            count = min(BATCH, max(1, BATCH_TOKENS // max(1, len(ids[order[0]]))))
            some, order = order[:count], order[count:]
            block, mask = (np.full((len(some), len(ids[some[0]])), fill, np.int64) for fill in (self.pad, 0))
            for row, i in enumerate(some):
                block[row, :len(ids[i])], mask[row, :len(ids[i])] = ids[i], 1
            feed = {"input_ids": block, "attention_mask": mask, "token_type_ids": np.zeros_like(block)}
            out = WORKER.submit(self.session.run, None, {k: v for k, v in feed.items() if k in self.inputs}, self.shrink if block.size >= LARGE else None).result()[0]
            if block.size >= LARGE:
                _give_back()
            yield some, out


class Meaning(_Model):
    """Unit vectors."""

    def __init__(self, root: str | Path, threads: int = 3, spec: Spec | None = None):
        super().__init__(root, spec or MEANING, threads)

    def embed(self, texts: list[str]) -> list[np.ndarray]:
        out: list[np.ndarray | None] = [None] * len(texts)
        with self._unchanged():
            for some, hidden in self._run(texts):
                v = hidden[:, 0, :self.spec.dims].astype(np.float32)           # what it says of the first token stands for the text
                v /= np.linalg.norm(v, axis=1, keepdims=True)
                for i, x in zip(some, v, strict=True):
                    out[i] = x
        return out


class Rerank(_Model):
    """How well each text answers the question; only the order means something."""

    def __init__(self, root: str | Path, threads: int = 3, spec: Spec | None = None):
        super().__init__(root, spec or RERANK, threads)

    def score(self, question: str, texts: list[str]) -> list[float]:
        out = [0.0] * len(texts)
        while True:                       # only the text is cut to fit; a question that fills the room alone gets shorter
            try:
                self.tokens.encode(question, "a a a a")
                break
            except Exception:             # the tokenizer has no error type of its own
                if len(question) < 2:
                    raise
                question = question[:len(question) // 2]
        with self._unchanged():
            for some, logits in self._run([(question, t) for t in texts]):
                for i, s in zip(some, logits.reshape(len(some), -1)[:, 0].tolist(), strict=True):
                    out[i] = s
        return out
