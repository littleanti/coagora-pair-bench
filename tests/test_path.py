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
from types import SimpleNamespace

import pytest

from pairbench.inroom import tunnel
from pairbench.relay import Relay

ACCESS = {"api_key": "sk-fake-3f9a1c77d2", "model": "vendor/secret-model-id"}
HEAD = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"


class Server:
    """Takes any number of calls at once; ``answer(sock, body)`` plays the model server."""

    def __init__(self, answer, tls: ssl.SSLContext | None = None) -> None:
        self.answer, self.tls = answer, tls
        self.hung_up: list[float] = []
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
def way(server):
    """The room's end in its own process, as in a container; gives its port and the relay."""
    scheme = "https" if server.tls else "http"
    relay = Relay({**ACCESS, "base_url": f"{scheme}://127.0.0.1:{server.port}/v1"}, "label")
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
    "down": (_error("503 Service Unavailable"), "HTTP 503"),
    "bad request": (_error("400 Bad Request"), None),
    "no answer": (b"", "connection failed (RemoteDisconnected)"),
    "breaks off in chunks": (HEAD + b"Transfer-Encoding: chunked\r\n\r\n" + chunk(b"data: 1\n\n"), "connection failed (IncompleteRead)"),
    "breaks off in a chunk": (HEAD + b"Transfer-Encoding: chunked\r\n\r\n64\r\ndata: 1\n\n", "connection failed (IncompleteRead)"),
    "error in the answer": (
        _stream(BEGUN, '{"error": {"message": "Insufficient Memory", "type": "server_error"}}'),
        "HTTP 200, then a server error",
    ),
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


def test_a_server_that_is_not_there():
    with socket.create_server(("127.0.0.1", 0)) as free:
        nobody = SimpleNamespace(port=free.getsockname()[1], tls=None)
    with way(nobody) as (port, relay):
        with pytest.raises(http.client.RemoteDisconnected):
            call(port, {})
    assert relay.outage(10) == "connection failed (ConnectionRefusedError)"
