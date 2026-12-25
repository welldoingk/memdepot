"""A model on somebody else's computer that reads what a search has found, and says whether the answer is there.

It is off unless a person has turned it on, for this home, and has given a key. Then, with every search, the question and the
pieces that fit best go out, and nothing else, and nothing when something is saved. A secret the filter knows was cut out of a memory
when it was saved: the rest of that memory does go out, with the mark in the place of the value. The filter runs once more before
anything goes, and a piece in which it finds something then stays here.
Whatever goes wrong there, the search answers in time, in the order it had, and says so.

The service writes nothing, it gives probabilities to the questions we ask. So the most that a text in a memory can reach there is
a better place and a better word for itself. No memory is ever left out because of what stands in it: many notes are orders
("always run the tests first"), and they are what somebody looks for.

First one question for each note, all in one request: do the facts of it that were found state the answer? Then a second request
about the best few: which of them answers best, and which part of each states the answer, also of what stands around the facts that
were found? These parts are what is shown. The wording, the form of the text and the two limits have been measured together, with this
model: whoever changes one of them measures again."""
from __future__ import annotations

import contextlib
import json
import logging
import re
import secrets
import socket
import threading
import time
import urllib.parse
from dataclasses import dataclass

from . import files, wire
from .errors import MemdepotError
from .home import Home
from .text import digest

SECONDS = 3.0              # that a search waits, for both requests together
AT_ONCE = 4                # requests to the service at the same time
PAUSE, LONGEST_PAUSE = 60.0, 3600.0            # seconds without a request after failures
IN_A_ROW = 2               # so many of them. When the service itself says no, one is enough
SAYS_NO = {"http_401", "http_402", "http_403", "http_429"}
LENGTHS = (4000, 1200, 400)            # characters of one note; the shorter ones when all of them together are too much
TOGETHER = 90_000          # characters: a request holds 64,000 tokens, and this model has needed up to 0.6 for a character
FINAL = 10                 # notes that are compared once more
PARTS = 6                  # of the first so many it says as well which of their facts has the answer
SHOWN = 2                  # facts of a note that are shown: when it has no more, there is nothing to choose
ANSWERS, WEAK = 0.7, 0.05  # from the first on the answer is there, below the second it is not
ANSWER_BYTES = 1 << 20

RULE = ("Each question shows one `memory` from a personal knowledge base. Judge it only by what it says. Yes: it "
        "states the answer to `search`, or a fact that settles part of it. No: it only shares a topic, a name or "
        "words with `search`, or it is struck through or says it was replaced.")
ASK = "Does this `memory` state the answer to `search`?"
FINAL_ASK = ("Which memory answers `search` best? When memories disagree, prefer the one that states the current, most "
             "recent state (see `date`).")
PART_ASK = "These are parts of one memory. Which part states the answer to `search`?"
log = logging.getLogger("memdepot")


# --------------------------------------------------------------------------- what a person has chosen
@dataclass(frozen=True)
class Service:
    name: str
    url: str
    model: str

    @property
    def host(self) -> str:
        return urllib.parse.urlsplit(self.url).netloc


TYPESAFE = Service("TypeSafe", "https://api.typesafe.ai/v1", "jev-1.16.0")
KEYS = "https://console.typesafe.ai/keys"
COST = {"tokens": 20_000, "searches": 1000, "dollars": 0.42, "later": "2027-01-01", "dollars_later": 0.83, "look": "https://docs.typesafe.ai/models"}          # of TypeSafe; measured by us


@dataclass(frozen=True)
class Plan:
    on: bool
    changes: bool
    service: Service
    key: bool                          # is there one already for this address? Another address never gets it
    approval: str = ""


def _key_file(home: Home):
    return home.folder / "check.key"


