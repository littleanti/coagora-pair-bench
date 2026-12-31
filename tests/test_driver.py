"""Stop reasons: the driver process against a room that misbehaves in one way."""

from __future__ import annotations

import json
import sys
import time
from types import SimpleNamespace
from typing import Any

import pytest
from local import ACCESS, FAKE_ROOM, drive, job_for, model_server

from pairbench.inroom.driver import Session, Watcher
from pairbench.relay import Relay, RelayError, owner_of, scrub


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
def test_model_server_trouble_is_named_without_any_value(change, detail):
    access = {**model_server({}), **change}
    with pytest.raises(RelayError, match=detail) as e:
        Relay(access, "label").preflight()
    assert not any(value in str(e.value) for value in access.values())


def test_an_event_may_come_before_its_person_is_listed(tmp_path):
    """The thread that listens starts within ``Person()``. If it met an empty list, it died, and nobody could join."""
    session, read = Session(job_for(tmp_path, []), 0), list[str]()
    session.watcher = SimpleNamespace(feed=lambda event, raw, t: read.append(event))  # type: ignore[assignment]
    first: Any = object()
    second: Any = object()
    session._event(first, "early", "{}", 1.0)
    session.people.append(first)
    session._event(first, "later", "{}", 2.0)
    session._event(second, "again", "{}", 2.0)
    assert read == ["early", "later"]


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


@pytest.mark.parametrize("event, reason", [(STEPS, "step_limit"), (FAILED, "tool_error")])
def test_turn_that_ends_in_an_error(event, reason):
    w = Watcher(["alder"], parallel=False)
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


def in_a_queue(tmp_path) -> Session:
    """Three people whose requests are all due; the watcher is fed by hand."""
    session = Session({**job_for(tmp_path, []), "queue": True}, 0)
    session.people = [SimpleNamespace(name=n, asked=None, sent=None) for n in ("alder", "birch", "cedar")]  # type: ignore[misc]
    session.watcher.expect([p.name for p in session.people])
    return session


@pytest.mark.parametrize(
    "ends",
    [(final("alder"),), (FAILED,), (STEPS,), (), (("jobs", {"count": 1}),)],
    ids=["answered", "failed", "out of steps", "without an answer", "waiting for background work"],
)
def test_a_queue_hands_over_the_next_request_when_the_one_before_is_over_however_it_ended(tmp_path, ends):
    session = in_a_queue(tmp_path)
    (a, b, c), watcher = session.people, session.watcher
    due: list = [(3.0, c, "c"), (1.0, a, "a"), (2.0, b, "b")]
    assert session._next(due[1:], 2.5) == [due[1]] and (a.asked, b.asked, c.asked) == (2.5, 2.5, None)
    a.sent = 2.6
    due = [due[0], due[2]]
    assert session._next(due, 3.0) == []  # the room has not begun yet, which is no rest
    feed(watcher, BUSY, A_IN)
    assert session._next(due, 4.0) == []
    feed(watcher, *(("other", {}),) * 2, *ends)
    assert session._next(due, 5.0) == [] and not watcher.over(5.0, HOLD)
    watcher.feed("worker_state", json.dumps({"busy": False}), 6.0)
    assert "alder" in watcher.verdicts
    watcher.busy = True  # the tool works on after an answer, say with the result of background work
    assert session._next(due, 6.0) == []
    watcher.busy = False
    assert session._next(due, 6.0) == [due[1]]  # who asked first, not who is first in the list
    b.sent = 6.1
    assert session._next(due[:1], 7.0) == [] and not watcher.over(1000.0, HOLD)
    assert (a.asked, b.asked, c.asked) == (2.5, 2.5, 3.0)  # the moment does not change


def test_a_request_in_the_queue_is_not_lost_with_the_call_that_fails_at_the_time_limit():
    watcher = Watcher(["alder", "birch"], False, lambda since: "", dict)
    feed(watcher, BUSY, A_IN)
    watcher.cut("time_limit", 9.0, "", {"": "HTTP 503"}, ["birch"])
    assert {n: (v["stop_reason"], v["detail"]) for n, v in watcher.verdicts.items()} == {
        "alder": ("harness_error", "model server: HTTP 503, still at the time limit"), "birch": ("time_limit", "still in the queue"),
    }  # fmt: skip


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


