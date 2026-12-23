from __future__ import annotations

import pytest

from pairbench import plan, report
from pairbench.builds import BUILD, PACKAGE
from pairbench.settings import CONDITIONS, UsageError, digest

PAIRS = [(f"a_task/task{n}", 1, 2) for n in range(6)]
CONFIG = {
    "tool": {"version": "1.0", "wheel_sha256": "ab" * 32},
    "model": "m",
    "cooperbench": "5" * 40,
    "pair_list": "c" * 64,
    "repetitions": 5,
    "b_delay_s": 30.0,
    "options": {"time_limit_s": 3600.0, "step_limit": 0, "memory": "4g", "cpus": 4.0},
    "mock": "",
}
TRIED = {"pairs_offered": 50, "pairs_tried": 40, "pairs_left": 9, "pairs_added": 0,
         "pairs_left_with_added": 9, "candidates": 53,
         "left_out": [{"task": "a_task/task9", "feature": 3, "reason": "unstable", "detail": "2 of 3"}],
         "usable_table": [["in the list", 80, 53], ["unstable", 1, 3], ["usable", 79, 50]]}  # fmt: skip


def result(key: tuple, passed: bool, seconds: float | None = 100.0, error: str = "") -> dict:
    task, a, b, condition, _ = key
    person = {"stop_reason": "finished" if seconds else "time_limit"}
    merge = {"status": "conflicts", "seconds": 1.5, "passed_as_merged": False}
    separate = condition == "separate"
    return {
        "key": ["run", *key], "task": task, "features": [a, b], "condition": condition,
        "passed": passed, "harness_error": error, "image": "sha256:1",
        "people": {"A": person, "B": person}, "both_finished_s": seconds, "a_finished_s": 40.0,
        "overlap": a == 1, "b_joined_a_turn": condition == "serial", "confirmations": [],
        "questions": [], "config": digest(CONFIG), "harness": "h",
        "b_off_s": -0.02, "clock_ratio": 1.0004, "clock_jump_s": 0.01, "model_failure_count": 3 if separate else 0,
        "merge": merge if separate else None, "resolution": person if separate else None,
        "evaluation": {"timed_out": condition == "parallel" and a == 1,
                       "installs": [{"what": "x", "usual": condition == "serial",
                                     "why": {"separate": PACKAGE, "parallel": BUILD}.get(condition, "")}]},
        "tokens": {"input": 1000, "output": 10, "unreported": 0},
        "concurrency": {"refused_writes": {"changed": 1}, "lock_waits": 2, "lock_wait_ms": 1500.0},
    }  # fmt: skip


def rows(wins: dict[str, list[int]], **more) -> list[dict]:
    """``wins[condition][repetition - 1]`` pairs pass."""
    index = {p[0]: n for n, p in enumerate(PAIRS)}
    return [
        result(key, index[key[0]] < wins[key[3]][key[4] - 1], **more) for key in plan.schedule(PAIRS, 5)
    ]


WINS = {"separate": [2, 3, 2, 3, 2], "serial": [4, 4, 5, 4, 4], "parallel": [3, 4, 4, 3, 5]}


def build(data: list[dict], config=CONFIG, pairs=PAIRS) -> str:
    begun = {c: sum(r["condition"] == c for r in data) + (c == "serial") for c in CONDITIONS}
    return report.build(config, pairs, data, ["## Pilot section"], TRIED, begun)


def test_verdict_sentences():
    text = build(rows(WINS))
    assert "| separate | 2 3 2 3 2 | 2 | 2 | 3 |" in text
    assert "serial passed more pairs than separate: its lowest repetition (4) is above the highest of separate (3)." in text
    assert "parallel and separate are not distinguishable: their repetitions overlap (3-5 and 2-3)." in text
    assert "parallel and serial are not distinguishable" in text
    assert "53 candidates, 50 usable, 40 tried, 9 left with both features solvable alone, 6 kept" in text


def test_a_worse_parallel_is_reported_as_it_is():
    text = build(rows({**WINS, "parallel": [0, 1, 1, 0, 0]}))
    assert "separate passed more pairs than parallel" in text and "serial passed more pairs than parallel" in text


def test_no_verdict_while_runs_are_missing_or_only_harness_errors_exist():
    data = rows(WINS)
    data[-1]["harness_error"] = "docker: gone"
    text = build(data)
    assert "No verdict yet:** 1 runs are missing" in text and "Harness errors (repeated, not counted): 1, see below." in text
    assert "4 of 5 repetitions complete" in text and "distinguishable" not in text


def test_too_few_repetitions_or_pairs_give_no_comparison():
    assert "No verdict:** 3 repetition(s)" in build([r for r in rows(WINS) if r["key"][5] < 4], {**CONFIG, "repetitions": 3})
    few = build([r for r in rows(WINS) if r["task"] in ("a_task/task0", "a_task/task1")], pairs=PAIRS[:2])
    assert "No comparison." in few and "Only 2 pairs were left" in few and "## Pilot section" in few
    assert "| separate |" not in few and "distinguishable" not in few