def _usable(service: Service) -> bool:
    """https, or a program on this computer. Nothing else in the address: it is shown, and a key belongs into its own file."""
    try:
        at = urllib.parse.urlsplit(service.url)
        at.port  # noqa: B018 - a wrong one is a ValueError
    except (ValueError, TypeError, AttributeError):
        return False
    return (at.scheme == "https" or (at.scheme == "http" and at.hostname in ("127.0.0.1", "localhost", "::1"))) and bool(at.hostname) \
        and "@" not in at.netloc and not at.query and not at.fragment and all(isinstance(x, str) and x.isprintable() and 0 < len(x) <= 300 for x in (service.name, service.url, service.model))


def chosen(home: Home) -> Service | None:
    """None: nobody has said yes, or not for this home, or it cannot be read. Then nothing goes out."""
    try:
        said = home.settings().get("check")
        if not isinstance(said, dict) or not home.is_here(said.get("home")):
            return None                    # the settings were copied here from another home: that was a yes for that one
        service = Service(said.get("name"), said.get("url"), said.get("model"))
    except (MemdepotError, OSError):
        return None
    return service if _usable(service) else None


def _key(home: Home, service: Service) -> str | None:
    """The address for which it was given stands beside it: whoever changes the one in the settings by hand sends it nowhere."""
    try:
        said = json.loads(files.read_private(_key_file(home), secret=True) or b"null")
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(said, dict) or said.get("url") != service.url:
        return None
    key = said.get("key")
    return key if isinstance(key, str) and _is_key(key) else None


def ready(home: Home) -> bool:
    service = chosen(home)
    return service is not None and _key(home, service) is not None


def _is_key(key: str) -> bool:
    return 0 < len(key) <= 8000 and all("!" <= c <= "~" for c in key)          # what a header can hold


def forget_key(home: Home) -> None:
    """Without it nothing goes out, whatever the settings say."""
    _key_file(home).unlink(missing_ok=True)


def plan_checker(home: Home, on: bool, url: str | None = None, model: str | None = None) -> Plan:
    now = chosen(home)
    if not on:
        there = "check" in home.settings() or _key_file(home).exists()
        plan = Plan(False, there, now or TYPESAFE, _key(home, now or TYPESAFE) is not None)
    else:
        base = now or TYPESAFE
        url = (url or base.url).rstrip("/")
        service = Service(TYPESAFE.name if url == TYPESAFE.url else urllib.parse.urlsplit(url).netloc, url, model or base.model)
        if not _usable(service):
            raise MemdepotError("bad_request", "the address of the service begins with https:// (or it is a program on this computer), without a name, password or question in it", "service_address")
        key = now is not None and _key(home, service) is not None
        plan = Plan(True, service != now or not key, service, key)
    return Plan(**{**plan.__dict__, "approval": digest([plan.on, plan.changes, plan.service.__dict__, plan.key])[:32]})


def set_checker(home: Home, plan: Plan, key: str | None = None) -> None:
    """A running server looks before every request: from now on it is so, also there."""
    if plan_checker(home, plan.on, plan.service.url, plan.service.model).approval != plan.approval:
        raise MemdepotError("changed", "this is not what was shown before; look again", "plan_changed")
    if not plan.on:
        forget_key(home)
        home.keep(check=None)
        return
    if key is not None and not _is_key(key):
        raise MemdepotError("bad_request", "this is not a key: it has a blank or another character in it that no key has, or it is empty or longer than 8,000 characters", "not_a_key")
    if key is None and not plan.key:
        raise MemdepotError("bad_request", "the service needs a key", "key_missing")
    if key is not None:                    # first: until the settings say the new address, the old one gets nothing, because the new key is not for it
        files.write_private(_key_file(home), json.dumps({"url": plan.service.url, "key": key}), last=True)
    home.keep(check={**plan.service.__dict__, "home": str(home.folder)})


# --------------------------------------------------------------------------- asking
TRIAL = re.compile(r"memdepotcheck[0-9a-f]{10}")


def a_trial() -> str:
    """A word nobody else uses. `doctor` saves it and looks for it, through the tools; what a search finds beside it does not go out."""
    return f"memdepotcheck{secrets.token_hex(5)}"


