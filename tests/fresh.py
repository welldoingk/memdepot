"""New, empty PostgreSQL databases for tests, measurements and the benchmark adapter. An address has many spellings, so it is
read by libpq and never cut by hand, and nothing is handed out before the server itself says that it is the new one."""
from __future__ import annotations

import contextlib
import uuid
from collections.abc import Iterator
from urllib.parse import quote, urlencode


def beside(admin: str, name: str) -> str:
    """The address of another database on the same server, with everything else as it was."""
    from psycopg.conninfo import conninfo_to_dict
    rest = {k: v for k, v in conninfo_to_dict(admin).items() if k != "dbname" and v is not None}
    return f"postgresql:///{quote(name, safe='')}" + (f"?{urlencode(rest, quote_via=quote)}" if rest else "")


def is_new(where: str, name: str) -> None:
    import psycopg
    with psycopg.connect(where) as db:
        there, tables = db.execute("""SELECT current_database(), (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind IN ('r', 'p') AND n.nspname NOT LIKE 'pg\\_%' AND n.nspname <> 'information_schema')""").fetchone()
    if there != name or tables:
        raise SystemExit(f"this is not the new database {name}: nothing was written")


@contextlib.contextmanager
def new_database(admin: str) -> Iterator[str]:
    """Dropped afterwards."""
    import psycopg
    name, where = (n := f"new_{uuid.uuid4().hex[:16]}"), beside(admin, n)
    with psycopg.connect(admin, autocommit=True) as db:
        db.execute(f"CREATE DATABASE {name}")
        try:
            is_new(where, name)
            yield where
        finally:
            db.execute(f"DROP DATABASE {name} WITH (FORCE)")
