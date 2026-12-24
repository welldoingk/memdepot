"""Addresses and commands as they may be shown: on the screen, in --json, in an error. What somebody has registered under our name,
or where their PostgreSQL is, can hold a password. It is said what it is, never the secret; and when it is not clear which part
is one, that part is left out."""
from __future__ import annotations

import re

ADDRESS = re.compile(r"\b([a-zA-Z][a-zA-Z0-9+.-]*)://([^\s'\"<>]*)")
TELLING = r"key|token|secret|passw|pwd|auth|cred|cookie|bearer|session|signature|header"
TAKES_ONE = re.compile(rf"-H|-e|-u|--?(?:env|user|(?:[\w.-]*(?:{TELLING})[\w.-]*))", re.I)          # the next argument is not shown
NAMED = re.compile(r"(-{0,2}[\w.-]+)=(.*)", re.S)
SAID = re.compile(rf"([\w.-]*(?:{TELLING})[\w.-]*\"?\s*[:=]\s*).*", re.I | re.S)
OPAQUE = re.compile(r"(?=[^\s/\\]*\d)(?=[^\s/\\]*[a-zA-Z])[^\s/\\]{20,}")          # letters and digits, long, and no path
HIDDEN = "***"


def _address(found: re.Match) -> str:
    kind, rest = found[1], found[2]
    head = re.split(r"[?#]", rest, maxsplit=1)[0]
    if "@" in rest[len(head):]:                                 # a password with a ? in it, or an @ in what is asked: who knows
        return f"{kind}://{HIDDEN}"
    who, _, place = head.rpartition("@")
    host, slash, path = place.partition("/")
    if path and not kind.lower().startswith("postgres"):        # some addresses are the secret themselves
        path = "…"
    return f"{kind}://{HIDDEN + '@' if who else ''}{host}{slash}{path}{'?' + HIDDEN if head != rest else ''}"


def address(text: str) -> str:
    """Every address in it without who, password and what is asked."""
    return ADDRESS.sub(_address, text)


def _known(text: str) -> str:
    from .secret_filter import redact        # only when something is shown: it is slow to load
    return redact(address(text))[0]


def words(command) -> tuple[str, ...]:
    """A command, argument by argument."""
    out, hide = [], False
    for i, word in enumerate(map(str, command)):
        if hide and not word.startswith("-"):
            out.append(HIDDEN)
        elif i and (named := NAMED.fullmatch(word)) and (not word.startswith("-") or TAKES_ONE.fullmatch(named[1])):
            out.append(f"{named[1]}={HIDDEN}")
        elif i and not ADDRESS.search(word) and (said := SAID.match(word)):
            out.append(said[1] + HIDDEN)
        else:
            out.append(HIDDEN if i and OPAQUE.fullmatch(word) else _known(word))
        hide = bool(i and TAKES_ONE.fullmatch(word))
    return tuple(out)


def text(said: str) -> str:
    """What another program has printed."""
    return "\n".join(SAID.sub(rf"\1{HIDDEN}", _known(line)) for line in said.split("\n"))