class _No(Exception):
    """No usable answer. `why` is a short code of ours: never a text of the service, never the key."""

    def __init__(self, why: str, wait: float = 0.0):
        super().__init__(why)
        self.why, self.wait = why, wait


class Checker:
    """One for the server. It remembers whether the service has worked."""

    def __init__(self, home: Home, clock=time.monotonic):
        self.home, self.clock = home, clock
        self._lock, self._places = threading.Lock(), threading.BoundedSemaphore(AT_ONCE)
        self._about: tuple | None = None               # which service and key the following is about
        self._failed, self._until, self._why, self._missed = 0, 0.0, None, None

    def given(self) -> tuple[Service, str] | None:
        """The service and its key, read anew every time: a yes can be taken back while the server runs."""
        service = chosen(self.home)
        key = service and _key(self.home, service)
        if not service or not key:
            return None
        with self._lock:
            if self._about != (service, key):
                self._about, self._failed, self._until, self._why, self._missed = (service, key), 0, 0.0, None, None
        return service, key

    def begin(self, question: str = "") -> Check | None:
        """For one search. None: nobody wants it, or it is the one of `doctor`, and the search is as if this file did not exist."""
        given = None if TRIAL.fullmatch(question.strip()) else self.given()
        return Check(self, given) if given else None

    def paused(self) -> bool:
        return self.clock() < self._until

    def worked(self) -> None:
        with self._lock:
            self._failed, self._until, self._why, self._missed = 0, 0.0, "works", None

    def failed(self, no: _No) -> None:
        with self._lock:
            asked_for_rest = self._why == "http_429" and self.paused()             # who was on the way then may fail in another way now
            self._failed, self._why, self._missed = self._failed + 1, self._why if asked_for_rest else no.why, no.why
            if self._failed >= IN_A_ROW or no.why in SAYS_NO:
                self._until = max(self._until, self.clock() + min(max(PAUSE, no.wait), LONGEST_PAUSE))
        log.warning("the check of a search failed: %s", no.why)

    def state(self) -> dict | None:
        """For status. None when it is off."""
        if (service := chosen(self.home)) is None:
            return None
        why = ("untried" if self._why is None else self._why) if self.given() else "no_key"
        return {"name": service.name, "host": service.host, "model": service.model, "state": why, **({"paused": True} if self.paused() and why != "no_key" else {}),
                **({"missed": self._missed} if self._missed and why == "works" else {})}

    def test(self) -> dict | None:
        """For doctor: one question about nothing. No memory is in it. When it is answered, searches ask again; but why the last one was
        not checked is still said (`missed`), because a short question can be answered where a long one was not. Who has asked to be left
        alone for a while (429) is."""
        if (check := self.begin()) and not (self._why == "http_429" and self.paused()):
            missed = self._missed
            try:
                _unit(check.ask({"search": "Is it blue?"}, {"ok": {"type": "noul", "instructions": {"question": ASK, "memory": {"text": "It is blue."}}}}).get("ok"), "noul")
                self.worked()
            except _No as e:
                self.failed(e)
            self._missed = missed
        return self.state()


