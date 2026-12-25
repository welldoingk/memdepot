"""A service that checks results, on this computer. It says of a piece what `says` makes of its text, and keeps all it has been sent."""
from __future__ import annotations

import json
import socketserver
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Server(ThreadingHTTPServer):
    """The usual one asks for the name of this computer when it starts. On a Mac without an answer to that it takes 35 seconds."""

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address


class FakeService:
    def __init__(self):
        self.says = lambda text: 0.1       # text of a piece -> probability that it answers
        self.answer = None                 # (request, number) -> (status, body or bytes, headers), or None for the usual one
        self.delay = 0.0
        self.sent: list[dict] = []         # path, headers, body
        self.lock = threading.Lock()
        me = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.do_POST()

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                with me.lock:
                    me.sent.append({"path": self.path, "headers": dict(self.headers), "body": json.loads(raw) if raw else None})
                    n = len(me.sent)
                time.sleep(me.delay)
                status, body, headers = me.answer and me.answer(me.sent[n - 1]["body"], n) or (200, me.usual(me.sent[n - 1]["body"]), {})
                raw = body if isinstance(body, bytes) else json.dumps(body).encode()
                try:
                    self.send_response(status)
                    for name, value in {"Content-Length": str(len(raw)), **headers}.items():
                        self.send_header(name, value)
                    self.end_headers()
                    self.wfile.write(raw)
                except OSError:            # nobody waits any more
                    pass
        self.server = Server(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def usual(self, body: dict) -> dict:
        out = {}
        for name, q in body["questions"].items():
            if q["type"] == "noul":
                out[name] = {"type": "noul", "noul": self.says(q["instructions"]["memory"]["text"])}
            else:
                share = {k: self.says(p["text"]) for k, p in q["criteria"].items()}
                out[name] = {"type": "choice", "probabilities": {k: v / (sum(share.values()) or 1) for k, v in share.items()}}
        return {"answers": out, "usage": {"input_tokens": 1000, "output_tokens": 10}}

    def pieces(self) -> list[dict]:
        """Every piece of a memory that has come, in the first questions."""
        return [q["instructions"]["memory"] for s in self.sent for q in s["body"]["questions"].values() if q["type"] == "noul"]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