def test_separate_shows_both_numbers_and_the_conflicts():
    data = rows(WINS)
    for row in data:  # in the first repetition one merge is clean and passes as it is
        if row["condition"] == "separate" and row["key"][5] == 1 and row["task"] == "a_task/task0":
            row["merge"], row["resolution"] = {"status": "clean", "seconds": 1, "passed_as_merged": True}, None
    text = build(data)
    assert "| separate, before conflicts were resolved | 1 0 0 0 0 | 0 | 0 | 1 |" in text
    assert "Merges that conflicted, per repetition: 5 6 6 6 6 of 6." in text
    assert "clean 1, conflicts 29 | finished 29 |" in text
    assert "| serial | 30 | 30 of 30 | 30 |" in text


def set_times(data: list[dict], medians: dict[str, list[float | None]]) -> list[dict]:
    for row in data:
        row["both_finished_s"] = medians[row["condition"]][row["key"][5] - 1]
    return data


def test_faster_needs_every_repetition_below_every_repetition():
    data = set_times(rows(WINS), {"separate": [90, 95, 99, 91, 92], "serial": [100, 120, 130, 110, 105],
                                  "parallel": [70, 80, 90, 60, 75]})  # fmt: skip
    text = build(data)
    assert "| parallel | 70.0 80.0 90.0 60.0 75.0 | 60.0 | 75.0 | 90.0 |" in text
    assert ("Both finished: parallel was faster than serial: its slowest repetition (90.0) is below the fastest "
            "of serial (100.0).") in text  # fmt: skip
    assert "Both finished: parallel and separate are not distinguishable (60.0 to 90.0 and 90.0 to 99.0)." in text
    assert "Both finished: separate was faster than serial" in text
    assert "A finished: parallel and serial are not distinguishable (40.0 to 40.0 and 40.0 to 40.0)." in text


def test_unfinished_requests_count_as_longer_than_finished_ones():
    assert report._time(report._middle([10, None, 20])) == "20.0"
    data = set_times(rows(WINS), {"separate": [90] * 5, "serial": [None] * 5, "parallel": [80] * 5})
    text = build(data)
    assert "| serial | not reached not reached" in text
    assert "parallel was faster than serial: its slowest repetition (80.0) is below the fastest of serial (not reached)" in text


def test_mixing_is_refused():
    data = rows(WINS)
    with pytest.raises(UsageError, match="other settings"):
        report.check_rows([*data, {**data[0], "config": "another"}], digest(CONFIG))
    with pytest.raises(UsageError, match="different images"):
        report.check_rows([*data, {**data[0], "image": "sha256:2"}], digest(CONFIG))


def test_mock_results_carry_a_banner():
    assert "SCRIPTED MOCK MODEL" in build(rows(WINS), {**CONFIG, "mock": "reference"})
    assert "MOCK" not in build(rows(WINS)) and set(WINS) == set(CONDITIONS)


def test_attempts_that_do_not_count_are_told_per_condition():
    data = rows(WINS)
    failed = [result(tuple(r["key"][1:]), False, error="container out of memory") for r in data[:9]]
    failed = [r for r in failed if r["condition"] == "parallel"]
    text = build(data + failed)
    assert f"| parallel | {30 + len(failed)} | {len(failed)} | 0 | container out of memory {len(failed)} | 30 | 30 | 0 |" in text
    assert "| serial | 31 | 0 | 1 | none | 0 | 0 | 0 |" in text  # one attempt was interrupted


def test_what_must_be_alike_is_shown_for_every_condition():
    """Failures of the model server, in counted and in discarded attempts, and B's time."""
    data = rows(WINS)
    last = next(r for r in data if r["condition"] == "parallel")
    last["b_off_s"], last["clock_ratio"], last["clock_jump_s"] = -0.42, 0.9958, 0.09
    lost = result(tuple(last["key"][1:]), False, error="model server: HTTP 429, still at the time limit")
    lost["model_failure_count"], lost["b_off_s"] = 7, 9.0
    gone = result(tuple(last["key"][1:]), False, error="docker: gone")
    del gone["b_off_s"], gone["model_failure_count"]  # ended before anything was read from the room
    text = build([*data, lost, gone])
    assert "| separate | 30 of 30 | 90 | 0 of 0 | 0 | 0.02 | 0.02 | 0.04% | 0.01 |" in text
    assert "| serial | 0 of 30 | 0 | 0 of 0 | 0 | 0.02 | 0.02 | 0.04% | 0.01 |" in text
    assert "| parallel | 0 of 30 | 0 | 1 of 2 | 7 | 0.02 | 0.42 | 0.42% | 0.09 |" in text  # B's time: counted runs only


def test_a_step_limit_is_told_with_its_effect():
    limited = {**CONFIG, "options": {**CONFIG["options"], "step_limit": 40}}
    assert "A step limit of 40 was set. It does not treat the conditions alike" in build(rows(WINS), limited)
    assert "step limit none per turn" in build(rows(WINS)) and "treat the conditions" not in build(rows(WINS))


def test_a_difference_that_cannot_be_seen_decides_nothing():
    data = set_times(rows(WINS), {"separate": [9.0] * 5, "serial": [6.223] * 5, "parallel": [6.197] * 5})
    assert "Both finished: parallel and serial are not distinguishable (6.2 to 6.2 and 6.2 to 6.2)." in build(data)
