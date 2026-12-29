"""The way from a room to the model server. Runs in the harness, never in a container.

The tool in the room is configured with a loopback address, a dummy key and the public model label.
Its calls arrive here through the room's tunnel; the relay puts in the real key and model id, counts
tokens, and takes the model id out of the answers. So nothing in a room - ``env``, a settings file,
another process's memory - holds the address, the key or the model id.
"""

from __future__ import annotations

import http.client
import json
import re
import socket
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from pairbench.inroom.driver import SERVER_TROUBLE


class RelayError(Exception):
    """The model server cannot be used; says nothing about the tool."""


def is_word(value: str) -> bool:
    """A value such as ``EMPTY`` or ``default``, which local servers use, stands in much code."""
    return len(value) < 8 or value.isalpha()


def secret_strings(access: dict, words: bool = True) -> list[tuple[str, str]]:
    """``(value, replacement)`` pairs to remove from any text, longest first."""
    pairs = []
    base = access.get("base_url") or ""
    parts = urlsplit(base)
    host = parts.hostname or ""
    generic = {"", "localhost", "127.0.0.1", "0.0.0.0", "::1", "host.docker.internal"}
    for value, name in (
        (base, "address"),
        (base.rstrip("/"), "address"),
        (parts.netloc if host not in generic or parts.port else "", "address"),
        (host if host not in generic else "", "address"),
        (access.get("api_key") or "", "key"),
        (access.get("model") or "", "model"),
    ):
        if len(value) >= 4 and (words or not is_word(value)):
            pairs.append((value, f"[redacted-{name}]"))
    return sorted(set(pairs), key=lambda p: -len(p[0]))


def scrub(text: str, access: dict, words: bool = True) -> str:
    """Without ``words`` everyday words stay: for what comes out of a room, where no value ever
    was. There a word is only a word, and taking it out would spoil the record."""
    for value, replacement in secret_strings(access, words):
        text = text.replace(value, replacement)
    return text


