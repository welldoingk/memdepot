"""Would the tests notice? Puts one mistake after the other into a copy of the code and runs tests on it: the random histories
(tests/test_history.py, SQLite) for the store, tests/test_web.py and tests/test_desk.py for the page in the browser. Every one has to be found; the code
without a mistake has to pass. A name can be a beginning: `page:` takes all of the page.

    uv run python scripts/mutations.py [name ...]"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE, LEDGER, BACKUP, WEB, DESK, CHECK, DOWNLOAD, TOOLS = (f"src/memdepot/{x}.py" for x in ("store/base", "store/ledger", "backup", "web", "desk", "check", "download", "tools"))
PAGE_SETUP, PAGE_ADMIN, PAGE_I18N = (f"src/memdepot/page/{x}" for x in ("setup.js", "admin.js", "i18n.js"))
MISTAKES = {
    "none": (BASE, "", ""),
    "as it was: compares live or trash, not with whom and since when": (BASE, "if (want := was.get(n, LIVE)) != said.get(n, LIVE):", "if (want := was.get(n, LIVE)).kind != said.get(n, LIVE).kind:"),
    "a start does not look for the last time": (BASE, "            self._heard(self._last_written(tx))\n", ""),
    "as it was: does not undo deletions": (BASE, 'again += [(n, "undo", b, now) for b in purges.get(n, ())]', "pass"),
    "one undo counts for every deletion": (LEDGER, "(note, batch) not in undone", "not any(n == note for n, b in undone)"),
    "nothing is written to the file": (BASE, "append_lines(self.removed_log, self._log_waiting)", "pass"),
    "any backup is taken, whether or not it is known what was deleted since": (BACKUP, "if not as_it_was and not (knows(", "if False and not (knows("),
    "what is gone stays in the database": (BASE, 'tx.run(f"DELETE FROM note WHERE id IN {marks(part)}", part)', 'tx.run(f"UPDATE note SET scope = -scope WHERE id IN {marks(part)}", part)'),
    # and what took the place of the copies that waited in the database
    "a history that came with a copy vouches for later ones": (BASE, 's._say(tx, scope, who, [("", "undo", b, until) for b in sorted(ledger.births(copied) - ledger.births(known))])', "pass"),
    "an empty backup may take any name": (BACKUP, "else births(known) or (here is not None and not other)", "else True"),
    "the file beside it is not asked": (BACKUP, "known = file.get(copy.scope, set()) | (here.lines if here and not other", "known = set() | (here.lines if here and not other"),
    "the new database does not know the time of the old one": (BASE, "            s._heard(heard)\n", ""),
    "an attempt that is refused is left behind": (BACKUP, "            _take_away(part, says, fd)\n\n\ndef", "            os.close(fd)\n\n\ndef"),
    "a restore forgets what was answered since": (BACKUP, "here.requests if same else []", "[]"),
    "an export does not look at the file beside the database": (BACKUP, "        if log.exists(): ", "        if False: "),
    "the same number: live wins": (LEDGER, 'x[3] == "trash"', 'x[3] == "restore"'),
    # the page in the browser: every rule of who may ask, taken away
    "page: none": (WEB, "", ""),
    "page: the code works twice": (WEB, "if self.used or not _same", "if not _same"),
    "page: two at once get in": (WEB, "            self.used, self.last = True, time.monotonic()\n", "            time.sleep(0.05); self.lock.release(); time.sleep(0.05); self.lock.acquire(); self.used, self.last = True, time.monotonic()\n"),
    "page: any code": (WEB, "or not _same(code, self.code)", "or False"),
    "page: the code is short": (WEB, "self.code, self.room, self.cookie = secrets.token_hex(16)", "self.code, self.room, self.cookie = secrets.token_hex(4)"),
    "page: any host": (WEB, 'return self.one("Host") == f"{HOST}:{self.server.server_address[1]}"', "return True"),
    "page: the last of two hosts": (WEB, "return found[0] if len(found) == 1 else None", "return found[0] if found else None"),
    "page: any origin": (WEB, 'self.one("Origin") == self.server.origin and ', ""),
    "page: no origin is fine": (WEB, 'self.one("Origin") == self.server.origin', 'self.one("Origin") in (self.server.origin, None)'),
    "page: a request from another site": (WEB, 'self.sent_from("same-origin") and', ""),
    "page: a frame or a link from another site": (WEB, ' and self.sent_from("same-origin", "none")', ""),
    "page: any kind of body": (WEB, '(self.one("Content-Type") or "").partition(";")[0].strip().lower() == "application/json"', "True"),
    "page: a request without the cookie": (WEB, "_same(room, self.server.room) and self.has_cookie() and name", "_same(room, self.server.room) and name"),
    "page: the page without the cookie": (WEB, "elif _same(room, self.server.room) and self.has_cookie() and", "elif _same(room, self.server.room) and"),
    "page: any folder": (WEB, "self.is_here() and _same(room, self.server.room) and", "self.is_here() and"),
    "page: the cookie for the whole computer": (WEB, "Path={there}; HttpOnly", "Path=/; HttpOnly"),
    "page: a script reads the cookie": (WEB, "HttpOnly; ", ""),
    "page: the cookie goes along from other sites": (WEB, "; SameSite=Strict", ""),
    "page: the code opens a picture": (WEB, 'self.headers.get("Sec-Fetch-Dest", "document") == "document" and ', ""),
    "page: other users": (WEB, "return not self.told or whose(theirs, self.server_address) in (os.getuid(), 0)", "return True"),
    "page: who is not known gets in": (WEB, "in (os.getuid(), 0)", "in (os.getuid(), 0, None)"),
    "page: the other table is not looked at": (WEB, '(("tcp", False), ("tcp6", True))', '(("tcp", False),)'),
    "page: the browser is opened where others see the address": (WEB, "and door.told is not False", ""),
    "page: the whole network": (WEB, "super().__init__((HOST, 0), Request)", 'super().__init__(("0.0.0.0", 0), Request)'),
    "page: the standard library answers": (WEB, "    def send_error(self, *_, **__) -> None:", "    def send_no_error(self, *_, **__) -> None:"),
    "page: whoever is gone is user 0": (WEB, "int(said[7]) if int(said[9]) else None", "int(said[7])"),
    "page: user 0 is somebody else": (WEB, "in (os.getuid(), 0)", "in (os.getuid(),)"),
    "page: it is believed that users can be told apart": (WEB, "return whose(s.getsockname(), ours) == os.getuid()", "return True"),
    "page: nobody makes room": (WEB, "if len(here) >= (AT_ONCE if ours else STRANGERS):", "if False:"),
    "page: whoever comes last has to go": (WEB, "del here[oldest := next(iter(here))]", "del here[oldest := next(reversed(here))]"),
    "page: other users push the owner out": (WEB, "here = self.waiting[ours]", "here = self.waiting[True]"),
    "page: a letter now and then keeps a place": (WEB, "if (left := self.until - time.monotonic()) <= 0:", "if (left := 30.0) <= 0:"),
    "page: a body in pieces": (WEB, 'and "Transfer-Encoding" not in self.headers ', ""),
    "page: any length of a length": (WEB, " and len(length) < 10", ""),
    "page: a broken connection is written down": (WEB, "    def handle_error(self,", "    def handle_no_error(self,"),
    "page: the answer is taken back": (WEB, 'NOTHING)\n        self.leave()', "NOTHING)"),
    "page: scripts in the page": (WEB, "script-src 'self'", "script-src 'self' 'unsafe-inline'"),
    "page: text as HTML": (WEB, "require-trusted-types-for 'script'; ", ""),
    "page: answers are kept": (WEB, '"Cache-Control": "no-store", ', ""),
    "page: what it is can be guessed": (WEB, '"X-Content-Type-Options": "nosniff", ', ""),
    "page: strangers keep it open": (WEB, "    def nothing(self) -> None:\n", "    def nothing(self) -> None:\n        self.server.last = time.monotonic()\n"),
    "page: a page that nobody looks at keeps it open": (DESK, 'QUIET = ("job",)', "QUIET = ()"),
    "page: it ends in the middle of a download": (WEB, "if self.running or self.desk.busy():", "if self.running:"),
    "page: it never ends": (WEB, "elif time.monotonic() - self.last > idle:", "elif False:"),
    "page: a change without the plan": (DESK, 'if (plan["approval"] if isinstance(plan, dict) else plan.approval) != approval:', "if False:"),
    "page: the key is said again": (DESK, '"changes": p.changes, "key": p.key,', '"changes": p.changes, "key": checker._key(home, p.service),'),
    "page: any file can be put back": (DESK, "if not backup.NAME.fullmatch(name):", "if False:"),
    "page: looking makes a database": (DESK, "        Desk._there(home)\n", ""),
    "page: the settings are read to close the page": (DESK, 'WITHOUT_HOME = ("hello", "bye",', 'WITHOUT_HOME = ("hello",'),
    "page: what was tried out is forgotten": (DESK, "wrong=back, events=job.events)", "wrong=back)"),
    "page: the settings are changed first": (CHECK, "    said = ask(Home(home.folder, database=plan.path), \"status\")\n", "    home.keep(database=plan.chosen)\n    said = ask(Home(home.folder, database=plan.path), \"status\")\n"),
    "page: the yes to one model is one to two": (DOWNLOAD, "digest([plan.licenses, ", "digest([0, "),
    "page: a stop loses the step": (DESK, 'self._mark("model", "done")', "pass"),
    "page: tool output keeps ANSI color codes": (TOOLS, "raw = ANSI.sub(\"\", ", "raw = ("),
    "page: Korean checker notice omits the question": (PAGE_I18N, "입력하신 질문 그대로와, 질문에 맞는 기억 조각", "질문과 관련된 기억 조각"),
    "page: checker big button ignores typed URL": (PAGE_SETUP, "if (typedUrl !== customUrl || typedModel !== customModel) {", "if (false) {"),
    "page: step 4 offers turn-off skip while checker is on": (PAGE_SETUP, "function updateCheckerFooter(isOn) {\n        if (stepName !== \"checker\") return;\n        if (isOn) {", "function updateCheckerFooter(isOn) {\n        if (stepName !== \"checker\") return;\n        if (false) {"),
    "page: forget changed notice is wiped on plan reload": (PAGE_ADMIN, "async function loadPlan({ keepError = false } = {}) {\n      if (!keepError) errSlot.replaceChildren();\n      confirmBtn.disabled = true;\n      planSlot.replaceChildren(loadingBlock());", "async function loadPlan() {\n      errSlot.replaceChildren();\n      confirmBtn.disabled = true;\n      planSlot.replaceChildren(loadingBlock());"),
    "page: save modal discards draft on Escape without asking": (PAGE_ADMIN, "if (!savedDone && textArea.value.trim().length > 0) {", "if (false) {"),
}


def run(name: str) -> tuple[str, bool, str]:
    file, old, new = MISTAKES[name]
    with tempfile.TemporaryDirectory(dir="/dev/shm" if Path("/dev/shm").is_dir() else None) as folder:
        for part in ("src", "tests"):
            shutil.copytree(ROOT / part, Path(folder, part), ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(ROOT / "pyproject.toml", folder)
        path = Path(folder, file)
        text = path.read_text()
        if old and text.count(old) != 1:
            return name, False, f"the place is there {text.count(old)} times"
        path.write_text(text.replace(old, new) if old else text)
        if file == TOOLS:
            tests = ["tests/test_page_ui.py", "-k", "test_tool_refused_strips_ansi"]
        elif file == PAGE_I18N:
            tests = ["tests/test_page_ui.py", "-k", "test_every_reason_code"]
        elif file == PAGE_SETUP:
            tests = ["tests/test_page_ui.py", "-k", "test_checker_i4_i5"]
        elif file == PAGE_ADMIN:
            tests = ["tests/test_page_ui.py", "-k", "test_i6_failure or test_i7_save"]
        elif name.startswith("page: "):
            ours = "test_desk.py" if file != WEB and "QUIET" not in old else "test_web.py"
            tests = [f"tests/{ours}"]
        else:
            tests = ["tests/test_history.py", "-k", "sqlite"]
        done = subprocess.run([sys.executable, "-m", "pytest", *tests, "-p", "no:cacheprovider", "--tb=no", "-x", "--basetemp", f"{folder}/t"],
                              cwd=folder, env={**os.environ, "PYTHONPATH": f"{folder}/src"}, capture_output=True, text=True)
    return name, (done.returncode == 0) == name.endswith("none"), next(x for x in reversed(done.stdout.splitlines()) if x.startswith("FAILED") or "passed" in x)


def main(names: list[str]) -> int:
    with ThreadPoolExecutor(5) as pool:
        out = list(pool.map(run, [m for m in MISTAKES if not names or any(m.startswith(n) for n in names)]))
    for name, right, last in out:
        print(f"{'ok ' if right else 'BAD'} {name}: {last}")
    return not all(right for _, right, _ in out)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
