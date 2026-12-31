"""The extra model calls of ``serial-load``, against a small model server."""

from __future__ import annotations

import json
import runpy
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from local import ACCESS as ROOM_ACCESS
from local import ended, model_server
from test_hosted import PAIRS, TestLab
from test_path import Clock

from pairbench import costs, load, store
from pairbench.load import Load
from pairbench.relay import Relay
from pairbench.settings import SERIAL, UsageError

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
            time.sleep(state.get("silent_s", 0))
            seen.append({**body, "auth": self.headers["Authorization"], "path": self.path, "at": time.monotonic()})
            if state.get("status"):
                self.send_response(state["status"])
                self.send_header("Retry-After", state.get("retry_after", ""))
                self.send_header("Content-Length", "0")
                return self.end_headers()
            self.send_response(200)
            if state.get("breaks"):
                self.send_header("Content-Length", "1000")
            self.end_headers()
            for _ in range(int(state.get("drips_s", 0) / 0.05)):  # an answer without an end of a line
                time.sleep(0.05)
                try:
                    self.wfile.write(b":")
                except OSError:
                    return
            state["gone"] = not_there = threading.Event()
            for _ in range(int(state.get("wait_s", 0) / 0.05)):
                time.sleep(0.05)
                try:
                    self.wfile.write(b'data: {"choices": []}\n\n')
                except OSError:
                    not_there.set()
                    return
            if state.get("error"):
                error = {"message": "Insufficient Memory", "type": "server_error", "code": state["error"]}
                self.wfile.write(f"data: {json.dumps({'error': error})}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")
                return
            words = len(body["messages"][0]["content"].split())
            usage = {"prompt_tokens": 2 * words, "completion_tokens": body["max_tokens"]}
            who = {"provider": state["provider"]} if "provider" in state else {}
            usage |= {"cost": 0.5} if who else {}
            self.wfile.write(f"data: {json.dumps({**who, 'choices': [], 'usage': usage})}\n\ndata: [DONE]\n\n".encode())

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


def test_the_extra_calls_carry_the_fields_of_the_tools_requests_and_are_written_down(server, recorded):
    relay, seen, state = server
    recorded([10, 25, 0])
    calls: list[dict] = []
    fields = {"provider": {"only": ["baidu"], "allow_fallbacks": False}, "reasoning": {"enabled": False}, "max_tokens": 1}
    relay = Relay({**relay.access, "server": {"provider": "baidu"}}, "label", fields, ended(calls))
    state["provider"] = "Baidu"
    extra = Load(relay, "x")
    extra.begin()
    until(lambda: len(seen) >= 3)
    made = extra.calls()
    assert all(s["provider"] == fields["provider"] and s["reasoning"] == {"enabled": False} for s in seen)
    assert {s["max_tokens"] for s in seen} == {25}  # its size is its own
    assert len(calls) == len(made) and {c["kind"] for c in calls} == {"extra"} and calls[0]["cost"] == made[0]["tokens"]["cost"] == 0.5
    assert relay.strays == []
    # Another provider: the run is lost, and no further call is made.
    state["provider"] = "Novita"
    extra = Load(relay, "x")
    extra.begin()
    until(lambda: bool(relay.strays))
    extra._thread.join(5)
    assert not extra._thread.is_alive() and len(extra.calls()) == 1
    assert relay.counts()["strays"] == ["an answer came from the provider Novita, not from baidu"]


@pytest.mark.parametrize("asked_for, waits", [("2", 2), ("Wed, 21 Oct 2026 07:28:00 GMT", 1), ("", 1)])
def test_after_a_refused_call_it_waits_as_long_as_the_server_asks_for(server, recorded, asked_for, waits):
    relay, seen, state = server
    recorded([10, 25, 0])
    state |= {"status": 429, "retry_after": asked_for}
    extra = Load(relay, "x")
    extra.begin()
    until(lambda: len(seen) >= 2)
    extra.end()
    assert waits <= seen[1]["at"] - seen[0]["at"] < waits + 0.9


def test_calls_of_one_size_leave_together_and_their_waiting_counts(server):
    relay, seen, state = server
    calls: list[dict] = []
    fields = {"provider": {"only": ["baidu"], "allow_fallbacks": False}}
    relay = Relay({**relay.access, "server": {"provider": "baidu"}}, "label", fields, ended(calls))
    state |= {"provider": "Baidu", "wait_s": 0.5}
    three = load.together(relay, 3)
    assert len(three) == len(seen) == 3 and max(s["at"] for s in seen) - min(s["at"] for s in seen) < 0.3
    assert {(s["max_tokens"], len(s["messages"][0]["content"].split())) for s in seen} == {(219, 3138 + 31)}
    assert all(s["provider"] == fields["provider"] for s in seen) and len({s["messages"][0]["content"] for s in seen}) == 3
    assert all(0.5 <= c["seconds"] < 1.5 and (c["refused"], c["failure"], c["output"]) == (0, "", 219) for c in three)
    assert [(c["kind"], c["provider"], c["cost"]) for c in calls] == [("block", "Baidu", 0.5)] * 3
    # Refused once: the whole time has the wait that the server asks for.
    state |= {"status": 429, "retry_after": "1"}
    threading.Timer(0.5, lambda: state.pop("status")).start()
    (alone,) = load.together(relay, 1)
    assert alone["refused"] == 1 and 1.5 <= alone["seconds"] < 2.5 and alone["failure"] == ""
    state |= {"status": 503}
    failed, before = load.together(relay, 1)[0], len(seen)
    assert failed["failure"] == "HTTP 503" and failed["seconds"] < 1 and load.counts_as(failed) == 120
    assert load.counts_as(alone) == alone["seconds"] and len(seen) == before == 6  # not made again


