"""Text rules shared by saving and searching: words, days, sameness, the line that is indexed, instants."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import unicodedata

# --------------------------------------------------------------------------- words
# Neither database can split Korean, so the application does it, the same way for stored text and for questions:
#   - ASCII letter/digit runs, lower-cased, one word each ("db-node" -> db, node)
#   - runs of Hangul / kana / CJK ideographs as overlapping pairs of characters (one character -> itself)
#   - everything else separates words
_CJK = r"가-힣぀-ヿ㐀-䶿一-鿿"
# A run of letters and digits this long is no word anybody types: it is kept as a digest, because PostgreSQL cannot index a
# value of a few thousand characters. Searching for the whole run still finds it.
MAX_WORD = 64
_WORD_RE = re.compile(rf"[A-Za-z0-9]+|[{_CJK}]+")


def words(text: str) -> list[str]:
    out: list[str] = []
    for run in _WORD_RE.findall(unicodedata.normalize("NFC", text)):
        if run[0] < "\u0080":
            word = run.lower()
            out.append(word if len(word) <= MAX_WORD else "~" + hashlib.sha256(word.encode()).hexdigest())
        elif len(run) == 1:
            out.append(run)
        else:
            out.extend(run[i:i + 2] for i in range(len(run) - 1))
    return out


# --------------------------------------------------------------------------- days
_DAY = re.compile(r"(?<!\d)(20\d{2})[-./](\d{1,2})[-./](\d{1,2})(?!\d)|(?<!\d)(20\d{2})년 ?(\d{1,2})월 ?(\d{1,2})일")


def days_in(text: str) -> set[str]:
    """ISO days written out in a text. Kept in a table at save time, so no database needs a regular expression."""
    out = set()
    for m in _DAY.finditer(text):
        y, mo, d = (int(x) for x in (m.groups()[:3] if m[1] else m.groups()[3:]))
        try:
            out.add(dt.date(y, mo, d).isoformat())
        except ValueError:
            pass
    return out


# --------------------------------------------------------------------------- sameness
def same_form(text: str) -> str:
    """The form in which two texts are compared: Unicode NFC, no blanks at line ends. Letter case and inner
    blanks stay: in paths and code they mean something else."""
    lines = unicodedata.normalize("NFC", text).replace("\r\n", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines).strip("\n")


def digest(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


# --------------------------------------------------------------------------- the indexed text
def index_text(project: str, day: str, context: str, text: str) -> str:
    """What the word search and the models read: the fact below one line that says where and when, and its heading."""
    head = f"[{project} | {day}]" if project else f"[{day}]"
    return "\n".join(x for x in (head, context, text) if x)


# --------------------------------------------------------------------------- withdrawn text
# A statement its author struck through: `~~...~~` covers the whole line, after an optional list marker, checkbox and
# leading date, and before an optional short note that only marks the withdrawal
# ("- 2026-12-01 ~~old plan~~ · replaced 2026-12-08"). A strike in the middle of live text ("A → ~~B~~ → C") is an edit.
_NOTE = r"(?:replaced|superseded|retracted|withdrawn|obsolete|deprecated|cancell?ed|취소|철회|폐기|대체|정정|무효)"
_STRUCK_LINE = re.compile(
    r"^\s*(?:>\s*)*(?:(?:[-*+]|\d+[.)])\s+)?(?:\[[ xX]\]\s+)?"
    r"(?:\(?20\d{2}-\d{2}-\d{2}\)?\s*[:·-]?\s*)?"
    r"(?:~~(?!\s)(?:(?!~~).)+(?<!\s)~~[\s.,;:]*)+"
    rf"(?:[·•–—\-(\[]?\s*{_NOTE}[^~]{{0,60}})?\s*$", re.IGNORECASE)


def is_withdrawn(text: str) -> bool:
    """True when every line that is not blank is a struck-through statement."""
    if "~~" not in text:
        return False
    lines = [line for line in text.splitlines() if line.strip()]
    return bool(lines) and all(_STRUCK_LINE.match(line) for line in lines)


# --------------------------------------------------------------------------- instants
def instant(value: str | dt.datetime | dt.date) -> str:
    """One fixed UTC form ("2026-12-23T00:00:00.000000Z"), so that text order is time order in every database.
    A time without an offset is UTC."""
    if isinstance(value, str):
        value = dt.datetime.fromisoformat(value)
    elif not isinstance(value, dt.datetime):
        value = dt.datetime(value.year, value.month, value.day)
    value = value.replace(tzinfo=dt.UTC) if value.tzinfo is None else value.astimezone(dt.UTC)
    return value.isoformat(timespec="microseconds")[:26] + "Z"
