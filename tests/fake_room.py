"""A stand-in for the tool's ``web`` command with one scripted misbehaviour. argv: scenario, port."""

from __future__ import annotations

import json
import os
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCENARIO, PORT = sys.argv[1], int(sys.argv[2])
log: list[tuple[str, dict]] = []
state = {"streams": 0, "refuse": False, "cut": 0, "name": "?"}
changed = threading.Condition()


def emit(event: str, data: dict) -> None:
    with changed:
        log.append((event, data))
        changed.notify_all()


def on_input() -> None:
    if SCENARIO == "crash":
        os._exit(3)
    if SCENARIO == "killed":
        os.kill(os.getpid(), signal.SIGKILL)
    if SCENARIO in ("gone", "blip"):  # every stream breaks; "gone" never lets anyone back in
        with changed:
            state["refuse"] = SCENARIO == "gone"
            state["cut"] += 1
            changed.notify_all()
    if SCENARIO in ("answer", "blip"):
        time.sleep(0.5)
        who = state["name"]
        emit("worker_state", {"busy": True})
        emit("user_message", {"content": "x", "author": who})
        emit("assistant_turn", {"turn": 1, "final": "ok", "requests": [{"id": "u-1", "author": who}]})
        emit("worker_state", {"busy": False})
    if SCENARIO == "background":  # the turn ends on "wait"; the end of the job opens another one
        who = state["name"]
        emit("worker_state", {"busy": True})
        emit("user_message", {"content": "x", "author": who})
        emit("jobs", {"count": 1, "list": [{}]})
        emit("worker_state", {"busy": False})
        time.sleep(2)
        emit("jobs", {"count": 0, "list": []})
        time.sleep(0.2)
        emit("worker_state", {"busy": True})
        emit("assistant_turn", {"turn": 9, "final": "ok", "requests": [{"id": "u-1", "author": who}]})
        time.sleep(0.5)
        emit("worker_state", {"busy": False})


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def reply(self, value: dict) -> None:
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(value).encode())

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if "nickname" in self.path:
            state["name"] = body["name"]
        self.reply({"accepted": True})
        if "/api/input" in self.path:
            threading.Thread(target=on_input).start()

    def do_GET(self) -> None:
        if "/api/stream" not in self.path:
            return self.reply({"status": "ok"})
        if state["refuse"]:
            return self.send_error(503)
        self.send_response(200)
        self.end_headers()
        state["streams"] += 1
        sent, cut = 0, state["cut"]
        self.push("worker_state", {"busy": False})  # a room says first how it stands
        self.push("identity", {"conn_id": f"c{state['streams']}"})
        while state["cut"] == cut:
            with changed:
                fresh = log[sent:]
                if not fresh:
                    changed.wait(0.2)
            for event, data in fresh:
                self.push(event, data)
            sent += len(fresh)

    def push(self, event: str, data: dict) -> None:
        self.wfile.write(f"event: {event}\r\ndata: {json.dumps(data)}\r\n\r\n".encode())
        self.wfile.flush()


ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
