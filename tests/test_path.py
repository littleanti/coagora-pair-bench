"""The way from a room to the model server: tunnel and relay against a scripted server. No Docker.

What the tool sees through them must be what it would see from the server itself, and no call may
wait for another one: the experiment measures how calls of two people overlap."""

from __future__ import annotations

import http.client
import json
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from email.utils import formatdate
from pathlib import Path
from types import SimpleNamespace

import pytest
from local import ended

from pairbench import relay as relay_module
from pairbench.inroom import tunnel
from pairbench.relay import Refused, Relay, with_cache_mark

ACCESS = {"api_key": "sk-fake-3f9a1c77d2", "model": "vendor/secret-model-id"}
HEAD = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"


class Server:
    """Takes any number of calls at once; ``answer(sock, body)`` plays the model server."""

    def __init__(self, answer, tls: ssl.SSLContext | None = None) -> None:
        self.answer, self.tls = answer, tls
        self.hung_up: list[float] = []
        self.raw: list[bytes] = []  # the bodies as they came
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self) -> None:
        while True:
            sock, _ = self._listener.accept()
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            threading.Thread(target=self._serve, args=(sock,), daemon=True).start()

    def _serve(self, sock: socket.socket) -> None:
        with self.tls.wrap_socket(sock, server_side=True) if self.tls else sock as sock:
            data = b""
            while b"\r\n\r\n" not in data:
                data += sock.recv(65536)
            head, _, body = data.partition(b"\r\n\r\n")
            length = int(head.lower().partition(b"content-length:")[2].split(b"\r\n")[0])
            while len(body) < length:
                body += sock.recv(65536)
            self.raw.append(body)
            self.answer(sock, json.loads(body))

    def wait_for_hang_up(self, sock: socket.socket) -> None:
        sock.settimeout(20)
        assert sock.recv(1) == b""
        self.hung_up.append(time.monotonic())


@pytest.fixture(params=["http", "https"])
def tls(request, tmp_path, monkeypatch):
    """None, or what a server at an ``https`` address needs, with a certificate that we trust."""
    if request.param == "http":
        return None
    if not shutil.which("openssl"):
        pytest.skip("openssl makes the certificate")
    key, certificate = tmp_path / "key.pem", tmp_path / "certificate.pem"
    command = "openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN=test -addext subjectAltName=IP:127.0.0.1"
    subprocess.run([*command.split(), "-keyout", key, "-out", certificate], check=True, capture_output=True)
    monkeypatch.setenv("SSL_CERT_FILE", str(certificate))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate, key)
    return context


def chunk(data: bytes) -> bytes:
    return b"%x\r\n%s\r\n" % (len(data), data)


@contextmanager
def way(server, log=None, named=None):
    """The room's end in its own process, as in a container; gives its port and the relay. ``named``: the server file."""
    scheme = "https" if server.tls else "http"
    relay = Relay({**ACCESS, "base_url": f"{scheme}://127.0.0.1:{server.port}/v1", "server": named}, "label", None, log)
    pipes = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE}
    room = subprocess.Popen([sys.executable, tunnel.__file__], **pipes)

    def write(data: bytes) -> None:
        room.stdin.write(data)
        room.stdin.flush()

    ours = tunnel.Tunnel(room.stdout.read, write, relay.serve)
    threading.Thread(target=ours.run, daemon=True).start()
    assert ours.ready.wait(10) and ours.port
    try:
        yield ours.port, relay
    finally:
        room.stdin.close()
        room.wait(10)
        room.stdout.close()


def call(port: int, body: dict) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    conn.request("POST", "/v1/chat/completions", json.dumps(body), {"Content-Type": "application/json"})
    return conn, conn.getresponse()


def test_calls_overlap_and_a_silent_one_holds_up_no_other():
    """Two streams of 25 events and a call that stays silent, all at once in one room."""

    def answer(sock, body) -> None:
        sock.sendall(HEAD + b"Transfer-Encoding: chunked\r\n\r\n")
        if body["n"] == "silent":
            return server.wait_for_hang_up(sock)
        for index in range(25):
            sock.sendall(chunk(f"data: {index} {time.monotonic()}\n\n".encode()))
            time.sleep(0.02)
        sock.sendall(b"0\r\n\r\n")

    server, arrived, late = Server(answer), {"a": [], "b": []}, {"a": [], "b": []}

    def read(name: str) -> None:
        for line in call(port, {"n": name})[1]:
            if line.strip():
                now = time.monotonic()
                arrived[name].append(now)
                late[name].append(now - float(line.split()[2]))

    with way(server) as (port, _):
        silent, _ = call(port, {"n": "silent"})
        threads = [threading.Thread(target=read, args=(name,)) for name in "ab"]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        silent.close()
    assert [len(arrived[name]) for name in "ab"] == [25, 25]
    assert max(arrived[n][0] for n in "ab") < min(arrived[n][-1] for n in "ab") - 0.3  # side by side
    for name in "ab":  # each event came when it was sent, not all of them at the end
        assert sorted(late[name])[12] < 0.02 and max(late[name]) < 0.25, late


