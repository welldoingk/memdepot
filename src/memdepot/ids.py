"""Ids. Inside they are UUIDs; a person and a tool see and type the short form, `n-4f7k2m0a` for a note and `f-...` for a fact: the
first 40 bits, without letters that look alike. When two memories begin the same, the short form is refused and the whole
id is asked for. The place in a result list is never an id: it means another memory after the next search."""
from __future__ import annotations

import re
import uuid

from .errors import MemdepotError

LETTERS = "0123456789abcdefghjkmnpqrstvwxyz"
SHORT = re.compile(rf"([nf])-([{LETTERS}]{{8}})")


def short(kind: str, whole: str) -> str:
    bits = uuid.UUID(whole).int >> 88
    return f"{kind}-" + "".join(LETTERS[bits >> 5 * i & 31] for i in range(7, -1, -1))


def beginning(any_id) -> tuple[str, str] | None:
    """What an id with this short form begins with: (n or f, `xxxxxxxx-xx`). None: it is not a short form."""
    found = SHORT.fullmatch(any_id.strip().lower()) if isinstance(any_id, str) else None
    if not found:
        return None
    bits = 0
    for c in found[2]:
        bits = bits << 5 | LETTERS.index(c)
    return found[1], f"{bits:010x}"[:8] + "-" + f"{bits:010x}"[8:]


def check_id(value) -> str:
    try:
        if isinstance(value, str) and len(value) == 36:
            return str(uuid.UUID(value))
    except ValueError:
        pass
    raise MemdepotError("bad_id", f"not a memory id: {str(value)[:40]!r}", "not_an_id", given=str(value)[:40])
