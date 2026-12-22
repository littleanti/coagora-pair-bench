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
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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


class Relay:
    """HTTP server without a port of its own: :meth:`serve` gives it one connection from a room."""

    def __init__(self, access: dict, label: str) -> None:
        self.access = access
        self.label = label
        self.usage = {"calls": 0, "input": 0, "cached": 0, "output": 0, "unreported": 0}
        self.failures: list[tuple[float, str]] = []
        self._lock = threading.Lock()
        relay = self

        class Handler(BaseHTTPRequestHandler):
            # Read-until-close framing: no buffering differences between streamed answers.
            protocol_version = "HTTP/1.0"

            def log_message(self, *args) -> None:
                pass

            def do_GET(self) -> None:
                if self.path.startswith("/outage?"):  # asked by the driver
                    self._json(relay.outage(float(parse_qs(urlsplit(self.path).query)["seconds"][0])))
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
                self.end_headers()
                self.wfile.write(body)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler, bind_and_activate=False)
        self._server.daemon_threads = True

    def serve(self, sock: socket.socket) -> None:
        self._server.process_request(sock, ("room", 0))

    def counts(self) -> dict:
        with self._lock:
            return {"tokens": dict(self.usage), "model_failures": [what for _, what in self.failures[-20:]]}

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

    def _failed(self, what: str) -> None:
        with self._lock:
            self.failures.append((time.monotonic(), what))

    def outage(self, seconds: float) -> str:
        """The latest connection to the model server that failed in the last seconds, or ``""``."""
        since = time.monotonic() - seconds
        with self._lock:
            broken = [what for t, what in self.failures if t >= since and not what.startswith("HTTP ")]
        return broken[-1] if broken else ""

    def forward(self, handler: BaseHTTPRequestHandler) -> None:
        raw = handler.rfile.read(int(handler.headers.get("Content-Length") or 0))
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
        try:
            conn = self._connect(None)
            conn.request("POST", self._path(handler.path), raw, {**headers, **self._auth()})
            answer = conn.getresponse()
        except (OSError, http.client.HTTPException) as e:
            # Close without an answer: the tool sees the same broken connection it would without us.
            self._failed(f"connection failed ({type(e).__name__})")
            return
        seen: dict[str, int] = {}
        try:
            self._answer(handler, answer, seen)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the tool hung up (a stopped run)
        finally:
            conn.close()
            self._count(seen)

    def _count(self, seen: dict[str, int]) -> None:
        with self._lock:
            self.usage["unreported"] -= bool(seen)
            for name, value in seen.items():
                self.usage[name] += value

    def _answer(self, handler: BaseHTTPRequestHandler, answer, seen: dict[str, int]) -> None:
        handler.send_response(answer.status)
        for name in ("Content-Type", "Retry-After"):
            if answer.getheader(name):
                handler.send_header(name, answer.getheader(name))
        handler.end_headers()
        if answer.status != 200:
            text = answer.read().decode("utf-8", "replace")
            handler.wfile.write(scrub(text, self.access).encode())
            if answer.status in SERVER_TROUBLE or answer.status >= 500:
                self._failed(f"HTTP {answer.status}")
            return
        real = re.compile(rb'("model"\s*:\s*)' + re.escape(json.dumps(self.access["model"]).encode()))
        label = json.dumps(self.label).encode()
        for line in self._lines(answer):
            if b'"usage"' in line:
                read_usage(line, seen)
            handler.wfile.write(real.sub(lambda m: m.group(1) + label, line))
            handler.wfile.flush()

    def _lines(self, answer) -> Iterator[bytes]:
        """The server's answer; what goes wrong here is the server's trouble, not the tool hanging up."""
        try:
            yield from answer
        except (http.client.HTTPException, OSError) as e:
            self._failed(f"answer broke off ({type(e).__name__})")
