"""The local models, when their files are there: MEMDEPOT_TEST_MODELS=FOLDER. Nothing is downloaded."""
from __future__ import annotations

import gc
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from memdepot import models

ROOT = os.environ.get("MEMDEPOT_TEST_MODELS")
pytestmark = pytest.mark.skipif(not ROOT, reason="MEMDEPOT_TEST_MODELS is not set")
TEXTS = ["The backup starts at 04:15.", "백업은 매일 새벽 4시 15분에 시작한다.", "Tomatoes need a lot of sun.", "x", "The hall is painted blue. " * 60, "복도는 파란색이다. " * 200]


def test_a_text_means_nearly_the_same_alone_and_among_others():
    """Not exactly: a model of 8-bit numbers takes one scale for all texts it reads at once."""
    model = models.Meaning(ROOT)
    together, alone = model.embed(TEXTS), [model.embed([t])[0] for t in TEXTS]
    assert all(np.isclose(np.linalg.norm(v), 1, atol=1e-5) and v.shape == (models.MEANING.dims,) for v in together)
    assert min(float(a @ b) for a, b in zip(together, alone, strict=True)) > 0.97
    assert together[0] @ together[1] > together[0] @ together[2] + 0.2          # the same in another language


def test_the_answer_comes_first_and_a_long_question_is_no_error():
    model = models.Rerank(ROOT)
    scores = model.score("When does the backup start?", TEXTS)
    assert int(np.argmax(scores)) in (0, 1) and len(scores) == len(TEXTS)
    assert len(model.score("When does the backup start? " * 200, TEXTS)) == len(TEXTS)


def test_a_changed_file_is_not_used(tmp_path):
    assert models.installed(ROOT, models.MEANING)
    home = models.folder(tmp_path, models.MEANING)
    (home / "onnx").mkdir(parents=True)
    assert not models.installed(tmp_path, models.MEANING)
    for name in models.MEANING.files:
        (home / name).write_bytes(b"something else")
    assert not models.installed(tmp_path, models.MEANING)


@pytest.mark.parametrize("spec", [models.MEANING, models.RERANK])
def test_no_text_alone_is_more_than_a_batch(spec):
    model = (models.Meaning if spec.dims else models.Rerank)(ROOT)
    shapes, session = [], model.session

    class Watch:
        def run(self, names, feed, how):
            shapes.append(feed["input_ids"].shape)
            return session.run(names, feed, how)
    model.session = Watch()
    long = "The hall is painted blue. " * 2000
    model.embed([long, "short", long]) if spec.dims else model.score("Which hall?", [long, "short", long])
    assert max(n for _, n in shapes) == min(spec.max_tokens, models.BATCH_TOKENS) and all(a * b <= models.BATCH_TOKENS for a, b in shapes)


@pytest.mark.skipif(sys.platform != "linux", reason="/proc")
def test_the_weights_are_not_read_into_memory():
    """The whole file read at once took 964 MB at its highest, mapped 668. The server stays under its limit only this way."""
    code = f"""if True:
        from memdepot import models
        models.one_heap()
        models.Meaning({ROOT!r}).embed(["The backup starts at 04:15."])
        print(next(x.split()[1] for x in open("/proc/self/status") if x.startswith("VmHWM")))"""
    most = int(subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=100, check=True).stdout) // 1024
    assert most < 800, f"{most} MB"


def test_the_file_of_the_model_is_mapped(monkeypatch):
    """On all three systems. What stays mapped is the table of all words, 256 MB, of which a text needs a few hundred rows."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from memory_of import mapped
    gc.collect()                           # the models of other tests
    model = models.Meaning(ROOT)
    model.embed(["The backup starts at 04:15."])
    found = mapped(os.getpid(), "model_quantized.onnx")
    assert 200 < (found["mapped_mb"] or 0) < 400, found