def test_small_calls_that_are_all_reasoning_are_whole():
    """A model that thinks first has no token left for words: neither in the call before a run nor in those before a block."""
    calls: list[dict] = []
    access = {**model_server({}, provider="Baidu"), "server": {"provider": "baidu", "spending_limit": 30}}
    relay = Relay(access, "label", {"provider": {"only": ["baidu"]}, "reasoning": {"effort": "high"}}, ended(calls))
    relay.preflight()
    made = load.together(relay, 2)
    assert access["api_key"] == ROOM_ACCESS["api_key"] and relay.strays == []
    assert [(c["kind"], c["output"], c["reasoning"], c["failure"]) for c in calls] == [("check", 16, 16, ""), *[("block", 219, 219, "")] * 2]
    assert [(c["failure"], c["output"], load.counts_as(c) == c["seconds"]) for c in made] == [("", 219, True)] * 2


@pytest.mark.parametrize("silence", [{"silent_s": 6}, {"wait_s": 30}, {"drips_s": 6}])  # not a word, empty ones, or one without an end
def test_a_silent_server_does_not_hold_up_a_block(server, monkeypatch, silence):
    relay, _, state = server
    monkeypatch.setattr(load, "ANSWER_S", 1.0)
    calls: list[dict] = []
    state |= silence
    begun = time.monotonic()
    two = load.together(Relay(relay.access, "label", None, ended(calls)), 2)
    assert time.monotonic() - begun < 4 and [c["failure"] for c in two] == ["no whole answer in 1 s"] * 2
    assert [(c["failure"], c["abandoned"]) for c in calls] == [("no whole answer in 1 s", True)] * 2


@pytest.mark.parametrize(
    "status, asked_for, pauses",
    [
        (429, "", [2, 4, 8, 16, 32]),  # 62 s; 64 more are too many
        (429, "50", [50, 50]),
        (429, "0", [1] * 119),  # not at once, and more often than the tool would do it
        (429, "500", []),
        (529, "", [2, 4, 8, 16, 32]),
        (503, "", None),  # not made again
    ],
)
def test_the_waits_of_a_call_before_a_block_never_go_beyond_its_time(server, monkeypatch, status, asked_for, pauses):
    relay, seen, state = server
    monkeypatch.setattr(load, "time", instead := Clock())
    state |= {"status": status, "retry_after": asked_for}
    (call,) = load.together(relay, 1)
    assert instead.pauses == (pauses or []) and call["refused"] == (0 if pauses is None else len(pauses) + 1) and len(seen) == len(pauses or []) + 1
    assert (call["failure"], call["seconds"], load.counts_as(call)) == (f"HTTP {status}", sum(pauses or []), 120)


def test_an_answer_after_a_refusal_has_the_rest_of_the_time(server, monkeypatch):
    relay, _, state = server
    monkeypatch.setattr(load, "ANSWER_S", 2.0)
    state |= {"status": 429, "retry_after": "1"}
    threading.Timer(0.5, lambda: (state.update(wait_s=30), state.pop("status"))).start()
    (call,) = load.together(relay, 1)
    assert (call["refused"], call["failure"]) == (1, "no whole answer in 2 s") and 1.9 < call["seconds"] < 2.6


@pytest.mark.parametrize("answer, code", [({"status": 401}, 401), ({"status": 402}, 402), ({"status": 403}, 403), ({"error": 402}, 402)])
def test_a_refusal_for_the_key_or_the_money_stops_the_command_before_a_block(server, tmp_path, monkeypatch, answer, code):
    """It says nothing about speed. The one alone is answered, then the two at once are refused."""
    relay, seen, state = server
    lab, key = TestLab(tmp_path / "deepseek"), ("deepseek", *PAIRS[0], SERIAL, 1)
    lab.folder.mkdir()
    lab.access |= relay.access
    state["provider"] = "Baidu"
    real = load.together
    monkeypatch.setattr(load, "together", lambda relay, count: (state.update(answer if count == 2 else {}), real(relay, count))[1])
    with pytest.raises(UsageError, match=rf"the calls before a block: .* because of the key or the money \(HTTP {code}\)"):
        lab.before(key)
    assert len(seen) == 3 and not (lab.folder / "blocks.jsonl").exists()
    assert costs.spent(tmp_path).known == 0.5  # what was answered has been paid
    for name in answer:
        state.pop(name)
    monkeypatch.setattr(load, "together", real)  # it was put right, and the study goes on
    lab.before(key)
    (block,) = store.read(lab.folder / "blocks.jsonl")[0]
    assert len(seen) == 3 + 6 and block["whole"] and not any(c["failure"] for calls in block["groups"].values() for c in calls)
    assert costs.spent(tmp_path).known == 7 * 0.5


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
