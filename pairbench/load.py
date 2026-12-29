"""The model calls of ``serial-load`` (see :mod:`pairbench.mixed`): as many as a second turn would make, one at a time.

Made by the harness, with the relay's access, beside a room that knows nothing of them. Their sizes and the pauses
between them are drawn from the recorded calls of the first study (``study-mixed/calls.py``); their text is filler, and
their answers are thrown away.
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

from pairbench.relay import BROKE, Relay, broke, read_usage

RECORDED = Path(__file__).with_name("e5_calls.json")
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

    def __init__(self, relay: Relay, seed: str) -> None:
        self._relay = relay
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
        words = tokens = 1  # the server's count corrects the length of the next text
        while not self._stop.is_set():
            size, output, pause = self._draw.choice(recorded)
            count = max(1, round(size * words / tokens))
            text = " ".join(self._draw.choices(_WORDS, k=count))
            # The beginning differs in every call ever made, or the server would have the text in its cache.
            call = self._call(f"{uuid.uuid4().hex} {text}{_TASK}", max(1, output))
            self._calls.append({**call, "asked": {"input": size, "output": output}})
            if call["tokens"].get("input"):
                words, tokens = count, call["tokens"]["input"]
            # As a second person's next turn would, the next call begins at once after the last one of a turn.
            self._stop.wait(max(pause or 0, 1 if call["failure"] else 0))

    def _call(self, text: str, output: int) -> dict:
        relay, seen, failure = self._relay, dict[str, int](), ""
        body = {
            "model": relay.access["model"], "max_tokens": output, "messages": [{"role": "user", "content": text}],
            "stream": True, "stream_options": {"include_usage": True},
        }  # fmt: skip
        conn, begun = relay._connect(None), time.time()
        try:
            conn.connect()
            with self._lock:
                self._sock = conn.sock
                if self._stop.is_set():
                    self._hang_up()
            headers = {"Content-Type": "application/json", **relay._auth()}
            conn.request("POST", relay._path("/v1/chat/completions"), json.dumps(body).encode(), headers)
            answer = conn.getresponse()
            for line in answer:
                if b'"usage"' in line:
                    read_usage(line, seen)
                if broke(line):
                    failure = BROKE
            if answer.status != 200:
                failure = f"HTTP {answer.status}"
            elif answer.length or (answer.chunked and answer.chunk_left is not None):
                failure = "the answer broke off"
        except (OSError, http.client.HTTPException) as e:
            failure = f"connection failed ({type(e).__name__})"
        finally:
            with self._lock:
                self._sock = None
            conn.close()
        cut = self._stop.is_set()  # by ourselves
        return {"begun": begun, "ended": time.time(), "tokens": seen, "failure": "" if cut else failure, "cut": cut}
