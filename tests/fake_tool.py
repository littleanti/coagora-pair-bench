"""A small stand-in for the tool: ``web`` with one turn at a time or parallel ones, and ``join``.

Takes the options that the harness gives to the real one, asks the (scripted) model over the same way, runs its shell
commands, and leaves the records that the harness reads. With ``FAKE_OLD=1`` it takes no notice of ``join``, like a
build that does not have it; with ``FAKE_SHORT=1`` a joined message is never read by the turn that it was sent into;
with ``FAKE_EARLY=1`` the room says that early answers are on, whatever it was told; with ``FAKE_UNPINNED=1`` it leaves
the ``request_fields`` of the model's entry out of its requests.
"""

from __future__ import annotations

import itertools
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = int(sys.argv[sys.argv.index("--port") + 1])
PARALLEL = "--concurrency-contract" in sys.argv
EARLY = {"off": False, "plain": "plain"}.get(" ".join(sys.argv).partition("--early-answers ")[2].split(" ")[0], True)
RECORDS = Path(os.environ["AGENT_CLI_SESSIONS_DIR"]) / "1"
SERVER = json.loads((Path(os.environ["HOME"]) / ".agent-cli" / "config.json").read_text())["endpoints"]["bench"]
MODELS = json.loads((Path(os.environ["HOME"]) / ".agent-cli" / "models.json").read_text())["endpoints"]["bench"]["models"]
FIELDS = {} if "FAKE_UNPINNED" in os.environ else MODELS[SERVER["default_model"]].get("request_fields", {})
RECORDS.mkdir(parents=True)

changed = threading.Condition(threading.RLock())
events: list[tuple[str, str]] = []
names: dict[str, str] = {}
numbers = itertools.count(1)
said: list[dict] = []  # one conversation for everybody
turns: dict[str, dict] = {}  # the open ones: {"owner", "waiting": [request, ...]}


def emit(event: str, data: dict) -> None:
    with changed:
        events.append((event, json.dumps({**data, "ts": time.time()})))
        changed.notify_all()


def write(name: str, row: dict) -> None:
    with changed, open(RECORDS / name, "a", encoding="utf-8") as f:
        f.write(json.dumps({"timestamp": datetime.now(timezone.utc).isoformat(), **row}) + "\n")


write("concurrency.jsonl", {"event": "room", "early_answers": EARLY or "FAKE_EARLY" in os.environ})


def phase(what: str, request: dict, turn: str = "", **more) -> None:
    who = {"person": request["name"]} if PARALLEL else {}
    here = {"turn": turn} if turn and PARALLEL else {}
    row = {"event": "turn", "phase": what, "request": request["id"], "conn": request["conn"], **who, **here, **more}
    write("concurrency.jsonl", {**row, "mono_ms": time.monotonic() * 1000})


def ask_model(turn: dict, items: list[dict]) -> tuple[str, dict]:
    lines = [f'[{r["id"]}] ({r["name"]}) "{r["text"][:60]}"' for r in items]
    block = f"## Your turn\nThis turn answers:\n[{items[0]['name']}]: \"...\"\n" if PARALLEL else ""
    title = "## Open Items" + (" — close each one when it is ready" if EARLY is True and len(items) > 1 else "")
    with changed:
        messages = [*said, {"role": "user", "content": block + title + "\n" + "\n".join(lines)}]
    body = json.dumps({"model": SERVER["default_model"], "messages": messages, **FIELDS}).encode()
    call = urllib.request.Request(f"{SERVER['base_url']}/chat/completions", body, {"Content-Type": "application/json"})
    begun = time.monotonic()
    with urllib.request.urlopen(call) as answer:
        data = json.load(answer)
    ms = (time.monotonic() - begun) * 1000
    # As if it had taken a second to write; the harness reads the speed of the server from these.
    write("turns.jsonl", {"llm_ms": ms + 1000, "ttft_ms": ms, "output_tokens": 100, "input_tokens": 10})
    words, _, ops = data["choices"][0]["message"]["content"].partition("\n")
    return words, json.loads(ops)[0]


