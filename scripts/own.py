"""Where the scripts write: databases they make themselves, never one that is there already. What MEMDEPOT_DATABASE and
MEMDEPOT_HOME say belongs to the person who runs them, so it is forgotten first, also for every program started from here."""
from __future__ import annotations

import contextlib
import os
import shutil
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

from memdepot.home import Home

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))      # corpus, fresh, helpers
from fresh import new_database  # noqa: E402


def forget_the_users() -> None:
    for name in ("MEMDEPOT_DATABASE", "MEMDEPOT_HOME"):
        os.environ.pop(name, None)


def lend_models(home: Home, models: str) -> None:
    """The files of the models, for a home that is only made for a measurement."""
    try:
        home.models.symlink_to(Path(models).resolve(), target_is_directory=True)
    except OSError:                                    # Windows lets only some people make links
        shutil.copytree(models, home.models)


@contextlib.contextmanager
def new_home(folder: str | None = None, postgres: str | None = None) -> Iterator[Home]:
    """A new folder with a new database: SQLite in it, or one on the given PostgreSQL server."""
    forget_the_users()
    with tempfile.TemporaryDirectory(dir=folder, ignore_cleanup_errors=True) as tmp, \
            new_database(postgres) if postgres else contextlib.nullcontext() as where:
        if where:
            os.environ["MEMDEPOT_DATABASE"] = where
        try:
            home = Home(Path(tmp) / "home")
            assert where or (Path(home.database).is_relative_to(Path(tmp).resolve()) and not Path(home.database).exists())
            yield home
        finally:
            os.environ.pop("MEMDEPOT_DATABASE", None)