def test_the_room_itself_must_say_that_it_is_parallel(tmp_path):
    job = job_for(tmp_path, [sys.executable, str(FAKE_ROOM), "answer", "{port}"], people=1)
    result = drive(tmp_path, {**job, "parallel": True}, model_server({}))
    assert result["failure"] == "the room works one turn at a time, not in parallel" and not result["people"]


@pytest.mark.parametrize(
    "error, broken, reason, detail",
    [
        ("LLM call failed (iter=1): 503 Server Error: x for url: y", "", "harness_error", "model server: HTTP 503"),
        ("LLM call failed (iter=1): 401 Client Error: x for url: y", "", "harness_error", "model server: HTTP 401"),
        ("LLM call failed (iter=1): 400 Client Error: too long", "lost", "tool_error", "LLM call failed"),
        ("LLM call failed (iter=1): ConnectionError: closed", "lost", "harness_error", "model server: lost"),
        ("LLM call failed (iter=1): ConnectionError: closed", "", "tool_error", "LLM call failed"),
        ("something else went wrong", "lost", "tool_error", "something else"),
    ],
)
def test_whose_trouble_a_failed_turn_is_follows_from_its_own_error(error, broken, reason, detail):
    """In a shared room the other person's calls go on, well or badly, and must not decide."""
    asked = []
    watcher = Watcher(["alder", "birch"], True, lambda since: asked.append(since) or broken)
    for turn, name, t in (("t-1", "alder", 1.0), ("t-2", "birch", 2.0)):
        start = {"kind": "turn", "task_id": turn, "agent": f"main · {turn} · {name}"}
        watcher.feed("scope_start", json.dumps(start), t)
    watcher.feed("turn_error", json.dumps({"turn_id": "t-1", "content": error}), 5.0)
    answer = {"turn_id": "t-2", "final": "ok", "requests": [{"id": "u-2", "author": "birch"}]}
    watcher.feed("assistant_turn", json.dumps(answer), 6.0)
    watcher.feed("scope_end", json.dumps({"kind": "turn", "task_id": "t-1"}), 7.0)
    assert watcher.verdicts["alder"]["stop_reason"] == reason
    assert watcher.verdicts["alder"]["detail"].startswith(detail)
    assert asked in ([], [1.0])  # since this turn began


@pytest.mark.parametrize(
    "error, latest, counts, reason",
    [
        ("LLM call failed (iter=1): 429 Client Error: x for url: y", "HTTP 429", True, "rate_limit"),
        ("LLM call failed (iter=1): 429 Client Error: x for url: y", "HTTP 429", False, "harness_error"),
        ("LLM call failed (iter=1): 529 Server Error: x for url: y", "HTTP 529", True, "rate_limit"),  # the provider has too many
        ("LLM call failed (iter=1): 529 Server Error: x for url: y", "HTTP 529", False, "harness_error"),
        ("No progress: 10 responses in a row (last: server error). Stopping.", "HTTP 200, then HTTP 529", True, "rate_limit"),
        ("LLM call failed (iter=1): 502 Server Error: x for url: y", "HTTP 502", True, "harness_error"),
        ("No progress: 10 responses in a row (last: server error). Stopping.", "HTTP 200, then HTTP 429", True, "rate_limit"),
        ("No progress: 10 responses in a row (last: server error). Stopping.", "HTTP 200, then a server error", True, "tool_error"),
        ("LLM call failed (iter=1): 402 Client Error: x for url: y", "HTTP 402", True, "harness_error"),
        ("LLM call failed (iter=1): 403 Client Error: x for url: y", "HTTP 429", True, "harness_error"),
        ("LLM call failed (iter=1): 503 Server Error: x for url: y", "HTTP 503", True, "harness_error"),
    ],
)
def test_a_request_that_ends_because_of_refused_calls_is_a_result_only_where_the_job_says_so(error, latest, counts, reason):
    """With a hosted model too many calls at once are a cost of working that way; money and access are not."""
    watcher = Watcher(["alder"], True, lambda since: "", (lambda: {"alder": latest, "birch": ""}) if counts else None)
    watcher.feed("scope_start", json.dumps({"kind": "turn", "task_id": "t-1", "agent": "main · t-1 · alder"}), 1.0)
    watcher.feed("turn_error", json.dumps({"turn_id": "t-1", "content": error}), 5.0)
    watcher.feed("scope_end", json.dumps({"kind": "turn", "task_id": "t-1"}), 7.0)
    assert watcher.verdicts["alder"]["stop_reason"] == reason