def work(turn_id: str) -> None:
    turn = turns[turn_id]
    here = {"turn_id": turn_id} if PARALLEL else {}
    items: list[dict] = []
    first = True
    if PARALLEL:
        emit("scope_start", {"kind": "turn", "task_id": turn_id, "agent": f"main · {turn_id} · {turn['owner']}", **here})
    emit("worker_state", state())
    while True:
        with changed:
            fresh = [r for r in turn["waiting"] if first or not (r["joins"] and os.environ.get("FAKE_SHORT"))]
            turn["waiting"] = [r for r in turn["waiting"] if r not in fresh]
            if not fresh and not items:
                if PARALLEL:
                    emit("scope_end", {"kind": "turn", "task_id": turn_id})
                del turns[turn_id]
                for request in turn["waiting"]:  # not read: it goes to its sender's own turn
                    take(request)
                if not turns:
                    emit("worker_state", state())
                return
        for request in fresh:
            items.append(request)
            with changed:
                said.append({"role": "user", "content": f"[{request['name']}]: {request['text']}"})
            phase("dispatch", request, turn_id, joined=not first)
            emit("user_message", {"content": request["text"], "author": request["name"], **here})
        first = False
        try:
            words, op = ask_model(turn, items)
        except urllib.error.HTTPError as e:
            emit("turn_error", {"content": f"LLM call failed: {e.code} Client Error", **here})
            items = []
            continue
        for request in fresh:
            phase("first_token", request, turn_id, kind="text")
        with changed:
            said.append({"role": "assistant", "content": words})
        if op["action"] == "complete":
            done = [r for r in items if r["id"] in op["answers"]]
            items = [r for r in items if r not in done]
            answered = [{"id": r["id"], "author": r["name"]} for r in done]
            emit("assistant_turn", {"thought": words, "final": op["result"], "requests": answered, **here})
            for request in done:
                phase("complete", request, turn_id)
            continue
        emit("assistant_turn", {"thought": words, "action": {"tool_name": "shell", "tool_input": op["command"]}, **here})
        done = subprocess.run(["sh", "-c", op["command"]], capture_output=True, text=True)
        emit("observation", {"tool_name": "shell", "content": done.stdout + done.stderr, "success": done.returncode == 0, **here})


def take(request: dict) -> None:
    """Under the lock: to the sender's open turn (or, one at a time, to the open one), or into a new one."""
    turn = next((t for t in turns.values() if not PARALLEL or t["owner"] == request["name"]), None)
    if turn:
        turn["waiting"].append({**request, "joins": False})
        return
    turn_id = f"t-{next(numbers)}"
    turns[turn_id] = {"owner": request["name"], "waiting": [{**request, "joins": False}]}
    threading.Thread(target=work, args=(turn_id,), daemon=True).start()


def state() -> dict:
    return {"busy": bool(turns), **({"active_turns": len(turns)} if PARALLEL else {})}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def reply(self, value: dict, status: int = 200) -> None:
        self.send_response(status)
        self.end_headers()
        self.wfile.write(json.dumps(value).encode())

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if "nickname" in self.path:
            names[body["conn_id"]] = body["name"]
        if "/api/input" not in self.path:
            return self.reply({"ok": True})
        join = None if os.environ.get("FAKE_OLD") else body.get("join")
        with changed:
            if join is not None and join not in turns:
                return self.reply({"detail": "no such open turn"}, 409)
            request = {"id": f"u-{next(numbers)}", "name": names[body["conn_id"]], "conn": body["conn_id"], "text": body["content"]}
            phase("enqueue", request)
            if join is None:
                take(request)
            else:
                turns[join]["waiting"].append({**request, "joins": True})
        self.reply({"accepted": True})

    def do_GET(self) -> None:
        if "/api/stream" not in self.path:
            return self.reply({"status": "ok"})
        self.send_response(200)
        self.end_headers()
        self.push("worker_state", json.dumps(state()))
        with changed:
            conn_id = f"c{next(numbers)}"
        self.push("identity", json.dumps({"conn_id": conn_id}))
        sent = 0
        while True:
            with changed:
                changed.wait_for(lambda sent=sent: len(events) > sent, 5)
                fresh = events[sent:]
            for event, data in fresh:
                self.push(event, data)
            sent += len(fresh)

    def push(self, event: str, data: str) -> None:
        self.wfile.write(f"event: {event}\r\ndata: {data}\r\n\r\n".encode())
        self.wfile.flush()


ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
