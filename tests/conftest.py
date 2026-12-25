"""Every test that takes `db` runs twice, on SQLite and on PostgreSQL. PostgreSQL is a throwaway server:

    MEMDEPOT_TEST_POSTGRES=postgresql://postgres@127.0.0.1:PORT/postgres uv run pytest -n 8 --need-postgres

A good part of the time is the way to PostgreSQL and back: a Unix socket (?host=FOLDER), its data in memory and fsync=off help.
Without it those runs are skipped, and `--need-postgres` turns that into an error."""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")     # before numpy: many processes at once, each with a thread for every core, wait for each other

from fresh import new_database
from helpers import Db
from memdepot.client import Client
from memdepot.home import Home

POSTGRES = os.environ.get("MEMDEPOT_TEST_POSTGRES", "")
UNTIL = float(os.environ.get("MEMDEPOT_TEST_UNTIL") or 0)          # seconds since 1970. What has not begun by then is skipped: on a machine that is paid by the minute


def pytest_addoption(parser):
    parser.addoption("--need-postgres", action="store_true", help="fail instead of skipping when there is no PostgreSQL")


def pytest_configure(config):
    if config.getoption("--need-postgres") and not POSTGRES:
        raise pytest.UsageError("MEMDEPOT_TEST_POSTGRES is not set")
    if UNTIL and not hasattr(config, "workerinput"):          # and what hangs is not waited for
        end = threading.Timer(max(0.0, UNTIL + 20 - time.time()), lambda: (print("\nThe time is up, and a test still runs.", flush=True), os._exit(3)))
        end.daemon = True
        end.start()


def pytest_runtest_setup(item):
    if UNTIL and time.time() > UNTIL:
        pytest.skip("no time left")


def pytest_collection_modifyitems(items):
    """The long ones first: then no worker is left alone with one at the end."""
    items.sort(key=lambda i: "slow" not in i.keywords)


@pytest.fixture(autouse=True)
def nobody_elses_database(monkeypatch):
    """Whatever the person who runs the tests has set: a test writes only where it says so itself."""
    for name in ("MEMDEPOT_DATABASE", "MEMDEPOT_HOME"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(params=["sqlite", "postgres"])
def db(request, tmp_path):
    if request.param == "sqlite":
        found = Db("sqlite", str(tmp_path / "memory.db"), tmp_path)
        yield found
        found.close()
        return
    if not POSTGRES:
        pytest.skip("MEMDEPOT_TEST_POSTGRES is not set")
    with new_database(POSTGRES) as where:
        found = Db("postgres", where, tmp_path, admin=POSTGRES)
        try:
            yield found
        finally:
            found.close()


@pytest.fixture
def clock():
    return Clock()


class Clock:
    """A clock the test moves."""

    def __init__(self):
        self.at = dt.datetime(2026, 12, 23, 9, 0, tzinfo=dt.UTC)

    def __call__(self) -> dt.datetime:
        return self.at

    def tick(self, **by) -> None:
        self.at += dt.timedelta(**by)


class Computer:
    """A person's computer with AI tools on it (fake_tool.py), and nothing of whoever runs the tests."""

    def __init__(self, folder: Path, monkeypatch):
        self.folder, self.bin = folder / "a person", folder / "bin"            # a blank in the path, as on many computers
        self.claude, self.codex = self.folder / ".claude", self.folder / ".codex"
        self.share = self.folder / "share"
        for f in (self.bin, self.claude, self.codex):
            f.mkdir(parents=True)
        for name, value in {"HOME": self.folder, "USERPROFILE": self.folder, "CLAUDE_CONFIG_DIR": self.claude, "CODEX_HOME": self.codex, "XDG_DATA_HOME": self.share,
                            "LOCALAPPDATA": self.share, "MEMDEPOT_HOME": self.share / "memdepot", "FAKE_TOOLS": self.bin}.items():
            monkeypatch.setenv(name, str(value))
        monkeypatch.setenv("PATH", os.pathsep.join([str(self.bin), *(["/usr/bin", "/bin"] if sys.platform != "win32" else [os.environ["SYSTEMROOT"] + "\\System32"])]))
        self.home = Home()

    def install(self, *names: str) -> None:
        script = Path(__file__).with_name("fake_tool.py")
        for name in names or ("claude", "codex"):
            if sys.platform == "win32":
                (self.bin / f"{name}.cmd").write_text(f'@"{sys.executable}" "{script}" {name} %*\n')
            else:
                (self.bin / name).write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" {name} "$@"\n')
                (self.bin / name).chmod(0o755)

    def how(self, **how) -> None:
        (self.bin / "how.json").write_text(json.dumps(how))

    def made(self, path: Path, entry: dict) -> None:
        """As if this home had made this entry in this file, some time ago."""
        self.home.keep_made(str(path), entry)

    def calls(self) -> list[list[str]]:
        return [json.loads(x) for x in (self.bin / "calls").read_text().splitlines()] if (self.bin / "calls").exists() else []

    def memdepot(self, *args, answers: str = "", code: int | None = 0) -> str:
        """The command as one types it. What is on the screen, also what it complains about."""
        done = subprocess.run([sys.executable, "-P", "-m", "memdepot", *args], input=answers.encode(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=90)
        out = done.stdout.decode().replace("\r\n", "\n")
        assert code is None or done.returncode == code, out
        assert "Traceback" not in out, out
        return out

    def json(self, *args):
        return json.loads(self.memdepot(*args, "--json"))


@pytest.fixture
def computer(tmp_path, monkeypatch):
    found = Computer(tmp_path, monkeypatch)
    yield found
    client = Client(found.home, "test")
    client.ask("stop")
    client.close()
    with found.home.lock(wait=10) as free:
        assert free, "the server does not end"
