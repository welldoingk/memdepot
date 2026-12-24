"""Getting the models, from a server on this computer: whatever the line does, only the pinned files are ever used."""
from __future__ import annotations

import hashlib
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from helpers import refused
from memdepot import download, files, models, server
from memdepot.client import Client
from memdepot.home import Home
from memdepot.models import Spec

BODY = {"onnx/model.onnx": bytes(range(256)) * 9000, "tokenizer.json": b'{"a": 1}' * 100}


class Hub:
    """What the site does, and what goes wrong with it."""

    def __init__(self):
        self.asked, self.cut, self.wrong, self.code, self.no_ranges, self.to = [], 0, False, 0, False, ""
        hub = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                hub.asked.append((self.path, dict(self.headers)))
                name = self.path.partition("/resolve/")[2].partition("/")[2]
                body = BODY.get(name)
                if hub.code or body is None:
                    return self.send_error(hub.code or 404)
                if hub.to:
                    self.send_response(302)
                    self.send_header("Location", hub.to + self.path)
                    return self.end_headers()
                begin = 0 if hub.no_ranges else int(self.headers.get("Range", "bytes=0-")[6:-1])
                if begin >= len(body):
                    return self.send_error(416)
                body = (b"x" * len(body) if hub.wrong else body)[begin:]
                self.send_response(206 if begin else 200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if hub.cut:
                    hub.cut -= 1
                    self.wfile.write(body[:len(body) // 3])
                    self.close_connection = True
                    return None
                return self.wfile.write(body)

            def log_message(self, *a):
                pass
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.host = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()


@pytest.fixture
def hub(monkeypatch):
    hub = Hub()
    monkeypatch.setattr(download, "HOST", hub.host)
    monkeypatch.setattr(download.time, "sleep", lambda s: None)
    pinned = {n: (len(b), hashlib.sha256(b).hexdigest()) for n, b in BODY.items()}
    monkeypatch.setattr(models, "MEANING", Spec("one/meaning", "r1", "MIT", pinned, dims=4))
    monkeypatch.setattr(models, "RERANK", Spec("two/order", "r2", "MIT", pinned))
    yield hub
    hub.server.shutdown()
    hub.server.server_close()


@pytest.fixture
def home(tmp_path):
    return Home(tmp_path / "home")


ALL = 2 * sum(map(len, BODY.values()))


def both(home) -> download.Plan:
    return download.plan_models(home, rerank=True)


def test_what_is_shown_is_what_comes(hub, home):
    plan = both(home)
    assert hub.asked == [] and plan.bytes == ALL and len(plan.files) == 4 and [x[1] for x in plan.licenses] == ["MIT", "MIT"]
    seen = []
    assert download.get_models(home, plan, lambda done, all_: seen.append((done, all_))) == ["one/meaning", "two/order"]
    assert seen[-1] == (ALL, ALL) and seen == sorted(seen)
    assert sorted(p for p, _ in hub.asked) == sorted(f"/{r}/{n}" for r in ("one/meaning/resolve/r1", "two/order/resolve/r2") for n in BODY)
    for _, headers in hub.asked:                                       # nothing about the person
        assert {k.lower() for k in headers} <= {"host", "user-agent", "accept-encoding", "connection"} and headers["User-Agent"] == "memdepot"
    again = both(home)
    assert again.files == () and again.bytes == 0 and download.get_models(home, again) == ["one/meaning", "two/order"] and len(hub.asked) == 4


def test_only_the_first_model_unless_somebody_asks(hub, home, monkeypatch):
    """What nobody asked for is not fetched. A second model that an older memdepot has left here is not used either."""
    used = []
    monkeypatch.setattr(server, "Memory", lambda store, local, **_: used.append(local and local.can_rank) or store.close())
    plan = download.plan_models(home)
    assert plan.bytes == ALL // 2 and plan.licenses == (("one/meaning", "MIT"),) and download.get_models(home, plan) == ["one/meaning"]
    for wanted, there in ((True, ["one/meaning", "two/order"]), (False, ["one/meaning", "two/order"]), (True, ["one/meaning", "two/order"])):
        plan = download.plan_models(home, rerank=wanted)
        assert download.get_models(home, plan) == there
        server.main(str(home.folder))
    assert used == [True, False, True] and len(hub.asked) == 4


def test_the_line_breaks_and_goes_on(hub, home):
    hub.cut = 3
    download.get_models(home, both(home))
    assert sum("Range" in h for _, h in hub.asked) == 3 and not list(home.models.rglob("*.part"))


def test_the_line_breaks_for_good_and_the_next_try_goes_on(hub, home):
    big = len(BODY["onnx/model.onnx"])
    hub.cut = 10 ** 6
    e = refused("download_failed", download.get_models, home, both(home))
    assert "what has come is kept" in e.message and both(home).bytes < ALL
    left = ALL - both(home).bytes
    assert 0 < left <= big and not models.installed(home.models, models.MEANING)
    hub.cut, hub.asked = 0, []
    plan = both(home)
    download.get_models(home, plan)
    assert hub.asked[0][1]["Range"] == f"bytes={left}-"


def test_a_server_that_cannot_go_on_in_the_middle(hub, home):
    hub.cut = 1
    hub.no_ranges = True
    assert len(download.get_models(home, both(home))) == 2


def test_a_file_that_is_not_the_pinned_one(hub, home):
    hub.wrong = True
    e = refused("download_failed", download.get_models, home, both(home))
    assert "thrown away" in e.message and [p for p in home.models.rglob("*") if p.is_file()] == []
    hub.wrong = False
    assert len(download.get_models(home, both(home))) == 2


@pytest.mark.skipif(not files.POSIX, reason="links are for administrators there")
@pytest.mark.parametrize("kind", ["link", "second name", "pipe"])
def test_I9_what_comes_is_never_written_to_where_a_link_leads(hub, home, tmp_path, kind):
    other = tmp_path / "letter.txt"
    other.write_text("Dear reader")
    plan = both(home)
    part = download._part(plan.files[0])
    part.parent.mkdir(parents=True)
    {"link": lambda: part.symlink_to(other), "second name": lambda: part.hardlink_to(other), "pipe": lambda: os.mkfifo(part)}[kind]()
    assert both(home).bytes == ALL and len(download.get_models(home, plan)) == 2
    assert other.read_text() == "Dear reader" and not Path(plan.files[0].path).is_symlink() and not part.exists()


@pytest.mark.skipif(not files.POSIX, reason="links are for administrators there")
def test_I9_nor_to_one_that_is_put_there_in_the_last_moment(hub, home, tmp_path, monkeypatch):
    other, real = tmp_path / "letter.txt", download._open
    other.write_text("Dear reader")
    plan = both(home)

    def late(ask):
        part = download._part(plan.files[0])
        if not part.is_symlink():
            part.symlink_to(other)
        return real(ask)
    monkeypatch.setattr(download, "_open", late)
    refused("download_failed", download.get_models, home, plan)
    assert other.read_text() == "Dear reader"


def test_I9_a_file_that_was_changed_is_read_again(hub, home):
    """Of the same length, and with its old time."""
    download.get_models(home, both(home))
    path = models.folder(home.models, models.MEANING) / "tokenizer.json"
    before, body = path.stat(), path.read_bytes()
    path.write_bytes(b"x" * len(body))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_mtime_ns == before.st_mtime_ns and path.stat().st_size == before.st_size
    if files.POSIX:                        # Windows has no time of the last change of any kind that cannot be set back
        assert not models.installed(home.models, models.MEANING)
        refused("unavailable", models.Meaning, home.models)
    assert not models.installed(home.models, models.MEANING, again=True)
    assert [(f.model, f.name) for f in both(home).files] == [("one/meaning", "tokenizer.json")]


def test_I9_a_start_does_not_read_them_all(hub, home, monkeypatch):
    download.get_models(home, both(home))
    monkeypatch.setattr(models.hashlib, "file_digest", None)
    assert models.installed(home.models, models.MEANING) and models.installed(home.models, models.RERANK)


@pytest.mark.parametrize("said", ["[1]", "{", '{"tokenizer.json": 1}'])
def test_I9_notes_that_say_nothing(hub, home, said):
    download.get_models(home, both(home))
    (models.folder(home.models, models.MEANING) / "checked.json").write_text(said)
    assert models.installed(home.models, models.MEANING)


@pytest.mark.parametrize("code,asked", [(404, 1), (403, 1), (500, download.TRIES), (429, download.TRIES)])
def test_the_site_says_no(hub, home, code, asked):
    hub.code = code
    refused("download_failed", download.get_models, home, both(home))
    assert len(hub.asked) == asked


def test_no_line_at_all(hub, home, monkeypatch):
    monkeypatch.setattr(download, "HOST", "http://127.0.0.1:9")
    refused("download_failed", download.get_models, home, both(home))


def test_sent_on_to_a_line_that_is_not_private(hub, home):
    hub.to = "http://localhost:1"
    refused("download_failed", download.get_models, home, both(home))
    assert len(hub.asked) == 1


def test_a_broken_file_is_fetched_again_and_a_good_one_is_not(hub, home):
    download.get_models(home, both(home))
    (models.folder(home.models, models.RERANK) / "tokenizer.json").write_text("{}")
    plan = both(home)
    assert [(f.model, f.name) for f in plan.files] == [("two/order", "tokenizer.json")]
    download.get_models(home, plan)
    assert both(home).files == ()


def test_the_disk_is_full(hub, home, monkeypatch):
    monkeypatch.setattr(download.shutil, "disk_usage", lambda p: type("U", (), {"free": 1000})())
    assert "less room" in refused("download_failed", download.get_models, home, both(home)).message and hub.asked == []


def test_another_plan_than_what_is_missing_now(hub, home):
    plan = both(home)
    download.get_models(home, download.plan_models(home))
    refused("changed", download.get_models, home, plan)


def test_no_server_has_a_file_open_that_is_replaced(hub, home, monkeypatch):
    """Windows would refuse it: the server keeps the file of the model in its memory."""
    download.get_models(home, download.plan_models(home))
    client, running = Client(home, "test"), []
    client.ask("status")
    (models.folder(home.models, models.MEANING) / "tokenizer.json").write_text("{}")
    replace = files.replace

    def look(part, path):
        if str(path).startswith(str(home.models)):
            with home.lock(wait=10) as free:
                running.append(not free)
        replace(part, path)
    monkeypatch.setattr(files, "replace", look)
    download.get_models(home, download.plan_models(home))
    client.close()
    assert running and not any(running) and models.installed(home.models, models.MEANING)


def test_a_server_that_runs_starts_again_with_the_models(hub, home):
    client = Client(home, "test")
    pid = client.ask("status")["pid"]
    download.get_models(home, both(home))
    assert client.ask("status")["pid"] != pid
    client.ask("stop")
    client.close()
    with home.lock(wait=10) as free:
        assert free
