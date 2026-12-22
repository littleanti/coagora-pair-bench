"""Stop reasons: the driver process against a room that misbehaves in one way."""

from __future__ import annotations

import json
import sys

import pytest
from local import ACCESS, FAKE_ROOM, drive, job_for, model_server

from pairbench.inroom.driver import Watcher, scrub


def person_a(tmp_path, scenario: str, **over) -> dict:
    command = [sys.executable, str(FAKE_ROOM), scenario, "{port}"]
    job = job_for(tmp_path, command, people=1, **over)
    return drive(tmp_path, job, model_server({}))["people"]["A"]


@pytest.mark.parametrize(
    "scenario, reason, detail",
    [
        ("answer", "finished", "claimed"),
        ("blip", "finished", "claimed"),
        ("silent", "time_limit", ""),
        ("crash", "tool_error", "ended with code 3"),
        ("killed", "harness_error", "signal 9"),
        ("gone", "harness_error", "lost connection to the room"),
    ],
)
def test_stop_reason(tmp_path, scenario, reason, detail):
    person = person_a(tmp_path, scenario, time_limit_s=4)
    assert person["stop_reason"] == reason and detail in person["detail"], person
    assert (person["answered_s"] is not None) == (reason == "finished")
    if scenario not in ("crash", "killed"):  # there the stream may break before the room is seen dead
        assert (person["stream_drops"] > 0) == (scenario in ("blip", "gone"))


@pytest.mark.parametrize(
    "change, detail",
    [
        ({"base_url": "http://127.0.0.1:9/v1"}, "unreachable"),
        ({"api_key": "sk-wrong-key-000"}, "refused the key"),
        ({"model": "vendor/other-model"}, "does not serve"),
    ],
)
def test_model_server_trouble_is_a_harness_error_that_names_no_value(tmp_path, change, detail):
    access = {**model_server({}), **change}
    job = job_for(tmp_path, [sys.executable, str(FAKE_ROOM), "answer", "{port}"], people=1)
    result = drive(tmp_path, job, access)
    assert detail in result["failure"]
    assert not any(value in json.dumps(result) for value in access.values())


# ----------------------------------------------------------------------- the event reader


def feed(watcher: Watcher, *events) -> None:
    for t, (event, data) in enumerate(events):
        watcher.feed(event, json.dumps({"n": t, **data}), float(t))


def final(*names: str, **more) -> tuple[str, dict]:
    return "assistant_turn", {"final": "x", "requests": [{"author": n} for n in names], **more}


def reasons(watcher: Watcher) -> dict:
    return {n: (s["stop_reason"], s["at"]) for n, s in watcher.settled.items()}


BUSY, IDLE = ("worker_state", {"busy": True}), ("worker_state", {"busy": False})
A_IN, B_IN = (("user_message", {"author": n}) for n in ("alder", "birch"))
STEPS = ("turn_error", {"content": "Max turns (5) reached."})
FAILED = ("turn_error", {"content": "LLM call failed: ConnectionError"})


def test_serial_requests_are_answered_one_by_one():
    w = Watcher(["alder", "birch"], parallel=False)
    feed(w, BUSY, A_IN, B_IN, final("alder"), final("birch"), IDLE)
    assert reasons(w) == {"alder": ("finished", 3.0), "birch": ("finished", 4.0)}


def test_serial_run_that_never_names_a_request_ends_with_the_run():
    w = Watcher(["alder", "birch"], parallel=False)
    feed(w, BUSY, A_IN, final(), IDLE)
    assert reasons(w) == {"alder": ("finished", 2.0)}  # birch has not been taken up yet


@pytest.mark.parametrize(
    "event, outage, reason",
    [(STEPS, "", "step_limit"), (FAILED, "", "tool_error"), (FAILED, "HTTP 503", "harness_error")],
)
def test_run_that_ends_in_an_error(event, outage, reason):
    w = Watcher(["alder"], parallel=False, outage=lambda: outage)
    feed(w, BUSY, A_IN, event, IDLE)
    assert reasons(w) == {"alder": (reason, 3.0)}


def test_parallel_turns_are_judged_apart():
    w = Watcher(["alder", "birch"], parallel=True)
    start = [("scope_start", {"kind": "turn", "task_id": t, "agent": f"main · {t} · {n}"})
             for t, n in (("t-2", "alder"), ("t-4", "birch"))]  # fmt: skip
    helper = final("birch", turn_id="t-4", task_id="agt-1")  # a helper's own answer
    error = ("turn_error", {"content": "boom", "turn_id": "t-2", "task_id": "t-2"})
    end = [("scope_end", {"kind": "turn", "task_id": t}) for t in ("t-2", "t-4")]
    feed(w, *start, helper, error, end[0], final("birch", turn_id="t-4", task_id="t-4"), end[1])
    assert reasons(w) == {"alder": ("tool_error", 4.0), "birch": ("finished", 5.0)}
    assert w.owner({"asker": "t-4"}) == "birch" and w.owner({"asker": "main"}) == "alder"


def test_scrub_removes_every_form_of_the_private_values():
    text = f"{ACCESS['base_url']} 127.0.0.1:18099 {ACCESS['api_key']} {ACCESS['model']}"
    cleaned = scrub(text, ACCESS)
    assert cleaned == "[redacted-address] [redacted-address] [redacted-key] [redacted-model]"
    private = scrub("see gpu7.example.net", {"base_url": "https://gpu7.example.net/v1"})
    assert private == "see [redacted-address]"
