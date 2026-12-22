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
    result = drive(tmp_path, job, model_server({}))
    if result["failure"]:
        return {"stop_reason": "harness_error", "detail": result["failure"], "named_s": None}
    return result["people"]["A"]


@pytest.mark.parametrize(
    "scenario, reason, detail",
    [
        ("answer", "finished", "named"),
        ("blip", "finished", "named"),
        ("background", "finished", "named"),
        ("silent", "time_limit", ""),
        ("crash", "tool_error", "ended with code 3"),
        ("killed", "harness_error", "signal 9"),
        ("gone", "harness_error", "lost connection to the room"),
    ],
)
def test_stop_reason(tmp_path, scenario, reason, detail):
    person = person_a(tmp_path, scenario, time_limit_s=4)
    assert person["stop_reason"] == reason and detail in person["detail"], person
    assert (person["named_s"] is not None) == (reason == "finished")
    if scenario == "background":  # over when the second turn ends, not when the first one does
        assert person["ended_s"] == pytest.approx(person["sent_s"] + 2.7, abs=0.4)
    if scenario not in ("crash", "killed"):  # there the stream may break before the room is seen dead
        assert scenario == "gone" or (person["stream_drops"] > 0) == (scenario == "blip")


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
    return {n: (v["stop_reason"], v["at"]) for n, v in watcher.verdicts.items()}


HOLD = {"always": 1, "jobs": 60, "unanswered": 330}
BUSY, IDLE = ("worker_state", {"busy": True}), ("worker_state", {"busy": False})
A_IN, B_IN = (("user_message", {"author": n}) for n in ("alder", "birch"))
STEPS = ("turn_error", {"content": "Max turns (5) reached."})
FAILED = ("turn_error", {"content": "LLM call failed: ConnectionError"})


def serial(*events) -> Watcher:
    w = Watcher(["alder", "birch"], parallel=False)
    feed(w, *events)
    return w


def test_serial_requests_of_one_turn_are_over_together_when_it_ends():
    w = serial(BUSY, A_IN, B_IN, final("alder"), final("birch"), IDLE)
    assert reasons(w) == {"alder": ("finished", 5.0), "birch": ("finished", 5.0)}
    assert w.taken["alder"] == w.taken["birch"]  # birch joined alder's turn
    assert w.named == {"alder": 3.0, "birch": 4.0}


def test_serial_request_that_comes_after_the_turn_opens_its_own():
    w = serial(BUSY, A_IN, final("alder"), IDLE, BUSY, B_IN, final("birch"), IDLE)
    assert reasons(w) == {"alder": ("finished", 3.0), "birch": ("finished", 7.0)}
    assert w.taken["alder"] != w.taken["birch"]


def test_answer_that_names_nobody_counts_at_the_end_of_the_turn():
    w = serial(BUSY, A_IN, final(), IDLE)
    assert reasons(w) == {"alder": ("finished", 3.0)} and not w.over(100, HOLD)  # birch is open


def test_a_named_request_stays_finished_when_the_turn_fails_later():
    w = serial(BUSY, A_IN, B_IN, final("alder"), STEPS, IDLE)
    assert reasons(w) == {"alder": ("finished", 5.0), "birch": ("step_limit", 5.0)}


def test_turn_opened_by_background_work_goes_on_with_the_request():
    w = Watcher(["alder"], parallel=False)
    feed(w, BUSY, A_IN, ("jobs", {"count": 1}), IDLE)
    assert w.verdicts["alder"]["waiting"] and not w.over(300, HOLD)
    for t, (event, data) in enumerate([("jobs", {"count": 0}), BUSY, final("alder"), IDLE], 400):
        w.feed(event, json.dumps({"n": t, **data}), float(t))
    assert reasons(w) == {"alder": ("finished", 403.0)}
    assert not w.over(403.5, HOLD) and w.over(404, HOLD)


def test_a_job_that_outlives_the_answer_is_not_waited_for_long():
    w = Watcher(["alder"], parallel=False)
    feed(w, BUSY, A_IN, ("jobs", {"count": 1}), final("alder"), IDLE)
    assert not w.over(60, HOLD) and w.over(64, HOLD) and reasons(w) == {"alder": ("finished", 4.0)}


@pytest.mark.parametrize(
    "event, outage, reason",
    [(STEPS, "", "step_limit"), (FAILED, "", "tool_error"), (FAILED, "HTTP 503", "harness_error")],
)
def test_turn_that_ends_in_an_error(event, outage, reason):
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
    feed(w, BUSY, *start, helper, error, end[0], final("birch", turn_id="t-4", task_id="t-4"), end[1], IDLE)
    assert reasons(w) == {"alder": ("tool_error", 5.0), "birch": ("finished", 7.0)}
    assert w.taken == {"alder": "t-2", "birch": "t-4"} and w.over(9, HOLD)
    assert w.owner({"asker": "t-4"}) == "birch" and w.owner({"asker": "main"}) == "alder"


def test_time_limit_ends_what_is_running_and_what_stops_later_changes_nothing():
    w = serial(BUSY, A_IN, final("alder"), IDLE, BUSY, B_IN)
    w.cut("time_limit", 50.0, "")
    w.feed("turn_error", json.dumps({"content": "stopped"}), 51.0)
    w.feed("worker_state", json.dumps({"busy": False}), 51.0)
    assert reasons(w) == {"alder": ("finished", 3.0), "birch": ("time_limit", 50.0)}


def test_further_request_is_watched_on_its_own():
    w = Watcher(["birch"], parallel=False)
    feed(w, BUSY, B_IN, final("birch"), IDLE)
    w.expect(["birch"])
    assert not w.over(100, HOLD)
    for t, (event, data) in enumerate([BUSY, B_IN, final("birch"), IDLE], 200):
        w.feed(event, json.dumps({"n": t, **data}), float(t))
    assert reasons(w) == {"birch": ("finished", 203.0)}


def test_scrub_removes_every_form_of_the_private_values():
    text = f"{ACCESS['base_url']} 127.0.0.1:18099 {ACCESS['api_key']} {ACCESS['model']}"
    cleaned = scrub(text, ACCESS)
    assert cleaned == "[redacted-address] [redacted-address] [redacted-key] [redacted-model]"
    private = scrub("see gpu7.example.net", {"base_url": "https://gpu7.example.net/v1"})
    assert private == "see [redacted-address]"
