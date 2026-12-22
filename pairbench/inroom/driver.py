"""Runs inside a task container: one room, the people in it, and the way to the model.

Standard library only. The harness copies this file in, starts it with the tool's own Python and
speaks a small protocol over stdin and stdout::

    stdin  line 1   {"base_url": ..., "api_key": ..., "model": ...}     (never written anywhere)
    stdout          READY <wall clock>
    stdin           GO <wall clock at which person A sends>
    stdout          SETTLED {...}            every request is over and the room is at rest
    stdin           MORE {"text": ..., "limit_s": ...}   one further request, then SETTLED again
    stdin           END
    stdout          DONE                     also if something failed on the way

Everything else goes to ``<out>/driver.json``. Three parts:

* :class:`Relay` - a loopback HTTP server between the tool and the model server. The tool is
  configured with the relay's address, a dummy key and the public model label, so neither the tool
  nor a command the agent runs (``env``, ``cat ~/.agent-cli/config.json``) can see the real address,
  key or model id.
* :class:`Watcher` - turns the room's event stream into "whose request is over, when and how".
* :class:`Person` - one scripted person: an event stream, requests, fixed answers.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import secrets as _secrets
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

FINISHED = "finished"
TIME_LIMIT = "time_limit"
STEP_LIMIT = "step_limit"
TOOL_ERROR = "tool_error"
HARNESS_ERROR = "harness_error"

RELAY_KEY = "relay"
#: An upstream answer with one of these is the server's trouble, not the tool's.
_OUTAGE = {401, 403, 404, 408, 429}


class HarnessError(Exception):
    """The run says nothing about the tool: report it and run it again."""


# --------------------------------------------------------------------------- secrets


def secret_strings(access: dict) -> list[tuple[str, str]]:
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
        if len(value) >= 4:
            pairs.append((value, f"[redacted-{name}]"))
    return sorted(set(pairs), key=lambda p: -len(p[0]))


def scrub(text: str, access: dict) -> str:
    for value, replacement in secret_strings(access):
        text = text.replace(value, replacement)
    return text


# --------------------------------------------------------------------------- relay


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
    """Loopback server the tool talks to; forwards to the real model server."""

    def __init__(self, access: dict, label: str) -> None:
        self.access = access
        self.label = label
        self.usage = {"calls": 0, "input": 0, "cached": 0, "output": 0, "unreported": 0}
        self.last_ok = 0.0
        self.last_failure = 0.0
        self.failures: list[str] = []
        self._lock = threading.Lock()
        relay = self

        class Handler(BaseHTTPRequestHandler):
            # Read-until-close framing: no buffering differences between streamed answers.
            protocol_version = "HTTP/1.0"

            def log_message(self, *args) -> None:
                pass

            def do_GET(self) -> None:
                if self.path.rstrip("/").endswith("/models"):
                    # Checked against the real server in preflight(); the tool only sees the label.
                    self._json({"object": "list", "data": [{"id": relay.label, "object": "model"}]})
                else:
                    self.send_error(404)

            def do_POST(self) -> None:
                relay.forward(self)

            def _json(self, value: dict) -> None:
                body = json.dumps(value).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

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
            raise HarnessError(f"model server unreachable ({type(e).__name__})") from None
        if status in (401, 403):
            raise HarnessError(f"model server refused the key (HTTP {status})")
        if status != 200:
            return  # no model list on this server: the first call will tell
        try:
            ids = {m.get("id") for m in json.loads(body).get("data", [])}
        except (ValueError, AttributeError):
            return
        if ids and self.access["model"] not in ids:
            raise HarnessError("the model server does not serve the requested model")

    def _failed(self, what: str) -> None:
        with self._lock:
            self.last_failure = time.monotonic()
            self.failures.append(what)

    def outage(self) -> str:
        """Why the last model call failed for reasons outside the tool, or ``""``."""
        with self._lock:
            return self.failures[-1] if self.last_failure > self.last_ok else ""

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
            if answer.status in _OUTAGE or answer.status >= 500:
                self._failed(f"HTTP {answer.status}")
            return
        real = re.compile(rb'("model"\s*:\s*)' + re.escape(json.dumps(self.access["model"]).encode()))
        label = json.dumps(self.label).encode()
        try:
            for line in answer:
                if b'"usage"' in line:
                    read_usage(line, seen)
                handler.wfile.write(real.sub(lambda m: m.group(1) + label, line))
                handler.wfile.flush()
        except (http.client.HTTPException, TimeoutError) as e:
            self._failed(f"answer broke off ({type(e).__name__})")
            return
        with self._lock:
            self.last_ok = time.monotonic()


# --------------------------------------------------------------------------- watching the room


class Watcher:
    """What the room's events say about each person's request.

    ``feed`` takes the events of one stream in order. **A request is over when the last turn that
    handled it ends.** A turn handles a request if it took the message up or names the request in an
    answer. In a serial room a message usually joins the running turn; both requests are then over
    at the same moment. A turn may also end with work still running in the background (the tool's
    ``wait``): the turn that the tool opens when that work ends goes on with the same requests, so a
    room is only taken to be at rest after :meth:`over` has given such a turn time to open.
    """

    def __init__(self, names: list[str], parallel: bool, outage=lambda: "") -> None:
        self.parallel = parallel
        self.outage = outage
        self.confirms: dict[str, dict] = {}
        self.questions: dict[str, dict] = {}
        self.owners: dict[str, str] = {}  # parallel: turn -> person
        self.busy = False
        self.jobs = 0
        self.quiet_since = 0.0
        self._count = 0  # serial: turns so far
        self._people: dict[str, list[str]] = {}  # running turn -> people it works for
        self._last_people: list[str] = []
        self._final: set[str] = set()
        self._error: dict[str, str] = {}
        self._seen: set[tuple[str, str]] = set()
        self.expect(names)

    def expect(self, names: list[str]) -> None:
        """Watch for the next request of these people; earlier ones are done with."""
        self.names = names
        self.verdicts: dict[str, dict] = {}
        self.taken: dict[str, str] = {}  # person -> turn that took the request up
        self.named: dict[str, float] = {}  # person -> when an answer named the request
        self._closed = False

    def feed(self, event: str, raw: str, t: float) -> None:
        if event in ("assistant_turn", "turn_error", "user_message", "scope_start", "scope_end"):
            # A reconnecting stream replays these; count each once.
            if (event, raw) in self._seen:
                return
            self._seen.add((event, raw))
        try:
            data = json.loads(raw)
        except ValueError:
            return
        handler = getattr(self, f"_on_{event}", None)
        if handler and isinstance(data, dict):
            handler(data, t)

    def _turn(self, data: dict) -> str:
        """The tool names parallel turns (``t-N``). A serial room has one at a time: from busy to
        idle, which the tool reports between any two turns."""
        return str(data.get("turn_id") or "") if self.parallel else f"turn-{self._count}"

    def _handles(self, turn: str, name: str) -> None:
        people = self._people.setdefault(turn, [])
        if name in self.names and name not in people:
            people.append(name)
            self.taken.setdefault(name, turn)

    # ------------------------------------------------------------------ events

    def _on_worker_state(self, data: dict, t: float) -> None:
        was, self.busy = self.busy, bool(data.get("busy"))
        if was == self.busy:
            return
        self.quiet_since = t
        if self.parallel:
            return
        if self.busy:
            self._count += 1
            self._people[self._turn({})] = []
        else:
            self._ended(self._turn({}), t)

    def _on_scope_start(self, data: dict, t: float) -> None:
        if self.parallel and data.get("kind") == "turn":
            turn = str(data.get("task_id"))
            self.owners[turn] = str(data.get("agent") or "").rsplit(" · ", 1)[-1]
            self._handles(turn, self.owners[turn])

    def _on_scope_end(self, data: dict, t: float) -> None:
        if self.parallel and data.get("kind") == "turn":
            self._ended(str(data.get("task_id")), t)

    def _on_user_message(self, data: dict, t: float) -> None:
        if not self.parallel:
            self._handles(self._turn({}), str(data.get("author") or ""))

    def _on_assistant_turn(self, data: dict, t: float) -> None:
        # ``task_id`` other than the turn itself is a helper agent or a skill, not the answer.
        turn = self._turn(data)
        if "final" not in data or data.get("task_id", "") not in ("", turn):
            return
        self._final.add(turn)
        for request in data.get("requests") or []:
            name = str(request.get("author") or "")
            if name in self.names:
                self._handles(turn, name)
                self.named[name] = t

    def _on_turn_error(self, data: dict, t: float) -> None:
        turn = self._turn(data)
        if data.get("failed", True) and data.get("task_id", "") in ("", turn):
            self._error[turn] = str(data.get("content") or "")

    def _on_jobs(self, data: dict, t: float) -> None:
        self.jobs = int(data.get("count") or 0)
        if not self.busy:
            self.quiet_since = t  # the turn that a finished job opens is about to start

    def _on_open_confirms(self, data: dict, t: float) -> None:
        self._tray(self.confirms, data.get("confirms") or [], t)

    def _on_open_questions(self, data: dict, t: float) -> None:
        self._tray(self.questions, data.get("questions") or [], t)

    @staticmethod
    def _tray(store: dict, items: list, t: float) -> None:
        for item in items:
            store.setdefault(str(item.get("id")), {**item, "seen": t})

    # ------------------------------------------------------------------ conclusions

    def owner(self, item: dict) -> str:
        """Who answers a confirmation or question: the person whose turn asks, else the first
        person whose request is not over."""
        name = self.owners.get(str(item.get("asker") or ""), "")
        if name in self.names:
            return name
        return next((n for n in self.names if n not in self.verdicts), self.names[0])

    def _ended(self, turn: str, t: float) -> None:
        # A serial turn that nobody's message is in goes on with the work of the turn before.
        people = self._people.pop(turn, []) or ([] if self.parallel else self._last_people)
        self._last_people = people
        final, error = turn in self._final, self._error.pop(turn, None)
        for name in people:
            if name in self.named:
                self._judge(name, FINISHED, t, "named")
            elif error is not None and error.startswith("Max turns ("):
                self._judge(name, STEP_LIMIT, t, error)
            elif error is not None and self.outage():
                self._judge(name, HARNESS_ERROR, t, f"model server: {self.outage()}")
            elif error is not None:
                self._judge(name, TOOL_ERROR, t, error[:500])
            elif final:
                self._judge(name, FINISHED, t, "turn_end")
            else:
                self._judge(name, TOOL_ERROR, t, "the turn ended without an answer", waiting=True)

    def _judge(self, name: str, reason: str, t: float, detail: str, waiting: bool = False) -> None:
        if name in self.names and not self._closed:
            verdict = {"stop_reason": reason, "at": t, "detail": detail, "waiting": waiting}
            self.verdicts[name] = verdict

    def over(self, now: float, hold: dict) -> bool:
        """Every request is over and no further turn is to be expected.

        ``hold``: seconds of quiet to wait for one - ``always``; ``jobs``, if background work is
        still running after an answer; ``unanswered``, if a turn ended without one."""
        if self.busy or any(n not in self.verdicts for n in self.names):
            return False
        wait = hold["always"]
        if self.jobs:
            wait = hold["jobs"]
        if any(v["waiting"] for v in self.verdicts.values()):
            wait = hold["unanswered"]
        return now - self.quiet_since >= wait

    def cut(self, reason: str, t: float, detail: str) -> None:
        """The room is ended from outside: whatever is not over ends now, for this reason. What
        the room still reports while it stops changes nothing any more."""
        running = {n for people in self._people.values() for n in people}
        if self.busy and not running:
            running = set(self._last_people)
        for name in self.names:
            verdict = self.verdicts.get(name)
            if verdict and not verdict["waiting"] and name not in running:
                continue
            if name in self.named:
                self._judge(name, FINISHED, t, "named")
            else:
                self._judge(name, reason, t, detail)
        self._closed = True


# --------------------------------------------------------------------------- the room


class Room:
    """The tool's ``web`` process and its HTTP interface."""

    def __init__(self, job: dict, relay_port: int) -> None:
        self.job = job
        self.token = _secrets.token_hex(16)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        # The tool's code index belongs to the nearest folder above that has a ``.agent-cli``. With
        # one in the copy itself, the index can never spread to a folder around it.
        (Path(job["cwd"]) / ".agent-cli").mkdir(exist_ok=True)
        home = Path(job["env"].get("HOME") or os.environ.get("HOME") or "/root")
        self._configure(home / ".agent-cli", relay_port)
        command = [
            part.replace("{port}", str(self.port)).replace("{token}", self.token)
            for part in job["room_cmd"]
        ]
        self.log = open(Path(job["out"]) / "room.log", "wb")
        self.process = subprocess.Popen(
            command,
            cwd=job["cwd"],
            env={**os.environ, **job["env"]},
            stdin=subprocess.DEVNULL,
            stdout=self.log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    def _configure(self, folder: Path, relay_port: int) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        label, entry = self.job["model_label"], self.job["model_profile"]
        server = {
            "provider": entry.get("provider", "openai"),
            "base_url": f"http://127.0.0.1:{relay_port}/v1",
            "api_key": RELAY_KEY,
            "default_model": label,
        }
        (folder / "config.json").write_text(
            json.dumps({"endpoint": "bench", "endpoints": {"bench": server}})
        )
        (folder / "models.json").write_text(
            json.dumps({"endpoints": {"bench": {"models": {label: entry}}}})
        )

    def alive(self) -> bool:
        return self.process.poll() is None

    def exit_verdict(self) -> tuple[str, str]:
        code = self.process.returncode
        if code == -signal.SIGKILL:
            return HARNESS_ERROR, "the room was killed (signal 9), most likely by the memory limit"
        return TOOL_ERROR, f"the room process ended with code {code}"

    def call(self, path: str, body: dict | None = None, timeout: float = 15) -> tuple[int, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            glue = "&" if "?" in path else "?"
            payload = None if body is None else json.dumps(body)
            conn.request(
                "GET" if body is None else "POST",
                f"{path}{glue}token={self.token}",
                payload,
                {"Content-Type": "application/json"},
            )
            answer = conn.getresponse()
            text = answer.read()
            try:
                return answer.status, json.loads(text)
            except ValueError:
                return answer.status, {}
        finally:
            conn.close()

    def wait_ready(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self.alive():
                raise HarnessError(f"the room did not start (exit code {self.process.returncode})")
            try:
                if self.call("/api/health", timeout=3)[0] == 200:
                    return
            except (OSError, http.client.HTTPException):
                pass
            time.sleep(0.1)
        raise HarnessError(f"the room did not answer within {timeout:g} s")

    def stop_all(self) -> None:
        try:
            self.call("/api/stop", {"scope": "all"})
        except (OSError, http.client.HTTPException):
            pass

    def close(self) -> None:
        for sig, wait in ((signal.SIGTERM, 20), (signal.SIGKILL, 10)):
            if self.alive():
                self.process.send_signal(sig)
                try:
                    self.process.wait(wait)
                except subprocess.TimeoutExpired:
                    pass
        try:  # whatever the room's session group left behind
            os.killpg(self.process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        self.log.close()


class Person:
    """One scripted person: keeps an event stream open and sends requests."""

    def __init__(self, spec: dict, room: Room, grace: float, on_event) -> None:
        self.role, self.name, self.text = spec["role"], spec["name"], spec["text"]
        self.delay = float(spec["delay_s"])
        self.room, self.grace, self.on_event = room, grace, on_event
        self.conn_id = ""
        self.sent: float | None = None
        self.drops = 0
        self.lost = ""
        self.joined = threading.Event()
        self._leaving = False
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self) -> None:
        down_since = time.monotonic()
        while not self._leaving:
            conn = http.client.HTTPConnection("127.0.0.1", self.room.port, timeout=60)
            try:
                conn.request("GET", f"/api/stream?token={self.room.token}&viewer={self.name}")
                answer = conn.getresponse()
                if answer.status == 200:
                    self._read(answer)
                    down_since = time.monotonic()
            except (OSError, http.client.HTTPException):
                if self.conn_id:
                    down_since = max(down_since, self._last_line)
            finally:
                conn.close()
            if self._leaving:
                return
            if self.conn_id:
                self.drops += 1
                self.conn_id = ""
            if time.monotonic() - down_since > self.grace:
                self.lost = f"no event stream for {self.grace:g} s"
                return
            time.sleep(0.5)

    _last_line = 0.0

    def _read(self, answer) -> None:
        event, data = "", []
        for raw in answer:
            self._last_line = time.monotonic()
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].removeprefix(" "))
            elif not line and event:
                self._dispatch(event, "\n".join(data))
                event, data = "", []

    def _dispatch(self, event: str, raw: str) -> None:
        if event == "identity":
            conn_id = json.loads(raw)["conn_id"]
            self.room.call("/api/nickname", {"conn_id": conn_id, "name": self.name})
            self.conn_id = conn_id
            self.joined.set()
        self.on_event(self, event, raw, time.monotonic())

    def send(self, text: str) -> None:
        body = {"kind": "chat", "content": text, "conn_id": self.conn_id, "viewer": self.name}
        self.sent = time.monotonic()
        try:
            status, answer = self.room.call("/api/input", body)
        except (OSError, http.client.HTTPException) as e:
            raise HarnessError(f"the request could not be sent ({type(e).__name__})") from None
        if status != 200:
            raise HarnessError(f"the room refused the request (HTTP {status}: {answer.get('detail')})")

    def leave(self) -> None:
        self._leaving = True


# --------------------------------------------------------------------------- one session


class Session:
    def __init__(self, job: dict, access: dict) -> None:
        self.job = job
        self.access = access
        self.relay = Relay(access, job["model_label"])
        self.watcher = Watcher(
            [p["name"] for p in job["people"]], job["parallel"], self.relay.outage
        )
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)
        self.room: Any = None  # a Room once open() has started it
        self.people: list[Person] = []
        self.answers: dict[str, dict] = {}
        self.start = 0.0
        self.rounds: list[dict] = []  # state(): after the requests, after the further one

    def open(self) -> None:
        self.relay.preflight()
        self.room = Room(self.job, self.relay.port)
        self.room.wait_ready(self.job["ready_timeout_s"])
        for spec in self.job["people"]:
            person = Person(spec, self.room, self.job["connect_grace_s"], self._event)
            self.people.append(person)
            if not person.joined.wait(30):
                raise HarnessError(f"{person.role} could not join the room")

    def _event(self, person: Person, event: str, raw: str, t: float) -> None:
        if person is self.people[0]:  # everyone sees the same events; one stream is enough
            with self.changed:
                self.watcher.feed(event, raw, t)
                self.changed.notify_all()

    def run(self, start_wall: float) -> None:
        """The people's requests, each at its time."""
        self.start = time.monotonic() + (start_wall - time.time())
        self._watch([(self.start + p.delay, p, p.text) for p in self.people], self.job["time_limit_s"])

    def again(self, text: str, limit_s: float) -> None:
        """One further request of the only person in this room."""
        with self.lock:
            self.watcher.expect([self.people[0].name])
        self.people[0].sent = None
        now = time.monotonic()
        self._watch([(now, self.people[0], text)], now + limit_s - self.start)

    def _watch(self, waiting: list[tuple[float, Person, str]], limit_s: float) -> None:
        deadline = self.start + limit_s
        while True:
            now = time.monotonic()
            for item in [w for w in waiting if now >= w[0]]:
                waiting.remove(item)
                item[1].send(item[2])
            self._answer_trays(now)
            if self._over(now, deadline):
                self.rounds.append(self.state())
                return
            with self.changed:
                self.changed.wait(0.1)

    def _over(self, now: float, deadline: float) -> bool:
        with self.lock:
            if self.watcher.over(now, self.job["hold_s"]):
                return True
            if not self.room.alive():
                time.sleep(0.5)  # events already on their way
                self.watcher.cut(*_with_time(self.room.exit_verdict(), now))
                return True
            lost = next((p.lost for p in self.people if p.lost), "")
            if lost:
                raise HarnessError(f"lost connection to the room: {lost}")
            if now >= deadline:
                self.watcher.cut(TIME_LIMIT, deadline, self._open_trays())
                self.room.stop_all()  # at once: nobody gets more time than the others
                rest = time.monotonic() + self.job["rest_s"]
                while self.watcher.busy and self.room.alive() and time.monotonic() < rest:
                    self.changed.wait(0.2)
                return True
        return False

    def _open_trays(self) -> str:
        stuck = [i for i in (*self.watcher.confirms, *self.watcher.questions) if i not in self.answers]
        return f"unanswered at the limit: {', '.join(stuck)}" if stuck else ""

    def _answer_trays(self, now: float) -> None:
        """Fixed answers, the same in every condition: approve once, and one fixed sentence."""
        policy = self.job["answers"]
        with self.lock:
            asked = [("confirms", c) for c in self.watcher.confirms.values()]
            asked += [("questions", q) for q in self.watcher.questions.values()]
            todo = [
                (kind, item, self.watcher.owner(item))
                for kind, item in asked
                if str(item["id"]) not in self.answers and now - item["seen"] >= policy["delay_s"]
            ]
        for kind, item, name in todo:
            if policy[kind] is None:
                continue  # this person never answers; the time limit ends the run
            person = next(p for p in self.people if p.name == name)
            body: dict = {"conn_id": person.conn_id}
            if kind == "questions":
                body["content"] = policy[kind]
            action = "answer" if kind == "questions" else policy[kind]
            try:
                status, _ = self.room.call(f"/api/{kind}/{item['id']}/{action}", body)
            except (OSError, http.client.HTTPException):
                continue  # try again on the next pass
            self.answers[str(item["id"])] = {
                "answer": policy[kind],
                "by": person.role,
                "accepted": status == 200,
            }

    def close(self) -> None:
        if self.room is None:
            return
        if self.room.alive():
            self.room.stop_all()
        for person in self.people:
            person.leave()
        self.room.close()

    def state(self) -> dict:
        """Each person's latest request. All times are seconds after the common start signal."""
        people = {}
        for person in self.people:
            verdict = self.watcher.verdicts.get(person.name)
            if verdict:
                named = self.watcher.named.get(person.name)
                people[person.role] = {
                    "stop_reason": verdict["stop_reason"],
                    "detail": verdict["detail"],
                    "sent_s": _since(self.start, person.sent),
                    "ended_s": _since(self.start, verdict["at"]),
                    "named_s": _since(self.start, named),
                    "turn": self.watcher.taken.get(person.name),
                    "stream_drops": person.drops,
                }
        return {"people": people, "room_alive": self.room.alive()}

    def result(self, failure: str) -> dict:
        """What ``driver.json`` holds."""
        w = self.watcher

        def tray(items: dict, text: str) -> list[dict]:
            return [
                {
                    "id": i,
                    "asker": c.get("asker"),
                    "text": str(c.get(text) or c.get("title") or "")[:500],
                    "at_s": _since(self.start, c["seen"]),
                    **self.answers.get(i, {"answer": None, "by": None, "accepted": False}),
                }
                for i, c in items.items()
            ]

        return {
            "failure": failure,
            "people": self.rounds[0]["people"] if self.rounds else {},
            "further": self.rounds[1]["people"] if len(self.rounds) > 1 else {},
            "confirmations": tray(w.confirms, "command"),
            "questions": tray(w.questions, "text"),
            "tokens": dict(self.relay.usage),
            "model_failures": self.relay.failures[-20:],
        }


