"""What has been said about notes, and what follows from it.

A line is (number, batch, note, action, at). It says a state, not a change:

  trash     the note is in the trash since `at`, together with the others of `batch`
  restore   the note is live
  purge     the note is gone. `batch` is the name of this deletion
  undo      the deletion with the name `batch` does not count for this note: somebody asked for a copy exactly as it was
  new       (no note) a history begins here. `batch` is its name: who has written it knows all that is said from then on
  undo      (no note) the history with the name `batch` was not written here but came with a copy. It is known up to `at`

The state of a note is what states() makes of all lines that are known, from the database, the file beside it, or a copy,
in any order and as often as they come. Nothing else decides, so every way back leads to the same state:

  a purge that nobody undid by name wins. It has no number to beat, so a history that was lost in part cannot bring a text back
  else the trash or restore line with the highest number wins
  a note nobody said anything about is live"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

ACTIONS = ("trash", "restore", "purge", "undo", "new")
Line = tuple[int, str, str, str, str]


@dataclass(frozen=True)
class State:
    kind: str = "live"                             # live, trash, gone
    batch: str = ""                                # in the trash: with whom, and since when
    at: str = ""
    number: int = field(default=0, compare=False)  # of the line that said it


LIVE = State()


def purges(lines: Iterable[Line]) -> dict[str, list[str]]:
    """The deletions that count, by note."""
    lines = list(lines)
    undone = {(note, batch) for _, batch, note, action, _ in lines if action == "undo"}
    out: dict[str, list[str]] = {}
    for _, batch, note, action, _ in sorted(lines):
        if action == "purge" and (note, batch) not in undone:
            out.setdefault(note, []).append(batch)
    return out


def states(lines: Iterable[Line]) -> dict[str, State]:
    """By note. A note that is not in it is LIVE."""
    lines, out = list(lines), {}
    # one number twice: two histories that did not know of each other. The trash is the careful answer
    for number, batch, note, action, at in sorted(lines, key=lambda x: (x[0], x[3] == "trash", x[1], x[4])):
        if action == "trash":
            out[note] = State("trash", batch, at, number)
        elif action == "restore":
            out[note] = State(number=number)
    for note in purges(lines):
        out[note] = State("gone")
    return out


def learned(lines: Iterable[Line]) -> dict[str, str]:
    """Histories that came with a copy, and until when they are known."""
    out: dict[str, str] = {}
    for _, batch, note, action, at in lines:
        if action == "undo" and not note:
            out[batch] = max(at, out.get(batch, ""))
    return out


def births(lines: Iterable[Line]) -> set[str]:
    """Histories that are written here."""
    lines = list(lines)
    return {batch for _, batch, _, action, _ in lines if action == "new"} - set(learned(lines))


def knows(known: Iterable[Line], copied: Iterable[Line], until: str) -> bool:
    """Is all that was said after the copy was made among what is known? `until` is the last time the copy has. A copy of the
    history that is written here: yes. One of a history that came with another copy: only if it is not newer than that one."""
    known = list(known)
    here, came = births(known), learned(known)
    theirs = births(copied)
    return bool(theirs) and all(b in here or until <= came.get(b, "") for b in theirs)


def too_many(live: dict[str, tuple], said: dict[str, State]) -> list[str]:
    """`live` has the decision and the instant of notes that should all be live. Only one can be for one instant: the one that
    was spoken of last. Returns the others."""
    best: dict[tuple, str] = {}
    for note, place in live.items():
        if place not in best or (said.get(note, LIVE).number, note) > (said.get(best[place], LIVE).number, best[place]):
            best[place] = note
    return sorted(set(live) - set(best.values()))