@pytest.mark.parametrize("framing", ["chunked", "length", "close"])
def test_the_bytes_of_a_large_answer_are_exact(framing, tls):
    events = [f"data: {n} 가나다라 naïve 🙂 {'x' * (n * 37 % 3000)}\n\n" for n in range(2000)]
    whole = "".join(events).encode()

    def answer(sock, body) -> None:
        extra = {"chunked": b"Transfer-Encoding: chunked\r\n", "length": b"Content-Length: %d\r\n" % len(whole)}
        sock.sendall(HEAD + extra.get(framing, b"Connection: close\r\n") + b"\r\n")
        for at in range(0, len(whole), 1013):  # cuts through lines and through characters
            part = whole[at : at + 1013]
            sock.sendall(chunk(part) if framing == "chunked" else part)
        if framing == "chunked":
            sock.sendall(b"0\r\n\r\n")

    assert len(whole) > 2_000_000
    with way(Server(answer, tls)) as (port, relay):
        assert call(port, {})[1].read() == whole
    assert relay.failures == []


def test_only_the_model_id_changes_on_the_way():
    seen = []

    def answer(sock, body) -> None:
        seen.append(body["model"])
        text = json.dumps({"model": body["model"], "content": "a model: vendor/other"}).encode()
        sock.sendall(HEAD + b"Content-Length: %d\r\n\r\n" % len(text) + text)

    with way(Server(answer)) as (port, _):
        got = json.loads(call(port, {"model": "label"})[1].read())
    assert seen == [ACCESS["model"]] and got == {"model": "label", "content": "a model: vendor/other"}


@pytest.mark.parametrize("when", ["before the answer", "between two events"])
def test_a_call_that_the_tool_ends_ends_at_the_server_too(when, tls, capfd):
    """Also while the server says nothing: it must not go on generating for nobody."""

    def answer(sock, body) -> None:
        if when == "between two events":
            sock.sendall(HEAD + b"Transfer-Encoding: chunked\r\n\r\n" + chunk(b"data: 1\n\n"))
        waiting.set()
        server.wait_for_hang_up(sock)

    server, waiting = Server(answer, tls), threading.Event()
    with way(server) as (port, relay):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        conn.request("POST", "/v1/chat/completions", "{}")
        assert waiting.wait(10)
        if when == "between two events":
            assert conn.getresponse().readline() == b"data: 1\n"
        ended = time.monotonic()
        conn.close()
        for _ in range(100):
            if server.hung_up:
                break
            time.sleep(0.05)
        assert server.hung_up and server.hung_up[0] - ended < 1
        assert relay.failures == [] and relay.usage["unreported"] == 1
    assert "Traceback" not in capfd.readouterr().err


def test_when_the_room_is_gone_its_calls_end_at_the_server():
    def answer(sock, body) -> None:
        waiting.set()
        server.wait_for_hang_up(sock)

    server, waiting = Server(answer), threading.Event()
    with way(server) as (port, _):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        conn.request("POST", "/v1/chat/completions", "{}")
        assert waiting.wait(10)
    for _ in range(100):
        if server.hung_up:
            break
        time.sleep(0.05)
    assert server.hung_up


def _error(status: str, extra: str = "") -> bytes:
    text = b'{"error": "too much"}'
    return f"HTTP/1.1 {status}\r\nContent-Type: application/json\r\n{extra}Content-Length: {len(text)}\r\n\r\n".encode() + text


def _stream(*events: str) -> bytes:
    return HEAD + b"\r\n" + b"".join(f"data: {event}\n\n".encode() for event in (*events, "[DONE]"))


