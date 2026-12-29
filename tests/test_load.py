"""The extra model calls of ``serial-load``, against a small model server."""

from __future__ import annotations

import json
import runpy
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from pairbench import load
from pairbench.load import Load
from pairbench.relay import Relay

STUDY = Path(__file__).parents[1] / "study-mixed"
ACCESS = {"api_key": "sk-fake-3f9a1c77d2", "model": "vendor/secret"}


@pytest.fixture
def server():
    """Answers with ``max_tokens`` tokens after ``wait_s``; two tokens in a word, as another tokenizer might count."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append({**body, "auth": self.headers["Authorization"], "path": self.path, "at": time.monotonic()})
            if state.get("status"):
                return self.send_error(state["status"])
            self.send_response(200)
            if state.get("breaks"):
                self.send_header("Content-Length", "1000")
            self.end_headers()
            state["gone"] = not_there = threading.Event()
            for _ in range(int(state.get("wait_s", 0) / 0.05)):
                time.sleep(0.05)
                try:
                    self.wfile.write(b'data: {"choices": []}\n\n')
                except OSError:
                    not_there.set()
                    return
            if state.get("error"):
                self.wfile.write(b'data: {"error": {"message": "Insufficient Memory", "type": "server_error"}}\n\n')
                self.wfile.write(b"data: [DONE]\n\n")
                return
            words = len(body["messages"][0]["content"].split())
            usage = {"prompt_tokens": 2 * words, "completion_tokens": body["max_tokens"]}
            self.wfile.write(f"data: {json.dumps({'choices': [], 'usage': usage})}\n\ndata: [DONE]\n\n".encode())

    seen: list[dict] = []
    state: dict = {}
    there = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    there.daemon_threads = True
    threading.Thread(target=there.serve_forever, daemon=True).start()
    relay = Relay({**ACCESS, "base_url": f"http://127.0.0.1:{there.server_address[1]}/v1"}, "label")
    yield relay, seen, state
    there.shutdown()
    there.server_close()


@pytest.fixture
def recorded(tmp_path, monkeypatch):
    def write(*calls: list) -> None:
        (tmp_path / "calls.json").write_text(json.dumps({"calls": calls}))
        monkeypatch.setattr(load, "RECORDED", tmp_path / "calls.json")

    return write


def until(is_so, seconds: float = 10) -> None:
    end = time.monotonic() + seconds
    while not is_so() and time.monotonic() < end:
        time.sleep(0.01)
    assert is_so()


def test_calls_have_the_recorded_sizes_and_pauses_and_new_text(server, recorded):
    relay, seen, _ = server
    recorded([3000, 40, 0.2])
    extra = Load(relay, "a pair")
    extra.begin()
    extra.begin()  # one at a time, also if it is said twice
    until(lambda: len(seen) >= 5)
    calls = extra.calls()
    assert {(s["path"], s["model"], s["auth"], s["max_tokens"], s["stream"]) for s in seen} == {
        ("/v1/chat/completions", "vendor/secret", f"Bearer {ACCESS['api_key']}", 40, True)
    }
    assert all(b["at"] - a["at"] >= 0.2 for a, b in zip(seen, seen[1:], strict=False))
    assert len({s["messages"][0]["content"][:32] for s in seen}) == len(seen)
    # The first text is too long for this tokenizer, the next ones are not.
    assert calls[0]["tokens"]["input"] > 5900 and all(abs(c["tokens"]["input"] - 3000) < 150 for c in calls[1:4])
    assert all(c["asked"] == {"input": 3000, "output": 40} and c["tokens"]["output"] == 40 for c in calls[:4])
    assert not any(c["failure"] for c in calls) and all(c["begun"] <= c["ended"] for c in calls)
    count = len(seen)
    time.sleep(0.5)
    assert len(seen) == count  # nothing goes on
    # The room's own numbers do not contain them.
    assert relay.counts()["tokens"]["calls"] == 0 and relay.counts()["model_failures"] == []


def test_the_seed_decides_the_sizes(server):
    relay, seen, _ = server
    drawn = []
    for seed in ("one", "one", "two"):
        extra, before = Load(relay, seed), len(seen)
        extra.begin()
        until(lambda before=before: len(seen) >= before + 3, 60)
        drawn.append([c["asked"] for c in extra.calls()][:3])
    assert drawn[0] == drawn[1] != drawn[2]


def test_the_open_call_ends_at_the_server_too(server, recorded):
    relay, seen, state = server
    recorded([10, 10, 0])
    state["wait_s"] = 30
    extra = Load(relay, "x")
    extra.begin()
    until(lambda: bool(seen) and "gone" in state)
    begun = time.monotonic()
    extra.end()
    (call,) = extra.calls()
    assert call["cut"] and call["failure"] == "" and call["tokens"] == {} and time.monotonic() - begun < 5
    assert state["gone"].wait(5)
    extra.begin()  # over is over
    assert len(extra.calls()) == 1


@pytest.mark.parametrize(
    "trouble, failure",
    [
        ({"status": 503}, "HTTP 503"),
        ({"breaks": True}, "the answer broke off"),
        ({"error": True}, "HTTP 200, then a server error"),
    ],
)
def test_a_failure_is_written_down_and_the_next_call_comes_a_second_later(server, recorded, trouble, failure):
    relay, seen, state = server
    recorded([10, 10, 0])
    state.update(trouble)
    extra = Load(relay, "x")
    extra.begin()
    until(lambda: len(seen) >= 2)
    assert seen[1]["at"] - seen[0]["at"] >= 1
    assert extra.calls()[0]["failure"] == failure
    assert relay.outage(100) == "" and relay.latest == {}  # says nothing about the room's calls


def test_a_server_that_is_gone(recorded):
    recorded([10, 10, 0])
    extra = Load(Relay({**ACCESS, "base_url": "http://127.0.0.1:9/v1"}, "label"), "x")
    extra.begin()
    until(lambda: bool(extra._calls))
    assert extra.calls()[0]["failure"] == "connection failed (ConnectionRefusedError)"


def test_a_load_that_never_began(server):
    assert Load(server[0], "x").calls() == []


@pytest.mark.skipif(not (STUDY.parent / "study" / "raw.tar.xz").exists(), reason="without the study's archive")
def test_the_recorded_calls_are_those_of_the_study():
    made = runpy.run_path(str(STUDY / "calls.py"))["build"]()
    assert made == json.loads(load.RECORDED.read_text(encoding="utf-8"))
    assert len(made["calls"]) == 4355 and sum(c[2] is None for c in made["calls"]) == 2 * 115  # two turns in each run


def test_a_recorded_call_ends_before_its_tools_and_belongs_to_the_turn_that_wrote_last():
    def at(second: float) -> str:
        return f"2026-12-29T00:00:{second:09.6f}+00:00"

    def call(written: float, tool_ms: int, size: int) -> dict:  # each takes 4 s
        return {"timestamp": at(written), "llm_ms": 4000, "ttft_ms": 1000, "tool_ms": tool_ms, "input_tokens": size, "output_tokens": 9}

    def line(written: float, turn: str, kind: str) -> dict:
        return {"ts": at(written), "origin_turn": turn, "kind": kind, "role": "assistant" if kind == "action" else "user"}

    # The first turn: a call from 1 to 5 s and 3 s of tools, then calls from 8.5 to 12.5 and from 13 to 17 s. The answer
    # of the second one could not be read, so it left no line but the tool's reply. The other turn: one call, 6 to 10 s.
    rows = [call(8, 3000, 1), call(10, 0, 2), call(12.5, 0, 3), call(17, 0, 4)]
    history = [
        line(0.5, "t-1", "query"), line(8, "t-1", "action"), line(10.0001, "t-2", "action"), line(12.4, "t-2", "query"),
        line(12.5, "t-1", "observation"), line(17, "t-1", "action"),
    ]  # fmt: skip
    calls_of = runpy.run_path(str(STUDY / "calls.py"))["calls_of"]
    assert calls_of(rows, history) == [[1, 9, 3.5], [3, 9, 0.5], [4, 9, None], [2, 9, None]]
