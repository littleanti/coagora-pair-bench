"""The way from a room to the model server. Runs in the harness, never in a container.

The tool in the room is configured with a loopback address, a dummy key and the public model label.
Its calls arrive here through the room's tunnel; the relay puts in the real key and model id, counts
tokens, writes each call down, and takes the model id out of the answers. So nothing in a room - ``env``, a settings file,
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
import uuid
from collections.abc import Callable
from datetime import timezone
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from pairbench.inroom.driver import SERVER_TROUBLE, TOO_MANY
from pairbench.settings import is_pinned


class RelayError(Exception):
    """The model server cannot be used; says nothing about the tool."""


class Refused(RelayError):
    """It refused every call as one too many (HTTP 429 or 529) for :data:`PATIENCE_S`."""


#: What the tool does about a refused call (HTTP 429 or 529): it sends it so often in all, with pauses of 2, 4, 8 ...
#: seconds up to the second number, or as long as the server asks for, up to the third (``agent_cli/providers/http.py``).
TRIES, LONGEST_PAUSE_S, LONGEST_ASKED_S = 8, 64.0, 120.0
#: So long the small call before a run is made again if it is refused, with the same pauses. Then the command stops.
PATIENCE_S = 1800.0


def pause(retry_after: str, refusals: int) -> float:
    """Seconds that the tool waits after this many refusals in a row. ``retry_after``: what the server asks for, in
    seconds or as a date, or ``""``."""
    asked: float | None = None
    if retry_after.isascii() and retry_after.isdigit():
        asked = float(retry_after)
    elif retry_after:
        try:
            when = parsedate_to_datetime(retry_after)
            asked = (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp() - time.time()
        except (TypeError, ValueError, IndexError):
            pass  # not to be read, so as if there were none
    return min(2.0**refusals, LONGEST_PAUSE_S) if asked is None else max(0.0, min(asked, LONGEST_ASKED_S))


def is_word(value: str) -> bool:
    """A value such as ``EMPTY`` or ``default``, which local servers use, stands in much code."""
    return len(value) < 8 or value.isalpha()


def secret_strings(access: dict, words: bool = True) -> list[tuple[str, str]]:
    """``(value, replacement)`` pairs to remove from any text, longest first."""
    if access.get("server"):  # named in the configuration: only the key is a secret
        access = {"api_key": access["api_key"]}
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


def read_usage(line: bytes, seen: dict[str, float]) -> None:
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
            "reasoning": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0,
        }
        if usage.get("cost") is not None:  # in dollars; 0 is an answer, too
            seen["cost"] = max(seen.get("cost", 0), float(usage["cost"]))
    except (ValueError, AttributeError, TypeError):
        return
    for name, value in read.items():
        if value:
            seen[name] = max(seen.get(name, 0), value)


#: An error that arrives in an answer that began well (status 200), for example when the server ran out of memory.
BROKE = "HTTP 200, then a server error"


#: The same for one call too many, which a server can also say after it has begun to answer. Its code follows.
BROKE_BY_LIMIT = "HTTP 200, then HTTP "
#: Refusals because of the key or the money.
DENIED = ("401", "402", "403")


def codes_of(line: bytes) -> tuple[str, ...]:
    """What the server calls an error that it reports in this line of a streamed answer; ``()``: it reports none."""
    if b'"error"' not in line:
        return ()
    try:
        data = json.loads(line.strip().removeprefix(b"data:"))
        error = data.get("error") or next((c["error"] for c in data.get("choices") or () if c.get("error")), None)
    except (ValueError, AttributeError, TypeError):
        return ()
    if not error:
        return ()
    return (str(error.get("code")), str(error.get("type"))) if isinstance(error, dict) else ("",)


def broke(line: bytes) -> bool:
    """Whether the server says in this line of a streamed answer that it failed. An answer that ends within a tool
    call is reported in the same form, but there the model stopped, not the server."""
    return bool(codes := codes_of(line)) and "incomplete_tool_call" not in codes


_TURN = b"## Your turn\\n"
_NAME = re.compile(rb"\[([^\]\\]+)\]")


def owner_of(raw: bytes) -> str:
    """Whose turn makes this call: in a parallel room the tool ends each call of a turn with a block that
    names the person. ``""`` where there is one turn at a time, and for a turn's helpers."""
    _, found, block = raw.rpartition(_TURN)
    name = _NAME.search(block) if found else None
    return name[1].decode("utf-8", "replace") if name else ""


