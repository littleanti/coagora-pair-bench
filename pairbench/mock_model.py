"""A scripted model server (OpenAI-compatible) - for checking the harness, never for results.

Runs in the harness, where the relay finds it like a real server. The script says what each
person's request makes the "model" do::

    {"key_sha256": "...", "model": "...", "people": {"alder": [step, ...], "birch": [...]},
     "further": {"head": "...", "steps": [step, ...]}}

``further`` is for the request that begins with ``head``, whoever sends it.

A step is ``{"op": {...}}`` (one tool call), ``{"answer": "..."}`` (this answer, which ends the request),
``{"hang_s": n}`` (no answer for n seconds) or ``{"break": true}`` (the connection closes without an
answer). After its last step a request is answered with ``complete``.

With ``"provider": "..."`` in the script the answers look like those of OpenRouter: they name this upstream provider,
and their usage has a cost, by the prices of 2026-12-30 of the model of ``study-deepseek/PLAN.md``. If such a request asks
for ``reasoning``, the model thinks first (:data:`THOUGHTS` tokens), and with a small ``max_tokens`` it writes nothing else.

**Telling turns apart.** All turns of a room share one conversation, so neither "the last request"
nor "the number of tool results so far" says whose turn a model call belongs to. Two facts do:

1. *Whose turn?* Every call ends with the tool's own list of what this turn still has to close
   (``## Open Items``, lines such as ``[u-2] (birch) "..."``). The list belongs to the calling turn
   and is not kept in the conversation, so the last such block in the call names the request. If a
   turn carries several requests (serial room), the first open one is worked on first, unless the tool asks for
   each answer when it is ready: then one that needs no work is answered first.
2. *How far?* Each step's text carries a mark that no other step has (``pairbench-step birch/3``).
   A step is done when its mark stands in an assistant message. Marks of different requests differ,
   so the other turn's progress is never counted, and a call that is sent again gets the same step.

The server therefore keeps no state between calls.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

#: The section with this title, wherever it stands; other sections mention its name.
OPEN_ITEMS = re.compile(r"^## Open Items.*?(?=^## |\Z)", re.M | re.S)
#: In its title when the tool asks for each answer as soon as there is one.
EARLY = "close each one when it is ready"
_REQUEST = re.compile(r"\[(u-\d+)\] \(([^)\n]+)\)[ \"]*([^\n]*)")
MARK = "pairbench-step {name}/{index}."
#: More than the small call before a run (16 tokens) and those before a block (219) may have in all.
THOUGHTS = 300


def text_of(message: dict) -> str:
    content = message.get("content")
    if isinstance(content, list):
        return "\n".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    return str(content or "")


def open_items(messages: list[dict]) -> str:
    """The list of the turn that makes this call."""
    return next((s[-1] for m in reversed(messages) if (s := OPEN_ITEMS.findall(text_of(m)))), "")


def open_requests(messages: list[dict]) -> list[tuple[str, str, str]]:
    """``[(request id, person, how it begins), ...]`` of the turn that makes this call, oldest first."""
    return list(dict.fromkeys(_REQUEST.findall(open_items(messages))))


def next_step(script: dict, messages: list[dict]) -> tuple[str, dict]:
    """``(text before the tool call, step)`` for this call."""
    said = "\n".join(text_of(m) for m in messages if m.get("role") == "assistant")
    requests = open_requests(messages)
    if EARLY in open_items(messages).partition("\n")[0]:
        requests.sort(key=lambda r: "answer" not in next(iter(script["people"].get(r[1], [])), {}))
    for request_id, name, begins in requests[:1]:
        steps = script["people"].get(name, [])
        further = script.get("further")
        if further and begins.startswith(further["head"]):
            name, steps = "further", further["steps"]
        for index, step in enumerate(steps):
            mark = MARK.format(name=name, index=index)
            if mark not in said:
                if "answer" in step:
                    step = {"op": {"action": "complete", "result": step["answer"], "answers": [request_id]}}
                return mark, step
        return f"All steps of {request_id} are done.", {
            "op": {"action": "complete", "result": "The change is in place.", "answers": [request_id]}
        }
    return "Nothing is open.", {"op": {"action": "complete", "result": "Done.", "answers": []}}


def is_summary(messages: list[dict]) -> bool:
    return any(k in text_of(messages[-1]) for k in ("Transcript to summarise", "Running summary of earlier"))


def thinks(body: dict) -> bool:
    """Whether the request turns reasoning on, in the form of OpenRouter."""
    asked = body.get("reasoning")
    return isinstance(asked, dict) and asked.get("enabled") is not False and asked.get("effort") != "none"


def as_function(op: dict) -> dict:
    """A step in the form of the service's own function calls."""
    arguments = {k: v for k, v in op.items() if k != "action"}
    return {"id": "call_mock", "type": "function", "function": {"name": op["action"], "arguments": json.dumps(arguments, ensure_ascii=False)}}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    script: dict = {}

    def log_message(self, *args) -> None:
        pass

    def _allowed(self) -> bool:
        key = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
        if hashlib.sha256(key.encode()).hexdigest() == self.script["key_sha256"]:
            return True
        self.send_error(401)
        return False

    def _json(self, value: dict) -> None:
        body = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self._allowed():
            self._json({"object": "list", "data": [{"id": self.script["model"], "object": "model"}]})

    def do_POST(self) -> None:
        if not self._allowed():
            return
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        if body.get("model") != self.script["model"]:
            self.send_error(404)
            return
        messages = body.get("messages") or [{}]
        call = None
        if is_summary(messages):
            text = "Summary of the work so far."
        else:
            thought, step = next_step(self.script, messages)
            if "hang_s" in step:
                time.sleep(step["hang_s"])
            if step.get("break"):
                self.close_connection = True
                return
            op = step.get("op") or {"action": "shell", "command": "true"}
            if body.get("tools"):  # the tool asks for the service's own function calls
                text, call = thought, op
            else:
                text = f"{thought}\n{json.dumps([op], ensure_ascii=False)}"
        thoughts = min(THOUGHTS, body.get("max_tokens") or THOUGHTS) if self.script.get("provider") and thinks(body) else 0
        end = "length" if thoughts and thoughts == body.get("max_tokens") else "tool_calls" if call else "stop"
        text, call = ("", None) if end == "length" else (text, call)
        usage: dict = {
            "prompt_tokens": sum(len(text_of(m)) for m in messages) // 4,
            "completion_tokens": max(1, thoughts + len(text) // 4),
        }
        who = {"model": self.script["model"]}
        if self.script.get("provider"):
            name = self.script["provider"]
            who |= {"id": "gen-mock", "provider": name[0].upper() + name[1:]}  # asked for as "baidu", it calls itself "Baidu"
            given, cached, written = usage["prompt_tokens"], usage["prompt_tokens"] // 2, usage["completion_tokens"]
            cost = (0.015 * (given - cached) + 0.0003 * cached + 0.06 * written) / 1e6
            usage |= {
                "total_tokens": given + written, "cost": cost, "is_byok": False,
                "prompt_tokens_details": {"cached_tokens": cached, "cache_write_tokens": 0},
                "cost_details": {"upstream_inference_cost": cost},
                "completion_tokens_details": {"reasoning_tokens": thoughts},
            }  # fmt: skip
        try:
            if body.get("stream"):
                self._stream(text, usage, who, "Hm." if thoughts else "", end, call)
            else:
                message: dict = {"role": "assistant", "content": text, **({"reasoning": "Hm."} if thoughts else {})}
                message |= {"tool_calls": [as_function(call)]} if call else {}
                choice = {"index": 0, "message": message, "finish_reason": end}
                self._json({**who, "choices": [choice], "usage": usage})
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _stream(self, text: str, usage: dict, who: dict, thought: str = "", end: str = "stop", call: dict | None = None) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        half = len(text) // 2
        deltas: list[tuple[dict, str | None, dict]] = [
            ({"role": "assistant", "content": text[:half]}, None, {}),
            ({"content": text[half:]}, None, {}),
            *([({"tool_calls": [{"index": 0, **as_function(call)}]}, None, {})] if call else []),
            ({}, end, {"usage": usage}),
        ]
        if thought:
            deltas.insert(0, ({"role": "assistant", "content": "", "reasoning": thought}, None, {}))
        for delta, reason, extra in deltas:
            choice = {"index": 0, "delta": delta, "finish_reason": reason}
            chunk = {"id": "mock", "object": "chat.completion.chunk", **who}
            line = json.dumps({**chunk, "choices": [choice], **extra})
            self.wfile.write(b"data: " + line.encode() + b"\n\n")
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")


def serve(script: dict, port: int) -> ThreadingHTTPServer:
    handler = type("ScriptedHandler", (Handler,), {"script": script})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    return server
