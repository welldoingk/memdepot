from __future__ import annotations

from pathlib import Path

from .base import Access, Draft, Fact, Store

__all__ = ["Access", "Draft", "Fact", "Store", "open_store"]


def open_store(where: str | Path, removed_log: str | Path | None = None, clock=None, own: float | None = None) -> Store:
    """A file path, or postgresql://... `own`: to be its one server, see Store."""
    if str(where).startswith(("postgresql://", "postgres://")):
        from .postgres import PostgresStore
        return PostgresStore(str(where), removed_log=removed_log, clock=clock, own=own)
    from .sqlite import SqliteStore
    return SqliteStore(where, removed_log=removed_log, clock=clock, own=own)
