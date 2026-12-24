"""The time of everything that reads a whole text before it is saved or sent grows with its length and not with its square,
whatever the text is. A note may have 200,000 characters, and while the server reads one nobody else is served."""
import re
import time

import pytest

from memdepot import secret_filter
from memdepot.service import MAX_TEXT
from memdepot.split import split
from memdepot.text import index_text, words

PEM = "-----BEGIN " + "PRIVATE KEY"           # in parts, like the words: a check for secrets reads this file, too
SECRET_WORDS = ["pass" + "word", "to" + "ken", "비밀" + "번호", "--pass" + "word", "토" + "큰", "api " + "키", "secret " + "key", "authori" + "zation: ", "bearer "]
UNITS = [
    *"-=_*|#.:/\\\"'`@ \t\n+~<>()[]{}0a1Zf가,;",                                      # one character, for ever
    "a-", "a.", "a:", "a@", "a|", "- ", "* ", "# ", "> ", "| ", "|a", "|-", ":-", "=-", "\\\"", "a\\", "1:", "f:", "::", ". ", "a. ", "1. ",
    "| --- | --- |\n", "| a | b |\n", "|a|\n", "a\n", "a\n\n", "# a\nb\n", "- a\n", "  - a\n", "```\ncode = 'x'\n```\n", "```\n", "    x = y\n",
    "://", "a://", "a://b:", "a://b:c", "a://b@", "a://aaaaaaaaaaaaaaa1", ":@", "key=", "key: ", "key=aaaaaaaaaaaaaaa1", "키:", "http://a/", "/home", "c:\\", "op://",
    "eyJ", "-eyJ", "-eyJaaaaaaaa", "-eyJaaaaaaaa.", ".eyJaaaaaaaaaaaa", "sk-", "ghp_", "hf_", "-sk-", "xoxb-", "AIza", "ops_", "AKIA", "a_", "12345678:",
    "-----BEGIN ", "-----BEGIN A ", "-----END ", PEM, "A ", "fd12", "fd12:", "fd12:1:", "fd12:1:1:1:1:1:1:", ":ffff:", "10.", "10.1" + ".1.", "192" + ".168.",
    *(w + more for w in SECRET_WORDS for more in ("", " ", ":", "=", "=\"", ": '", "=\\\"", "=`", "=`a ", "_", "1", " =", "\"", "=\"\\", "=\"\\\"", ": a\n", " --")),
]


def longest(unit: str) -> str:
    return (unit * (MAX_TEXT // len(unit) + 1))[:MAX_TEXT]


def texts():
    for unit in UNITS:
        yield unit, longest(unit)
    for first in [*SECRET_WORDS, *(w + end for w in SECRET_WORDS for end in (":", "=", "=\"", "=`", "=`a ")), "-----BEGIN ", PEM + "-----", "://", "a://b:", "eyJ", "a@", "# ", "| ", "- ", "fd12:", "1Password"]:
        for unit in ("a", " ", "-", "1", "A ", "a.", "\\", "\"'", "가", "\n", "=", "a "):
            yield first + "+" + unit, first + longest(unit)[len(first):]


def patterns():
    for name, value in vars(secret_filter).items():
        if isinstance(value, re.Pattern):
            yield name, value
    yield from secret_filter._TOKEN_PATTERNS


LIMIT = 1.0                                  # seconds, for a whole text


def slowest(run) -> tuple[float, str]:
    """Every text a tenth as long, and then the ones that took longest in full. What is quadratic is among them. The first one over
    the limit is the answer: a tenth that takes so long will not be faster in full, and to measure on would take hours. Counted is the
    work of this thread: a machine that does something else meanwhile (seen on Windows: ten times as long) is not the text's fault."""
    def took(text):
        began = time.thread_time()
        run(text)
        return time.thread_time() - began
    short = []
    for name, text in texts():
        short.append((took(text[:MAX_TEXT // 10]), name, text))
        if short[-1][0] >= LIMIT:
            return short[-1][:2]
    full = []
    for _, name, text in sorted(short, reverse=True)[:5]:
        full.append((took(text), name))
        if full[-1][0] >= LIMIT:
            break
    return max(full)


@pytest.mark.parametrize("name,pattern", list(patterns()), ids=lambda x: x if isinstance(x, str) else "")
def test_every_pattern(name, pattern):
    seconds, text = slowest(lambda t: sum(1 for _ in pattern.finditer(t)))          # sub() looks in the same places
    assert seconds < LIMIT, text


@pytest.mark.parametrize("what", [secret_filter.redact, split, words, lambda t: index_text("p", "2026-12-23", "c", t)],
                         ids=["redact", "split", "words", "index_text"])
def test_everything_that_reads_a_whole_note(what):
    seconds, text = slowest(what)
    assert seconds < LIMIT, text