def _with_time(verdict: tuple[str, str], t: float) -> tuple[str, float, str]:
    return verdict[0], t, verdict[1]


def _since(start: float | None, t: float | None) -> float | None:
    return None if start is None or t is None else round(t - start, 3)


def main() -> int:
    job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    access = json.loads(sys.stdin.readline())
    out = Path(job["out"])
    out.mkdir(parents=True, exist_ok=True)
    session, failure = Session(job, access), ""
    try:
        session.open()
        print(f"READY {time.time():.3f}", flush=True)
        word, _, start = sys.stdin.readline().partition(" ")
        if word != "GO":
            raise HarnessError("no start signal")
        session.run(float(start))
        while True:
            state = json.dumps(session.rounds[-1], ensure_ascii=False)
            print(f"SETTLED {scrub(state, access)}", flush=True)
            word, _, rest = sys.stdin.readline().partition(" ")
            if word != "MORE":
                break
            session.again(**json.loads(rest))
    except HarnessError as e:
        failure = str(e)
    except Exception as e:  # a bug here must not look like a failed task
        failure = f"driver: {type(e).__name__}: {e}"
    finally:
        session.close()
    text = json.dumps(session.result(failure), ensure_ascii=False, indent=1)
    (out / "driver.json").write_text(scrub(text, access), encoding="utf-8")
    print("DONE", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