def _begins(event: dict) -> bool:
    """Whether the model writes in this event, be it thoughts, words or a tool call."""
    deltas = [c.get("delta") or {} for c in event.get("choices") or ()]
    wrote = any(d.get(k) for d in deltas for k in ("content", "reasoning", "reasoning_content", "tool_calls"))
    return wrote or event.get("type") == "content_block_delta"


class Call:
    """What is written down about a call, as the harness saw it: without the way out of the room. ``kind``: of the
    ``room``, ``extra`` (see :mod:`pairbench.load`), or the ``check`` before a run."""

    def __init__(self, kind: str, owner: str = "") -> None:
        self.kind, self.owner, self.number = kind, owner, uuid.uuid4().hex[:12]
        self.begun, self._start = time.time(), time.monotonic()
        self.seconds: float | None = None  # until it is over
        self.status: int | None = None
        self.provider = self.id = self.retry_after = self.failure = ""
        self.tokens: dict[str, float] = {}
        self.first_token_s: float | None = None
        #: ``sent``: the request has left, so the server may charge for it.
        self.sent = self.whole = self.abandoned = False
        self.limited = self.denied = ""  # which one of TOO_MANY and of DENIED it met

    def begin(self, answer: http.client.HTTPResponse) -> None:
        self.status, self.retry_after = answer.status, answer.getheader("Retry-After") or ""
        self._refused((str(self.status),))

    def _refused(self, codes: tuple[str, ...]) -> None:
        self.limited = self.limited or next((c for c in codes if c in TOO_MANY), "")
        self.denied = self.denied or next((c for c in codes if c in DENIED), "")

    def read(self, line: bytes) -> None:
        if b'"usage"' in line:
            read_usage(line, self.tokens)
        self._refused(codes_of(line))
        self.whole = self.whole or line.strip() == b"data: [DONE]"
        if self.first_token_s is not None and (self.provider or b'"provider"' not in line):
            return
        try:
            event = json.loads(line.strip().removeprefix(b"data:"))
            begins = _begins(event)
            self.provider = self.provider or str(event.get("provider") or "")[:100]
            self.id = self.id or str(event.get("id") or "")[:100]
        except (ValueError, AttributeError, TypeError):
            return
        if begins and self.first_token_s is None:
            self.first_token_s = time.monotonic() - self._start

    def end(self, failure: str = "", abandoned: bool = False) -> None:
        """``abandoned``: by the one who made it, before the answer was whole. The server then states no tokens and no
        cost, but may charge for it; ``id`` is what it can be asked by."""
        self.seconds = time.monotonic() - self._start
        self.failure, self.abandoned = failure, abandoned and not self.whole

    def writing(self) -> tuple[float, float]:
        """Output tokens and the seconds they took, or zeros if there is no speed to be had (as in ``collect``)."""
        output, seconds = self.tokens.get("output", 0), (self.seconds or 0) - (self.first_token_s or 0)
        return (output, seconds) if self.first_token_s is not None and output >= 20 and seconds > 0.2 else (0, 0)

    def as_dict(self) -> dict:
        counted = ("input", "cached", "output", "reasoning")
        first = self.first_token_s
        return {
            "call": self.number, "kind": self.kind, "owner": self.owner, "begun": round(self.begun, 3),
            "sent": self.sent, "over": self.seconds is not None, "status": self.status, "limited": bool(self.limited),
            "provider": self.provider, "id": self.id,
            **{k: self.tokens.get(k, 0) if self.tokens else None for k in counted}, "cost": self.tokens.get("cost"),
            "first_token_s": None if first is None else round(first, 3),
            "seconds": None if self.seconds is None else round(self.seconds, 3),
            "retry_after": self.retry_after, "failure": self.failure, "abandoned": self.abandoned,
        }  # fmt: skip


def _plain(name: str) -> str:
    """Requests name a provider by its slug (``z-ai``, ``baidu/fp8``), answers by its name (``Z.AI``, ``Baidu``)."""
    return re.sub(r"[^a-z0-9]", "", name.partition("/")[0].lower())


def with_cache_mark(body: dict) -> dict:
    """The request with a mark up to which the service keeps the prompt (``cache_mark`` in the server file). The text is the
    same.

    The tool's last message (open requests, state) is another one in every call; all before it stays. Services that write
    their cache only up to the end of the newest message (OpenAI since GPT-5.6) then never find it again. So the mark is set
    at the newest message before the last one that holds text and is not the model's own."""
    messages = list(body.get("messages") or [])
    for i in range(len(messages) - 2, -1, -1):
        message, text = messages[i], messages[i].get("content")
        if message.get("role") in ("system", "developer", "user", "tool") and isinstance(text, str) and text:
            part = {"type": "text", "text": text, "prompt_cache_breakpoint": {"mode": "explicit"}}
            messages[i] = {**message, "content": [part]}
            return {**body, "messages": messages}
    return body


