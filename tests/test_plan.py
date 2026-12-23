from __future__ import annotations

import pytest

from pairbench import plan
from pairbench.settings import CONDITIONS, UsageError

T1, T7 = "lib_task/task1", "app_task/task7"
PAIRS = [(T1, 1, 2), (T1, 2, 3), (T7, 1, 2)]


def ran(task: str, feature: int, run: int, passed: bool, error: str = "") -> dict:
    return {"key": ["pilot", task, feature, run], "passed": passed, "harness_error": error}


def play(pairs: list, outcome) -> list[dict]:
    """Do what the pilot does; ``outcome(task, feature, run)`` says whether a run passes."""
    rows: list[dict] = []
    while following := plan.pilot_next(plan.features_of(pairs), rows):
        rows.append(ran(*following, passed=outcome(*following)))
    return rows


def test_pilot_goes_through_the_file_and_drops_a_feature_that_fails_first():
    rows = play(PAIRS, lambda task, feature, run: (task, feature) != (T1, 2))
    assert [tuple(r["key"][1:]) for r in rows] == [
        (T1, 1, 1), (T1, 1, 2), (T1, 1, 3), (T1, 2, 1), (T1, 3, 1), (T1, 3, 2), (T1, 3, 3),
        (T7, 1, 1), (T7, 1, 2), (T7, 1, 3), (T7, 2, 1), (T7, 2, 2), (T7, 2, 3),
    ]  # fmt: skip
    assert plan.tally(PAIRS, plan.features_of(PAIRS), rows) == {
        "pairs_tried": 3, "pairs_left": 1, "features_tried": 5, "features_dropped_after_first_run": 1,
        "features_dropped_after_three_runs": 0, "features_solvable": 4,
    }  # fmt: skip


def test_runs_left_lie_between_all_failing_and_all_passing():
    assert plan.pilot_left(plan.features_of(PAIRS), []) == (5, 15)
    assert plan.pilot_left(plan.features_of(PAIRS), [ran(T1, 1, 1, True), ran(T1, 2, 1, False)]) == (5, 11)


def test_a_harness_error_is_not_a_failed_task():
    assert plan.pilot_next(plan.features_of(PAIRS), [ran(T1, 1, 1, passed=False, error="docker")]) == (T1, 1, 1)


def test_two_of_three_passes_are_needed():
    one = [(T1, 1, 2)]
    rows = play(one, lambda task, feature, run: run != 2 if feature == 1 else run == 1)
    assert plan.solvable(plan.features_of(one), rows) == {(T1, 1)}
    assert plan.tally(one, plan.features_of(one), rows)["features_dropped_after_three_runs"] == 1
    with pytest.raises(UsageError, match="not complete"):
        plan.solvable(plan.features_of(one), rows[:-1])


def test_other_pairs_are_those_of_the_same_features_in_the_same_task():
    pairs = [(T1, 2, 4), (T1, 1, 2), (T7, 1, 2)]
    assert plan.other_pairs(pairs, plan.features_of(pairs)) == [(T1, 1, 4)]
    assert plan.other_pairs([(T1, 1, 2)], [(T1, 1), (T1, 2)]) == []
    assert plan.other_pairs([(T1, 1, 2)], [(T1, 1), (T1, 2), (T1, 5)]) == [(T1, 1, 5), (T1, 2, 5)]


def test_what_was_left_out_takes_its_pairs_along_but_not_its_partner():
    out = [{"task": T1, "feature": 1, "reason": "second"}, {"task": T7, "feature": 2, "reason": "first"}]
    features = plan.usable_features(PAIRS, out)
    assert features == [(T1, 2), (T1, 3), (T7, 1)] and plan.of_features(PAIRS, features) == [(T1, 2, 3)]
    assert plan.usable_features(PAIRS, []) == plan.features_of(PAIRS)
    both = [*out, {"task": T1, "feature": 2, "reason": "first"}]
    assert plan.usable_table(PAIRS, both, ("first", "second", "third")) == [
        ["in the list", 5, 3], ["first", 2, 3], ["second", 1, 0], ["third", 0, 0], ["usable", 2, 0]
    ]  # fmt: skip


def test_all_that_are_left_are_kept_or_a_number_spread_over_repositories():
    left = [("b_task/task1", 1, n) for n in range(2, 6)] + [("b_task/task2", 1, 2)]
    left += [("a_task/task3", 1, 2), ("c_task/task4", 1, 2), ("c_task/task4", 1, 3)]
    assert plan.choose(left, None) == plan.choose(left, 8) == left
    assert plan.choose(left, 5) == [left[0], left[1], left[5], left[6], left[7]]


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


@pytest.mark.parametrize(
    "times, delay",
    [([29.6], 5), ([30.0], 10), ([50.0], 15), ([3.0], 5), ([213.0], 55), ([900, 41, 200], 50), ([20, 40.2], 10)],
)
def test_the_delay_of_b_is_a_quarter_of_the_median_in_steps_of_5_s(times, delay):
    """50 s: a quarter is 12.5 s, in the middle between 10 and 15; Python's ``round`` would go down."""
    assert plan.b_delay(times) == delay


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
