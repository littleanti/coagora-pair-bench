"""Numbers from the files a room leaves behind."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from statistics import median

from pairbench import store


def concurrency(folder: Path) -> dict:
    """Refused writes and lock waits (written by the tool only when turns can overlap)."""
    refused: dict[str, int] = {}
    waits: list[float] = []
    for path in sorted(folder.glob("**/sessions/**/concurrency.jsonl")):
        for row in store.read(path)[0]:
            if row.get("event") == "stale_write":
                reason = str(row.get("reason"))
                refused[reason] = refused.get(reason, 0) + 1
            elif row.get("event") == "lock":
                waits.append(float(row.get("wait_ms") or 0))
    return {
        "refused_writes": refused,
        "locks": len(waits),
        "lock_waits": sum(w >= 1 for w in waits),
        "lock_wait_ms": round(sum(waits), 1),
        "lock_wait_max_ms": round(max(waits, default=0.0), 1),
    }


def early_answers(folder: Path) -> bool | str | None:
    """Whether the tool asks the agent to answer each request as soon as it can, as the room itself has written down.
    "plain": an answer can come before the end of a turn, but the agent is told nothing about when to give it.
    None if it does not say."""
    lines = [row for path in folder.glob("**/sessions/**/concurrency.jsonl") for row in store.read(path)[0]]
    return next((row.get("early_answers") for row in lines if row.get("event") == "room"), None)


def requests(folder: Path, roles: dict[str, str]) -> dict[str, dict]:
    """How far each person's request came, by role, from the tool's own records; seconds since the room took it.
    ``roles`` tells who is behind a connection or, in a parallel room, a person's id. For somebody with several
    requests it is the first."""
    phases: dict[str, dict[str, dict]] = {}  # request -> phase -> its first line
    for path in sorted(folder.glob("**/sessions/**/concurrency.jsonl")):
        for row in store.read(path)[0]:
            if row.get("event") == "turn" and row.get("request"):
                phases.setdefault(row["request"], {}).setdefault(str(row.get("phase")), row)
    found: dict[str, dict] = {}
    for request, by in phases.items():
        begun = by.get("enqueue")
        role = begun and (roles.get(begun.get("conn", "")) or roles.get(begun.get("person", "")))
        if not begun or not role or role in found:
            continue

        def after(phase: str, by: dict = by, begun: dict = begun) -> float | None:
            return round((by[phase]["mono_ms"] - begun["mono_ms"]) / 1000, 3) if phase in by else None

        read = by.get("dispatch", {})
        found[role] = {
            "request": request, "turn": read.get("turn"), "joined": read.get("joined"), "read_s": after("dispatch"),
            "first_token_s": after("first_token"), "complete_s": after("complete"),
            "ended": by.get("ended", {}).get("reason"),
        }  # fmt: skip
    return found


#: How a call of a tool begins that DeepSeek's model writes as text.
AS_TEXT = "<｜DSML｜"
_ANSWER_NOW = re.compile(r"Answer (the user )?now with `complete`")


def calls_as_text(folder: Path) -> int | None:
    """How many answers of the model hold a call of a tool as plain text, by the tool's own record of the answers that it
    could not use; it asked again after each. None if the raw data are missing."""
    if not any(folder.glob("**/sessions/**/*.jsonl")):
        return None
    paths = folder.glob("**/sessions/**/failures.jsonl")  # only if there was one
    return sum(AS_TEXT in (row.get("text") or "") for path in paths for row in store.read(path)[0])


def told_to_answer(folder: Path) -> int | None:
    """How often the tool refused to ``wait`` because somebody had written, and told the agent to answer "now": it says so
    with and without early answers. None if the raw data are missing."""
    paths = list(folder.glob("**/sessions/**/history.jsonl"))
    rows = [row for path in paths for row in store.read(path)[0] if row.get("tool") == "wait"]
    return sum(bool(_ANSWER_NOW.search(row.get("content") or "")) for row in rows) if paths else None


def model_calls(folder: Path) -> list[dict]:
    """The answered model calls of the room, from the tool's own records: time of day, seconds of writing, tokens.
    The tool writes a call's line after it has run the tools that the call asked for: the call ended before them."""
    calls = []
    for path in sorted(folder.glob("**/sessions/**/turns.jsonl")):
        for row in store.read(path)[0]:
            if row.get("llm_ms") and row.get("ttft_ms") is not None:
                written = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")).timestamp()
                end = written - (row.get("tool_ms") or 0) / 1000
                writing = (row["llm_ms"] - row["ttft_ms"]) / 1000
                output = row.get("output_tokens") or 0
                calls.append({"begun": end - row["llm_ms"] / 1000, "ended": end, "output": output, "writing_s": writing})
    return calls


def relayed(calls: list[dict], key: list, attempt: int) -> list[dict]:
    """The same as :func:`model_calls`, from what the relay wrote down (``calls.jsonl``). To the tool the first token of a
    call is the first one after the thoughts, while the thoughts are among the output tokens; the relay's first token is
    the first thought. So only the relay tells the speed of a model that reasons."""
    return [
        {"begun": c["begun"], "ended": c["begun"] + c["seconds"], "output": c["output"], "writing_s": c["seconds"] - c["first_token_s"]}
        for c in calls
        if (c.get("key"), c.get("attempt"), c["kind"]) == (key, attempt, "room") and c["over"] and c["output"] and c["first_token_s"] is not None
    ]


# The next three follow ``study/analyse.py``.


def _measurable(calls: list[dict]) -> list[dict]:
    """Too few tokens or too short a time give no speed."""
    return [c for c in calls if c["output"] >= 20 and c["writing_s"] > 0.2]


def early_speed(calls: list[dict], seconds: float) -> float | None:
    """Output tokens per second of the calls that end within so many seconds of the first call's start: how fast the
    model server was before the conditions differ. None if there is no such call."""
    begin = min((c["begun"] for c in calls), default=0.0)
    early = [c for c in _measurable(calls) if c["ended"] <= begin + seconds]
    return round(sum(c["output"] for c in early) / sum(c["writing_s"] for c in early), 3) if early else None


def speed(calls: list[dict]) -> float | None:
    """Output tokens per second of a call, the median."""
    each = [c["output"] / c["writing_s"] for c in _measurable(calls)]
    return round(median(each), 3) if each else None


def overlap(calls: list[dict], others: list[dict]) -> float | None:
    """The share of the time of ``calls`` during which another one of them, or one of ``others``, was open."""
    shared = 0.0
    for call in calls:
        reached = call["begun"]
        for other in sorted((c for c in [*calls, *others] if c is not call), key=lambda c: c["begun"]):
            begin, end = max(other["begun"], reached), min(other["ended"], call["ended"])
            if end > begin:
                shared += end - begin
                reached = end
    return round(shared / sum(c["ended"] - c["begun"] for c in calls), 4) if calls else None
