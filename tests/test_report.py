from __future__ import annotations

import pytest

from pairbench import plan, report
from pairbench.settings import CONDITIONS, UsageError, digest

PAIRS = [(f"a_task/task{n}", 1, 2) for n in range(6)]
CONFIG = {
    "tool": {"version": "1.0", "wheel_sha256": "ab" * 32},
    "model": "m",
    "cooperbench": "5" * 40,
    "pair_list": "c" * 64,
    "repetitions": 5,
    "options": {"b_delay_s": 30.0, "time_limit_s": 3600.0, "step_limit": 0},
    "mock": "",
}
TRIED = {"pairs": 40, "eligible": 9}


def result(key: tuple, passed: bool, seconds: float | None = 100.0, error: str = "") -> dict:
    task, a, b, condition, repetition = key
    person = {"seconds": seconds, "stop_reason": "finished" if seconds else "time_limit"}
    combine = {"status": "clean" if passed else "conflicts", "seconds": 1.5}
    return {
        "key": ["run", *key], "task": task, "features": [a, b], "condition": condition,
        "repetition": repetition, "passed": passed, "harness_error": error, "image": "sha256:1",
        "people": {"A": person, "B": person}, "both_finished_s": seconds, "confirmations": [],
        "questions": [], "config": digest(CONFIG), "harness": "h",
        "combine": combine if condition == "separate" else None,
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
    return report.build(config, pairs, data, ["## Pilot section"], TRIED)


def test_verdict_sentences():
    text = build(rows(WINS))
    assert "| separate | 2 3 2 3 2 | 2 | 2 | 3 |" in text
    assert "serial passed more pairs than separate: its lowest repetition (4) is above the highest of separate (3)." in text
    assert "parallel and separate are not distinguishable: their repetitions overlap (3-5 and 2-3)." in text
    assert "parallel and serial are not distinguishable" in text
    assert "40 possible, 9 with both features solvable alone, 6 kept" in text


def test_a_worse_parallel_is_reported_as_it_is():
    text = build(rows({**WINS, "parallel": [0, 1, 1, 0, 0]}))
    assert "separate passed more pairs than parallel" in text and "serial passed more pairs than parallel" in text


def test_no_verdict_while_runs_are_missing_or_only_harness_errors_exist():
    data = rows(WINS)
    data[-1]["harness_error"] = "docker: gone"
    text = build(data)
    assert "No verdict yet:** 1 runs are missing" in text and "Harness errors (repeated, not counted): 1." in text
    assert "4 of 5 repetitions complete" in text and "distinguishable" not in text


def test_too_few_repetitions_or_pairs_give_no_comparison():
    assert "No verdict:** 3 repetitions" in build([r for r in rows(WINS) if r["repetition"] < 4], {**CONFIG, "repetitions": 3})
    few = build([r for r in rows(WINS) if r["task"] in ("a_task/task0", "a_task/task1")], pairs=PAIRS[:2])
    assert "No comparison." in few and "Only 2 pairs were left" in few and "## Pilot section" in few
    assert "| separate |" not in few and "distinguishable" not in few


def test_unanswered_requests_count_as_longer_than_answered_ones():
    data = rows(WINS)
    for n, row in enumerate(r for r in data if r["condition"] == "serial"):
        if n % 3:  # two of three not answered
            row["both_finished_s"] = None
    assert "| serial | 30 | not reached | 100.0 | 100.0 |" in build(data)
    assert report._seconds([10, None, 20]) == "20.0"


def test_mixing_is_refused():
    data = rows(WINS)
    with pytest.raises(UsageError, match="other settings"):
        report.check_rows([*data, {**data[0], "config": "another"}], digest(CONFIG))
    with pytest.raises(UsageError, match="different images"):
        report.check_rows([*data, {**data[0], "image": "sha256:2"}], digest(CONFIG))


def test_mock_results_carry_a_banner():
    assert "SCRIPTED MOCK MODEL" in build(rows(WINS), {**CONFIG, "mock": "reference"})
    assert "MOCK" not in build(rows(WINS)) and set(WINS) == set(CONDITIONS)
