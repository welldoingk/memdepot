"""Stands in for `claude` and `codex`: it knows `mcp add` and `mcp remove`, and writes the same files as the real ones, which
were looked at. python fake_tool.py claude|codex mcp add ...

A file `how.json` beside the program changes it: {"fail": "add"} ends with an error, {"nothing": true} says well and does nothing."""
from __future__ import annotations

import json
import os
import sys
import tomllib
from pathlib import Path


def main(tool: str, args: list[str]) -> str | None:
    beside = Path(os.environ["FAKE_TOOLS"])
    how = json.loads((beside / "how.json").read_text()) if (beside / "how.json").exists() else {}
    with (beside / "calls").open("a", encoding="utf-8") as f:
        f.write(json.dumps([tool, *args]) + "\n")
    assert args[0] == "mcp" and args[1] in ("add", "remove"), args
    if how.get("fail") == args[1]:
        return f"\x1b[31mno {args[1]} today"
    if how.get("nothing"):
        return None
    rest = args[2:]
    if tool == "claude":
        assert rest[:2] == ["--scope", "user"], rest
        rest = rest[2:]
        path = Path(os.environ["CLAUDE_CONFIG_DIR"]) / ".claude.json"
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        servers = data.setdefault("mcpServers", {})
    else:
        path = Path(os.environ["CODEX_HOME"]) / "config.toml"
        data = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        servers = data.setdefault("mcp_servers", {})
    name = rest[0]
    if args[1] == "remove":
        if name not in servers:
            return f'No MCP server found with name: "{name}"'
        del servers[name]
    else:
        assert rest[1] == "--", rest
        if tool == "claude" and name in servers:               # codex overwrites without a word
            return f"MCP server {name} already exists in user config"
        servers[name] = {**({"type": "stdio"} if tool == "claude" else {}), "command": rest[2], "args": rest[3:]}
    path.parent.mkdir(parents=True, exist_ok=True)
    if tool == "claude":
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    else:                                                      # strings and lists of strings are the same in JSON and TOML
        lines = [f"{k} = {json.dumps(v)}" for k, v in data.items() if not isinstance(v, dict)]
        for n, s in servers.items():
            lines += ["", f"[mcp_servers.{n}]", *(f"{k} = {json.dumps(v)}" for k, v in s.items())]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return None


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2:]))