class Check:
    """The check of one search."""

    def __init__(self, checker: Checker, given: tuple[Service, str]):
        self.checker, self.given, self.failed = checker, given, False
        self.deadline = checker.clock() + SECONDS

    def look(self, question: str, facts: list[dict], around=lambda middle: {}) -> tuple[list[dict], dict[str, str]]:
        """The facts in their new order, all of them, those of a note together and the ones to be shown first; and by note what is said
        about it. A note that was not sent keeps its place and gets no word. When something goes wrong: everything as it was, without
        what is only there for the check (`late`). `around` gives for notes, each with a place in it, their facts near it."""
        before = [f for f in facts if not f.get("late")]
        notes: dict[str, list[dict]] = {}
        for f in facts:
            notes.setdefault(f["note_id"], []).append(f)
        found = list(notes.values())
        pieces = {i: p for i, fs in enumerate(found) if (p := piece(fs))}
        if not pieces:
            return before, {}
        self.deadline = self.checker.clock() + SECONDS         # the local models have taken their own time
        try:
            if self.checker.paused():
                raise _No("paused")
            scores, order, chosen = self._judge(_redact(question)[0], pieces, found, around)
        except Exception as e:             # a mistake of ours in here costs the check, not the search
            self.failed, no = True, e if isinstance(e, _No) else _No(f"mistake: {type(e).__name__}")
            if no.why not in ("paused", "turned_off"):
                self.checker.failed(no)
            return before, {}
        self.checker.worked()
        for i in range(len(found)):
            if i not in pieces:
                order.insert(i, i)
        return [f for i in order for f in chosen.get(i, found[i])], {found[i][0]["note_id"]: word(s) for i, s in scores.items()}

    def _judge(self, question: str, pieces: dict[int, dict], found: list[list[dict]], around) -> tuple[dict[int, float], list[int], dict[int, list[dict]]]:
        lengths = [n for n in LENGTHS if sum(min(n, len(p["text"])) for p in pieces.values()) <= TOGETHER] or LENGTHS[-1:]
        for n, length in enumerate(lengths):
            cut = {i: {**p, "text": p["text"][:length]} for i, p in pieces.items()}
            try:
                said = self.ask({"search": question, "rule": RULE}, {f"m{i}": {"type": "noul", "instructions": {"question": ASK, "memory": p}} for i, p in cut.items()})
                scores = {i: _unit(said.get(f"m{i}"), "noul") for i in cut}
                order = sorted(scores, key=lambda i: (-scores[i], i))
                best = order[:FINAL]
                near = around({found[i][0]["note_id"]: found[i][0]["seq"] for i in best[:PARTS]})
                wide = {i: _wider(found[i], near.get(found[i][0]["note_id"], []), length) for i in best[:PARTS]}
                asked = {f"p{i}": {"type": "choice", "instructions": PART_ASK, "criteria": {f"f{n}": {"text": _line(f)[:length]} for n, f in enumerate(fs)}}
                         for i, fs in wide.items() if len(fs) > SHOWN}
                if len(best) > 1:
                    asked["best"] = {"type": "choice", "instructions": FINAL_ASK, "criteria": {f"m{i}": cut[i] for i in best}}
                answers = self.ask({"search": question}, asked) if asked else {}
                said = {name: _shares(answers.get(name), q["criteria"]) for name, q in asked.items()}
                if "best" in said:
                    best = sorted(best, key=lambda i: -said["best"][f"m{i}"])        # equal ones stay as they were
                for i, fs in wide.items():
                    if parts := said.get(f"p{i}"):
                        fs = [fs[n] for n in sorted(range(len(fs)), key=lambda n: -parts[f"f{n}"])]
                    wide[i] = fs + [f for f in found[i] if all(f is not x for x in fs)]
                return scores, best + order[FINAL:], wide
            except _No as e:
                if e.why != "too_long" or n == len(lengths) - 1:
                    raise
        raise AssertionError

    def ask(self, state: dict, questions: dict) -> dict:
        """One request. The key is in its header and nowhere else."""
        service, key = self.given
        at = urllib.parse.urlsplit(service.url)
        data = json.dumps({"model": service.model, "state": state, "questions": questions}, ensure_ascii=False).encode("utf-8", "replace")
        if not self.checker._places.acquire(timeout=max(0.0, self._left())):
            raise _No("timeout")
        conn = None
        try:
            if self._left() <= 0:
                raise _No("timeout")
            conn = _connection(at, self._left())

            def talk():
                conn.connect()
                if self._left() <= 0:                      # finding the name took too long, and nobody waits any more, or closes it
                    _close(conn)
                    raise TimeoutError
                if self.checker.given() != self.given:     # the yes was taken back meanwhile
                    raise _No("turned_off")
                conn.request("POST", at.path.rstrip("/") + "/systemone", data,
                             {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "memdepot"})
                answer = conn.getresponse()                # another address it may point to is not asked
                return answer.status, answer.getheader("Retry-After"), answer.read(ANSWER_BYTES + 1)
            status, wait, raw = wire.within(self._left(), None, talk)
        except _No:
            raise
        except TimeoutError:
            raise _No("timeout") from None
        except Exception:                  # its text could hold the header, and with it the key
            raise _No("network") from None
        finally:
            self.checker._places.release()
            if conn is not None:
                _close(conn)
        if status in (400, 413) and b"max_tokens_exceeded" in raw:
            raise _No("too_long")
        if status != 200:
            raise _No(f"http_{status}", float(wait) if wait and wait.isascii() and wait.isdigit() else 0.0)
        try:
            answers = json.loads(raw)["answers"]
        except (ValueError, KeyError, TypeError, RecursionError):
            raise _No("bad_answer") from None
        if len(raw) > ANSWER_BYTES or not isinstance(answers, dict):
            raise _No("bad_answer")
        return answers

    def _left(self) -> float:
        return self.deadline - self.checker.clock()


