"""Is the installed `memdepot` command usable on this system? In steps, so that the last one shows that the server went on
after everything that started it had ended.

    python check_install.py first FOLDER       setup without the models, save, search: what a new person waits for
    python check_install.py models FOLDER      setup gets the local model from the internet (587 MB), search by meaning
    python check_install.py second FOLDER      the same server still there, search, stop, start again, doctor

memdepot makes FOLDER itself, for this user only, so it must not be there before `first`. Nothing of the person is touched:
MEMDEPOT_DATABASE is not followed, and AI tools that are installed here are connected in settings of their own, beside FOLDER."""
from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path

TEXT = "The backup of the photo library starts at 04:15 every night. 사진 백업은 매일 새벽 4시 15분에 시작한다."

OTHERS = ["The printer in the hall needs black ink.", "점심 모임은 금요일 12시에 한다.", "Photos from the trip are sorted by country.", "The router is restarted on Sundays."]


CLEAN = {k: v for k, v in os.environ.items() if k not in ("MEMDEPOT_DATABASE", "MEMDEPOT_HOME")}


def run(home: str, *args, patience: int = 90) -> tuple[str, float]:
    env = dict(CLEAN)
    for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        env[name] = f"{home}-{name.lower()}"
        Path(env[name]).mkdir(exist_ok=True)
    began = time.perf_counter()
    done = subprocess.run(["memdepot", *args, "--home", home], stdin=subprocess.DEVNULL, capture_output=True, timeout=patience, env=env)
    took = time.perf_counter() - began
    if done.returncode:
        raise SystemExit(f"{args[0]}: {(done.stdout + done.stderr).decode(errors='replace')}\n{log(home)}")
    return done.stdout.decode("utf-8"), took


def memdepot(home: str, *args) -> tuple[dict, float]:
    out, took = run(home, *args, "--json")
    return json.loads(out), took


def log(home: str) -> str:
    path = Path(home, "memory.db.server.log")
    return path.read_text(encoding="utf-8", errors="replace")[-2000:] if path.exists() else f"no {path.name}"


def main(step: str, home: str) -> None:
    notes = Path(home, "check.json")
    out = {"system": platform.platform(), "machine": platform.machine(), "python": platform.python_version()}
    if step == "first":
        if Path(home).exists():
            raise SystemExit(f"{home} is there already; give a folder that is not")
        began = time.perf_counter()
        said, out["setup_s"] = run(home, "setup", "--yes", "--model", "none")
        assert "Everything works." in said, said
        saved, out["first_save_s"] = memdepot(home, "save", TEXT, "--source", "check", "--as", "tool one")
        found, out["search_s"] = memdepot(home, "search", "when does the photo backup run", "--as", "tool two")
        out["from_setup_to_first_search_s"] = time.perf_counter() - began
        assert found["results"][0]["id"] == saved["id"] and "사진 백업" in json.dumps(found, ensure_ascii=False), found
        for text in OTHERS:
            memdepot(home, "save", text, "--source", "check")
        state, _ = memdepot(home, "status")
        notes.write_text(json.dumps({"id": saved["id"], "pid": state["pid"], "at": time.time()}))
        out.update(state)
    elif step == "models":
        before = json.loads(notes.read_text())
        for tries in range(1, 4):                # the site was silent for minutes once; memdepot goes on from where it was
            said, out["setup_with_models_s"] = run(home, "setup", "--yes", "--model", patience=600)
            out["tries"] = tries
            if "breaks again and again" not in said:
                break
            print(f"try {tries}: the site did not answer", flush=True)
        assert "checksum ok" in said and "Everything works." in said, said
        began = time.perf_counter()
        while True:                              # they are read into memory, and the memories that are there get their vectors
            state, _ = memdepot(home, "status")
            found, out["meaning_search_s"] = memdepot(home, "search", "写真のバックアップは何時ですか")
            if state["meaning"] and found["search"] == "words+meaning" and found["results"] and "degraded" not in found:
                break
            assert time.perf_counter() - began < 90, f"{found}\n{log(home)}"
            time.sleep(0.3)
        out["ready_after_s"] = time.perf_counter() - began
        assert found["results"][0]["id"] == before["id"], found
        notes.write_text(json.dumps({**before, "pid": state["pid"], "at": time.time()}))
    else:
        before = json.loads(notes.read_text())
        state, _ = memdepot(home, "status")
        assert state["pid"] == before["pid"], f"another server: {state} {before}\n{log(home)}"
        out["alive_after_s"] = round(time.time() - before["at"], 1)
        found, out["search_s"] = memdepot(home, "search", "새벽 사진 백업")
        assert found["results"][0]["id"] == before["id"]
        memdepot(home, "stop")
        found, out["search_with_start_s"] = memdepot(home, "search", "photo library")
        again, _ = memdepot(home, "status")
        assert found["results"][0]["id"] == before["id"] and again["pid"] != before["pid"]
        out["doctor_s"] = run(home, "doctor")[1]
        memdepot(home, "stop")
    print(json.dumps({k: round(v, 2) if isinstance(v, float) else v for k, v in out.items()}, ensure_ascii=False))


if __name__ == "__main__":
    main(*sys.argv[1:])