BEGUN = '{"choices": [{"delta": {"reasoning_content": "User"}}]}'
FAULTS = {
    "busy": (_error("429 Too Many Requests", "Retry-After: 7\r\n"), "HTTP 429"),
    "overloaded": (_error("529 Provider Overloaded", "Retry-After: 7\r\n"), "HTTP 529"),
    "down": (_error("503 Service Unavailable"), "HTTP 503"),
    "bad request": (_error("400 Bad Request"), None),
    "no answer": (b"", "connection failed (RemoteDisconnected)"),
    "breaks off in chunks": (HEAD + b"Transfer-Encoding: chunked\r\n\r\n" + chunk(b"data: 1\n\n"), "connection failed (IncompleteRead)"),
    "breaks off in a chunk": (HEAD + b"Transfer-Encoding: chunked\r\n\r\n64\r\ndata: 1\n\n", "connection failed (IncompleteRead)"),
    "error in the answer": (
        _stream(BEGUN, '{"error": {"message": "Insufficient Memory", "type": "server_error"}}'),
        "HTTP 200, then a server error",
    ),
    "error on the choice": (
        _stream(BEGUN, '{"choices": [{"delta": {"content": ""}, "finish_reason": "error", "error": {"code": 502, "message": "x"}}]}'),
        "HTTP 200, then a server error",
    ),
    "too many in the answer": (_stream(BEGUN, '{"error": {"code": 429, "message": "x"}}'), "HTTP 200, then HTTP 429"),
    "overloaded in the answer": (_stream(BEGUN, '{"error": {"code": 529, "message": "x"}}'), "HTTP 200, then HTTP 529"),
    "error as a word": (_stream(BEGUN, '{"error": "busy"}'), "HTTP 200, then a server error"),
    "the model stops in a tool call": (
        _stream(BEGUN, '{"error": {"message": "cut", "type": "x", "code": "incomplete_tool_call"}}'),
        None,
    ),
    "the model writes about an error": (_stream('{"choices": [{"delta": {"content": "{\\"error\\": 1}"}}], "error": null}'), None),
    "shorter than announced": (HEAD + b"Content-Length: 500\r\n\r\ndata: 1\n\n", "connection failed (IncompleteRead)"),
}  # fmt: skip


@pytest.mark.parametrize("fault", FAULTS)
def test_the_tool_sees_a_fault_as_it_would_without_us(fault):
    raw, noted = FAULTS[fault]
    server = Server(lambda sock, body: sock.sendall(raw))

    def seen(port: int) -> tuple:
        try:
            _, answer = call(port, {})
            return answer.status, answer.getheader("Retry-After"), answer.read()
        except http.client.HTTPException as e:
            return (type(e).__name__,)

    with way(server) as (port, relay):
        through, direct = seen(port), seen(server.port)
    assert through == direct
    assert [what for _, what in relay.failures] == ([noted] if noted else [])
    assert relay.counts()["tokens"]["http_429"] == bool(noted and noted.endswith(("429", "529")))
    if fault.startswith(("breaks", "shorter", "no")):
        assert len(through) == 1 and relay.outage(10) == noted


def test_an_error_counts_too_if_the_tool_reads_no_further():
    def answer(sock, body) -> None:
        sock.sendall(HEAD + b'\r\ndata: {"error": {"message": "Insufficient Memory"}}\n\n')
        server.wait_for_hang_up(sock)

    server = Server(answer)
    with way(server) as (port, relay):
        conn, there = call(port, {})
        assert b"error" in there.readline()
        there.close()
        conn.close()
        for _ in range(200):
            if relay.failures:
                break
            time.sleep(0.05)
    assert [what for _, what in relay.failures] == ["HTTP 200, then a server error"]
    assert relay.latest == {"": "HTTP 200, then a server error"} and relay.outage(10) == ""


def until(is_so) -> None:
    for _ in range(200):
        if is_so():
            break
        time.sleep(0.05)
    assert is_so()


HEADER = {"id": "gen-7", "provider": "Baidu", "object": "chat.completion.chunk"}
USAGE = {"prompt_tokens": 900, "completion_tokens": 40, "cost": 0.00125, "prompt_tokens_details": {"cached_tokens": 800},
         "completion_tokens_details": {"reasoning_tokens": 7}}  # fmt: skip
PINNED = {"provider": {"only": ["baidu"], "allow_fallbacks": False}}


def event(delta: dict, **more) -> bytes:
    return f"data: {json.dumps({**HEADER, 'choices': [{'index': 0, 'delta': delta}], **more})}\n\n".encode()


