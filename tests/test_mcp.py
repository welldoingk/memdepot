"""The connector, `memdepot mcp`, as an AI tool meets it: a process with two pipes. What it promises, and the protocol."""
from __future__ import annotations

import contextlib
import json
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from multiprocessing.connection import Listener
from pathlib import Path

import pytest

import memdepot
from memdepot import files, mcp, wire
from memdepot.client import Client
from memdepot.home import Home

NEW = {"io.modelcontextprotocol/protocolVersion": mcp.NOW, "io.modelcontextprotocol/clientCapabilities": {}}
HERE = Path(__file__).parent


@pytest.fixture
def home(tmp_path):
    home = Home(tmp_path / "home")
    yield home
    client = Client(home, "test")
    client.ask("stop")
    client.close()
    with home.lock(wait=10) as free:
        assert free


class Tool:
    """Speaks the newer protocol. Answers may come in any order."""

    def __init__(self, home, name="tool", command=None):
        code = f"import sys, json; from memdepot import mcp, client; c = json.loads({json.dumps(json.dumps(command))}); C = client.Client\nif c: mcp.Client = lambda h, n, _: C(h, n, c)\nsys.exit(mcp.main(sys.argv[1], sys.argv[2]))"
        self.process = subprocess.Popen([sys.executable, "-P", "-c", code, str(home.folder), name], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.answers, self.all, self.arrived, self.last = {}, [], threading.Condition(), 0
        self.reading = threading.Thread(target=self._read, daemon=True)
        self.reading.start()

    def _read(self):
        for line in self.process.stdout:
            message = json.loads(line)
            with self.arrived:
                self.all.append(message)
                if isinstance(message, dict) and "method" not in message:
                    self.answers[json.dumps(message["id"])] = message
                self.arrived.notify_all()

    def write(self, message) -> None:
        self.process.stdin.write((message if isinstance(message, bytes) else json.dumps(message, ensure_ascii=False).encode()) + b"\n")
        self.process.stdin.flush()

    def send(self, method, id_=None, meta=NEW, **params) -> object:
        self.last += 1
        id_ = self.last if id_ is None else id_
        self.write({"jsonrpc": "2.0", "id": id_, "method": method, "params": {**params, **({"_meta": meta} if meta else {})}})
        return id_

    def wait(self, id_, seconds=60) -> dict:
        with self.arrived:
            assert self.arrived.wait_for(lambda: json.dumps(id_) in self.answers, seconds), f"no answer to {id_}: {self.all[-3:]}"
            return self.answers[json.dumps(id_)]

    def ask(self, method, meta=NEW, **params) -> dict:
        return self.wait(self.send(method, meta=meta, **params))

    def call(self, name, **args) -> dict:
        """The answer of a tool, read."""
        said = self.ask("tools/call", name=name, arguments=args)["result"]
        assert not said["isError"], said
        return json.loads(said["content"][0]["text"])

    def refused(self, name, **args) -> str:
        said = self.ask("tools/call", name=name, arguments=args)["result"]
        assert said["isError"], said
        return said["content"][0]["text"]

    def end(self) -> str:
        """The tool closes the line. What the process wrote to the other pipe."""
        self.process.stdin.close()
        assert self.process.wait(20) == 0
        self.reading.join(5)
        return self.process.stderr.read().decode()


@pytest.fixture
def tool(home):
    tool = Tool(home)
    yield tool
    tool.process.kill()
    tool.process.wait()


# ------------------------------------------------------------------ what it promises
def test_S1_eight_tools_at_once_each_with_a_request_that_stays_open(home):
    """One server for all, and what stays open holds nobody up: a first prototype hung here."""
    with ThreadPoolExecutor(8) as pool:
        found = list(pool.map(lambda i: Tool(home, f"tool{i}"), range(8)))

        def work(i):
            t = found[i]
            listening = t.send("subscriptions/listen", notifications={"toolsListChanged": True})
            saved = t.call("store_memory", text=f"The lamp of tool{i} hangs in room{i}.", source_ref="chat")
            other = found[(i + 1) % 8]
            while not (hits := other.call("search_memory", query=f"lamp room{i}")["results"]) or hits[0]["id"] != saved["id"]:
                raise AssertionError(hits)
            assert hits[0]["saved_by"] == f"tool{i}" and json.dumps(listening) not in t.answers
            return saved["id"]
        assert len(set(pool.map(work, range(8)))) == 8
    assert home.log.read_text().count("serving") == 1
    assert all(t.end() == "" for t in found)


def test_S2_the_server_is_killed_before_and_after_a_commit(tmp_path):
    """The tools only see answers. What was answered is there, once."""
    home = Home(tmp_path / "home")
    command = [sys.executable, str(HERE / "crashing_server.py"), str(home.folder), "6", "6"]
    found = [Tool(home, f"tool{i}", command) for i in range(3)]
    with ThreadPoolExecutor(3) as pool:
        told = [x for some in pool.map(lambda t: [(text, t.call("store_memory", text=text, source_ref="chat")) for text in (f"{t.last} thing of {id(t)}" for _ in range(25))], found) for x in some]
    assert (home.folder / "deaths").read_text().count("a") == 3 == (home.folder / "deaths").read_text().count("b")
    for t in found:
        t.end()
    client = Client(home, "test", command)
    assert client.ask("status")["notes"] == 75 and all(a["created"] for _, a in told)
    assert all(client.ask("read", id=a["id"])["text"] == text for text, a in told)
    client.ask("stop")
    client.close()


def test_S3_a_stranger_in_the_place_of_the_server(home, tool):
    with home.lock() as held:
        assert held
        home.key(make=True)
        address, heard = home.new_address(), []
        with Listener(address, wire.FAMILY) as stranger, ThreadPoolExecutor(1) as pool:
            home.publish({"address": address, "pid": os.getpid(), "version": "0"})

            def listen():
                with stranger.accept() as conn, contextlib.suppress(Exception):
                    wire.prove(conn, b"a guess", server=True)
                    while True:
                        heard.append(conn.recv_bytes())
            listening = pool.submit(listen)
            assert "nothing was sent" in (said := tool.refused("store_memory", text="SECRET-LOOKING text", source_ref="chat")) and "memdepot doctor" in said
            listening.result(20)
        home.publish(None)
    assert heard == [] and tool.call("store_memory", text="And now it works.", source_ref="chat")["created"]


# Versions of client and server that take turns: test_server.py. The connector asks with the same client.

def test_S5_the_server_has_ended_because_nobody_asked(home):
    tool = Tool(home, command=[sys.executable, "-P", "-m", "memdepot", "serve", "--idle", "0.4", "--home", str(home.folder)])
    tool.send("subscriptions/listen", notifications={})                        # open, and still nobody asks
    first = tool.call("store_memory", text="The ladder is in the shed.", source_ref="chat")
    with home.lock(wait=10) as free:
        assert free
    assert tool.call("store_memory", text="The rake is in the shed, too.", source_ref="chat")["created"]
    assert first["id"] in [r["id"] for r in tool.call("search_memory", query="ladder shed")["results"]]
    assert home.log.read_text().count("serving") >= 2
    tool.end()


# ------------------------------------------------------------------ both kinds of the protocol
def test_discover_says_what_is_here(tool):
    said = tool.ask("server/discover")["result"]
    assert said["supportedVersions"][0] == mcp.NOW and said["capabilities"] == {"tools": {}} and said["resultType"] == "complete"
    assert "Search it before you answer" in said["instructions"] and said["_meta"]["io.modelcontextprotocol/serverInfo"]["version"] == memdepot.__version__ and said["cacheScope"] == "private"
    tools = tool.ask("tools/list")["result"]
    assert [t["name"] for t in tools["tools"]] == ["search_memory", "store_memory", "read_memory"] and tools["ttlMs"] > 0
    for t in tools["tools"]:
        assert t["_meta"] == {"anthropic/alwaysLoad": True} and t["inputSchema"]["additionalProperties"] is False
    assert tools["tools"][0]["inputSchema"]["required"] == ["query"] and tools["tools"][1]["inputSchema"]["required"] == ["text", "source_ref"]        # as in the service before


@pytest.mark.parametrize("asked,answered", [*((v, v) for v in mcp.BEFORE), ("2099-01-01", mcp.BEFORE[0]), (None, mcp.BEFORE[0])])
def test_initialize_for_tools_that_do_not_know_discover(tool, asked, answered):
    said = tool.ask("initialize", meta=None, protocolVersion=asked, capabilities={}, clientInfo={"name": "x", "version": "1"})["result"]
    assert said["protocolVersion"] == answered and said["serverInfo"]["name"] == "memdepot" and not {"resultType", "_meta"} & set(said) and said["instructions"]
    tool.write({"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert "ttlMs" not in tool.ask("tools/list", meta=None)["result"] and tool.ask("ping", meta=None)["result"] == {}
    saved = tool.ask("tools/call", meta=None, name="store_memory", arguments={"text": "One lamp.", "source_ref": "chat"})["result"]
    assert not saved["isError"] and "resultType" not in saved


def test_what_a_tool_hears_of_vectors_that_come_later():
    """`meaning: pending` looked like something to wait for, or to save again."""
    assert mcp.saved({"id": "1", "meaning": "pending"}) == {"id": "1", "found": "by its words at once, by its meaning in a while"}
    assert mcp.saved({"id": "1", "meaning": "ready"}) == mcp.saved({"id": "1"}) == {"id": "1"}


def test_errors_of_the_protocol(tool):
    code = lambda m: m["error"]["code"]  # noqa: E731
    assert code(tool.ask("server/discover", meta=None)) == -32602
    assert code(tool.ask("tools/list", meta={"io.modelcontextprotocol/protocolVersion": mcp.NOW})) == -32602
    wrong = tool.ask("tools/list", meta={**NEW, "io.modelcontextprotocol/protocolVersion": "2031-01-01"})["error"]
    assert wrong["code"] == -32022 and wrong["data"]["requested"] == "2031-01-01" and mcp.NOW in wrong["data"]["supported"]
    assert code(tool.ask("resources/list")) == -32601 and code(tool.ask("initialize")) == -32601
    assert code(tool.ask("tools/call", name="forget_memory", arguments={})) == -32602            # that is for people
    assert code(tool.ask("tools/call", name="search_memory", arguments=[1])) == -32602
    for bad, code_ in ((b"{", -32700), (b"\xff\xfe", -32700), (b"7", -32600), (b'{"id": null, "method": 5}', -32600), (b'{"jsonrpc": "1.0", "id": null, "method": "ping"}', -32600)):
        tool.answers.pop("null", None)
        tool.write(bad)
        assert code(tool.wait(None)) == code_, bad
    tool.write({"jsonrpc": "2.0", "id": 5000, "result": {}})                                     # an answer nobody asked for
    tool.write({"jsonrpc": "2.0", "method": "notifications/something/else"})
    tool.write({"jsonrpc": "2.0", "id": "p", "method": "tools/list", "params": [1]})
    assert code(tool.wait("p")) == -32602
    assert tool.ask("tools/list")["result"]["tools"] and "5000" not in tool.answers


def test_a_message_that_is_too_long(tool):
    tool.write(b'{"jsonrpc": "2.0", "id": 1, "method": "' + b"x" * (mcp.LINE * 2 + 5) + b'"}')
    assert tool.wait(None)["error"]["code"] == -32600 and tool.ask("tools/list")["result"]["tools"]


def test_several_at_once_in_one_message(tool):
    """2025-03-26 knew that."""
    tool.write([{"jsonrpc": "2.0", "id": "a", "method": "tools/list"}, {"jsonrpc": "2.0", "method": "notifications/initialized"}, {"jsonrpc": "2.0", "id": "b", "method": "ping"}])
    with tool.arrived:
        assert tool.arrived.wait_for(lambda: any(isinstance(m, list) for m in tool.all), 20)
    assert [m["id"] for m in next(m for m in tool.all if isinstance(m, list))] == ["a", "b"]


def test_a_request_that_was_given_up_is_not_answered(home, tmp_path):
    begin = tmp_path / "the server may begin"
    tool = Tool(home, command=[sys.executable, str(HERE / "odd_server.py"), str(home.folder), json.dumps({"late": str(begin)})])
    first = tool.send("tools/call", name="search_memory", arguments={"query": "lamp"})
    listening = tool.send("subscriptions/listen", id_="open", notifications={})
    tool.write({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": first, "reason": "the user has gone on"}})
    tool.write({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": listening}})
    tool.ask("tools/list")                 # one line after the other: it has read that
    begin.touch()
    tool.call("search_memory", query="lamp")
    assert tool.end() == "" and json.dumps(first) not in tool.answers and '"open"' not in tool.answers
    assert [m["params"]["_meta"] for m in tool.all if m.get("method") == "notifications/subscriptions/acknowledged"] == [{"io.modelcontextprotocol/subscriptionId": "open"}]


SAVE = {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "store_memory", "arguments": {"text": "It came in a bundle.", "source_ref": "chat"}}}


@pytest.mark.parametrize("change", [{"jsonrpc": "1.0"}, {"jsonrpc": None}, {"id": None}, {"id": True}, {"id": [1]}, {"method": 5}, None])
def test_I10_in_a_bundle_a_message_is_looked_at_as_it_is_alone(tool, home, change):
    bad = {**SAVE, "id": 7, **change} if change else 5
    tool.write(bad)
    tool.write([bad, {"jsonrpc": "2.0", "id": "ping", "method": "ping"}])
    with tool.arrived:
        assert tool.arrived.wait_for(lambda: len(tool.all) == 2, 20), tool.all
    alone, (together, ping) = tool.all
    assert alone == together and alone["error"]["code"] == -32600 and ping == {"jsonrpc": "2.0", "id": "ping", "result": {}}
    tool.end()
    assert not Path(home.database).exists()


def test_I10_bundles_that_say_nothing(tool):
    tool.write([])
    assert tool.wait(None)["error"]["code"] == -32600
    tool.write([{"jsonrpc": "2.0", "method": "notifications/initialized"}, {"jsonrpc": "2.0", "id": 5, "result": {}}])
    assert tool.ask("tools/list")["result"]["tools"] and len(tool.all) == 2


@pytest.mark.parametrize("params", [[1], [], "x", 5, None, {}, {"requestId": [1]}, {"requestId": {"a": 1}}])
def test_I10_a_notification_that_is_wrong_ends_nothing(tool, params):
    for m in ({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": params}, {"jsonrpc": "2.0", "method": "notifications/other", "params": params}):
        tool.write(m)
        tool.write([m])
    tool.write(b"[" * 200_000)
    assert tool.ask("tools/list")["result"]["tools"] and [m["error"]["code"] for m in tool.all if "error" in m] == [-32700]


def test_I10_one_of_a_bundle_is_given_up(home):
    """The one that runs is not answered, the one whose turn has not come is not begun, and the third is not touched."""
    out, asked, begun, go = [], [], threading.Event(), threading.Event()
    line = mcp.Connector(home, "test", out.append)

    def slow(op, args):
        asked.append(args["text"])
        begun.set()
        assert go.wait(20)
        return {"id": args["text"]}
    line._ask = slow
    line.receive(json.dumps([{**SAVE, "id": i, "params": {"name": "store_memory", "arguments": {"text": t, "source_ref": "c"}}} for i, t in ((1, "one"), ("1", "two"), (3, "three"))]).encode())
    assert begun.wait(20)
    for i in (1, 3):
        line.receive(json.dumps({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": i}}).encode())
    go.set()
    line.close()
    answers, = map(json.loads, out)
    assert [a["id"] for a in answers] == ["1"] and asked == ["one", "two"]


def test_a_save_that_has_begun_is_finished_when_the_tool_ends(home, tmp_path):
    begin = tmp_path / "the server may begin"
    tool = Tool(home, command=[sys.executable, str(HERE / "odd_server.py"), str(home.folder), json.dumps({"late": str(begin)})])
    tool.send("tools/call", name="store_memory", arguments={"text": "The last thing that was said.", "source_ref": "chat"})
    tool.process.stdin.close()
    time.sleep(1)                          # long enough to end, for one that does not wait; a slower computer changes nothing
    assert tool.process.poll() is None
    begin.touch()
    tool.end()
    with contextlib.closing(sqlite3.connect(home.database)) as db:
        assert db.execute("SELECT text FROM note").fetchall() == [("The last thing that was said.",)]


def test_nothing_else_gets_between_the_messages(home):
    """A library that prints would break the protocol."""
    code = ("import sys; from memdepot import mcp; real = mcp.Connector._do\n"
            "def loud(self, *a): print('hello from a library'); return real(self, *a)\n"
            "mcp.Connector._do = loud; sys.exit(mcp.main(sys.argv[1], 'x'))")
    done = subprocess.run([sys.executable, "-c", code, str(home.folder)], input=b'{"jsonrpc": "2.0", "id": 1, "method": "ping"}\n', capture_output=True, timeout=30)
    assert json.loads(done.stdout) == {"jsonrpc": "2.0", "id": 1, "result": {}} and b"hello" in done.stderr


# ------------------------------------------------------------------ the three tools
def test_what_a_tool_reads(tool):
    first = tool.call("store_memory", text="Deploy on Fridays.", source_ref="chat", decision_key="deploy.day", project="shop")
    tool.call("store_memory", text="Deploy on Tuesdays.", source_ref="chat", decision_key="deploy.day", project="shop")
    old = tool.call("store_memory", text="# Printer\n\n- It is on port 9100\n- It needs black ink", source_ref="notes.md")
    tool.call("store_memory", text="The printer is on port 631 now.", source_ref="chat", replaces=[old["facts"][0]])
    said = tool.call("search_memory", query="deploy day", k=1)
    result, = said["results"]
    assert result["facts"][0]["text"] == "Deploy on Tuesdays." and result["support"] == "unchecked" and "say so" in said["next"]["unchecked"]
    assert set(result) == {"id", "facts", "project", "decision_key", "since", "saved_by", "source_ref", "support"} and "score" not in result
    whole = tool.call("read_memory", id=result["id"])
    assert [v["text"] for v in whole["versions"]] == ["Deploy on Fridays.", "Deploy on Tuesdays."] and whole["versions"][0]["id"] == first["id"]
    assert "until" in tool.call("read_memory", id=old["id"])["facts"][0]
    assert tool.call("search_memory", query="deploy day", as_of="2020-01-01")["next"].startswith("Nothing was found")
    assert "zebra" not in json.dumps(tool.call("search_memory", query="zebra crossing"))


def test_long_memories_come_in_parts(tool):
    text = "\n".join(f"- line {i} says that the lamp hangs in room {i}" for i in range(1500))
    note = tool.call("store_memory", text=text, source_ref="chat")["id"]
    first = tool.call("read_memory", id=note)
    assert first["parts"] > 1 and len(first["facts"]) == mcp.FACTS and "more_facts" in first
    assert "".join(tool.call("read_memory", id=note, part=i + 1)["text"] for i in range(first["parts"])) == text
    assert "parts" in tool.refused("read_memory", id=note, part=99)
    one = tool.call("store_memory", text="word " * 1500, source_ref="chat", facts=None)["id"]
    hit = next(r for r in tool.call("search_memory", query="word")["results"] if r["id"] == one)
    assert hit["facts"][0]["text"].endswith("read_memory has all of it)") and len(hit["facts"][0]["text"]) < 2100


def test_a_mistake_of_the_model_is_explained(tool):
    assert "'source_ref' is missing" in tool.refused("store_memory", text="x")
    assert "'when' is not an argument" in tool.refused("search_memory", query="x", when="now")
    assert "k is a number" in tool.refused("search_memory", query="x", k="five")
    assert "memory id" in tool.refused("read_memory", id="1")
    assert "Read the decision first" in [tool.call("store_memory", text="Blue.", source_ref="c", decision_key="k", valid_from="2026-12-01T00:00:00Z"),
                                         tool.refused("store_memory", text="Red.", source_ref="c", decision_key="k", valid_from="2026-12-01T00:00:00Z")][1]


def test_a_tool_cannot_do_what_is_for_people(home, tool):
    note = tool.call("store_memory", text="It stays.", source_ref="chat")["id"]
    for name in ("forget", "forget_plan", "purge", "purge_plan", "unforget", "stop", "decisions", "trashed"):
        assert tool.ask("tools/call", name=name, arguments={"id": note})["error"]["code"] == -32602
    assert {op for op, _ in mcp.CALLS.values()} == {"search", "save", "read"}
    assert tool.call("read_memory", id=note)["text"] == "It stays."


def test_another_database_while_the_tool_runs(home, tool, tmp_path):
    """`memdepot setup --database`: nobody has to start the tools again."""
    first = tool.call("store_memory", text="In the first place.", source_ref="chat")["id"]
    Client(home, "x").ask("stop")
    files.private_folder(tmp_path / "other")
    home.keep(database=str(tmp_path / "other/memory.db"))
    second = tool.call("store_memory", text="In the second place.", source_ref="chat")["id"]
    assert [r["id"] for r in tool.call("search_memory", query="place")["results"]] == [second]
    Client(home, "x").ask("stop")
    home.keep(database=None)
    assert tool.call("read_memory", id=first)["text"] == "In the first place."


def test_the_queue_of_one_tool(home):
    """More at once than there are connections: all are answered."""
    tool = Tool(home)
    asked = [tool.send("tools/call", name="store_memory", arguments={"text": f"Thing number {i}.", "source_ref": "chat"}) for i in range(40)]
    assert len({json.loads(tool.wait(i)["result"]["content"][0]["text"])["id"] for i in asked}) == 40
    tool.end()


def test_the_connector_ends_by_a_signal(home):
    tool = Tool(home)
    tool.ask("tools/list")
    tool.process.send_signal(signal.SIGTERM)
    assert tool.process.wait(10) != 0