def read_usage(line: bytes, seen: dict[str, int]) -> None:
    """Token counts of one line of an answer (OpenAI or Anthropic form, streamed or not).

    ``input`` includes the cached part. Servers that repeat the counts while streaming send running
    totals, so the largest value of a call is its count."""
    try:
        data = json.loads(line.strip().removeprefix(b"data:"))
        usage = data.get("usage") or (data.get("message") or {}).get("usage") or {}
        cached = usage.get("cache_read_input_tokens") or 0
        read = {
            "input": usage.get("prompt_tokens")
            or (usage.get("input_tokens") or 0) + cached + (usage.get("cache_creation_input_tokens") or 0),
            "cached": cached or (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0,
            "output": usage.get("completion_tokens") or usage.get("output_tokens") or 0,
        }
    except (ValueError, AttributeError, TypeError):
        return
    for name, value in read.items():
        if value:
            seen[name] = max(seen.get(name, 0), value)


#: An error that arrives in an answer that began well (status 200), for example when the server ran out of memory.
BROKE = "HTTP 200, then a server error"


def broke(line: bytes) -> bool:
    """Whether the server says in this line of a streamed answer that it failed. An answer that ends within a tool
    call is reported in the same form, but there the model stopped, not the server."""
    if b'"error"' not in line:
        return False
    try:
        error = json.loads(line.strip().removeprefix(b"data:")).get("error")
    except (ValueError, AttributeError):
        return False
    codes = (error.get("code"), error.get("type")) if isinstance(error, dict) else ()
    return bool(error) and "incomplete_tool_call" not in codes


_TURN = b"## Your turn\\n"
_NAME = re.compile(rb"\[([^\]\\]+)\]")


def owner_of(raw: bytes) -> str:
    """Whose turn makes this call: in a parallel room the tool ends each call of a turn with a block that
    names the person. ``""`` where there is one turn at a time, and for a turn's helpers."""
    _, found, block = raw.rpartition(_TURN)
    name = _NAME.search(block) if found else None
    return name[1].decode("utf-8", "replace") if name else ""


class Relay:
    """HTTP server without a port of its own: :meth:`serve` gives it one connection from a room."""

    def __init__(self, access: dict, label: str) -> None:
        self.access = access
        self.label = label
        self.usage = {"calls": 0, "input": 0, "cached": 0, "output": 0, "unreported": 0}
        self.failures: list[tuple[float, str]] = []
        #: By owner of the turn: how its latest call that is over failed at the server, "" if it did not.
        self.latest: dict[str, str] = {}
        #: ``pairbench.load.Load``, if this room's work is to have one beside it.
        self.load: Any = None
        self._lock = threading.Lock()
        relay = self

        class Handler(BaseHTTPRequestHandler):
            # Answers go out in chunks (1.1), so that one that breaks off looks broken to the tool,
            # as it would without us, and not like a short answer.
            protocol_version = "HTTP/1.1"

            def log_message(self, *args) -> None:
                pass

            def do_GET(self) -> None:
                if self.path.startswith("/outage?"):  # asked by the driver
                    self._json(relay.outage(float(parse_qs(urlsplit(self.path).query)["seconds"][0])))
                elif self.path == "/latest":  # also by the driver
                    with relay._lock:
                        self._json(relay.latest)
                elif self.path in ("/load/begin", "/load/end") and relay.load:  # also by the driver
                    relay.load.begin() if self.path == "/load/begin" else relay.load.end()
                    self._json({})
                elif self.path.rstrip("/").endswith("/models"):
                    # Checked against the real server in preflight(); the tool only sees the label.
                    self._json({"object": "list", "data": [{"id": relay.label, "object": "model"}]})
                else:
                    self.send_error(404)

            def do_POST(self) -> None:
                relay.forward(self)

            def _json(self, value: object) -> None:
                body = json.dumps(value).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler, bind_and_activate=False)
        self._server.daemon_threads = True

    def serve(self, sock: socket.socket) -> None:
        self._server.process_request(sock, ("room", 0))

    def counts(self) -> dict:
        load = {"load": self.load.calls()} if self.load else {}
        with self._lock:
            failures = [what for _, what in self.failures]
            return {
                **load,
                "tokens": dict(self.usage),
                "model_failures": failures[-20:],
                "model_failure_count": len(failures),
            }

    # -- upstream ----------------------------------------------------------

    def _connect(self, timeout: float | None):
        parts = urlsplit(self.access["base_url"])
        if parts.scheme == "https":
            context = ssl.create_default_context()
            try:
                import certifi

                context.load_verify_locations(certifi.where())
            except ImportError:
                pass
            return http.client.HTTPSConnection(
                parts.hostname, parts.port, timeout=timeout, context=context
            )
        return http.client.HTTPConnection(parts.hostname, parts.port, timeout=timeout)

    def _path(self, tool_path: str) -> str:
        """The tool calls ``/v1/<rest>`` here; the server's own prefix may differ."""
        return urlsplit(self.access["base_url"]).path.rstrip("/") + tool_path.removeprefix("/v1")

    def _auth(self) -> dict:
        key = self.access.get("api_key") or ""
        return {"Authorization": f"Bearer {key}", "x-api-key": key} if key else {}

    def preflight(self) -> None:
        """The model server answers and serves the model - checked before anything is timed."""
        try:
            conn = self._connect(20)
            conn.request("GET", self._path("/v1/models"), headers=self._auth())
            answer = conn.getresponse()
            status, body = answer.status, answer.read()
        except (OSError, http.client.HTTPException) as e:
            raise RelayError(f"model server unreachable ({type(e).__name__})") from None
        if status in (401, 403):
            raise RelayError(f"model server refused the key (HTTP {status})")
        if status != 200:
            return  # no model list on this server: the first call will tell
        try:
            ids = {m.get("id") for m in json.loads(body).get("data", [])}
        except (ValueError, AttributeError):
            return
        if ids and self.access["model"] not in ids:
            raise RelayError("the model server does not serve the requested model")

    def _over(self, owner: str, failure: str = "") -> None:
        with self._lock:
            self.latest[owner] = failure
            if failure:
                self.failures.append((time.monotonic(), failure))

    def outage(self, seconds: float) -> str:
        """The latest connection to the model server that failed in the last seconds, or ``""``."""
        since = time.monotonic() - seconds
        with self._lock:
            broken = [what for t, what in self.failures if t >= since and not what.startswith("HTTP ")]
        return broken[-1] if broken else ""

    def forward(self, handler: BaseHTTPRequestHandler) -> None:
        raw = handler.rfile.read(int(handler.headers.get("Content-Length") or 0))
        owner = owner_of(raw)
        try:
            body = json.loads(raw)
            body["model"] = self.access["model"]
            raw = json.dumps(body).encode()
        except (ValueError, TypeError):
            pass
        headers = {"Content-Type": "application/json", "Content-Length": str(len(raw))}
        for name in ("Accept", "anthropic-version", "anthropic-beta"):
            if handler.headers.get(name):
                headers[name] = handler.headers[name]
        with self._lock:
            self.usage["calls"] += 1
            self.usage["unreported"] += 1  # until its token counts arrive
        handler.close_connection = True
        conn, hung_up = self._connect(None), threading.Event()
        seen: dict[str, int] = {}
        try:
            conn.connect()
            _end_together(handler.connection, conn.sock, hung_up)
            conn.request("POST", self._path(handler.path), raw, {**headers, **self._auth()})
            self._over(owner, self._answer(handler, conn.getresponse(), seen))
        except _Tool as e:  # it does not want the rest (a stopped turn, or the server's error is all it needs)
            if e.failure:
                self._over(owner, e.failure)
        except (OSError, http.client.HTTPException) as e:
            # The connection closes without an end: the tool sees what it would see without us.
            if not hung_up.is_set():
                self._over(owner, f"connection failed ({type(e).__name__})")
        finally:
            conn.close()
            with self._lock:
                self.usage["unreported"] -= bool(seen)
                for name, value in seen.items():
                    self.usage[name] += value

    def _answer(self, handler: BaseHTTPRequestHandler, answer, seen: dict[str, int]) -> str:
        """Pass on each line as it comes, in chunks; the last chunk only if the answer is whole. Returns
        the server's failure, if the answer is one."""
        good = answer.status == 200
        lines = answer if good else [scrub(answer.read().decode("utf-8", "replace"), self.access).encode()]
        handler.send_response(answer.status)
        for name in ("Content-Type", "Retry-After"):
            if answer.getheader(name):
                handler.send_header(name, answer.getheader(name))
        handler.send_header("Transfer-Encoding", "chunked")
        handler.send_header("Connection", "close")

        failure = ""

        def pass_on(data: bytes) -> None:
            try:
                handler.wfile.write(data)
            except OSError:
                raise _Tool(failure) from None

        try:
            handler.end_headers()
        except OSError:
            raise _Tool from None
        real = re.compile(rb'("model"\s*:\s*)' + re.escape(json.dumps(self.access["model"]).encode()))
        label = json.dumps(self.label).encode()
        for line in lines:
            if b'"usage"' in line:
                read_usage(line, seen)
            if good and broke(line):
                failure = BROKE
            line = real.sub(lambda m: m.group(1) + label, line)
            pass_on(b"%x\r\n%s\r\n" % (len(line), line) if line else b"")
        # http.client does not mind an answer that ends between two chunks or before its announced length.
        if good and (answer.length or (answer.chunked and answer.chunk_left is not None)):
            raise http.client.IncompleteRead(b"")
        pass_on(b"0\r\n\r\n")
        trouble = answer.status in SERVER_TROUBLE or answer.status >= 500
        return f"HTTP {answer.status}" if trouble else failure


class _Tool(Exception):
    """The tool ended the call."""

    def __init__(self, failure: str = "") -> None:
        self.failure = failure  # of the server, before that


def _end_together(tool: socket.socket, server: socket.socket, hung_up: threading.Event) -> None:
    """End the call at the model server as soon as the tool ends it, also while the server is silent.
    Otherwise the server would go on for nobody and slow down the next run."""

    def wait() -> None:
        try:
            while tool.recv(4096):  # the request is read; nothing more is expected
                pass
        except OSError:
            pass
        hung_up.set()
        try:
            # The plain socket's method: that of a TLS socket would take the layer away from under the
            # thread that is reading.
            socket.socket.shutdown(server, socket.SHUT_RDWR)
        except OSError:
            pass  # over already

    threading.Thread(target=wait, daemon=True).start()