def test_each_call_is_written_down_as_the_server_told_it():
    """The form of OpenRouter: comments while it waits, the provider in each event, the usage in the last one."""

    def answer(sock, body) -> None:
        if body["n"] == "busy":
            return sock.sendall(_error("429 Too Many Requests", "Retry-After: 7\r\n"))
        if body["n"] == "busy later":
            return sock.sendall(HEAD + b"\r\n" + event({}, error={"code": 429, "message": "x"}) + b"data: [DONE]\n\n")
        sock.sendall(HEAD + b"\r\n: OPENROUTER PROCESSING\n\n" + event({"role": "assistant", "content": ""}))
        time.sleep(0.3)
        sock.sendall(event({"reasoning": "Hm"}))
        if body["n"] == "left":
            return server.wait_for_hang_up(sock)
        time.sleep(0.5)
        sock.sendall(event({"content": "Yes"}) + event({}, usage=USAGE) + b"data: [DONE]\n\n")
        if body["n"] == "polite":  # the tool hangs up once it has read [DONE], before the connection ends
            server.wait_for_hang_up(sock)

    server, calls = Server(answer), []
    with way(server, ended(calls)) as (port, relay):
        assert b"[DONE]" in call(port, {"n": "whole"})[1].read()
        assert call(port, {"n": "busy"})[1].read()
        assert call(port, {"n": "busy later"})[1].read()
        assert relay.latest == {"": "HTTP 200, then HTTP 429"}
        for name, last in (("polite", b"[DONE]"), ("left", b"Hm")):
            conn, there = call(port, {"n": name})
            while last not in there.readline():
                pass
            there.close()
            conn.close()
            until(lambda name=name: len(calls) == (4 if name == "polite" else 5))
        tokens = relay.counts()["tokens"]
    whole, busy, later, polite, left = calls
    assert [c["limited"] for c in calls] == [False, True, True, False, False]
    assert later["status"] == 200 and later["failure"] == "HTTP 200, then HTTP 429"
    assert whole["status"] == 200 and (whole["provider"], whole["id"], whole["kind"]) == ("Baidu", "gen-7", "room")
    assert [whole[k] for k in ("input", "cached", "output", "reasoning", "cost")] == [900, 800, 40, 7, 0.00125]
    assert 0.3 <= whole["first_token_s"] < 0.6 and 0.8 <= whole["seconds"] < 1.3 and not whole["abandoned"]
    assert (busy["status"], busy["retry_after"], busy["failure"], busy["cost"], busy["input"]) == (429, "7", "HTTP 429", None, None)
    assert not polite["abandoned"] and polite["cost"] == 0.00125 and polite["failure"] == ""
    assert left["abandoned"] and left["provider"] == "Baidu" and left["cost"] is None and left["first_token_s"] >= 0.3
    assert {k: tokens[k] for k in ("calls", "input", "cached", "output", "reasoning", "cost", "unreported", "abandoned", "http_429")} == {
        "calls": 5, "input": 1800, "cached": 1600, "output": 80, "reasoning": 14, "cost": 0.0025, "unreported": 3,
        "abandoned": 1, "http_429": 2,
    }  # fmt: skip
    assert tokens["written"] == 80 and tokens["writing_s"] == pytest.approx(1, abs=0.3)
    assert "strays" not in relay.counts()  # no provider is expected


def test_the_answers_of_the_pinned_service_are_read_in_full():
    """Their form on 2026-12-30: costs as small as 3.9e-07, and thoughts, if they are on, twice in the same event."""
    thought = {"role": "assistant", "content": "", "reasoning": "Hm", "reasoning_details": [{"type": "reasoning.text", "text": "Hm"}]}

    def answer(sock, body) -> None:
        cost, thinking = body["cost"], body["thinking"]
        usage = {
            "prompt_tokens": 18, "completion_tokens": 2 + thinking, "total_tokens": 20 + thinking, "cost": cost, "is_byok": False,
            "prompt_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
            "cost_details": {"upstream_inference_cost": cost}, "completion_tokens_details": {"reasoning_tokens": thinking},
        }  # fmt: skip
        words = event(thought) if thinking else b""
        sock.sendall(HEAD + b"\r\n" + words + event({"role": "assistant", "content": "Yes"}) + event({}, usage=usage) + b"data: [DONE]\n\n")

    calls: list[dict] = []
    with way(Server(answer), ended(calls), {"provider": "baidu"}) as (port, relay):
        for cost, thinking in ((3.9e-07, 0), (3.4e-09, 5)):
            call(port, {**PINNED, "cost": cost, "thinking": thinking})[1].read()
        until(lambda: len(calls) == 2)
        counts = relay.counts()
    assert counts["strays"] == [] and counts["providers"] == {"Baidu": 2}  # asked for as "baidu"
    assert [(c["cost"], c["output"], c["reasoning"]) for c in calls] == [(3.9e-07, 2, 0), (3.4e-09, 7, 5)]
    assert counts["tokens"]["cost"] == pytest.approx(3.934e-07, rel=1e-9, abs=0) and counts["tokens"]["reasoning"] == 5


