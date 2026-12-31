"""Runs inside a task container: one room and the people in it.

Standard library only. The harness copies this file in, starts it with the tool's own Python
(``driver.py <job.json> <port of the model relay>``) and speaks a small protocol over stdin and
stdout::

    stdout          READY <wall clock>
    stdin           GO <wall clock at which person A sends>
    stdout          SETTLED {...}            every request is over and the room is at rest
    stdin           MORE {"text": ..., "limit_s": ...}   one further request, then SETTLED again
    stdin           END
    stdout          DONE                     also if something failed on the way

Everything else goes to ``<out>/driver.json``. Nothing in here knows the model server: the tool gets
the relay's port (see :mod:`pairbench.inroom.tunnel`), a dummy key and the public model label. Parts:

* :class:`Watcher` - turns the room's event stream into "whose request is over, when and how".
* :class:`Person` - one scripted person: an event stream, requests, fixed answers.
* :class:`Record`, :class:`Changes` - what people could see, and which files were changed when; only for a
  job that asks for it (``record``).
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import secrets as _secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

FINISHED = "finished"
TIME_LIMIT = "time_limit"
STEP_LIMIT = "step_limit"
TOOL_ERROR = "tool_error"
HARNESS_ERROR = "harness_error"

#: The server had too many calls at once until the tool gave up. A result, but only where the job says so
#: (``refused_counts``): with a hosted model this is a cost of working that way.
REFUSED = "rate_limit"

#: An answer of the model server with one of these, or from 500 up, is the server's trouble.
SERVER_TROUBLE = {401, 402, 403, 404, 408, 429}
#: Too many calls at once; 529: the provider has too many of them. The tool waits after both alike.
TOO_MANY = ("429", "529")
RELAY_KEY = "relay"  # what the tool has for a key; the relay puts the real one in its place


class HarnessError(Exception):
    """The run says nothing about the tool: report it and run it again."""


class Watcher:
    """What the room's events say about each person's request.

    ``feed`` takes the events of one stream in order. **A request is over when the last turn that
    handled it ends.** A turn handles a request if it took the message up or names the request in an
    answer. In a serial room a message usually joins the running turn; both requests are then over
    at the same moment. A turn may also end with work still running in the background (the tool's
    ``wait``): the turn that the tool opens when that work ends goes on with the same requests, so a
    room is only taken to be at rest after :meth:`over` has given such a turn time to open.
    """

    def __init__(self, names: list[str], parallel: bool, outage=lambda since: "", refused=None) -> None:
        """``outage(since)``: how the connection to the model server failed since then. ``refused()``, if refused calls
        are results: how the latest call of each person's turn failed, as for :meth:`cut`."""
        self.parallel = parallel
        self.outage = outage
        self.refused = refused
        #: What the room itself says: only a parallel one counts its turns. None: nothing yet.
        self.is_parallel: bool | None = None
        self.confirms: dict[str, dict] = {}
        self.questions: dict[str, dict] = {}
        self.owners: dict[str, str] = {}  # parallel: turn -> person
        self.beside: dict[str, set[str]] = {}  # parallel: turn -> the turns that were open when it began
        self.busy = False
        self.jobs = 0
        self.quiet_since = 0.0
        self._count = 0  # serial: turns so far
        self._people: dict[str, list[str]] = {}  # running turn -> people it works for
        self._began: dict[str, float] = {}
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

    def turn_of(self, data: dict) -> str:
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
        self.is_parallel = "active_turns" in data
        was, self.busy = self.busy, bool(data.get("busy"))
        if was == self.busy:
            return
        self.quiet_since = t
        if self.parallel:
            return
        if self.busy:
            self._count += 1
            self._people[self.turn_of({})] = []
            self._began[self.turn_of({})] = t
        else:
            self._ended(self.turn_of({}), t)

    def _on_scope_start(self, data: dict, t: float) -> None:
        if self.parallel and data.get("kind") == "turn":
            turn = str(data.get("task_id"))
            self.beside[turn] = set(self._began)
            self._began[turn] = t
            self.owners[turn] = str(data.get("agent") or "").rsplit(" · ", 1)[-1]
            self._handles(turn, self.owners[turn])

    def _on_scope_end(self, data: dict, t: float) -> None:
        if self.parallel and data.get("kind") == "turn":
            self._ended(str(data.get("task_id")), t)

    def _on_user_message(self, data: dict, t: float) -> None:
        # In a parallel room a turn shows its owner's message, and one that somebody sent into it (``join``).
        if turn := self.turn_of(data):
            self._handles(turn, str(data.get("author") or ""))

    def _on_assistant_turn(self, data: dict, t: float) -> None:
        # ``task_id`` other than the turn itself is a helper agent or a skill, not the answer.
        turn = self.turn_of(data)
        if "final" not in data or data.get("task_id", "") not in ("", turn):
            return
        self._final.add(turn)
        for request in data.get("requests") or []:
            name = str(request.get("author") or "")
            if name in self.names:
                self._handles(turn, name)
                self.named[name] = t

    def _on_turn_error(self, data: dict, t: float) -> None:
        turn = self.turn_of(data)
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

    def _host(self, name: str) -> str:
        """Whose turn this person's request is in: the calls of a joined turn may carry only its owner's name."""
        return self.owners.get(self.taken.get(name, ""), name)

    def turn_with(self, name: str) -> str:
        """Parallel: the latest turn that this person opened, running or not; ``""`` if there was none."""
        return next((turn for turn, owner in reversed(self.owners.items()) if owner == name), "")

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
        final, error, began = turn in self._final, self._error.pop(turn, None), self._began.pop(turn, t)
        for name in people:
            if name in self.named:
                self._judge(name, FINISHED, t, "named")
            elif error is not None and error.startswith("Max turns ("):
                self._judge(name, STEP_LIMIT, t, error)
            elif error is not None and self._was_refused(name, error):
                self._judge(name, REFUSED, t, error[:500])
            elif error is not None and (outage := self._outage(error, began)):
                self._judge(name, HARNESS_ERROR, t, f"model server: {outage}")
            elif error is not None:
                self._judge(name, TOOL_ERROR, t, error[:500])
            elif final:
                self._judge(name, FINISHED, t, "turn_end")
            else:
                self._judge(name, TOOL_ERROR, t, "the turn ended without an answer", waiting=True)

    def _latest(self, name: str, latest: dict[str, str]) -> str:
        return latest.get(name) or latest.get(self._host(name)) or latest.get("") or ""

    def _was_refused(self, name: str, error: str) -> bool:
        """By the turn's own error, or by the relay if the refusal came within an answer that had begun."""
        if self.refused is None:
            return False
        if answer := re.search(r"\b([45]\d\d) (Client|Server) Error", error):
            return answer[1] in TOO_MANY
        return self._latest(name, self.refused()).endswith(TOO_MANY)

    def _outage(self, error: str, began: float) -> str:
        """Why a turn failed for reasons outside the tool, going by the turn's own error: the calls
        of another person's turn, good or bad, say nothing about this one."""
        if not error.startswith("LLM call failed"):
            return ""
        if answer := re.search(r"\b([45]\d\d) (Client|Server) Error", error):
            status = int(answer[1])
            return f"HTTP {status}" if status in SERVER_TROUBLE or status >= 500 else ""
        return self.outage(began)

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

    def cut(
        self, reason: str, t: float, detail: str, latest: dict[str, str] | None = None, queued: list[str] | None = None
    ) -> None:
        """The room is ended from outside: whatever is not over ends now, for this reason. What
        the room still reports while it stops changes nothing any more.

        ``latest``: how the latest model call of each person's turn failed at the server (see Relay; ``""``
        stands for turns that name nobody). A request that ends like this says nothing: the tool repeats
        such a call for minutes, without a word in its events. ``queued``: whose requests the room has never got, so
        that no call was theirs."""
        latest = latest or {}
        running = {n for people in self._people.values() for n in people}
        if self.busy and not running:
            running = set(self._last_people)
        for name in self.names:
            verdict = self.verdicts.get(name)
            if verdict and not verdict["waiting"] and name not in running:
                continue
            if name in self.named:
                self._judge(name, FINISHED, t, "named")
            elif name in (queued or ()):
                self._judge(name, reason, t, "still in the queue")
            elif failure := self._latest(name, latest):
                counts = self.refused is not None and failure.endswith(TOO_MANY)
                self._judge(name, reason if counts else HARNESS_ERROR, t, f"model server: {failure}, still at the time limit")
            else:
                self._judge(name, reason, t, detail)
        self._closed = True


