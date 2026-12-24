"""Would the random histories notice? Puts one mistake after the other into a copy of the code and runs tests/test_history.py on it
(SQLite). Every one has to be found; the code without a mistake has to pass.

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
BASE, LEDGER, BACKUP = (f"src/memdepot/{x}.py" for x in ("store/base", "store/ledger", "backup"))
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
        done = subprocess.run([sys.executable, "-m", "pytest", "tests/test_history.py", "-k", "sqlite", "-p", "no:cacheprovider", "--tb=no", "-x", "--basetemp", f"{folder}/t"],
                              cwd=folder, env={**os.environ, "PYTHONPATH": f"{folder}/src"}, capture_output=True, text=True)
    return name, (done.returncode == 0) == (name == "none"), next(x for x in reversed(done.stdout.splitlines()) if x.startswith("FAILED") or "passed" in x)


def main(names: list[str]) -> int:
    with ThreadPoolExecutor(5) as pool:
        out = list(pool.map(run, names or MISTAKES))
    for name, right, last in out:
        print(f"{'ok ' if right else 'BAD'} {name}: {last}")
    return not all(right for _, right, _ in out)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