def test_a_request_without_the_pin_never_reaches_the_server():
    asked, calls = [], []
    server = Server(lambda sock, body: asked.append(body) or sock.sendall(HEAD + b"\r\n" + event({"content": "x"})))
    with way(server, ended(calls), {"provider": "baidu"}) as (port, relay):
        assert call(port, PINNED)[1].read() and relay.counts()["strays"] == []
        for body in ({}, {"provider": {"only": ["baidu"]}}, {"provider": {"only": ["novita"], "allow_fallbacks": False}}):
            _, there = call(port, body)
            assert there.status == 400 and b"was not pinned to the provider baidu" in there.read()
        assert b"was not pinned" in call(port, PINNED)[1].read()  # the run is lost: no further call costs money
    assert len(asked) == len(calls) == 1
    assert set(relay.counts()["strays"]) == {"a request of the room was not pinned to the provider baidu"}
    assert relay.counts()["tokens"]["calls"] == 1 and relay.counts()["providers"] == {"Baidu": 1}


@pytest.mark.parametrize("name, slug, same", [
    ("Baidu", "baidu", True), ("Z.AI", "z-ai", True), ("DeepInfra", "deepinfra/turbo", True), ("Novita", "baidu", False),
    ("Baidu Two", "baidu", False),
])  # fmt: skip
def test_an_answer_of_another_provider_ends_the_run(name, slug, same):
    server = Server(lambda sock, body: sock.sendall(HEAD + b"\r\n" + event({"content": "x"}, provider=name)))
    body = {"provider": {"only": [slug], "allow_fallbacks": False}}
    with way(server, named={"provider": slug}) as (port, relay):
        assert call(port, body)[1].read()
        until(lambda: relay.providers)
        assert relay.strays == ([] if same else [f"an answer came from the provider {name}, not from {slug}"])
        _, there = call(port, body)
        assert there.read() and there.status == (200 if same else 400)


@pytest.mark.parametrize("status", ["429 Too Many Requests", "529 Provider Overloaded"])
def test_the_waiting_after_a_refused_call_is_counted_until_the_same_turn_calls_again(status):
    left = {"alder": 2, "birch": 0}

    def answer(sock, body) -> None:
        if left[body["n"]]:
            left[body["n"]] -= 1
            return sock.sendall(_error(status))
        sock.sendall(HEAD + b"\r\n" + event({"content": "x"}, usage=USAGE) + b"data: [DONE]\n\n")

    def ask(name: str) -> None:
        turn = {"role": "user", "content": f"## Your turn\n[{name}] asks"}
        call(port, {"n": name, "messages": [turn]})[1].read()
        time.sleep(0.1)  # until it is noted

    with way(Server(answer), None, {"base_url": "x"}) as (port, relay):
        for name, pause in (("alder", 0.4), ("birch", 0.4), ("alder", 0.4), ("alder", 0.4), ("alder", 0)):
            ask(name)
            time.sleep(pause)
        counts = relay.counts()
    # The first one waits for 0.5 s, for birch's call and 0.5 s more; the second one for 0.5 s; then nobody waits.
    assert counts["tokens"]["http_429"] == 2 and counts["tokens"]["waited_s"] == pytest.approx(1.5, abs=0.25)
    assert counts["first_call"] is None  # refused, so there is nothing to say about the cache


def test_the_pauses_after_refusals_are_those_of_the_tool():
    """``_rate_limit_delay`` in ``agent_cli/providers/http.py``."""
    pause = relay_module.pause
    assert [pause("", n) for n in range(1, 9)] == [2, 4, 8, 16, 32, 64, 64, 64]
    assert [pause(asked_for, 3) for asked_for in ("0", "7", "500", "soon", "1.5")] == [0, 7, 120, 8, 8]
    assert pause(formatdate(time.time() + 60, usegmt=True), 1) == pytest.approx(60, abs=2)
    assert pause(formatdate(time.time() - 60, usegmt=True), 1) == 0 and pause(formatdate(time.time() + 9999, usegmt=True), 1) == 120