class Record:
    """What people could see of the agent's work, step by step. The harness draws the conclusions."""

    def __init__(self, watcher: Watcher) -> None:
        self.watcher = watcher
        self.steps: list[dict] = []
        self.answered: set[str] = set()  # whose request an answer has named
        self._seen: set[tuple[str, str]] = set()

    def feed(self, event: str, raw: str, t: float) -> None:
        """After the watcher, which knows the turn."""
        if event not in ("user_message", "assistant_turn", "observation") or (event, raw) in self._seen:
            return
        self._seen.add((event, raw))  # a reconnecting stream replays them
        try:
            data = json.loads(raw)
        except ValueError:
            return
        turn = self.watcher.turn_of(data)
        step: dict = {"at": t, "turn": turn}
        if event == "user_message":
            step["read"] = str(data.get("author") or "")
        elif event == "observation":
            step |= {"done": str(data.get("tool_name") or ""), "ok": bool(data.get("success"))}
        else:
            step["words"] = str(data.get("thought") or "")
            if "final" in data:
                step["final"] = str(data["final"] or "")
                own = data.get("task_id", "") in ("", turn)  # else a helper's result, not an answer
                step["answers"] = [str(r.get("author") or "") for r in data.get("requests") or [] if own]
                self.answered |= set(step["answers"])
            else:
                action = data.get("action") or {}
                step |= {"call": str(action.get("tool_name") or ""), "input": str(action.get("tool_input") or "")}
        self.steps.append(step)


