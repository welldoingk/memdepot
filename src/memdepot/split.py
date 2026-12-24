"""Cut one long note into facts with fixed rules (no model).

A fact is one list item with its sub-items, one table row with its column names, one paragraph, or, when a paragraph is
long, a few sentences. Headings and the lead line of a list go along as `context`, because "- 03:15" alone says nothing.

What goes along is short, and there are at most MOST facts, so the facts of a note are never much larger than the note
(SIZE). A note that has more to say is cut into plain pieces instead.

Search reads facts and nothing else. So every word of the note is in one: what has gone along with no fact in full (a heading
with nothing under it, the first line of a table with no other) becomes a fact of its own.
"""
from __future__ import annotations

import re
from itertools import zip_longest

from .store import Fact

MAX, MIN = 400, 25
CONTEXT = 200
MOST = 1000                # facts of one note
SIZE = 200_000 + MOST * (CONTEXT + MAX)        # characters of all facts with their contexts: the largest note, and what goes along
_ITEM = re.compile(r"^(\s*)(?:[-*+]|\d+[.)])\s+(.*)$")
_HEAD = re.compile(r"^(#{1,6})\s+(.*)$")
_CELL = re.compile(r"(?<!\\)\|")           # \| is a sign in a cell, and no end of it
_SENTENCE = re.compile(r"(?<=[.!?。])\s+(?=[^\s\d])|(?<=[다요함됨음임]\.)\s+")


def _is_rule(line: str) -> bool:
    """A line across the page, or the one under the names of the columns."""
    s = line.strip()
    return (len(s) > 2 and s[0] in "-*_" and s == s[0] * len(s)) or ("|" in s[1:] and set(s) <= set(" \t:|-"))


def _sentences(text: str) -> list[str]:
    out, cur = [], ""
    for s in _SENTENCE.split(text):
        if cur and len(cur) + len(s) > MAX:
            out.append(cur)
            cur = s
        else:
            cur = f"{cur} {s}".strip()
    return [*out, cur] if cur else out


def _title(text: str) -> str:
    """Of a heading, without the signs that close it: `Notes ##`, but not `C#`."""
    text = text.strip()
    bare = text.rstrip("#")
    return bare.rstrip() if not bare or bare[-1].isspace() else text


def _cells(line: str) -> list[str]:
    line = line.strip()[1:]
    return [c.strip().replace("\\|", "|") for c in _CELL.split(line[:-1] if line.endswith("|") and not line.endswith("\\|") else line)]


class _Cutter:
    def __init__(self):
        self.facts: list[Fact] = []
        self.heads: list[list] = []       # level, text, and whether it has gone along with a fact in full
        self.lead: list = [0, "", True]   # the line before a list ("Ports:"), in the same way
        self.block: list[str] = []
        self.columns: list[str] = []      # of the table we are in
        self.first = ""                   # its first line, until another one has come
        self.unsaid: list[int] = []       # columns that no row has named yet

    def above(self) -> list[list]:
        return [*self.heads, *([self.lead] if self.lead[1] else [])]

    def add(self, text: str) -> None:
        self.facts.append(Fact(text, " > ".join(x[1] for x in self.above())[-CONTEXT:]))
        room = CONTEXT
        for x in reversed(self.above()):
            if (room := room - len(x[1])) < 0:
                break
            x[2], room = True, room - len(" > ")

    def flush(self) -> None:
        body, self.block = "\n".join(self.block).strip(), []
        if body:
            for p in [body] if len(body) <= MAX or body.startswith("```") else _sentences(body):
                self.add(p)

    def over(self, x: list) -> None:
        """A heading or a lead. When it has gone along with nothing, or never in full, it is a fact."""
        if not x[2]:
            for p in _sentences(x[1]):
                self.add(p)

    def end_lead(self) -> None:
        lead, self.lead = self.lead, [0, "", True]
        self.over(lead)

    def end_table(self) -> None:
        if self.first:
            self.add(self.first)
        elif names := [self.columns[i] for i in self.unsaid]:
            self.add(" · ".join(names))
        self.columns, self.first, self.unsaid = [], "", []

    def end_heads(self, level: int) -> None:
        """All of this level and below, the innermost first."""
        self.end_lead()
        while self.heads and self.heads[-1][0] >= level:
            self.over(self.heads.pop())

    def end(self) -> None:
        self.flush()
        self.end_table()
        self.end_heads(0)

    def in_item(self) -> bool:
        return bool(self.block and _ITEM.match(self.block[0]))

    def line(self, line: str) -> None:
        head, item = _HEAD.match(line), _ITEM.match(line)
        if not line.strip() or _is_rule(line):
            if not self.in_item():
                self.flush()
        elif head:
            self.flush()
            self.end_table()
            self.end_heads(len(head[1]))
            self.heads.append([len(head[1]), _title(head[2]), False])
        elif line.lstrip().startswith("|"):
            cells = _cells(line)
            if not self.columns:
                self.flush()
                self.columns, self.first, self.unsaid = cells, line.strip(), [i for i, c in enumerate(cells) if c]
                if sum(map(len, cells)) > MAX:             # too long to be said again with every row: they are a fact, too
                    self.columns, self.first, self.unsaid = [""] * len(cells), "", []
                    self.add(line.strip())
            elif any(cells):
                self.first, self.unsaid = "", [i for i in self.unsaid if i >= len(cells) or not cells[i]]
                self.add(" · ".join(f"{k}: {v}" if k else v for k, v in zip_longest(self.columns, cells, fillvalue="") if v))
        elif item and len(item[1]) < 2:
            self.end_table()
            if self.block and not self.in_item() and self.block[-1].rstrip().endswith(":"):
                self.end_lead()
                self.lead = [0, self.block.pop().strip(), False]
            self.flush()
            self.block = [line]
        else:
            self.end_table()
            if not line.startswith((" ", "\t")) and self.in_item():
                self.flush()
                self.end_lead()
            self.block.append(line)


def split(text: str) -> tuple[Fact, ...]:
    cutter, fence = _Cutter(), False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fence = not fence
            cutter.end_table()
            cutter.block.append(line)
        elif fence:
            cutter.block.append(line)
        else:
            cutter.line(line)
    cutter.end()
    out: list[list] = []                                           # context, texts, room for scraps
    for f in cutter.facts:
        if not f.text.strip():
            continue
        if out and len(f.text) < min(MIN, out[-1][2]) and out[-1][0] == f.context:      # a scrap joins the fact before it
            out[-1][1].append(f.text)
            out[-1][2] -= len(f.text)
        else:
            out.append([f.context, [f.text], MAX])
    facts = [Fact("\n".join(texts), context) for context, texts, _ in out] or [Fact(text.strip())]
    if len(facts) > MOST or sum(len(f.text) + len(f.context) for f in facts) > SIZE:
        facts = _pieces(text)
    return tuple(facts)


def _pieces(text: str) -> list[Fact]:
    """Whole lines, as many as fit. Two that follow each other have more than `most` characters, so there are at most MOST."""
    most, out, cur, size = max(MAX, 2 * len(text) // MOST), [], [], 0
    for line in filter(str.strip, text.splitlines()):
        if cur and size + len(line) + 1 > most:
            out.append("\n".join(cur))
            cur, size = [], 0
        cur.append(line)
        size += len(line) + 1
    return [Fact(t.strip()) for t in [*out, "\n".join(cur)] if t.strip()]