class Clock:
    """In the place of the module ``time``: a pause is over at once."""

    def __init__(self) -> None:
        self.now, self.pauses = 1000.0, list[float]()

    def monotonic(self) -> float:
        return self.now

    time = monotonic

    def sleep(self, seconds: float) -> None:
        self.pauses.append(seconds)
        self.now += seconds


def small_calls(monkeypatch, refusals: int, header: str = "", say=None, status: int = 429) -> tuple[Clock, list[dict], Relay]:
    """A server named in a file that refuses so many small calls."""
    left = [refusals]

    def answer(sock, body) -> None:
        if left[0]:
            left[0] -= 1
            return sock.sendall(_error(f"{status} Too Many", header))
        said = json.dumps({"provider": "Baidu", "choices": [], "usage": {**USAGE, "cost": 0.1}}).encode()
        sock.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(said), said))

    instead, calls = Clock(), list[dict]()
    monkeypatch.setattr(relay_module, "time", instead)
    named = {"provider": "baidu", "spending_limit": 1}
    return instead, calls, Relay({**ACCESS, "base_url": f"http://127.0.0.1:{Server(answer).port}/v1", "server": named}, "label", None, ended(calls), say)


@pytest.mark.parametrize("status", [429, 529])
def test_a_small_call_that_is_refused_is_made_again(monkeypatch, status):
    said: list[str] = []
    instead, calls, relay = small_calls(monkeypatch, 3, say=said.append, status=status)
    relay.preflight()
    what = f"the model server refuses the small call before a run (HTTP {status}), "  # a person at the screen sees why nothing happens
    assert said == [f"{what}{n} times so far; the next try is in {s} s" for n, s in ((1, 2), (2, 4), (3, 8))]
    assert instead.pauses == [2, 4, 8] and [c["status"] for c in calls] == [status, status, status, 200] and {c["kind"] for c in calls} == {"check"}


def test_a_server_that_refuses_for_half_an_hour_stops_the_command(monkeypatch):
    instead, calls, relay = small_calls(monkeypatch, 10_000, "Retry-After: 0\r\n")
    with pytest.raises(Refused, match="refused the small call before a run as one too many .* in 30 minutes. No run was started"):
        relay.preflight()
    # Eight times as the server allows, like the tool, then about once a minute.
    assert instead.pauses == [0] * 7 + [64] * 28 and len(calls) == 36


def test_the_first_call_of_a_room_says_how_much_of_it_was_cached():
    cached = iter([4489, 0])

    def answer(sock, body) -> None:
        usage = {**USAGE, "prompt_tokens": 6500, "prompt_tokens_details": {"cached_tokens": next(cached)}}
        sock.sendall(HEAD + b"\r\n" + event({"content": "x"}, usage=usage) + b"data: [DONE]\n\n")

    with way(Server(answer), None, {"base_url": "x"}) as (port, relay):
        for _ in range(2):
            call(port, {})[1].read()
        until(lambda: relay.counts()["tokens"]["input"] == 13000)
        assert relay.counts()["first_call"] == {"input": 6500, "cached": 4489}


def test_an_answer_that_names_no_provider_is_not_taken_for_pinned():
    """Only one that came whole has to: the tool can stop a call before the first word of the answer."""

    def answer(sock, body) -> None:
        sock.sendall(HEAD + b"\r\n: OPENROUTER PROCESSING\n\n")
        if body["n"] == "left":
            return server.wait_for_hang_up(sock)
        error = {"error": {"code": 502}} if body["n"] == "failed" else {}
        sock.sendall(event({"content": "x"}, provider="", **error) + b"data: [DONE]\n\n")

    server, calls = Server(answer), []
    with way(server, ended(calls), {"provider": "baidu"}) as (port, relay):
        conn, there = call(port, {**PINNED, "n": "left"})
        assert there.readline()
        there.close()
        conn.close()
        until(lambda: calls)
        assert call(port, {**PINNED, "n": "failed"})[1].read() and relay.strays == []
        assert call(port, {**PINNED, "n": "whole"})[1].read()
        until(lambda: relay.strays)
    assert relay.strays == ["an answer did not say which provider it came from, so it may not be baidu"]
    assert relay.counts()["providers"] == {"": 3}


