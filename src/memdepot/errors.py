"""One error type. `code` is part of the contract: clients and tests look at it, people read the message."""
from __future__ import annotations

CODES = {
    "access_required",     # a store method was called without an Access
    "bad_id",              # not an id (a place in a result list is not one)
    "bad_request",
    "not_found",           # does not exist, or is not yours to see: the same answer on purpose
    "other_scope",         # readable, but only its own scope may change it
    "request_conflict",    # the same request id with other content
    "decision_conflict",   # another text already holds this decision at this instant
    "changed",             # what was shown for approval, or answered to a request before, is no longer so
    "bad_copy",            # not a backup, damaged, or not one that can be put back here
    "not_installed",       # this memdepot, in a way that lasts
    "tool_failed",         # the command of an AI tool
    "download_failed",
    "taken",               # another server has the database
    "busy",                # too many saves are waiting
    "unavailable",         # the server cannot be reached, or is not ours
    "internal",            # a mistake of ours; the server's log says which
}


class Said(str):
    """A sentence for people. Beside it what a page needs to say the same in another language: a short name for it, and its values."""

    def __new__(cls, text: str, reason: str = "", /, **values):
        out = super().__new__(cls, text)
        out.reason, out.values = reason or getattr(text, "reason", ""), values or getattr(text, "values", {})
        return out

    def told(self) -> dict:
        return {"reason": self.reason, "values": self.values, "text": str(self)}


class MemdepotError(Exception):
    def __init__(self, code: str, message: str, reason: str = "", /, **values):
        assert code in CODES, code
        super().__init__(Said(message, reason, **values))
        self.code = code

    @property
    def message(self) -> Said:
        return self.args[0]