class Changes:
    """Which files differ from the starting commit: what ``git status --porcelain -uall`` lists, also after a
    commit of the agent's, and without what was so before the room opened."""

    def __init__(self, folder: str) -> None:
        self.folder = folder
        self.base = self._git("rev-parse", "HEAD").strip()
        self.before = {path: self._content(path) for path in self._listed()}

    def _git(self, *args: str) -> str:
        # Never takes git's lock, which a command of the agent may need just then.
        env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
        done = subprocess.run(["git", "-C", self.folder, *args], capture_output=True, env=env)
        if done.returncode != 0:
            raise HarnessError(f"git {args[0]} failed: {done.stderr.decode('utf-8', 'replace').strip()[-200:]}")
        return done.stdout.decode("utf-8", "replace")

    def _listed(self) -> list[str]:
        tracked = self._git("diff", "--name-only", "--no-renames", "--no-ext-diff", "-z", self.base)
        new = self._git("ls-files", "--others", "--exclude-standard", "--exclude=/.agent-cli/", "-z")
        return sorted({path for path in (tracked + new).split("\0") if path})

    def _content(self, path: str) -> str:
        try:
            return hashlib.sha256((Path(self.folder) / path).read_bytes()).hexdigest()
        except OSError:
            return ""

    def now(self) -> list[str]:
        return [p for p in self._listed() if p not in self.before or self.before[p] != self._content(p)]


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
        self.join_role = str(spec.get("join") or "")  # into whose open turn the request goes
        self.watches_files = bool(spec.get("watch_files"))
        self.room, self.grace, self.on_event = room, grace, on_event
        self.conn_id = ""
        self.conns: list[str] = []  # every one so far: the tool's records name a person by it
        self.asked: float | None = None  # with a queue: when the request was put into it
        self.sent: float | None = None  # when the room had it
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
            self.conns.append(conn_id)
            self.joined.set()
        self.on_event(self, event, raw, time.monotonic())

    def send(self, text: str, turn: str = "") -> tuple[int, str]:
        """``turn``: the open turn that is to take the request. If the room refuses that (4xx), nothing was sent
        and nothing has gone wrong; the answer says why."""
        body = {"kind": "chat", "content": text, "conn_id": self.conn_id, "viewer": self.name}
        if turn:
            body["join"] = turn
        try:
            status, answer = self.room.call("/api/input", body)
            sent = time.monotonic()  # the room has it: times count from here
        except (OSError, http.client.HTTPException) as e:
            raise HarnessError(f"the request could not be sent ({type(e).__name__})") from None
        if turn and 400 <= status < 500:
            return status, str(answer.get("detail") or "")
        self.sent = sent
        if status != 200:
            raise HarnessError(f"the room refused the request (HTTP {status}: {answer.get('detail')})")
        return status, ""

    def leave(self) -> None:
        self._leaving = True


