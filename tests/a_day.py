"""One day with memdepot, by its commands only: python a_day.py ANSWER_FILE. For whoever watches from outside what it does."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from memdepot import mcp

NEW = {"io.modelcontextprotocol/protocolVersion": mcp.NOW, "io.modelcontextprotocol/clientCapabilities": {}}


def run(*args: str) -> str:
    """Every command there is: test_nothing_goes_out.py counts them."""
    done = subprocess.run([sys.executable, "-P", "-m", "memdepot", *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=100)
    assert done.returncode == 0, (args, done.stdout, done.stderr)
    return done.stdout.decode()


def tool(*calls: tuple[str, dict]) -> list[dict]:
    """What an AI tool does in a session."""
    asked = [{"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": n, "arguments": a, "_meta": NEW}} for i, (n, a) in enumerate(calls)]
    p = subprocess.Popen([sys.executable, "-P", "-m", "memdepot", "mcp", "--as", "codex"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    out = []
    for m in asked:
        p.stdin.write(json.dumps(m).encode() + b"\n")
        p.stdin.flush()
        out.append(json.loads(json.loads(p.stdout.readline())["result"]["content"][0]["text"]))
    p.stdin.close()
    assert p.wait(60) == 0
    return out


def main() -> dict:
    run("setup", "--yes", "--model", "none", "--hint", "decisions")
    second = json.loads(run("save", "The lamp in the hall is green.", "--source", "chat", "--decision", "hall.lamp", "--json"))["id"]
    assert "green" in run("hint", "--as", "codex") and "green" in run("show", second)
    saved, = tool(("store_memory", {"text": "The backup of the photo library starts at 04:15 every night.", "source_ref": "chat", "decision_key": "photo.backup"}))
    for _ in range(100):                   # until the models are in memory, when there are any
        found, _whole = tool(("search_memory", {"query": "사진 백업은 언제 시작하나"}), ("read_memory", {"id": saved["id"]}))
        if not json.loads(run("status", "--json"))["meaning"] or found["results"]:
            break
        time.sleep(0.2)
    out = {"found_by_meaning": bool(found["results"]), "found": bool(json.loads(run("search", "photo backup", "--json"))["results"])}
    run("doctor")
    run("forget", saved["id"], "--yes")
    run("unforget", saved["id"])
    run("forget", second, "--yes", "--all")
    run("purge", second, "--yes")
    run("export", str(Path(tempfile.mkdtemp(dir=Path(sys.argv[1]).parent), "all.jsonl")))
    run("stop")                            # the next one makes the backup of the day when it starts
    run("status")
    for _ in range(100):
        if backups := json.loads(run("restore", "--json")):
            break
        time.sleep(0.2)
    run("restore", backups[0]["name"], "--yes")
    run("status")
    run("disconnect", "--yes")
    return out


if __name__ == "__main__":
    try:
        Path(sys.argv[1]).write_text(json.dumps(main()))
    finally:
        run("stop")                        # whoever watches waits for the last process