@pytest.mark.parametrize(
    "failure, counts, reason",
    [
        ("HTTP 429", True, "time_limit"), ("HTTP 200, then HTTP 429", True, "time_limit"), ("HTTP 429", False, "harness_error"),
        ("HTTP 529", True, "time_limit"), ("HTTP 200, then HTTP 529", True, "time_limit"), ("HTTP 529", False, "harness_error"),
        ("HTTP 402", True, "harness_error"), ("HTTP 503", True, "harness_error"), ("connection failed (X)", True, "harness_error"),
    ],
)  # fmt: skip
def test_a_refused_call_that_is_the_last_failure_at_the_time_limit(failure, counts, reason):
    watcher = Watcher(["alder"], True, lambda since: "", dict if counts else None)
    watcher.feed("scope_start", json.dumps({"kind": "turn", "task_id": "t-1", "agent": "main · t-1 · alder"}), 1.0)
    watcher.cut("time_limit", 9.0, "", {"alder": failure})
    assert watcher.verdicts["alder"]["stop_reason"] == reason
    assert watcher.verdicts["alder"]["detail"] == f"model server: {failure}, still at the time limit"


def test_the_relay_remembers_broken_connections_for_as_long_as_asked():
    relay = Relay(model_server({}), "label")
    relay._over("", "connection failed (X)")
    relay._over("", "HTTP 503")  # the tool's own error text says this one
    assert relay.outage(5) == "connection failed (X)"
    time.sleep(0.05)
    assert relay.outage(0.01) == ""
    for _ in range(30):
        relay._over("", "HTTP 429")
    counts = relay.counts()
    assert counts["model_failure_count"] == 32 and counts["model_failures"] == ["HTTP 429"] * 20


@pytest.mark.parametrize(
    ("latest", "ends"),
    [
        ({}, ["time_limit", "time_limit"]),
        ({"alder": "", "birch": "HTTP 429"}, ["time_limit", "harness_error"]),  # each turn for itself
        ({"alder": "HTTP 429", "birch": ""}, ["harness_error", "time_limit"]),
        ({"": "connection failed (X)"}, ["harness_error", "harness_error"]),  # one turn holds both
        ({"cedar": "HTTP 429"}, ["time_limit", "time_limit"]),
    ],
)
def test_whose_latest_call_failed_at_the_time_limit(latest, ends):
    watcher = Watcher(["alder", "birch"], True)
    for turn, name in (("t-1", "alder"), ("t-2", "birch")):
        watcher.feed("scope_start", json.dumps({"kind": "turn", "task_id": turn, "agent": f"turn · {name}"}), 1.0)
    watcher.cut("time_limit", 9.0, "", latest)
    assert [watcher.verdicts[n]["stop_reason"] for n in ("alder", "birch")] == ends


def test_a_request_that_was_answered_stays_finished_whatever_the_server_does():
    watcher = serial(("worker_state", {"busy": True}), ("user_message", {"author": "alder"}), final("alder"))
    watcher.cut("time_limit", 9.0, "", {"": "HTTP 429"})
    assert watcher.verdicts["alder"]["stop_reason"] == "finished"


def test_the_owner_of_a_call_is_the_name_in_its_last_block():
    old, new = "## Your turn\n[alder]: \"x\"", "## Your turn\nSeveral people.\n[birch]: \"see [cedar]\""
    messages = [{"content": old}, {"content": f"{new}\nmore"}]
    assert owner_of(json.dumps({"messages": messages}).encode()) == "birch"
    assert owner_of(json.dumps({"messages": [{"content": "[alder]: hello"}]}).encode()) == ""


def test_everyday_words_stay_in_what_comes_out_of_a_room():
    access = {"base_url": "https://gpu7.example.net/v1", "api_key": "EMPTY", "model": "default"}
    text = "def f(default=EMPTY): 'gpu7.example.net'"
    assert scrub(text, access, words=False) == "def f(default=EMPTY): '[redacted-address]'"
    assert "EMPTY" not in scrub(text, access) and "default" not in scrub(text, access)