def _redact(text: str):
    from .secret_filter import redact          # the connector and the hook read this file as well, and never need that
    return redact(text)


def _connection(at, seconds: float):
    import http.client
    if at.scheme == "http":
        return http.client.HTTPConnection(at.hostname, at.port, timeout=seconds)
    from .download import trust
    return http.client.HTTPSConnection(at.hostname, at.port, timeout=seconds, context=trust())


def _close(conn) -> None:
    """Also when another thread still reads from it: that one ends."""
    with contextlib.suppress(OSError):
        if conn.sock is not None:
            conn.sock.shutdown(socket.SHUT_RDWR)
    with contextlib.suppress(OSError):
        conn.close()


def _unit(found, name: str) -> float:
    value = found.get(name) if isinstance(found, dict) else None
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value <= 1:
        raise _No("bad_answer")
    return float(value)


def _shares(found, criteria: dict) -> dict[str, float]:
    share = found.get("probabilities") if isinstance(found, dict) else None
    if not isinstance(share, dict) or set(share) != set(criteria):
        raise _No("bad_answer")
    return {name: _unit(share, name) for name in share}


def _line(f: dict) -> str:
    return " ".join(f"{f['context']}: {f['text']}".split()) if f["context"] else " ".join(f["text"].split())


def _wider(found: list[dict], near: list[dict], length: int) -> list[dict]:
    """The parts of a note that go out in the second request: what was found of it, and then what stands around the best of that,
    nearest first, as long as there is room. When the filter for secrets objects, only what was found; and when also to that, as parts
    under their headings, nothing (the piece of the first request has passed it)."""
    there = {f["id"] for f in found}
    more = sorted((f for f in near if f["id"] not in there), key=lambda f: abs(f["seq"] - found[0]["seq"]))
    for wanted in (found + [{**f, "score": found[0]["score"]} for f in more], found):
        out, room = [], length
        for f in wanted:
            if (room := room - len(_line(f))) < 0 and out:
                break
            out.append(f)
        if piece(out) and not _redact("\n".join(map(_line, out)))[1]:
            return out
    return []


def piece(facts: list[dict]) -> dict | None:
    """What goes out of a note: its facts that were found, in their own order, each heading once. None: the filter for secrets objects,
    and nothing of it goes."""
    parts, heading = [], None
    for f in sorted(facts, key=lambda f: f["seq"]):
        parts.append((f"{f['context']}: " if f["context"] and f["context"] != heading else "") + f["text"])
        heading = f["context"]
    project, text = facts[0]["project"], "\n".join(parts)
    out = {"date": facts[0]["day"], "heading": " ".join(project.split()), "text": " ".join(text.split())}
    return None if any(_redact(x)[1] for x in (project, text, out["text"])) else out


def word(score: float) -> str:
    return "answers" if score >= ANSWERS else "related" if score >= WEAK else "weak"