def test_a_call_is_written_down_when_it_leaves():
    written, asked = [], threading.Event()

    def answer(sock, body) -> None:
        assert len(written) == 1  # before the server has it, so that it is known if the harness is killed now
        asked.set()
        sock.sendall(HEAD + b"\r\n" + event({"content": "x"}, usage=USAGE) + b"data: [DONE]\n\n")

    with way(Server(answer), written.append) as (port, _):
        assert call(port, {})[1].read() and asked.is_set()
        until(lambda: len(written) == 2)
    assert [(c["sent"], c["over"], c["status"], c["cost"]) for c in written] == [(True, False, None, None), (True, True, 200, 0.00125)]
    assert written[0]["call"] == written[1]["call"] and written[0]["begun"] == written[1]["begun"]


def test_a_server_that_is_not_there():
    with socket.create_server(("127.0.0.1", 0)) as free:
        nobody = SimpleNamespace(port=free.getsockname()[1], tls=None)
    with way(nobody) as (port, relay):
        with pytest.raises(http.client.RemoteDisconnected):
            call(port, {})
    assert relay.outage(10) == "connection failed (ConnectionRefusedError)"


#: Consecutive calls of the tool, in its two forms: the last message is another one in each call, the rest stays.
TOOL_CALL = {"id": "c1", "type": "function", "function": {"name": "shell", "arguments": "{}"}}
AS_FUNCTIONS = [
    {"role": "system", "content": "rules"}, {"role": "user", "content": "do it – now"},
    {"role": "assistant", "content": None, "tool_calls": [TOOL_CALL]}, {"role": "tool", "tool_call_id": "c1", "content": "output"},
    {"role": "user", "content": "## Open Items 1"},
]  # fmt: skip
AS_TEXT = [
    {"role": "system", "content": "rules"}, {"role": "user", "content": "do it – now"},
    {"role": "assistant", "content": "[]"}, {"role": "user", "content": "output and ## Open Items 1"},
]  # fmt: skip


def pinned(messages: list[dict], named: dict | None) -> dict:
    return {"model": "label", "messages": messages, "provider": {"only": [named["provider"] if named else "baidu"], "allow_fallbacks": False}}


def sent(messages: list[dict], named: dict | None) -> bytes:
    """What arrives at the service when the tool sends these messages."""
    server = Server(lambda sock, body: sock.sendall(HEAD + b"Content-Length: 2\r\n\r\n{}"))
    with way(server, named=named) as (port, _):
        call(port, pinned(messages, named))[1].read()
    (raw,) = server.raw
    return raw


def server_file(name: str) -> dict:
    return json.loads((Path(__file__).parents[1] / "study-followup" / name).read_text())


@pytest.mark.parametrize("messages", [AS_FUNCTIONS, AS_TEXT])
@pytest.mark.parametrize("named", [None, server_file("server-deepseek.json")])
def test_without_cache_mark_a_request_changes_in_its_model_only(messages, named):
    """Part A of the follow-up study: byte for byte what the relay sent before there was a mark."""
    assert sent(messages, named) == json.dumps({**pinned(messages, named), "model": ACCESS["model"]}).encode()


@pytest.mark.parametrize("messages, at", [(AS_FUNCTIONS, 3), (AS_TEXT, 1), (AS_TEXT[:2], 0)])
def test_the_cache_mark_is_at_the_last_message_that_stays(messages, at):
    got = json.loads(sent(messages, server_file("server-luna.json")))["messages"]
    (part,) = got[at]["content"]
    assert part.pop("prompt_cache_breakpoint") == {"mode": "explicit"}
    assert part == {"type": "text", "text": messages[at]["content"]}  # the model reads the same
    assert {**got[at], "content": part["text"]} == messages[at]
    assert [m for i, m in enumerate(got) if i != at] == [m for i, m in enumerate(messages) if i != at]


@pytest.mark.parametrize("body", [{}, {"messages": []}, {"messages": [{"role": "user", "content": "one"}]},
                                  {"messages": [{"role": "assistant", "content": "a"}, {"role": "user", "content": "b"}]},
                                  {"messages": [{"role": "user", "content": [{"type": "image_url"}]}, {"role": "user", "content": "b"}]}])  # fmt: skip
def test_no_cache_mark_where_nothing_stays_or_it_is_no_text(body):
    assert with_cache_mark(body) == body
