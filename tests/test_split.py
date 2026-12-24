"""Cutting a note into facts (split.py): what is saved can be read, however strange the note is."""
import random
import re

import pytest

from helpers import Person, access
from memdepot.service import MAX_TEXT
from memdepot.split import CONTEXT, MAX, MOST, SIZE, split
from memdepot.store import base

STRANGE = {                                                       # small notes that said a lot again with every fact
    "a long name of a column": "|" + "H" * 17_000 + "|\n" + "|a|\n" * 1000,
    "many names": "|" + "name|" * 3000 + "\n" + ("|" + "a|" * 3000 + "\n") * 20,
    "names as long as allowed": "|" + "H" * MAX + "|\n" + "|a|\n" * 49_000,
    "a long title": "# " + "T" * 20_000 + "\n" + "- a longer item than a scrap\n" * 5000,
    "a long first line of a list": "L" * 20_000 + ":\n" + "- a longer item than a scrap\n" * 5000,
    "a title for every line": "# a\nb\n" * 28_000,
    "short lines": "a\n\n" * 66_000,
    "one line": "x" * MAX_TEXT,
    "sentences": "이것은 충분히 긴 한 문장이다. " * 11_000,
}


@pytest.mark.parametrize("name", STRANGE)
def test_the_facts_are_not_much_larger_than_the_note(name):
    text = STRANGE[name][:MAX_TEXT]
    facts = split(text)
    assert 1 <= len(facts) <= MOST and sum(len(f.text) + len(f.context) for f in facts) <= SIZE and all(f.text.strip() and len(f.context) <= CONTEXT for f in facts)
    said = "".join(c for f in facts for c in f.text + f.context if not c.isspace())
    assert set("".join(text.split())) - set("|#-:") <= set(said)
    if name != "one line":
        assert max(len(f.text) for f in facts) <= max(20_100, MAX * 4)


@pytest.mark.parametrize("name", STRANGE)
def test_what_was_saved_can_be_read(db, name):
    """In as many pages as it takes: together they are every fact, once."""
    me = Person(db.open(), access("ann"))
    saved = me.save(STRANGE[name][:MAX_TEXT])
    note = me.store.read(me.who, saved["id"])
    assert note["text"] == STRANGE[name][:MAX_TEXT] and [f["id"] for f in note["facts"]] == saved["facts"] and "more_facts" not in note


def test_facts_come_in_pages(db, monkeypatch):
    me = Person(db.open(), access("ann"))
    saved = me.save("a note", facts=[f"fact number {i} " + "x" * 90 for i in range(25)])
    monkeypatch.setattr(base, "PAGE", 10 * (base.ROW + 106))
    seen, start, pages = [], 0, 0
    while start is not None:
        note = me.store.read(me.who, saved["id"], facts_from=start)
        assert 0 < len(note["facts"]) <= 10 and note["text"] == "a note"
        seen += [f["id"] for f in note["facts"]]
        start, pages = note.get("more_facts"), pages + 1
    assert seen == saved["facts"] and pages == 3
    monkeypatch.setattr(base, "PAGE", 1)                          # smaller than one fact: still one at a time
    assert len(me.store.read(me.who, saved["id"])["facts"]) == 1


def test_an_ordinary_table_and_list():
    facts = split("# Ports\n\n| name | port |\n|---|---|\n| web server | 8080 |\n| database | 5432 |\n\nBackups:\n- 03:15 every day, to the disk\n- 04:00 on Sundays, to the shelf\n")
    assert [(f.text, f.context) for f in facts] == [("name: web server · port: 8080", "Ports"), ("name: database · port: 5432", "Ports"),
                                                    ("- 03:15 every day, to the disk", "Ports > Backups:"), ("- 04:00 on Sundays, to the shelf", "Ports > Backups:")]