# --------------------------------------------------------------------------- one session


class Session:
    def __init__(self, job: dict, model_port: int) -> None:
        self.job, self.model_port = job, model_port
        refused = self._refused if job.get("refused_counts") else None
        self.watcher = Watcher([p["name"] for p in job["people"]], job["parallel"], self._outage, refused)
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)
        self.room: Any = None  # a Room once open() has started it
        self.people: list[Person] = []
        self.answers: dict[str, dict] = {}
        self.start = 0.0
        self.rounds: list[dict] = []  # state(): after the requests, after the further one
        self.way: float | None = None
        self.record = Record(self.watcher) if job.get("record") else None
        self.changes: Changes | None = None
        self.load_told = ""
        self.looks: dict[str, dict] = {}  # role -> the changed files when it sent and when it was answered
        self.join: dict | None = None  # what became of a request that was to go into somebody's turn

    def open(self) -> None:
        self.way = self.way_ms()
        if self.record:
            self.changes = Changes(self.job["cwd"])
        self.room = Room(self.job, self.model_port)
        self.room.wait_ready(self.job["ready_timeout_s"])
        for spec in self.job["people"]:
            person = Person(spec, self.room, self.job["connect_grace_s"], self._event)
            self.people.append(person)
            if not person.joined.wait(30):
                raise HarnessError(f"{person.role} could not join the room")
        with self.changed:
            self.changed.wait_for(lambda: self.watcher.is_parallel is not None, 10)
            found, wanted = self.watcher.is_parallel, self.job["parallel"]
        if found is not wanted:  # the condition is taken from the room, not from the option passed
            modes = {True: "in parallel", False: "one turn at a time", None: "in an unknown way"}
            raise HarnessError(f"the room works {modes[found]}, not {modes[wanted]}")

    def _outage(self, since: float) -> str:
        """The connection to the model server that failed since then, or ``""``."""
        try:
            return self._ask_relay(f"/outage?seconds={time.monotonic() - since:.3f}")
        except HarnessError as e:
            return str(e)

    def _refused(self) -> dict[str, str]:
        try:
            return self._ask_relay("/latest")
        except HarnessError:
            return {}  # then the turn's error is judged without it

    def _ask_relay(self, path: str):
        conn = http.client.HTTPConnection("127.0.0.1", self.model_port, timeout=20)
        try:
            conn.request("GET", path)
            return json.loads(conn.getresponse().read())
        except (OSError, http.client.HTTPException, ValueError) as e:
            raise HarnessError(f"the way out of the room is broken ({type(e).__name__})") from None
        finally:
            conn.close()

    def way_ms(self) -> float:
        """What the way out of the room adds to a model call: a question that the relay answers itself."""
        times = []
        for _ in range(9):
            begun = time.monotonic()
            conn = http.client.HTTPConnection("127.0.0.1", self.model_port, timeout=20)
            try:
                conn.request("GET", "/v1/models")
                conn.getresponse().read()
            except (OSError, http.client.HTTPException) as e:
                raise HarnessError(f"the way out of the room is broken ({type(e).__name__})") from None
            finally:
                conn.close()
            times.append(time.monotonic() - begun)
        return round(sorted(times)[len(times) // 2] * 1000, 2)

    def _event(self, person: Person, event: str, raw: str, t: float) -> None:
        # Everyone sees the same events; one stream is enough. The first one may bring some before its person is listed.
        if not self.people or person is self.people[0]:
            with self.changed:
                self.watcher.feed(event, raw, t)
                if self.record:
                    self.record.feed(event, raw, t)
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
            due = [w for w in waiting if now >= w[0]]
            for item in self._next(due, now) if self.job.get("queue") else due:
                waiting.remove(item)
                self._send(item[1], item[2])
            self._look()
            self._load()
            self._answer_trays(now)
            if self._over(now, deadline):
                self._look()
                self._load()
                self.rounds.append(self.state())
                return
            with self.changed:
                self.changed.wait(0.1)

    def _next(self, due: list[tuple[float, Person, str]], now: float) -> list[tuple[float, Person, str]]:
        """What leaves a queue in front of the room, first in, first out: one request, when the room is idle and every one
        that it was given is over, however it ended. The room knows nothing of the others."""
        for _, person, _ in due:
            person.asked = person.asked or now
        with self.lock:
            free = not self.watcher.busy and all(p.name in self.watcher.verdicts for p in self.people if p.sent is not None)
        return sorted(due, key=lambda w: w[0])[:1] if free else []

    def _send(self, person: Person, text: str) -> None:
        """A request that is to go into somebody's open turn becomes an ordinary one if that turn is over."""
        if person.join_role:
            host = next(p.name for p in self.people if p.role == person.join_role)
            with self.lock:
                turn = self.watcher.turn_with(host)
            status, why = person.send(text, turn) if turn else (None, "no turn of that person was seen")
            self.join = {"by": person.role, "turn": turn, "status": status, "accepted": status == 200, "detail": why}
            if status == 200:
                return
        person.send(text)

    def _check_join(self) -> None:
        """An older build knows no ``join`` and says nothing: the request opens a turn of its own beside the one that
        it was sent into. (If that one ends before it has read the request, the new turn begins after it.)"""
        if self.join and self.join["accepted"]:
            name = next(p.name for p in self.people if p.role == self.join["by"])
            if self.join["turn"] in self.watcher.beside.get(self.watcher.turn_with(name), ()):
                raise HarnessError("the room took no notice of 'join': this build of the tool does not have it")

    def _look(self) -> None:
        """The changed files when a question has been sent, and when the first answer to it is there."""
        for person in self.people:
            if not (self.changes and self.record and person.watches_files):
                continue
            looks = self.looks.setdefault(person.role, {})
            for when, is_so in (("sent", person.sent is not None), ("answered", person.name in self.record.answered)):
                if is_so and when not in looks:
                    files = self.changes.now()
                    looks[when] = {"at_s": _since(self.start, time.monotonic()), "files": files}

    def _load(self) -> None:
        """Tell the harness, which keeps the model server busy beside this room if the job says so, when a second turn
        would begin (B's request is there) and when both features are over."""
        if not self.job.get("load"):
            return
        workers = [p for p in self.people if p.role in ("A", "B")]
        with self.lock:
            over = all(p.name in self.watcher.verdicts for p in workers)
        if not self.load_told and workers[-1].sent is not None:
            self._ask_relay("/load/begin")
            self.load_told = "begin"
        if self.load_told == "begin" and over:
            self._ask_relay("/load/end")
            self.load_told = "end"

    def _over(self, now: float, deadline: float) -> bool:
        with self.lock:
            self._check_join()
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
                queued = [p.name for p in self.people if p.asked is not None and p.sent is None]
                self.watcher.cut(TIME_LIMIT, deadline, self._open_trays(), self._ask_relay("/latest"), queued)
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
                    **({"asked_s": _since(self.start, person.asked)} if self.job.get("queue") else {}),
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

        kept = {}
        if self.record:
            steps = [{"at_s": _since(self.start, s["at"]), **s} for s in self.record.steps]
            kept["record"] = {
                "steps": [{k: v for k, v in s.items() if k != "at"} for s in steps],
                "looks": self.looks,
                "join": self.join,
                "conns": {p.role: p.conns for p in self.people},
            }
        return {
            **kept,
            "failure": failure,
            "parallel": w.is_parallel,
            "way_ms": self.way,
            "people": self.rounds[0]["people"] if self.rounds else {},
            "further": self.rounds[1]["people"] if len(self.rounds) > 1 else {},
            "confirmations": tray(w.confirms, "command"),
            "questions": tray(w.questions, "text"),
        }


def _with_time(verdict: tuple[str, str], t: float) -> tuple[str, float, str]:
    return verdict[0], t, verdict[1]


def _since(start: float | None, t: float | None) -> float | None:
    return None if start is None or t is None else round(t - start, 3)


def main() -> int:
    job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    out = Path(job["out"])
    out.mkdir(parents=True, exist_ok=True)
    session, failure = Session(job, int(sys.argv[2])), ""
    try:
        session.open()
        print(f"READY {time.time():.3f}", flush=True)
        word, _, start = sys.stdin.readline().partition(" ")
        if word != "GO":
            raise HarnessError("no start signal")
        session.run(float(start))
        while True:
            print(f"SETTLED {json.dumps(session.rounds[-1], ensure_ascii=False)}", flush=True)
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
    (out / "driver.json").write_text(text, encoding="utf-8")
    print("DONE", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
