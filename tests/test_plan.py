from __future__ import annotations

import pytest

from pairbench import plan
from pairbench.settings import CONDITIONS, UsageError

FEATURES = {"lib_task/task1": [1, 2, 3], "app_task/task7": [1, 2]}


def ran(task: str, feature: int, run: int, passed: bool, error: str = "") -> dict:
    return {"key": ["pilot", task, feature, run], "passed": passed, "harness_error": error}


def test_pilot_first_tries_everything_once_then_repeats_what_passed():
    assert plan.pilot_todo(FEATURES, []) == [
        ("app_task/task7", 1, 1), ("app_task/task7", 2, 1),
        ("lib_task/task1", 1, 1), ("lib_task/task1", 2, 1), ("lib_task/task1", 3, 1),
    ]  # fmt: skip
    rows = [ran(t, f, 1, passed=(f == 1)) for t, fs in FEATURES.items() for f in fs]
    assert plan.pilot_todo(FEATURES, rows) == [
        ("app_task/task7", 1, 2), ("lib_task/task1", 1, 2), ("app_task/task7", 1, 3), ("lib_task/task1", 1, 3),
    ]  # fmt: skip


def test_a_harness_error_is_not_a_failed_task():
    rows = [ran("lib_task/task1", 1, 1, passed=False, error="docker")]
    assert ("lib_task/task1", 1, 1) in plan.pilot_todo(FEATURES, rows)


def test_two_of_three_passes_are_needed():
    one = {"lib_task/task1": [1, 2]}
    rows = [ran("lib_task/task1", 1, n, passed=n != 2) for n in (1, 2, 3)]
    rows += [ran("lib_task/task1", 2, n, passed=n == 1) for n in (1, 2, 3)]
    assert plan.solvable(one, rows) == {"lib_task/task1": [1]}
    with pytest.raises(UsageError, match="not complete"):
        plan.solvable(one, rows[:-1])


def test_choice_is_spread_over_repositories_then_tasks_and_repeatable():
    pairs = [("a_task/task1", 1, n) for n in range(2, 9)] + [("a_task/task2", 1, 2), ("b_task/task3", 1, 2)]
    pairs += [("c_task/task4", 1, 2), ("c_task/task4", 1, 3)]
    chosen = plan.choose(pairs, 6)
    assert [p[0] for p in chosen] == [
        "a_task/task1", "b_task/task3", "c_task/task4", "a_task/task2", "c_task/task4", "a_task/task1",
    ]  # fmt: skip
    assert plan.choose(list(reversed(pairs)), 6) == chosen
    assert len(plan.choose(pairs, 100)) == len(pairs)


def frozen(count: int) -> dict:
    return plan.freeze({"pairs": [{"task": f"a_task/task{n}", "features": [1, 2]} for n in range(count)]})


def test_a_changed_or_short_list_is_refused():
    assert len(plan.check_frozen(frozen(6))) == 6
    changed = frozen(7)
    changed["pairs"].pop()
    with pytest.raises(UsageError, match="hash does not match"):
        plan.check_frozen(changed)
    with pytest.raises(UsageError, match="only 5 pairs"):
        plan.check_frozen(frozen(5))
    assert len(plan.check_frozen(frozen(5), allow_few=True)) == 5
    with pytest.raises(UsageError, match="empty"):
        plan.check_frozen(frozen(0), allow_few=True)


def test_schedule_rotates_the_conditions():
    pairs = [(f"a_task/task{n}", 1, 2) for n in range(6)]
    runs = plan.schedule(pairs, 5)
    assert len(runs) == len(set(runs)) == 90
    assert [r[4] for r in runs] == sorted(r[4] for r in runs)  # one repetition after the other
    order = {(r[4], r[0]): [x[3] for x in runs if (x[4], x[0]) == (r[4], r[0])] for r in runs}
    assert all(sorted(o) == sorted(CONDITIONS) for o in order.values())
    for task, _, _ in pairs:  # the order of a pair changes from each repetition to the next
        assert all(order[n, task] != order[n + 1, task] for n in range(1, 5))
    for n in range(1, 6):  # and in every repetition each condition comes first equally often
        assert sorted(order[n, t][0] for t, _, _ in pairs) == sorted(CONDITIONS * 2)