def is_expected(name: str, server: dict) -> bool:
    """Whether an answer that names this provider came from the one that the server file expects."""
    return _plain(name) == _plain(server.get("provider_name") or server["provider"])


class Relay:
    """HTTP server without a port of its own: :meth:`serve` gives it one connection from a room."""

    def __init__(
        self, access: dict, label: str, fields: dict | None = None, log: Callable[[dict], None] | None = None,
        say: Callable[[str], None] | None = None,
    ) -> None:  # fmt: skip
        """``fields``: what the tool puts into every request (``request_fields`` of the model profile), for the calls
        that the harness makes itself; ``log`` takes every call when it is over; ``say``: for the person at the screen."""
        self.access = access
        self.label = label
        self.fields, self._log, self._say = fields or {}, log, say
        self.usage: dict[str, float] = {
            "calls": 0, "input": 0, "cached": 0, "output": 0, "unreported": 0, "reasoning": 0, "cost": 0,
            "abandoned": 0, "http_429": 0, "waited_s": 0, "written": 0, "writing_s": 0,
        }  # fmt: skip
        self.server: dict = access.get("server") or {}
        #: Why this run does not count: a request that was not pinned to the expected provider, an answer of another one.
        self.strays: list[str] = []
        self.providers: dict[str, int] = {}
        #: The first call of the room, which is of A's turn: how much of it was in the server's cache.
        self.first: Call | None = None
        #: When the latest refused call (HTTP 429 or 529) of an owner's turn was over, until that turn calls again.
        self._refused: dict[str, float] = {}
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
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if why := relay.refusal(raw):
                    self._json({"error": {"message": f"pairbench: {why}"}}, 400)
                else:
                    relay.forward(self, raw)

            def _json(self, value: object, status: int = 200) -> None:
                body = json.dumps(value).encode()
                self.send_response(status)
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
            first = {k: self.first.tokens.get(k, 0) for k in ("input", "cached")} if self.first and self.first.tokens else None
            pin = {"strays": list(self.strays), "providers": dict(self.providers), "first_call": first} if self.server else {}
            return {
                **load,
                **pin,
                "tokens": {k: round(v, 12) for k, v in self.usage.items()},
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
        if self.server:
            return self._check()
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

    def _check(self) -> None:
        """A server named in a file: one small call with the fields of the tool's requests shows whether the key, the model
        and the provider are right. A list of models would show none of the three. If it is refused as one too many, it
        shows nothing yet and is made again."""
        refused, until = 0, time.monotonic() + PATIENCE_S
        while (made := self._small_call())[0].limited:
            refused += 1
            wait = pause(made[0].retry_after, refused)
            if refused >= TRIES:  # the tool would have given up; from here on about once a minute, whatever the server says
                wait = max(wait, LONGEST_PAUSE_S)
            if time.monotonic() + wait > until:
                raise Refused(f"the model server refused the small call before a run as one too many (HTTP {made[0].limited}), {refused} times in "
                              f"{PATIENCE_S / 60:g} minutes. No run was started and no attempt is used up; start the same command again later")
            if self._say:
                self._say(f"the model server refuses the small call before a run (HTTP {made[0].limited}), {refused} times so far; the next try is in {wait:.0f} s")
            time.sleep(wait)
        call, text, failure = made
        if failure:
            try:
                said = scrub(str(json.loads(text)["error"]["message"]), self.access)[:200]  # a cut key would stay
            except (ValueError, KeyError, TypeError):
                said = "no reason given"
            what = "refused the key" if call.status in (401, 403) else "did not answer a small call"
            raise RelayError(f"the model server {what} (HTTP {call.status}: {said})")
        if self.strays:
            other = ". If it is the same one under another name, add provider_name to the server file" if call.provider else ""
            raise RelayError(self.strays[0] + other)
        if self.server.get("spending_limit") and "cost" not in call.tokens:
            raise RelayError("the model server states no cost, so the spending limit cannot be kept")

    def _small_call(self) -> tuple[Call, bytes, str]:
        """``(the call, the answer, how it failed)``."""
        call, text, failure = Call("check"), b"", ""
        body = {**self.fields, "model": self.access["model"], "max_tokens": 16,
                "messages": [{"role": "user", "content": "Reply with OK."}]}  # fmt: skip
        conn = self._connect(60)
        try:
            conn.connect()
            self.sending(call)
            conn.request("POST", self._path("/v1/chat/completions"), json.dumps(body).encode(),
                         {"Content-Type": "application/json", **self._auth()})  # fmt: skip
            answer = conn.getresponse()
            call.begin(answer)
            text = answer.read()
            call.read(text)
            call.whole = True
            failure = f"HTTP {call.status}" if call.status != 200 else BROKE if broke(text) else ""
        except (OSError, http.client.HTTPException) as e:
            failure = f"connection failed ({type(e).__name__})"
            raise RelayError(f"model server unreachable ({type(e).__name__})") from None
        finally:
            conn.close()
            call.end(failure)
            self.note(call)
        return call, text, failure

    def refusal(self, raw: bytes) -> str:
        """Why a call of the room is not made: it is not pinned, or the run is lost already and need not cost more."""
        if provider := self.server.get("provider"):
            try:
                pinned = is_pinned(json.loads(raw), provider)
            except ValueError:
                pinned = False
            if not pinned:
                self.strays.append(f"a request of the room was not pinned to the provider {provider}")
        return self.strays[0] if self.strays else ""

    def sending(self, call: Call) -> None:
        """Write down a call that is about to leave, in case the harness does not live to see its end."""
        call.sent = True
        if self._log:
            self._log(call.as_dict())

    def note(self, call: Call) -> None:
        """Write down a call that is over, and look who answered."""
        provider = self.server.get("provider")
        if provider and call.status == 200:
            with self._lock:
                self.providers[call.provider] = self.providers.get(call.provider, 0) + 1
            if call.provider and not is_expected(call.provider, self.server):
                self.strays.append(f"an answer came from the provider {call.provider}, not from {provider}")
            elif call.whole and not call.failure and not call.provider:
                self.strays.append(f"an answer did not say which provider it came from, so it may not be {provider}")
        if self._log:
            self._log(call.as_dict())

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

    def forward(self, handler: BaseHTTPRequestHandler, raw: bytes) -> None:
        owner = owner_of(raw)
        try:
            body = json.loads(raw)
            body["model"] = self.access["model"]
            if self.server.get("cache_mark"):
                body = with_cache_mark(body)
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
            if owner in self._refused:
                self.usage["waited_s"] += time.monotonic() - self._refused.pop(owner)
        handler.close_connection = True
        conn, hung_up = self._connect(None), threading.Event()
        call = Call("room", owner)
        self.first = self.first or call
        failure, ended_by_tool = "", False
        try:
            conn.connect()
            self.sending(call)
            _end_together(handler.connection, conn.sock, hung_up)
            conn.request("POST", self._path(handler.path), raw, {**headers, **self._auth()})
            failure = self._answer(handler, conn.getresponse(), call)
            ended_by_tool = hung_up.is_set()
            self._over(owner, failure)
        except _Tool as e:  # it does not want the rest (a stopped turn, or the server's error is all it needs)
            failure, ended_by_tool = e.failure, True
            if e.failure:
                self._over(owner, e.failure)
        except (OSError, http.client.HTTPException) as e:
            # The connection closes without an end: the tool sees what it would see without us.
            ended_by_tool = hung_up.is_set()
            if not ended_by_tool:
                failure = f"connection failed ({type(e).__name__})"
                self._over(owner, failure)
        finally:
            conn.close()
            call.end(failure, ended_by_tool)
            written, writing_s = call.writing()
            more = {"abandoned": call.abandoned, "http_429": bool(call.limited), "written": written, "writing_s": writing_s}
            with self._lock:
                self.usage["unreported"] -= bool(call.tokens)
                for name, value in {**call.tokens, **more}.items():
                    self.usage[name] += value
                if call.limited:
                    self._refused[owner] = time.monotonic()
            self.note(call)

    def _answer(self, handler: BaseHTTPRequestHandler, answer, call: Call) -> str:
        """Pass on each line as it comes, in chunks; the last chunk only if the answer is whole. Returns
        the server's failure, if the answer is one."""
        call.begin(answer)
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
            call.read(line)
            if good and broke(line):
                failure = BROKE_BY_LIMIT + call.limited if call.limited else BROKE
            line = real.sub(lambda m: m.group(1) + label, line)
            pass_on(b"%x\r\n%s\r\n" % (len(line), line) if line else b"")
        # http.client does not mind an answer that ends between two chunks or before its announced length.
        if good and (answer.length or (answer.chunked and answer.chunk_left is not None)):
            raise http.client.IncompleteRead(b"")
        # One that just ends when the connection does looks the same if the tool has hung up.
        call.whole = call.whole or bool(answer.chunked) or answer.length == 0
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