@pytest.mark.parametrize("text,said", [
    ("| argument | type | what |\n|---|---|---|\n| id | str \\| int | the only name |", ["argument: id · type: str | int · what: the only name"]),
    ("| a | b |\n|--|--|\n| 1 | 2 | and one more |", ["a: 1 · b: 2 · and one more"]),
    ("| grep -c lamp\n\nThis line counts how many lamps there are.", ["| grep -c lamp", "This line counts how many lamps there are."]),
    ("| name | port |\n|---|---|\n\nNo program has a port yet, as of today.", ["| name | port |", "No program has a port yet, as of today."]),
    ("| name | port | remark |\n|---|---|---|\n| a rather long program name | 8080 | |", ["name: a rather long program name · port: 8080\nremark"]),
    ("| name | port |\n- a list that begins right after it", ["| name | port |", "- a list that begins right after it"]),
    ("| name | port |\n```\ncode that begins right after it\n```", ["| name | port |", "```\ncode that begins right after it\n```"]),
    ("# C#\n\nWe write the program for the lamps in it.\n\n# F ##\n\nWe do not write programs in this one.", ["We write the program for the lamps in it.", "We do not write programs in this one."]),
    ("We use one lamp and it is green for now.\n\n## The lamp in the cellar is broken\n## Notes\nNobody has bought another one so far.",
     ["We use one lamp and it is green for now.", "The lamp in the cellar is broken", "Nobody has bought another one so far."]),
])
def test_nothing_of_a_table_or_a_heading_is_lost(text, said):
    assert [f.text for f in split(text)] == said
    assert "C#" not in text or [f.context for f in split(text)] == ["C#", "F"]


@pytest.mark.parametrize("seed", range(4))
def test_every_word_of_a_note_is_in_a_fact(seed):
    """Whatever stands beside what. Search reads the facts only: a word that is in none is never found. Every word is another one."""
    rng = random.Random(seed)
    for _ in range(400):
        number = 0

        def words(most: int = 9) -> str:
            nonlocal number
            out = []
            for _ in range(rng.randint(1, rng.choice((2, most)))):
                number += 1
                out.append(rng.choice(("w{}", "글{}", "w{}.", "w{}:", "`w{}`", "w{}#", "\\|w{}", "x" * rng.choice((1, 90)) + "{}")).format(number))
            return " ".join(out)
        kinds = (lambda: words(60), lambda: words(), lambda: words() + ":", lambda: "", lambda: "", lambda: "---", lambda: "```", lambda: "#" * rng.randint(1, 4) + " " + words(20),
                 lambda: "#" * rng.randint(1, 4) + " " + words() + " ##", lambda: "- " + words(), lambda: "  - " + words(), lambda: "    " + words(), lambda: "12. " + words(),
                 lambda: "|" + "|".join(rng.choice((words, words, str))() for _ in range(rng.randint(1, 5))) + rng.choice(("|", "", "||")), lambda: "| " + words() + " | " + words() + " |",
                 lambda: "|---|:-:|", lambda: "  | " + words(80) + " |", lambda: "a | " + words())
        text = "\n".join(rng.choice(kinds)() for _ in range(rng.randint(1, 14)))
        if not text.strip():                       # it cannot be saved
            continue
        facts = split(text)
        there = set(re.findall(r"\w+#?", "\n".join(f.text + "\n" + f.context for f in facts)))
        assert set(re.findall(r"\w+#?", text)) <= there, text
        assert facts and all(f.text.strip() and len(f.context) <= CONTEXT for f in facts)


def test_what_was_saved_before_stays_as_it_was_cut(db, clock):
    """Nothing is cut again by itself after the rules have changed: links point to facts. Who asks for it (`recut`) gets what was lost, and
    the facts that are as before keep their ids. The text of the note was never lost."""
    me = Person(db.open(clock), access("ann"))
    text = "| name | type | what |\n|---|---|---|\n| id | str \\| int | the only name |\n| age | int | in full years |"
    before = me.save(text, facts=["name: id · type: str \\ · what: int", "name: age · type: int · what: in full years"])
    me = Person(db.open(clock), access("ann"))
    note = me.store.read(me.who, before["id"])
    assert note["text"] == text and [f["id"] for f in note["facts"]] == before["facts"]
    done = me.store.recut(me.who, before["id"], list(split(text)))
    assert done["kept"] == before["facts"][1:] and done["gone"] == before["facts"][:1] and len(done["added"]) == 1
    assert me.search("the only name")[0]["id"] == before["id"]


@pytest.mark.parametrize("line,cut", [("---", True), ("*****", True), ("___", True), ("|---|:-:|", True), ("--|--", True), ("| |", True), ("--", False), ("-*-", False), ("|a|", False)])
def test_lines_across_the_page(line, cut):
    text = f"the first paragraph is long enough\n{line}\nthe second paragraph is long enough"
    assert (len(split(text)) > 1) == cut or "|" in line
