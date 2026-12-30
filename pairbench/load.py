"""The model calls of ``serial-load`` (see :mod:`pairbench.mixed`): as many as a second turn would make, one at a time.

Made by the harness, with the relay's access, beside a room that knows nothing of them. Their sizes and the pauses
between them are drawn from the recorded calls of the first study (``study-mixed/calls.py``); their text is filler, and
their answers are thrown away.

:func:`together` makes calls of one fixed size instead, for how much calls that overlap slow each other down.
"""

from __future__ import annotations

import http.client
import json
import random
import socket
import threading
import time
import uuid
from pathlib import Path

from pairbench.relay import BROKE, BROKE_BY_LIMIT, Call, Relay, RelayError, broke, pause

RECORDED = Path(__file__).with_name("e5_calls.json")
LONGEST_WAIT_S = 60
#: The calls before a block: tokens in and out, the medians of the recorded calls, and how many of them at once.
SIZE, GROUPS = {"input": 3138, "output": 219}, [1, 2, 3]
#: So long has such a call in all, the waits after refusals included. One that failed, for whatever reason, counts as this.
ANSWER_S = 120.0
#: Between two tries, also if the server asks for no wait at all.
SHORTEST_PAUSE_S = 1.0
#: If more of the calls fail, the server was not as busy as it should have been.
MAX_FAILED = 0.1
#: If the calls that ended by themselves wrote a smaller share of their output, neither.
MIN_WRITTEN = 0.8
#: Common words, about one token each.
_WORDS = (
    "the of and to in is that for it was on are as with his they at be this from have or by one had not but what all "
    "were when we there can an your which their said if do will each about how up out them then she many some so these "
    "would other into has more her two like him see time could no make than first been its who now people my made over "
    "did down only way find use may water long little very after words called just where most know"
).split()
#: Long enough for the longest recorded output (6979 tokens). A request without an end ("go on and on") does not work:
#: the model gives up early.
_TASK = (
    "\n\nThe text above has no meaning. Write out every whole number from 1 to 3000 in digits, separated by spaces, "
    "leaving none out. Begin at once with 1 2 3."
)


class Load:
    """``seed`` decides the calls. The driver says when to :meth:`begin` and to :meth:`end`."""

    def __init__(self, relay: Relay, seed: str, kind: str = "extra") -> None:
        self._relay, self._kind = relay, kind
        self._draw = random.Random(seed)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._thread = threading.Thread(target=self._work, daemon=True)
        self._calls: list[dict] = []

    def begin(self) -> None:
        with self._lock:
            if not self._stop.is_set() and self._thread.ident is None:
                self._thread.start()

    def end(self) -> None:
        """No further call; the one that is open ends at the server, too."""
        with self._lock:
            self._stop.set()
            self._hang_up()

    def calls(self) -> list[dict]:
        """All of them, when it is over: times of day, sizes as drawn (``asked``) and as counted by the server."""
        self.end()
        if self._thread.ident is not None:
            self._thread.join(10)
        return list(self._calls)

    def _hang_up(self) -> None:
        if self._sock:
            try:
                socket.socket.shutdown(self._sock, socket.SHUT_RDWR)  # see relay._end_together
            except OSError:
                pass  # over already

    def _work(self) -> None:
        recorded = json.loads(RECORDED.read_text(encoding="utf-8"))["calls"]
        words, tokens = 1, 1.0  # the server's count corrects the length of the next text
        while not self._stop.is_set() and not self._relay.strays:  # else the run is lost already
            size, output, gap = self._draw.choice(recorded)
            count = max(1, round(size * words / tokens))
            call, cut = self._call(self._text(count), max(1, output))
            wait = 0
            if call.failure:  # as long as the server asks for, but it may give a date
                wait = min(int(call.retry_after), LONGEST_WAIT_S) if call.retry_after.isascii() and call.retry_after.isdigit() else 1
            self._calls.append({"begun": call.begun, "ended": time.time(), "tokens": call.tokens, "failure": call.failure, "cut": cut, "wait": wait,
                                "limited": bool(call.limited), "asked": {"input": size, "output": output}})  # fmt: skip
            if call.tokens.get("input"):
                words, tokens = count, call.tokens["input"]
            # As a second person's next turn would, the next call begins at once after the last one of a turn.
            self._stop.wait(max(gap or 0, wait))

    def _text(self, words: int) -> str:
        """The beginning differs in every call ever made, or the server would have the text in its cache."""
        return f"{uuid.uuid4().hex} {' '.join(self._draw.choices(_WORDS, k=words))}{_TASK}"

    def _call(self, text: str, output: int, until: float | None = None) -> tuple[Call, bool]:
        """``(the call, whether it was ended by end())``; ``until``: the end of its time, by ``time.monotonic``."""
        relay, call, failure, late = self._relay, Call(self._kind), "", threading.Event()
        body = {
            **relay.fields,  # as in every request of the tool
            "model": relay.access["model"], "max_tokens": output, "messages": [{"role": "user", "content": text}],
            "stream": True, "stream_options": {"include_usage": True},
        }  # fmt: skip
        left = None if until is None else max(until - time.monotonic(), 0.001)
        conn = relay._connect(left)

        def time_is_up() -> None:
            """A timeout would not do: it begins anew with every byte that the server sends."""
            late.set()
            with self._lock:
                self._hang_up()

        timer = threading.Timer(left or 0, time_is_up)
        timer.daemon = True
        try:
            if left is not None:
                timer.start()
            conn.connect()
            with self._lock:
                self._sock = conn.sock
                if self._stop.is_set() or late.is_set():
                    self._hang_up()
            relay.sending(call)
            headers = {"Content-Type": "application/json", **relay._auth()}
            conn.request("POST", relay._path("/v1/chat/completions"), json.dumps(body).encode(), headers)
            answer = conn.getresponse()
            call.begin(answer)
            for line in answer:
                call.read(line)
                if broke(line):
                    failure = BROKE_BY_LIMIT + call.limited if call.limited else BROKE
            if answer.status != 200:
                failure = f"HTTP {answer.status}"
            elif answer.length or (answer.chunked and answer.chunk_left is not None):
                failure = "the answer broke off"
        except (OSError, http.client.HTTPException) as e:
            failure = f"connection failed ({type(e).__name__})"
            if left is not None and isinstance(e, TimeoutError):
                late.set()
        finally:
            timer.cancel()
            with self._lock:
                self._sock = None
            conn.close()
        if late.is_set():
            failure = f"no whole answer in {ANSWER_S:g} s"
        cut = self._stop.is_set()  # by ourselves
        call.end("" if cut else failure, abandoned=cut or late.is_set())
        relay.note(call)
        return call, cut


def counts_as(call: dict) -> float:
    """Seconds of a call that :func:`together` made. To leave out one that failed would hide just what is looked for."""
    return ANSWER_S if call["failure"] else call["seconds"]


def together(relay: Relay, count: int) -> list[dict]:
    """``count`` calls of :data:`SIZE` that leave at the same moment. ``seconds`` is the whole time of each until it is
    answered, or has failed, the waiting after refusals (HTTP 429 or 529) included: the call is made again when the tool
    would do it, unless its time is over before. A refusal because of the key or the money says nothing about speed: an error."""
    start, done, denied = threading.Barrier(count), list[dict](), list[str]()

    def one() -> None:
        one_ = Load(relay, uuid.uuid4().hex, "block")
        text = one_._text(SIZE["input"])
        start.wait()
        begun, refused = time.monotonic(), 0
        while (call := one_._call(text, SIZE["output"], begun + ANSWER_S)[0]).limited:
            refused += 1
            wait = max(pause(call.retry_after, refused), SHORTEST_PAUSE_S)
            if relay.strays or time.monotonic() + wait >= begun + ANSWER_S:
                break
            time.sleep(wait)
        seconds = round(time.monotonic() - begun, 3)
        denied.extend([call.denied] if call.denied else [])
        tokens = {k: call.tokens.get(k, 0) for k in ("input", "cached", "output")}
        done.append({"seconds": seconds, "refused": refused, "failure": call.failure, **tokens})

    threads = [threading.Thread(target=one, daemon=True) for _ in range(count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if denied:
        raise RelayError(f"the model server refused one because of the key or the money (HTTP {denied[0]})")
    return done
