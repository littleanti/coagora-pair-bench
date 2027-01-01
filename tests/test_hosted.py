"""The study with a hosted model (``--study deepseek``): what its plan fixes, each rule by itself, and one whole tiny study."""

from __future__ import annotations

import itertools
import json
import math
import random
import re
import statistics
from collections import Counter
from types import SimpleNamespace

import pytest
from test_mixed import hosted, patch_for, run_row, work  # noqa: F401  (a fixture)
from test_runner import PREPARED, TASK

from pairbench import cli, collect, costs, hosted_report, load, mixed, mixed_report, plan, runner, stats, store, studies
from pairbench.relay import Call
from pairbench.settings import UsageError, digest

STUDY = studies.DEEPSEEK
LATE, SERIAL, PARALLEL, QUEUE = "serial-late", "serial", "parallel", "queue"
#: Eight pairs of three tasks; the last two are not among those of the earlier studies.
PAIRS = [("a/t1", 1, n) for n in (2, 3, 4)] + [("a/t2", 1, n) for n in (2, 3)] + [("b/t1", 1, n) for n in (2, 3, 4)]
CONFIG = {
    "study": "deepseek", "mock": "", "server": {"provider": "baidu"}, "model": "m", "repetitions": 1, "serial_load": None,
    "tool": {"version": "1", "wheel_sha256": "ab" * 32}, "cooperbench": "c" * 40, "pair_list": "d" * 64, "questions": "e" * 64,
    "options": {"time_limit_s": 1000.0, "step_limit": 100}, "delays_s": {"A": 0.0, "B": 10.0, "C": 20.0, "D": 30.0},
}  # fmt: skip


# ------------------------------------------------------------------------------- the schedule


def test_the_study_runs_as_its_plan_says():
    """35 pairs x 4 conditions x 2 repetitions, blocks back to back, first every pair once, the four orders in turn."""
    pairs = [("t", 1, n) for n in range(2, 37)]
    runs = STUDY.schedule(pairs, STUDY.repetitions)
    assert len(runs) == len(set(runs)) == 280 and [r[4] for r in runs] == [1] * 140 + [2] * 140
    blocks = [runs[i : i + 4] for i in range(0, 280, 4)]
    assert [{r[:3] for r in b} for b in blocks] == [{pair} for pair in pairs] * 2
    orders = [tuple(r[3] for r in b) for b in blocks]
    assert all(order == orders[i % 4] for i, order in enumerate(orders))
    # A balanced Latin square: every condition once in every place, and once right after every other one.
    assert all({o[place] for o in orders[:4]} == set(STUDY.conditions) == {SERIAL, LATE, PARALLEL, QUEUE} for place in range(4))
    assert sorted(pair for o in orders[:4] for pair in itertools.pairwise(o)) == sorted(itertools.permutations(STUDY.conditions, 2))
    assert all(one != two for one, two in zip(orders[:35], orders[35:], strict=True))  # a pair has another order the second time
    assert STUDY.schedule(pairs, 1) == runs[:140]


def test_the_order_of_the_pairs_is_drawn_once_with_the_seed(tmp_path, monkeypatch):
    """Every pair that is usable, whatever the solo runs say; the earlier ones are only remembered."""
    prepared = {"pairs": [list(p) for p in PAIRS], "features": [list(f) for f in plan.features_of(PAIRS)]}
    config = {**prepared, "candidates": 9, "left_out": [], "usable_table": [], "model": "m"}
    store.write(tmp_path / "pilot/config.json", config)
    for n, (t, f) in enumerate(plan.features_of(PAIRS)):
        store.append(tmp_path / "pilot/results.jsonl", {
            "key": ["pilot", t, f, 1], "config": digest(config), "task": t, "harness_error": "", "passed": n > 0, "a_finished_s": 100.0})  # fmt: skip
    store.write(tmp_path / "earlier.json", plan.freeze({"pairs": [{"task": t, "features": [a, b]} for t, a, b in PAIRS[:6]]}))
    args = SimpleNamespace(study="deepseek", pairs=None, trial=None, earlier=tmp_path / "earlier.json", work=tmp_path, mock="")
    monkeypatch.setattr(cli, "_repetitions", lambda args: 2)
    frozen, more = cli._hosted_pairs(args, prepared)
    drawn = plan.check_frozen(frozen)
    assert drawn == random.Random(20261230).sample(PAIRS, 8) and drawn != PAIRS
    assert cli._hosted_pairs(args, prepared)[0] == frozen and "seed 20261230" in frozen["rule"]
    assert more["earlier_pairs"] == [list(p) for p in PAIRS[:6]] and more["repetitions"] == 2
    fixed = mixed.fixed(frozen | {"pair_list": "x"}, {}, 1, False, STUDY)
    assert fixed["pair_order"] == [list(p) for p in drawn] and "pair_order" not in mixed.fixed(frozen | {"pair_list": "x"}, {}, 1, False)


def test_the_comparisons_are_two_of_the_mixed_study_and_three_more():
    assert STUDY.primary[:2] == studies.MIXED.primary[:2]
    assert [c[1:] for c in STUDY.primary[2:]] == [
        (studies.BOTH, PARALLEL, SERIAL, studies.LATER), (studies.C_ANSWER, SERIAL, QUEUE, studies.SOONER), (studies.D_ANSWER, SERIAL, QUEUE, studies.SOONER),
    ]  # fmt: skip
    assert (STUDY.seed, studies.MIXED.seed, stats.RESAMPLES) == (20261230, 20261229, 10_000)


# ------------------------------------------------------------------------------- the statistics


def test_the_signs_of_a_task_turn_together():
    draw = random.Random(3)
    for tasks in (1, 3, 6):
        values = {(f"t{n % tasks}", 1, n): round(draw.gauss(0.4, 1), 1) for n in range(11)}
        given = sorted((v for v in values.items() if v[1]), key=lambda v: abs(v[1]))
        rank = {pair: sum(abs(w) < abs(d) for _, w in given) + (sum(abs(w) == abs(d) for _, w in given) + 1) / 2 for pair, d in given}
        by = {t: sum(math.copysign(rank[p], d) for p, d in given if p[0] == t) for t in {p[0] for p, _ in given}}
        sums = [abs(sum(s * w for s, w in zip(signs, by.values(), strict=True))) for signs in itertools.product((1, -1), repeat=len(by))]
        expected = sum(s >= abs(sum(by.values())) - 1e-9 for s in sums) / len(sums)
        assert stats.signed_rank_by_task(values) == pytest.approx(expected)
    alone = {(f"t{n}", 1, 2): d for n, d in enumerate([0.5, -0.1, 0.3, 0.3, 0.9, -0.2, 0.0])}
    assert stats.signed_rank_by_task(alone) == pytest.approx(stats.signed_rank(list(alone.values())))
    # A pair without any difference has no say, nor has a task that has no other pairs.
    same = {("t0", 1, 90): 0.0, ("new", 1, 1): 0.0}
    assert stats.signed_rank_by_task(alone | same) == stats.signed_rank_by_task(alone) and stats.signed_rank_by_task(same) == 1
    # Eleven pairs that all agree are no more than the two tasks that they come from.
    assert stats.signed_rank_by_task({(f"t{n % 2}", 1, n): 1.0 + n for n in range(11)}) == 0.5


def test_the_interval_draws_tasks_with_all_of_their_pairs():
    values = {("one", 1, n): 0.0 for n in range(9)} | {("two", 1, 1): 1.0}
    by_pair = stats.interval_of(values, studies.MIXED)
    assert by_pair == (0.0, 0.0) and stats.interval_of(values, STUDY) == (0.0, 1.0)
    assert stats.interval_of({("one", 1, n): float(n) for n in range(9)}, STUDY) == (4.0, 4.0)  # one task says nothing about others
    # By hand, with the seed and the number of draws of the plan.
    values, draw = {p: 0.1 * n * n for n, p in enumerate(PAIRS)}, random.Random(20261230)
    tasks = [[values[p] for p in PAIRS if p[0] == t] for t in ("a/t1", "a/t2", "b/t1")]
    drawn = sorted(statistics.median(sum(draw.choices(tasks, k=3), [])) for _ in range(10_000))
    assert stats.interval_of(values, STUDY) == (drawn[250], drawn[-251])


def test_the_hodges_lehmann_estimate():
    assert stats.hodges_lehmann([1.0, 2.0, 6.0]) == 2.75  # 1, 1.5, 2, 3.5, 4, 6


# ------------------------------------------------------------------------------- the report


def row(pair, condition, n, **more) -> dict:
    """A run that counts. ``more``: B's end, C's and D's waits, A's answer, refused calls, cost."""
    made = run_row(pair, condition, n, **{k: v for k, v in more.items() if k in ("C", "D", "both", "speed", "read")})
    both = more.get("both", 200.0)
    made["key"][0] = "deepseek"
    made["tokens"] |= {"cached": 800, "cost": more.get("cost", 0.002), "http_429": more.get("refused", 0), "waited_s": 7.0 * more.get("refused", 0),
                       "calls": 9, "reasoning": 60, "abandoned": 0, "unreported": 0, "written": 90, "writing_s": more.get("writing", 0.6)}  # fmt: skip
    made["asked"]["C"]["named_late_s"], made["asked"]["D"]["named_late_s"] = more.get("late"), None
    made["people"] = {
        "A": {"sent_s": 0.0, "ended_s": 100.0, "named_s": more.get("A", 90.0)}, "B": {"sent_s": 10.0, "ended_s": both or 1000.0},
        "C": {"sent_s": 20.0, "ended_s": 25.0}, "D": {"sent_s": 30.0, "ended_s": 35.0},
    }  # fmt: skip
    made["people"] = {q: {**p, "turn": f"turn-{q}", "stop_reason": "finished"} for q, p in made["people"].items()}
    return made | {"started_at": "2027-01-04T10:00:00+00:00", "wall_s": 210.0, "first_call": {"input": 6500, "cached": more.get("first", 0)}, "providers": {"Baidu": 9}, "passed": more.get("passed", True)}


def study_rows(repetitions: int = 1, **by_condition) -> list[dict]:
    return [
        row((t, a, b), c, n, **by_condition.get(c.replace("-", "_"), lambda i, n: {})(PAIRS.index((t, a, b)), n))
        for t, a, b, c, n in STUDY.schedule(PAIRS, repetitions)
    ]


def blocks(at_once: float, spread: float = 0.0, refused: int = 0) -> list[dict]:
    """One alone takes 2 s; ``at_once`` times as long, a block more and a block less."""
    def made(i: int, n: int) -> list[dict]:
        seconds = 2.0 if n == 1 else 2.0 * at_once * (1 + spread * (-1) ** i)
        return [{"seconds": seconds, "refused": refused if n == 3 else 0, "failure": "", "input": 3200, "cached": 0, "output": 219}] * n

    return [{"block": [*p, 1], "order": [1, 2, 3], "whole": True, "groups": {str(k): made(i, k) for k in (1, 2, 3)}} for i, p in enumerate(PAIRS)]


def build(rows, pairs=PAIRS, repetitions: int = 1, **more) -> str:
    begun = dict(Counter(r["condition"] for r in rows))
    given = {"begun": begun, "calls": [], "blocks": blocks(1.0), "earlier": PAIRS[:6], "ended": None, "as_text": lambda row: 0, **more}
    return mixed_report.build({**CONFIG, "repetitions": repetitions}, pairs, [], rows, **given)


def section(text: str, head: str) -> str:
    """From this headline to the next one."""
    return text.partition(head)[2].partition("\n#")[0]


def test_the_report_corrects_five_comparisons_together_and_tests_by_task(monkeypatch):
    rows = study_rows(serial=lambda i, n: {"C": 5.0, "both": 100.0}, parallel=lambda i, n: {"both": 200.0})
    text = build(rows)
    main = section(text, "## The comparisons named in advance, all blocks")
    assert main.count("\n| ") == 2 + 5 and "| Hodges-Lehmann |" in main
    # Three tasks that agree: 2 of 8 ways; five comparisons together.
    assert "| 3. one turn or two, both features | A and B both finished, s | parallel / serial | 2.00 [2.00, 2.00] | 2.00 | 0 / 8 / 8 | 0.2500 | 1.0000 |" in main
    assert "| 4. joining or queueing, code question | C's answer (code), s | serial / queue | 0.50 [0.50, 0.50] | 0.50 | 8 / 0 / 8 | 0.2500 | 1.0000 |" in main
    monkeypatch.setattr(mixed_report, "p_of", lambda logs, study: 0.004 if any(logs.values()) else 1.0)
    main = section(build(rows), "## The comparisons named in advance, all blocks")
    assert main.count("| 0.0040 | 0.0200 |") == 3 and "`serial` took 0.50 times as long as `queue` (median over pairs): sooner, as expected." in main
    assert "seed 20261230" in text and "turning the signs of whole tasks" in text and "The order of the pairs was drawn" in text
    assert "`serial-late`: the same without being asked to." in text.replace("**", "`") and "first repetition only" not in text
    assert "8 pairs, 1 repetition; 32 of 32 runs done." in text and "over its repetitions" not in text
    assert "Its times count from the moment it was put into the queue." in text and "a pair in all 4 conditions" in text
    assert "choice" not in text and "A's open turn" not in text and "into A's turn" not in text  # not a condition of this study
    assert "without the pairs of the probes" not in text


@pytest.mark.parametrize("idea, other", [("answering early", "serial_late"), ("joining instead of waiting", "queue")])
def test_what_counts_against_answering_early_and_against_joining(idea, other):
    rows = study_rows(serial=lambda i, n: {"both": 200.0, "passed": False}, **{other: lambda i, n: {"both": 150.0}})
    text = section(build(rows, read={}), "### What else would count against each idea")
    found = [line.split(" | ")[1:] for line in text.splitlines() if line.startswith(f"| {idea}")]
    assert [(what.partition(" in `")[0], so) for what, _, so in found] == [
        ("fewer right answers to the code question than", "no |"), ("fewer right answers to the progress question than", "no |"),
        ("fewer runs pass than", "yes |"), ("both features take over 1.10 times as long as", "yes |"),
    ]  # fmt: skip


@pytest.mark.parametrize("others, whole", [(10.0, True), (30.0, False)])
def test_own_turns_for_questions_have_an_interval_a_fixed_sentence_and_no_test(others, whole):
    """The interval draws tasks: one of the three with the other answer is enough for it to reach over to the other side."""
    rows = study_rows(serial=lambda i, n: {"C": 20.0, "D": 20.0}, parallel=lambda i, n: {"C": 10.0 if i < 5 else others, "D": 40.0})
    text = section(build(rows), "## An own turn for a quick question")
    interval = "0.50 [0.50, 0.50]" if whole else "0.50 [0.50, 1.50]"
    assert f"| the code question | C's answer (code), s | parallel / serial | {interval} | " in text
    assert "| the progress question | D's answer (progress), s | parallel / serial | 2.00 [2.00, 2.00] | 2.00 | 0 / 8 / 8 |" in text
    assert ("the code question: **the whole interval lies on the side of `parallel`. Own turns answered it sooner,**" in text) == whole
    assert ("- the code question: the interval does not lie wholly on the side of `parallel`." in text) != whole
    assert "- the progress question: the interval does not lie wholly on the side of `parallel`." in text
    assert "Described, not tested." in text and "Holm" not in text


def test_a_difference_is_worded_by_what_was_predicted(monkeypatch):
    monkeypatch.setattr(mixed_report, "p_of", lambda logs, study: 0.001)
    slower = build(study_rows(serial=lambda i, n: {"both": 100.0}))
    assert "`parallel` took 2.00 times as long as `serial` (median over pairs): later, as expected." in slower
    faster = build(study_rows(serial=lambda i, n: {"both": 400.0}))
    assert "`parallel` took 0.50 times as long as `serial` (median over pairs): sooner, **the other way**." in faster


def test_a_direction_needs_the_median_and_the_hodges_lehmann_estimate_on_the_same_side(monkeypatch):
    """Five pairs a little sooner and three much later: the median is 0.90, the other estimate 1.90."""
    rows = study_rows(serial=lambda i, n: {"both": 200.0}, parallel=lambda i, n: {"both": 180.0 if i < 5 else 800.0})
    assert "0.90 times as long as `serial` (median over pairs): no difference shown.\n" in build(rows)
    monkeypatch.setattr(mixed_report, "p_of", lambda logs, study: 0.001)
    main = section(build(rows), "## The comparisons named in advance, all blocks")
    assert "| 1.90 | 5 / 3 / 8 |" in main
    assert "`parallel` took 0.90 times as long as `serial` (median over pairs): the times differ, but the direction is not clear:" in main
    assert "sooner" not in main and "the other way" not in main and "as expected" not in main
    # The mixed study's rule was fixed before: the median alone.
    runs = {((k[1], k[2], k[3]), "choice" if k[4] == PARALLEL else PARALLEL, k[5]): r
            for k, r in ((r["key"], r) for r in rows) if k[4] != LATE}  # fmt: skip
    of_mixed = {k: v for k, v in CONFIG.items() if k != "study"}
    assert "`choice` took 0.90 times as long as `parallel` (median over pairs): sooner, as expected." in "\n".join(mixed_report.primary(runs, of_mixed))


@pytest.mark.parametrize(
    "at_once, spread, found",
    [(1.02, 0.0, "**holds**"), (1.5, 0.0, "**does not hold**"), (1.1, 0.1, "**not established**"), (1.1, 0.0, "**not established**")],
)
def test_the_condition_of_h4_goes_by_the_whole_interval(at_once, spread, found):
    text = section(build(study_rows(), blocks=blocks(at_once, spread, refused=1)), "## The condition of H4")
    assert found in text and "comparison" not in text and sum(word in text for word in ("**holds**", "**does not hold**", "**not established**")) == 1
    assert "8 of 8 blocks are compared. The" in text and "| 3 at once | 24 |" in text and "| 24 | 0 | none |" in text


@pytest.mark.parametrize("group, ratio, found", [("3", 60 ** (1 / 5), "**does not hold**"), ("1", 60 ** -1.0, "**holds**")])
def test_a_call_before_a_block_that_failed_counts_as_its_whole_time(group, ratio, found):
    """All others take 2 s, so a failed one 60 times as long: one of the five at once, or the one alone."""
    some = blocks(1.0)
    for n, block in enumerate(some):
        first = {**block["groups"][group][0], "seconds": 0.1, "output": 0, "failure": "HTTP 429" if n else "no whole answer in 120 s"}
        block["groups"][group] = [first, *block["groups"][group][1:]]
    text = section(build(study_rows(), blocks=some), "## The condition of H4")
    assert found in text and f"| **at once / alone** | {ratio:.2f} [{ratio:.2f}, {ratio:.2f}] |" in text and "8 of 8 blocks are compared. The" in text
    reasons = "| 8 | HTTP 429 7, no whole answer in 120 s 1 |"
    assert ("| 3 at once | 24 | 2.00 | 219 | 0 " if group == "3" else "| alone | 8 | 120.00 | - | 0 ") + reasons in text
    assert text.count("| 0 | none |") == 2 and "One that failed counts as 120 s, alone or at once." in text
    lines, _ = costs._before_blocks(some, [], 1)
    assert ("- 3 at once: 2.00 s" if group == "3" else "- 1 at once: 120.00 s") in "\n".join(lines) and "0 refusals, 8 failed (count as 120 s)" in "\n".join(lines)


def test_only_a_block_without_its_six_calls_is_left_out():
    some = blocks(1.0)
    some[0]["whole"] = False
    out = "Left out here: 1, in which a call was never made or was not answered by the pinned provider."
    for less in (some, some[1:]):  # the second one was stopped by an answer of another provider
        assert f"7 of 8 blocks are compared. {out} The condition holds if" in build(study_rows(), blocks=less)
    assert "8 of 8 blocks are compared. The" in build(study_rows(), blocks=[*some, blocks(1.0)[0]])  # made again
    assert "So the condition is **not established**" in build(study_rows(), blocks=[])


def test_the_earlier_pairs_are_a_second_table_without_a_test():
    rows = study_rows(serial=lambda i, n: {"both": 100.0 if i < 6 else 400.0})
    text = section(build(rows), "## The comparisons named in advance, only the 6 pairs of the earlier studies")
    assert "| parallel / serial | 2.00 [2.00, 2.00] | 2.00 | 0 / 6 / 6 |\n" in text and "Holm" not in text and "expected" not in text


def test_refused_calls_are_told_by_condition_and_their_blocks_left_out_of_a_second_look():
    rows = study_rows(parallel=lambda i, n: {"refused": 2 if i == 0 else 0, "cost": 0.004, "writing": 3.0 if i == 0 else 0.6},
                      serial=lambda i, n: {"first": 4489, "writing": 0})  # fmt: skip
    text = build(rows)
    second = section(text, "## The same, without the blocks in which a call was refused (HTTP 429 or 529)")
    assert "7 of 8 blocks." in second and "| 0 / 0 / 7 |" in second and "| 0 / 0 / 8 |" not in second
    hosted_ = section(text, "### The hosted model")
    assert "| output tokens, median | of them reasoning, median |" in hosted_
    assert "| of them reasoning, median | output tokens/s while writing | cached share of the input |" in hosted_
    assert "| parallel | 8 | 2 | 1 | 14 | 14 | 9 | 1,000 | 100 | 60 | 100.0 | 80.0% | 0.00400 | 0.00400 |" in hosted_  # 720 in 7.2 s
    assert "| serial | 8 | 0 | 0 | 0 | 0 | 9 | 1,000 | 100 | 60 | - | 80.0% |" in hosted_
    assert "Not so if that call was refused as one too many (HTTP 429 or 529): then the run counts" in text
    # In turn over the 8 blocks, `serial` is in every place twice.
    assert [line for line in hosted_.splitlines() if line.startswith("| 1 | 8 |")] == ["| 1 | 8 | 0 | 4,489 | 6,500 |"]


def test_questions_that_met_no_running_turn_are_counted():
    rows = study_rows()
    for r in rows:
        if r["condition"] == PARALLEL:  # all is done before D asks; C's own turn is still running when it does
            r["people"]["A"]["ended_s"] = r["people"]["B"]["ended_s"] = 19.0
            r["people"]["C"]["ended_s"] = 31.0
        if r["condition"] == QUEUE:  # handed over when the others were done, but they had asked before; one never was
            r["people"]["C"] |= {"asked_s": 20.0, "sent_s": 200.0, "ended_s": 205.0}
            r["people"]["D"] |= {"asked_s": 30.0, "sent_s": None if r["key"][1:4] == ["b/t1", 1, 4] else 205.0, "ended_s": 1000.0}
    text = build(rows)
    assert "| code question met no running turn | 0 of 8 | 0 of 8 | 8 of 8 | 0 of 8 |" in text
    assert "| progress question met no running turn | 0 of 8 | 0 of 8 | 0 of 8 | 0 of 8 |" in text
    assert "| a message never left the queue | 0 of 8 | 0 of 8 | 0 of 8 | 1 of 8 |" in text


def test_answers_that_named_nobody_at_first_are_counted():
    text = build(study_rows(serial_late=lambda i, n: {"late": 2.8 if i < 3 else None}))
    assert "| code answer had come before, word for word, but named nobody: timed at the repeat | 0 of 8 | 3 of 8 | 0 of 8 | 0 of 8 |" in text
    assert "| progress answer had come before, word for word, but named nobody: timed at the repeat | 0 of 8 | 0 of 8 | 0 of 8 | 0 of 8 |" in text


def test_long_waits_and_what_sharing_costs_the_first_one_are_described_in_all_conditions():
    rows = study_rows(serial=lambda i, n: {"A": 60.0, "C": 31.0, "D": 5.0}, serial_late=lambda i, n: {"A": 120.0},
                      queue=lambda i, n: {"A": 30.0, "both": 150.0, "C": 121.0 if i else None, "D": 61.0, "read": 50.0})  # fmt: skip
    text = build(rows)
    part = section(text, "### Long waits for an answer")
    assert "| over 30 s | over 60 s | over 120 s |" in part and "and one in a queue for the end of all work before it. No verdict" in part
    assert "| serial | 16 | 31.0 | 31.0 | 50% | 0% | 0% |" in part and "| queue | 16 | 121.0 | 980.0 | 100% | 100% | 50% |" in part
    assert "| `queue` | questions | median, s | 90th percentile, s | longest, s |" in part and "| asked until the model read it | 16 | 50.0 | 50.0 | 50.0 |" in part
    part = section(text, "## Described, not tested")
    assert "| median over runs | serial | serial-late | parallel | queue | serial-late / serial, over pairs [95 %] | parallel / serial" in part
    first = "| A's answer (feature 1), s | 60.0 | 120.0 | 90.0 | 30.0 | 2.00 [2.00, 2.00] | 1.50 [1.50, 1.50] | 0.50 [0.50, 0.50] |"
    assert first in part and "What sharing costs the one who was first is in the line" in part
    assert "| A and B both finished, s | 200.0 | 200.0 | 200.0 | 150.0 | 1.00 [1.00, 1.00] | 1.00 [1.00, 1.00] | 0.75 [0.75, 0.75] |" in part


PROBED = [*PAIRS[:3], ("go_chi_task/task26", 1, 2), ("pallets_jinja_task/task1559", 1, 2), PAIRS[3], ("pallets_jinja_task/task1621", 1, 6), PAIRS[4]]


def test_a_second_look_leaves_out_the_tasks_after_which_early_answers_were_developed():
    rows = [row((t, a, b), c, n, C=5.0 if c == SERIAL and (t, a, b) in PAIRS else 10.0) for t, a, b, c, n in STUDY.schedule(PROBED, 1)]
    head, all_ = "## The same, without the pairs of the probes' tasks", "## The comparisons named in advance, all blocks"
    why = "were developed after probes on go_chi_task/task26, pallets_jinja_task/task1559, pallets_jinja_task/task1621, with another model."
    text = build(rows, PROBED)
    assert "5 of 8 pairs. Early answers, which `serial` has" in section(text, head) and why in section(text, head) and "was designed after" not in text
    # Tested by task, too: five pairs of two tasks.
    assert "| 0.50 [0.50, 0.50] | 0.50 | 5 / 0 / 5 | 0.5000 | 1.0000 |" in section(text, head) and "| 5 / 0 / 8 |" in section(text, all_)
    # Ended after seven of the eight blocks, so there are too few pairs for a test.
    text = section(build(rows[:-1], PROBED, ended={"at": "2027-01-05", "why": "x"}), head)
    assert "4 of 7 pairs. Early answers" in text and "Described, not tested." in text and "| 0.50 [0.50, 0.50] | 0.50 | 4 / 0 / 4 |\n" in text and "Holm |" not in text
    assert "probes" not in build(rows[:-1], PROBED)  # nor anything else before the end


def as_text(*lines: str | None) -> str:
    return "".join(json.dumps({"failure_signal": "NO_JSON", "text": text, "thinking": "<｜DSML｜ calls>"}) + "\n" for text in lines)


def test_calls_written_as_text_are_counted_in_the_record_of_the_tool(tmp_path):
    session = tmp_path / "attempt-1/room-1/sessions/1798681960"
    session.mkdir(parents=True)
    assert collect.calls_as_text(tmp_path / "attempt-1") is None is collect.calls_as_text(tmp_path / "attempt-2")
    (session / "turns.jsonl").write_text("{}\n")
    assert collect.calls_as_text(tmp_path / "attempt-1") == 0  # the tool writes no file if it could use every answer
    lines = as_text("<｜DSML｜ calls>\n<｜DSML｜ invoke name=", "Now the tests.\n<｜DSML｜ calls>", None, '[{"action": "shell"')
    (session / "failures.jsonl").write_text(lines, encoding="utf-8")
    assert collect.calls_as_text(tmp_path / "attempt-1") == 2


def test_calls_written_as_text_and_turns_that_broke_off_are_told_by_condition():
    rows = study_rows()
    of = {SERIAL: [0, 0, 0, 0, 1, 2, 3, 12], LATE: [0] * 8, PARALLEL: [1, 1, 1, 1, 2, 2, None, None], QUEUE: [None] * 8}
    counts = {tuple(r["key"]): of[r["condition"]][PAIRS.index(tuple(r["key"][1:4]))] for r in rows}
    for r in rows:
        if r["key"][1:4] == list(PAIRS[7]) and r["condition"] in (SERIAL, PARALLEL):  # A's and B's work broke off
            for q in "AB":
                r["people"][q] |= {"stop_reason": "tool_error", **({"turn": "turn-1"} if r["condition"] == SERIAL else {})}
    text = section(build(rows, as_text=lambda r: counts[tuple(r["key"])]), "### Calls of tools that the model wrote as text")
    assert [line for line in text.splitlines() if line.startswith("| ")][2:] == [
        "| serial | 8 | 18 | 25.0% | 0.5 | 4 of 8 | 1 |",  # of nine calls a run; one turn for both
        "| serial-late | 8 | 0 | 0.0% | 0 | 0 of 8 | 0 |",
        "| parallel | 8 | 8 | 14.8% | 1 | 6 of 6 | 2 |",
        "| queue | 8 | - | - | - | - | 0 |",
    ]
    assert "**The raw data of some runs are missing** (parallel 2, queue 8)" in text and "`<｜DSML｜ calls> ...`" in text
    assert "are missing" not in section(build(rows), "### Calls of tools that the model wrote as text")

    def nobody_asks(row: dict) -> int:
        raise AssertionError

    assert "wrote as text" not in build(rows[:-1], as_text=nobody_asks)


def test_the_report_reads_the_attempt_that_counts(tmp_path, capsys):
    folder, pair = tmp_path / "mock/reference/deepseek", PAIRS[0]
    frozen = plan.freeze({"pairs": [{"task": pair[0], "features": list(pair[1:])}], "without": []})
    config = {**CONFIG, "mock": "reference", "questions": frozen["sha256"]}
    store.write(folder / "questions.json", frozen)
    store.write(folder / "config.json", config)
    for *_, c, n in STUDY.schedule([pair], 1):
        store.append(folder / "results.jsonl", row(pair, c, n) | {"attempt": 2, "config": digest(config)})
        for attempt, such in ((1, 5), (2, 1 if c == SERIAL else 0)):
            session = runner.raw_folder(folder, ("deepseek", *pair, c, n)) / f"attempt-{attempt}/room-1/sessions/17"
            session.mkdir(parents=True)
            (session / "failures.jsonl").write_text(as_text(*["<｜DSML｜ calls>"] * such, None), encoding="utf-8")
    assert cli.main(["mixed", "report", "--study", "deepseek", "--work", str(tmp_path), "--mock", "reference"]) == 0
    text = capsys.readouterr().out
    assert "| serial | 1 | 1 | 11.1% | 1 | 1 of 1 | 0 |" in text and "| queue | 1 | 0 | 0.0% | 0 | 0 of 1 | 0 |" in text


def test_blocks_of_even_speed_are_even_in_all_conditions():
    rows = study_rows(serial_late=lambda i, n: {"speed": 90.0 if i == 0 else 50.0})
    text = section(build(rows), "## The same, only blocks with an even speed")
    assert "median of all 4 conditions, 50.0 tokens/s, in each of them: 7 of 8 blocks, from 7 pairs" in text


def test_attempts_that_were_interrupted_are_told():
    """They have a folder and no row, as the harness was killed."""
    rows = [{"key": ["deepseek", *PAIRS[0], SERIAL, 1], "condition": SERIAL, "harness": "h", "harness_error": "docker: x"}, *study_rows()]
    assert "Attempts that do not count: 1." in build(rows)
    text = build(rows, begun={SERIAL: 12, LATE: 8, PARALLEL: 9, QUEUE: 8})
    assert "32 of 32 runs done. Attempts that do not count: 5, 4 of them interrupted." in text
    lost = section(text, "### Attempts that do not count")
    assert "| condition | attempts | harness errors | interrupted | reasons |" in lost
    assert "Attempts that do not count: 2, 1 of them interrupted or under way." in build(rows[:-1], begun={SERIAL: 9, LATE: 8, PARALLEL: 8, QUEUE: 8})
    assert "| serial | 12 | 1 | 3 | docker: x 1 |" in lost and "| serial-late | 8 | 0 | 0 | none |" in lost and "| parallel | 9 | 0 | 1 | none |" in lost


# -------------------------------------------------------------------------- before the end


def test_before_the_end_a_report_does_not_depend_on_any_outcome():
    calls = [{"call": "1", "kind": "room", "sent": True, "status": 200, "cost": 0.5, "input": 10, "cached": 5, "output": 2, "reasoning": 1, "limited": True}]
    one, other = study_rows()[:-1], study_rows()[:-1]
    for n, r in enumerate(other):
        for q in "CD":
            r["asked"][q].update(answered_s=1.0 + n, right=False)
        r.update(both_finished_s=17.0 + n, a_finished_s=3.0, passed=False, speed=9.0, early_speed=5.0)
        r["tokens"].update(input=77, output=n, reasoning=n, cost=9.0)
    text = build(one, calls=calls)
    assert text == build(other, calls=calls, blocks=blocks(3.0))
    assert "**No comparison yet:** 1 runs are missing." in text
    assert "cost of all 1 calls, those of discarded attempts and before the blocks included: $0.5000" in text
    assert "10 input, 5 of them cached, 2 output, 1 of them reasoning" in text and "refused as too many (HTTP 429 or 529): 1" in text


def ends_after(whole: int) -> str:
    """26 pairs were planned. The second block lacks a run, and ``whole`` others are complete; of these the last run is
    much slower than all others."""
    pairs = [(f"a/t{n % 8}", 1, n) for n in range(26)]
    todo = STUDY.schedule(pairs, 1)[: 4 * (whole + 1) + 3]
    rows = [row((t, a, b), c, n, both=100.0 if c == SERIAL else 200.0) for t, a, b, c, n in todo]
    del rows[5]
    return build(rows, pairs, ended={"at": "2027-01-05T10:00:00+00:00", "why": "the model is gone"})


def test_a_study_that_ends_early_is_tested_on_the_complete_blocks_of_24_pairs():
    text = ends_after(24)
    assert "**Ended early,** on 2027-01-05T10:00:00+00:00: the model is gone. 24 of 26 blocks are complete." in text
    assert "They are of 24 pairs, and each pair counts once, with the mean over its complete blocks." in text
    assert "the comparisons are tested on them; 6 runs of other blocks are left out" in text and "102 of 104 runs done" in text
    main = section(text, "## The comparisons named in advance, all blocks")
    assert "| parallel / serial | 2.00 [2.00, 2.00] | 2.00 | 0 / 24 / 24 | 0.0078 | 0.0391 |" in main and "later, as expected" in main
    assert "## The same, without the blocks in which a call was refused" in text


@pytest.mark.parametrize("seconds, estimate", [(0, "2.00 [2.00, 2.00] | 2.00"), (12, "2.00 [2.00, 4.00] | 2.83"), (14, "4.00 [2.00, 4.00] | 2.83")])
def test_a_pair_with_two_complete_blocks_counts_as_one_with_their_mean(seconds, estimate):
    """All 26 pairs have their first block, with a ratio of 2, and so many a second one, with a ratio of 8."""
    pairs = [(f"a/t{n % 8}", 1, n) for n in range(26)]
    todo = STUDY.schedule(pairs, 2)[: 4 * (26 + seconds) + 1]
    rows = [row((t, a, b), c, n, both=(200.0 if n == 1 else 800.0) if c == PARALLEL else 100.0) for t, a, b, c, n in todo]
    text = build(rows, pairs, 2, ended={"at": "2027-01-05", "why": "x"})
    assert f"{26 + seconds} of 52 blocks are complete. They are of 26 pairs," in text and "1 runs of other blocks are left out" in text
    assert f"| parallel / serial | {estimate} | 0 / 26 / 26 | 0.0078 | 0.0391 |" in section(text, "## The comparisons named in advance, all blocks")


def test_two_blocks_of_a_pair_are_not_two_pairs():
    """All blocks of 13 pairs are complete, and no block of the other 13."""
    pairs = [(f"a/t{n % 8}", 1, n) for n in range(26)]
    rows = [row((t, a, b), c, n) for t, a, b, c, n in STUDY.schedule(pairs, 2) if b < 13]
    text = build(rows, pairs, 2, ended={"at": "2027-01-05", "why": "x"})
    assert "26 of 52 blocks are complete. They are of 13 pairs," in text and "as a test takes at least 24 pairs; 0 runs" in text and "Holm |" not in text


def test_with_fewer_pairs_nothing_is_tested():
    text = ends_after(23)
    assert "23 of 26 blocks are complete. They are of 23 pairs, and" in text
    assert "By the rule of the plan they are only described, as a test takes at least 24 pairs; 6 runs" in text
    main = section(text, "## The comparisons named in advance, all blocks")
    assert "**Described, not tested.**" in main and "| parallel / serial | 2.00 [2.00, 2.00] | 2.00 | 0 / 23 / 23 |\n" in main
    assert "Holm |" not in text and "expected" not in text and "is it so?" not in text and "A second look" not in text
    assert "## Described, not tested" in text and "## The condition of H4" in text


def test_a_report_always_says_that_the_study_was_ended():
    text = build(study_rows(), ended={"at": "2027-01-05T10:00:00+00:00", "why": "the model is gone"})
    assert "**Ended,** on 2027-01-05T10:00:00+00:00: the model is gone. 8 of 8 blocks are complete." in text
    assert "32 of 32 runs done" in text and "as a test takes" not in text and "| p, Holm |" in text


def test_what_began_after_the_end_never_counts():
    rows = study_rows()
    for r in rows[-5:]:
        r["started_at"] = "2027-01-05T10:00:00+00:00"  # the end waits for the run under way, so this one began later
        r["both_finished_s"] = 1.0
    text = build(rows, ended={"at": "2027-01-05T10:00:00+00:00", "why": "x"})
    assert "6 of 8 blocks are complete" in text and "3 runs of other blocks are left out" in text and "27 of 32 runs done" in text
    assert "5 attempts that began after the end do not count" in text and "| 0 / 0 / 6 |" in text


def test_an_ended_study_without_a_complete_block_has_nothing_to_describe():
    text = build(study_rows()[:2], ended={"at": "2027-01-05", "why": "x"})
    assert "0 of 8 blocks are complete" in text and "No pair has runs to compare." in text


# --------------------------------------------------------------------------------- the delays


def solo_rows(times: list[float | None]) -> tuple[dict, list[dict]]:
    config = {"features": [["t", n] for n in range(len(times))], "pairs": [], "candidates": 1, "left_out": [], "usable_table": [], "model": "m"}
    return config, [
        {"key": ["pilot", "t", n, 1], "harness_error": "", "passed": t is not None, "a_finished_s": t} for n, t in enumerate(times)
    ]


def test_the_delays_come_from_one_solo_run_of_each_feature():
    config, rows_ = solo_rows([100.0, 160.0, 200.0, None])  # the failed one has no say, as in the first study
    made = mixed.solo(config, rows_)
    assert made["delays_s"] == {"B": 40.0, "C": 80.0, "D": 120.0} and plan.b_delay([100.0, 160.0, 200.0]) == 40
    assert (made["solo"]["runs"], made["solo"]["passed"], made["solo"]["config"]) == (4, 3, {"model": "m"})
    again = [*rows_, {"key": ["pilot", "t", 0, 2], "harness_error": "", "passed": True, "a_finished_s": 9999.0}]
    assert mixed.solo(config, again) == made  # one run each
    with pytest.raises(UsageError, match="1 of 4 usable features have no solo run yet"):
        mixed.solo(config, rows_[:-1])
    with pytest.raises(UsageError, match="no solo run passed"):
        mixed.solo(*solo_rows([None, None]))


# -------------------------------------------------------------------- the calls before a block


class TestLab:
    """A ``MixedLab`` without its rooms."""

    __test__ = False

    def __new__(cls, folder, study=STUDY):
        lab = object.__new__(mixed.MixedLab)
        lab.__dict__.update(folder=folder, study=study, mock="", label="m", config={}, frozen={})
        lab.access = {"base_url": "x", "api_key": "k", "model": "m", "server": {"provider": "baidu"}}
        lab.settings = SimpleNamespace(model_profile={"request_fields": {"a": 1}})
        return lab


def test_a_block_whose_six_calls_all_failed_compares_nothing():
    """All of them count as 120 s, so its ratio would be 1 and speak for the condition."""
    some = blocks(1.5)
    for block, but in ((some[0], 0), (some[1], 1)):  # of the second one the one alone was answered
        for n in ("1", "2", "3")[but:]:
            block["groups"][n] = [{**c, "output": 0, "failure": "HTTP 529" if n == "3" else "HTTP 503"} for c in block["groups"][n]]
    text = section(build(study_rows(), blocks=some), "## The condition of H4")
    assert "7 of 8 blocks are compared. Left out here: 1, in which all six calls failed (HTTP 503 3, HTTP 529 3). The condition" in text
    assert "| 3 at once | 21 |" in text and "| **at once / alone** | 1.50 [1.50, " in text and "**does not hold**" in text
    lost = "6 of 8 blocks are compared. Left out here: 1, in which a call was never made or was not answered by the pinned provider. Left out here: 1, in which all six"
    assert lost in build(study_rows(), blocks=some[:-1])
    assert "0 of 1 blocks are compared." in hosted_report.overlapping(some[:1], {tuple(some[0]["block"])}, STUDY)[0]


def test_before_each_block_come_calls_of_one_size_in_alternating_order(tmp_path, monkeypatch):
    made: list[int] = []
    failing: list[str] = []

    def together(relay, count):
        assert relay.fields == {"a": 1} and relay.server == {"provider": "baidu"}
        made.append(count)
        return [{"seconds": 1.0, "refused": 0, "failure": "".join(failing)}] * count

    monkeypatch.setattr(load, "together", together)
    lab = TestLab(tmp_path)
    for t, a, b, c, n in STUDY.schedule(PAIRS[:3], 1):
        lab.before(("deepseek", t, a, b, c, n))
    assert made == [1, 2, 3, 3, 2, 1, 1, 2, 3]  # once in a block, not before every run
    assert [b["order"] for b in store.read(tmp_path / "blocks.jsonl")[0]] == [[1, 2, 3], [3, 2, 1], [1, 2, 3]]
    TestLab(tmp_path).before(("deepseek", *PAIRS[0], SERIAL, 1))  # the harness started again
    assert len(made) == 9
    # Calls that failed count, so they are not made again.
    failing.append("HTTP 503")
    lab.before(("deepseek", *PAIRS[3], SERIAL, 1))
    lab.before(("deepseek", *PAIRS[3], SERIAL, 1))
    assert len(made) == 12 and store.read(tmp_path / "blocks.jsonl")[0][-1]["whole"]
    TestLab(tmp_path, studies.MIXED).before(("mixed", *PAIRS[4], SERIAL, 1))  # the old study has none
    assert len(made) == 12


def test_a_block_with_a_call_missing_is_not_whole(tmp_path, monkeypatch):
    """A call that died, as its record could not be written, left nothing behind."""
    made = {n: blocks(1.0)[0]["groups"][str(n)] for n in (1, 2, 3)}
    monkeypatch.setattr(load, "together", lambda relay, count: made[count][: 0 if count == 3 else None])
    TestLab(tmp_path).before(("deepseek", *PAIRS[0], SERIAL, 1))
    TestLab(tmp_path).before(("deepseek", *PAIRS[0], SERIAL, 1))
    found = store.read(tmp_path / "blocks.jsonl")[0]
    assert [b["whole"] for b in found] == [False, False]  # made again as long as no run of the block is done
    store.append(tmp_path / "results.jsonl", {"key": ["deepseek", *PAIRS[0], SERIAL, 1], "harness_error": ""})
    TestLab(tmp_path).before(("deepseek", *PAIRS[0], LATE, 1))
    assert len(store.read(tmp_path / "blocks.jsonl")[0]) == 2
    assert "0 of 8 blocks are compared. Left out here: 8, in which a call was never made or was not answered by the pinned provider. So the condition is **not established**" in build(study_rows(), blocks=found)
    trial, solo = made_before()  # nor does it stop the forecast
    assert "forecast for everything, hours" in decide(trial._replace(blocks=found), solo)


def test_a_wrong_provider_before_a_block_stops_the_command(tmp_path, monkeypatch):
    monkeypatch.setattr(load, "together", lambda relay, count: relay.strays.append("an answer came from the provider X") or [])
    with pytest.raises(UsageError, match="the calls before a block: an answer came from the provider X"):
        TestLab(tmp_path).before(("deepseek", *PAIRS[0], SERIAL, 1))
    assert not (tmp_path / "blocks.jsonl").exists()


# ---------------------------------------------------------------------------- one whole study


@pytest.fixture
def tiny(work, monkeypatch):  # noqa: F811
    """One usable pair of three usable features, so that two pairs are left for a trial."""
    task = work.path / "cooperbench/dataset" / TASK / "feature3"
    task.mkdir()
    (task / "feature.md").write_text("feature three")
    (task / "feature.patch").write_text(patch_for("two").replace("'two'", "'three'"))
    prepared = {**PREPARED, "features": [[TASK, 1], [TASK, 2], [TASK, 3]]}
    (work.path / "prepared.json").write_text(json.dumps(prepared))
    monkeypatch.setattr(plan, "b_delay", lambda times: 1)  # instead of at least 5 s
    return work


def call(work, *command: str) -> int:  # noqa: F811
    return cli.main([*command, "--work", str(work.path), "--mock", "reference"])


def server(work) -> list[str]:  # noqa: F811
    """The model thinks before it answers, so nothing is left for words in the small calls."""
    options, path = hosted(work, spending_limit=20), work.path / "profile.json"
    profile = json.loads(path.read_text())
    profile["request_fields"]["reasoning"] = {"effort": "high"}
    path.write_text(json.dumps(profile))
    return options


def test_a_tiny_study_from_the_trial_to_the_report(tiny, capsys, tmp_path, monkeypatch):
    folder = tiny.path / "mock/reference/deepseek"
    summary = ["summary", "--trial", "first", "--server", str(tiny.path / "server.json")]
    logged = Call.as_dict
    slow = {"first_token_s": 1.0, "seconds": 3.0}
    monkeypatch.setattr(Call, "as_dict", lambda c: logged(c) | (slow if c.kind == "room" and c.seconds is not None else {}))
    # A trial, with a pair that the study does not have.
    questions = ["mixed", "questions", "--study", "deepseek", "--trial", "first"]
    assert call(tiny, *questions, "--pair", f"{TASK}:1+2") == 2  # is the study's
    assert f"each one of: {TASK}:1+3, {TASK}:2+3" in capsys.readouterr().err
    for more in (["--repetitions", "1"], ["--after-trial", "first"]):
        assert call(tiny, *questions, "--pair", f"{TASK}:1+3", *more) == 2
        assert "are for the questions of a study with a hosted model itself" in capsys.readouterr().err
    assert call(tiny, *questions, "--pair", f"{TASK}:1+3") == 0  # before any solo run
    assert "next: pairbench mixed run --study deepseek --trial first" in capsys.readouterr().out
    trial = ["mixed", "run", "--study", "deepseek", "--trial", "first", *server(tiny), "--b-delay", "1"]
    for other in ("serial-load", "choice"):
        assert call(tiny, *trial, "--condition", other) == 2
    assert call(tiny, *trial, "--limit", "2") == 0
    assert call(tiny, *summary[:3]) == 2 and "depends on its spending_limit" in capsys.readouterr().err
    assert call(tiny, *summary) == 0
    found = go_list(capsys.readouterr().out)
    assert [met for *_, met in found.values()] == ["not known yet"] * 7
    assert call(tiny, *trial) == 0
    assert "next: pairbench pilot --once, then pairbench summary --trial first --server FILE" in capsys.readouterr().out
    first = store.read(tiny.path / "mock/reference/trial-first/results.jsonl")[0]
    config = runner.read_config(tiny.path / "mock/reference/trial-first")
    assert [r["condition"] for r in first] == list(STUDY.orders[0]) and config["repetitions"] == 1 and config["delays_s"] == {"A": 0.0, "B": 1.0, "C": 2.0, "D": 3.0}
    assert config["trial"]["pairs"] == [f"{TASK}:1+3"] and not folder.exists() and {tuple(r["strays"]) for r in first} == {()}

    # The solo runs, and what the authors decide by.
    questions = ["mixed", "questions", "--study", "deepseek", "--earlier", str(tiny.path / "pairs.json"), "--after-trial", "first", "--repetitions", "1"]
    run = ["mixed", "run", "--study", "deepseek", "--allow-few-pairs", *server(tiny)]
    assert call(tiny, *questions) == 2  # no solo run yet
    assert call(tiny, "pilot", "--once", *server(tiny)) == 0
    solo = store.read(tiny.path / "mock/reference/pilot/results.jsonl")[0]
    assert sorted(r["key"][2] for r in solo) == [1, 2, 3] and {r["key"][3] for r in solo} == {1}
    capsys.readouterr()
    assert call(tiny, *summary) == 0
    text = capsys.readouterr().out
    assert "|  | serial | serial-late | parallel | queue |" in text and "| cost of 2 runs, $ |" in text  # one usable pair, two repetitions
    assert re.search(r"\| of them reasoning, per run( \| [1-9],\d\d\d){4} \|", text) and "reasoning off" not in text
    assert "Calls of one size before 1 blocks:" in text and "- 3 at once: " in text and "would cost about $" in text
    assert text.count("0 refusals, 0 failed") == 3 and "--study deepseek --after-trial first --repetitions 2\n" in text
    found = go_list(text)
    assert found["solo runs that pass"] == ("3 of 3", "at least 50%", "yes") and found["the pin in the trial"][2] == "yes"
    assert found["B's delay by the solo runs"] == ("1 s", "at least 10 s", "**no**") and found["forecast for everything, $"][1:] == ("below 20", "yes")
    assert "**1 of 7 do not hold, so the study is not made as it is:** B's delay by the solo runs." in text

    # The study.
    assert call(tiny, *questions[:4], *questions[-4:-1], "2") == 2 and "--earlier names the list" in capsys.readouterr().err
    for missing in (questions[:-2], [*questions[:-4], *questions[-2:]]):
        assert call(tiny, *missing) == 2 and "--repetitions is needed, and --after-trial" in capsys.readouterr().err
    assert call(tiny, *questions) == 2 and "by the plan it is --repetitions 2: with 2 everything would take 0." in capsys.readouterr().err
    assert not (folder / "questions.json").exists()
    with monkeypatch.context() as m:
        m.setattr(hosted_report, "MOST_HOURS", 0)
        assert call(tiny, *questions[:-1], "2") == 2 and "by the plan it is --repetitions 1" in capsys.readouterr().err
        assert call(tiny, *questions) == 0
    assert "B, C and D ask after 1, 2, 3 s; repetitions: 1" in capsys.readouterr().out
    assert call(tiny, *run, "--b-delay", "9") == 2 and "frozen with the questions" in capsys.readouterr().err
    assert call(tiny, *questions[:-1], "2") == 2 and "never overwritten" in capsys.readouterr().err  # nor is the number of repetitions
    assert call(tiny, *run[:5]) == 2 and "name it with --server" in capsys.readouterr().err
    assert call(tiny, *run[:5], *hosted(tiny)) == 2 and "needs spending_limit" in capsys.readouterr().err
    server(tiny)
    assert call(tiny, *run, "--time-limit", "77") == 2  # the solo runs had other settings
    assert call(tiny, *run, "--limit", "2") == 0
    said = capsys.readouterr().out
    assert "2 runs now; 2 runs left. The same command goes on" in said  # no time per run: it would be that of known conditions
    assert said.count(": PASS") == 2  # said of a mock only: see test_before_the_end_the_screen_says_nothing_of_a_run
    config = runner.read_config(folder)
    assert (config["study"], config["delays_s"]) == ("deepseek", {"A": 0.0, "B": 1.0, "C": 2.0, "D": 3.0})
    assert config["block_calls"] == {"input": 3138, "output": 219, "at_once": [1, 2, 3]} and config["orders"] == [list(o) for o in STUDY.orders]
    assert config["pair_order"] == [[TASK, 1, 2]] and config["repetitions"] == 1
    report = ["mixed", "report", "--study", "deepseek"]
    assert call(tiny, *report) == 0 and "**No comparison yet:** 2 runs are missing" in capsys.readouterr().out
    assert call(tiny, "mixed", "audit", "--study", "deepseek") == 2
    assert call(tiny, *run) == 0 and "next: pairbench mixed audit --study deepseek" in capsys.readouterr().out
    assert call(tiny, *run, "--repetitions", "2") == 2 and "the repetitions are frozen" in capsys.readouterr().err
    rows = store.read(folder / "results.jsonl")[0]
    assert not [r["harness_error"] for r in rows if r["harness_error"]]
    assert [r["key"][4:] for r in rows] == [[c, 1] for c in STUDY.orders[0]]
    assert all(j.get("refused_counts") for j in tiny.jobs[-4:]) and len(tiny.jobs) == 4 + 3 + 4
    assert [bool(j.get("queue")) for j in tiny.jobs[-4:]] == [c == QUEUE for c in STUDY.orders[0]]
    assert all(r["passed"] and r["asked"]["C"]["right"] and r["tokens"]["reasoning"] > 1000 for r in rows)
    assert all(150 < r["speed"] < 400 for r in rows)  # over 300 tokens in 2 s by the relay; the tool's records say 100 tokens/s
    (queued,) = (r for r in rows if r["condition"] == QUEUE)
    ends = [queued["people"][q]["ended_s"] for q in "ABC"]
    assert queued["asked"]["D"]["right"] and all(e <= queued["people"][q]["sent_s"] for e, q in zip(ends, "BCD", strict=True))
    made, calls = store.read(folder / "blocks.jsonl")[0], costs.calls(folder / "calls.jsonl")
    assert [(b["block"], b["order"], b["whole"]) for b in made] == [([TASK, 1, 2, 1], [1, 2, 3], True)]
    before = [c for c in calls if c["kind"] == "block"]
    assert [c["output"] for c in before] == [c["reasoning"] for c in before] == [219] * 6 and not any(c["failure"] for c in before)
    assert len(before) == 6 and all("key" not in c and c["provider"] == "Baidu" and c["cost"] > 0 for c in before)
    paid = sum(r["tokens"]["cost"] for r in rows) + sum(c["cost"] for c in before)
    assert costs.add_up(calls).known == pytest.approx(paid)
    of_trial, of_solo = (costs.add_up(costs.calls(tiny.path / f"mock/reference/{f}/calls.jsonl")).known for f in ("trial-first", "pilot"))
    assert costs.spent(folder.parent).known == pytest.approx(paid + of_trial + of_solo) and min(of_trial, of_solo) > 0  # one limit for all

    assert call(tiny, "mixed", "audit", "--study", "deepseek", "--output", str(tmp_path / "read.json")) == 0
    assert "next: pairbench mixed report --study deepseek --audit FILE" in capsys.readouterr().out
    sheet = json.loads((tmp_path / "read.json").read_text())
    for answer in sheet["answers"]:
        answer["verdict"] = "right"
    (tmp_path / "read.json").write_text(json.dumps(sheet))
    assert call(tiny, *report, "--audit", str(tmp_path / "read.json"), "--output", str(tmp_path / "report.md")) == 0
    text = (tmp_path / "report.md").read_text(encoding="utf-8")
    for head in ("## The comparisons named in advance, all blocks", "## The condition of H4", "## An own turn for a quick question",
                 "only the 1 pairs of the earlier studies", "without the blocks in which a call was refused",
                 "only blocks with an even speed", "### The hosted model", "| place in the block |", "met no running turn",
                 "| 3. one turn or two, both features |", "| 5. joining or queueing, progress question |", "cost, $0.000001"):  # fmt: skip
        assert head in text, head
    assert "reasoning off" not in text and "of them reasoning" in text
    assert "1 of 1 blocks are compared. The" in text and "answers by upstream provider, all attempts: Baidu" in text


def test_before_the_end_the_screen_says_nothing_of_a_run(tmp_path):
    lab = TestLab(tmp_path)
    assert lab._line(row(PAIRS[0], SERIAL, 1) | {"harness_error": ""}) == "deepseek a/t1 1 2 serial 1: counts"


def test_a_command_that_is_running_makes_no_run_after_the_end(tmp_path):
    lab, made = TestLab(tmp_path), []
    lab.__dict__.update(mock="x", max_attempts=3, failures_in_a_row=0, say=lambda text: None, before=lambda key: None)

    def attempt(key, *_) -> dict:
        made.append(key)
        store.write(tmp_path / "ended.json", {"at": "2027-01-05T10:00:00+00:00", "why": "the model is gone"})
        return {"key": key, "harness_error": "docker: x"}

    lab.attempt = attempt
    with pytest.raises(UsageError, match="the study was ended on 2027-01-05T10:00:00.00:00 .the model is gone."):
        lab.work_through([(("deepseek", *PAIRS[0], c, 1), "a/t1", [1, 2], c) for c in STUDY.conditions], None)
    assert len(made) == 1  # nor is the failed one repeated


def test_a_study_that_was_ended_gets_no_further_run(tiny, capsys, tmp_path, monkeypatch):
    folder = tiny.path / "mock/reference/deepseek"
    prepared = json.loads((tiny.path / "prepared.json").read_text())
    (tiny.path / "prepared.json").write_text(json.dumps({**prepared, "pairs": [[TASK, 1, 2], [TASK, 1, 3]]}))
    assert call(tiny, "pilot", "--once", *server(tiny)) == 0
    monkeypatch.setattr(cli, "_repetitions", lambda args: 2)  # there is no trial
    assert call(tiny, "mixed", "questions", "--study", "deepseek", "--earlier", str(tiny.path / "pairs.json")) == 0
    run = ["mixed", "run", "--study", "deepseek", "--allow-few-pairs", *server(tiny)]
    assert call(tiny, *run, "--limit", "5") == 0 and runner.read_config(folder)["repetitions"] == 2
    audit = ["mixed", "audit", "--study", "deepseek", "--output", str(tmp_path / "read.json")]
    assert call(tiny, *audit) == 2  # it goes on
    capsys.readouterr()
    with store.only_one(tiny.path):  # as while a run is under way
        assert call(tiny, "mixed", "report", "--study", "deepseek", "--ended", "too early") == 2
    assert "another pairbench process is using" in capsys.readouterr().err and not (folder / "ended.json").exists()
    assert call(tiny, "mixed", "report", "--study", "deepseek", "--ended", "the model is gone") == 0
    text = capsys.readouterr().out
    assert "the model is gone. 1 of 4 blocks are complete. They are of 1 pairs," in text
    assert "a test takes at least 24 pairs; 1 runs of other blocks are left out" in text
    assert call(tiny, *run) == 2
    said = capsys.readouterr()
    assert "the study was ended on" in said.err and "looking at this machine's clock" not in said.out  # before anything is done or paid
    assert call(tiny, "mixed", "report", "--study", "deepseek", "--ended", "another reason") == 2  # said once
    assert call(tiny, "mixed", "report", "--study", "deepseek") == 0 and len(store.read(folder / "results.jsonl")[0]) == 5
    # Whatever is added all the same: the three missing runs of the second block, begun later.
    first = store.read(folder / "results.jsonl")[0]
    for (*_, c, n), old in zip(STUDY.schedule([tuple(p) for p in runner.read_config(folder)["pair_order"]], 1)[5:], first[1:4], strict=True):
        store.append(folder / "results.jsonl", {**old, "key": [*first[4]["key"][:4], c, n], "condition": c, "started_at": "2099-01-01T00:00:00+00:00"})
    capsys.readouterr()
    assert call(tiny, "mixed", "report", "--study", "deepseek") == 0
    text = capsys.readouterr().out
    assert "the model is gone. 1 of 4 blocks are complete." in text and "3 attempts that began after the end do not count" in text
    assert call(tiny, *audit) == 0 and len(json.loads((tmp_path / "read.json").read_text())["answers"]) == 8  # of the complete block


# ------------------------------------------------------------------------ can the study be made?


def go_list(text: str) -> dict[str, tuple[str, ...]]:
    """``{criterion: (value, threshold, met)}``."""
    lines = text.partition("| criterion | value | threshold | met |\n")[2].partition("\n\n")[0].splitlines()[1:]
    return {cells[0]: tuple(cells[1:]) for cells in (line.strip("| ").split(" | ") for line in lines)}


SOLO = [(f, 100.0 + f) for f in (1, 2, 3, 4)]


def made_before(solo=SOLO, trial=None) -> tuple[hosted_report.Part, hosted_report.Part]:
    """A trial of one block and four solo runs, each with one call of a cent; nothing went wrong."""
    def one(r: dict, **more) -> dict:
        return {"call": str(r["key"]), "key": r["key"], "attempt": 1, "kind": "room", "sent": True, "over": True, "status": 200, "cost": 0.01,
                "limited": False, "provider": "Baidu", "failure": "", "abandoned": False, **more}  # fmt: skip

    rows = [row(PAIRS[0], c, 1) | {"attempt": 1, "strays": []} for c in STUDY.conditions]
    for r in rows:
        r["people"] = {k: v | {"stop_reason": "finished", "detail": "named"} for k, v in r["people"].items()}
    alone = [{"key": ["pilot", "a/t1", f, 1], "condition": "alone", "attempt": 1, "harness_error": "", "passed": s is not None, "a_finished_s": s,
              "wall_s": 100.0, "people": {"A": {"stop_reason": "finished", "detail": "named"}}} for f, s in solo]  # fmt: skip
    before = [{**one(rows[0]), "call": f"b{n}", "key": None, "kind": "block", "block": [*PAIRS[0], 1], "cost": 0.001} for n in range(6)]
    return hosted_report.Part(rows, [*map(one, rows), *before], blocks(1.0)[:1]), hosted_report.Part(alone, list(map(one, alone)), [])


def before(trial, solo) -> hosted_report.Before:
    config = {**CONFIG, "trial": {"name": "first", "pairs": ["a/t1:1+2"], "conditions": list(STUDY.conditions)}}
    return hosted_report.Before(config, trial, ({"features": [["a/t1", f] for f in (1, 2, 3, 4)]}, solo), [trial, solo], 35)


def decide(trial, solo, limit: float = 30) -> str:
    return hosted_report.go(STUDY, before(trial, solo), limit)


def test_the_list_of_the_plan_with_all_that_the_forecast_has_to_hold():
    text = decide(*made_before())
    assert go_list(text) == {
        "solo runs that pass": ("4 of 4", "at least 50%", "yes"),
        "requests of the trial and the solo runs that ended because calls were refused (HTTP 429 or 529)": ("0", "none", "yes"),
        "calls of both that were refused (HTTP 429 or 529)": ("0 of 14, 0.0%", "under 5%", "yes"),
        "the pin in the trial": ("0 of 10 answers from elsewhere, 0 attempts with an unpinned request", "held in every call", "yes"),
        "B's delay by the solo runs": ("25 s", "at least 10 s", "yes"),
        # Four runs of 210 s and 6 s of calls before them, for the trial and twice for each of 35 pairs; four solo runs of 100 s.
        "forecast for everything, hours": (f"{(71 * 846 + 400) / 3600:.1f}", "at most 72", "yes"),
        "forecast for everything, $": (f"{71 * 0.046 + 0.04:.2f}", "below 30", "yes"),
    }
    assert "and 70 blocks that take what" in text and "with 2 16.8 hours and $3.31 and with 1 8.6 hours and $1.70." in text
    assert text.endswith("All hold.\n") and "do not hold" not in text


@pytest.mark.parametrize("limit, met", [(3.31, "yes"), (3.30, "**no**")])
def test_the_dollars_have_to_stay_below_the_limit_of_the_server_file(limit, met):
    assert go_list(decide(*made_before(), limit))["forecast for everything, $"] == ("3.31", f"below {limit:g}", met)


@pytest.mark.parametrize("solo_hours, hours, blocks", [(55.2, "72.0", 70), (55.3, "63.8", 35)])
def test_a_second_repetition_has_to_fit_into_72_hours(solo_hours, hours, blocks, monkeypatch):
    trial, solo = made_before()
    solo.rows[0].update(wall_s=solo_hours * 3600)
    text = decide(trial, solo)
    assert go_list(text)["forecast for everything, hours"] == (hours, "at most 72", "yes") and f"and {blocks} blocks that take" in text
    by_rule = blocks // 35
    assert f"so here it has {by_rule}: pairbench mixed questions --study deepseek --after-trial first --repetitions {by_rule}\n" in text
    # The questions are frozen with this number and no other.
    monkeypatch.setattr(cli, "_before", lambda args, name: before(trial, solo))
    args = SimpleNamespace(study="deepseek", after_trial="first", repetitions=by_rule)
    assert cli._repetitions(args) == by_rule
    with pytest.raises(UsageError, match=f"it is --repetitions {by_rule}: with 2 everything would take 72.. hours, and the limit is 72"):
        cli._repetitions(SimpleNamespace(**{**vars(args), "repetitions": 3 - by_rule}))
    trial.rows.pop()
    with pytest.raises(UsageError, match="the trial first is not a complete one of this study"):
        cli._repetitions(args)


def test_the_list_tells_no_time_by_condition():
    trial, solo = made_before()
    one = decide(trial, solo)
    for r, wall in zip(trial.rows, (10.0, 20.0, 600.0, 210.0), strict=True):
        r.update(wall_s=wall, both_finished_s=wall)
    assert decide(trial, solo) == one


def _refused_calls(trial, solo, count: int) -> None:
    """``count`` of 100 calls."""
    solo.calls.extend({**solo.calls[0], "call": f"x{n}", "limited": n < count, "key": None} for n in range(86))


@pytest.mark.parametrize(
    "what, change, met",
    [
        ("solo runs that pass", lambda t, s: [r.update(passed=False) for r in s.rows[:2]], True),
        ("solo runs that pass", lambda t, s: [r.update(passed=False) for r in s.rows[:3]], False),
        ("requests of", lambda t, s: t.rows[0]["people"]["C"].update(stop_reason="rate_limit", detail="x"), False),
        ("requests of", lambda t, s: t.rows[0]["people"]["C"].update(stop_reason="time_limit", detail="model server: HTTP 429, still at the time limit"), False),
        ("requests of", lambda t, s: t.rows[0]["people"]["C"].update(stop_reason="time_limit", detail="model server: HTTP 529, still at the time limit"), False),
        ("requests of", lambda t, s: s.rows[0].update(harness_error="model server: HTTP 429", people={"A": {
            "stop_reason": "harness_error", "detail": "model server: HTTP 429"}}) or s.rows.append({**s.rows[1], "key": s.rows[0]["key"]}), False),
        ("requests of", lambda t, s: s.rows[0]["people"]["A"].update(stop_reason="tool_error", detail="No progress") or _refused_calls(t, s, 0)
         or s.calls[0].update(limited=True), False),
        # The small call before a run is none of the request's.
        ("requests of", lambda t, s: _refused_calls(t, s, 0) or s.calls.append({**s.calls[0], "call": "c", "kind": "check", "limited": True}), True),
        ("calls of both", lambda t, s: _refused_calls(t, s, 4), True),
        ("calls of both", lambda t, s: _refused_calls(t, s, 5), False),
        ("the pin", lambda t, s: t.calls[-1].update(provider="Novita"), False),
        ("the pin", lambda t, s: t.calls[-1].update(provider=""), False),
        ("the pin", lambda t, s: t.calls[-1].update(provider="", abandoned=True), True),
        ("the pin", lambda t, s: t.rows[0].update(strays=["a request of the room was not pinned to the provider baidu"]), False),
        ("B's delay", lambda t, s: [r.update(a_finished_s=30.0) for r in s.rows], True),
        ("B's delay", lambda t, s: [r.update(a_finished_s=29.0) for r in s.rows], False),
        ("forecast for everything, hours", lambda t, s: s.rows[0].update(wall_s=63.4 * 3600), True),
        ("forecast for everything, hours", lambda t, s: s.rows[0].update(wall_s=63.5 * 3600), False),
        ("forecast for everything, hours", lambda t, s: t.blocks[0]["groups"]["3"][1].update(seconds=6300.0), True),
        ("forecast for everything, hours", lambda t, s: t.blocks[0]["groups"]["3"][1].update(seconds=6300.0) or t.rows[0].update(wall_s=400.0), False),
        ("forecast for everything, $", lambda t, s: s.calls[0].update(cost=26.7), True),
        ("forecast for everything, $", lambda t, s: s.calls[0].update(cost=26.8), False),
        ("forecast for everything, $", lambda t, s: t.calls[0].update(cost=0.9), False),
        # Not known: counts as the dearest call that is known.
        ("forecast for everything, $", lambda t, s: t.calls[0].update(cost=None) or s.calls[0].update(cost=0.8), False),
    ],
)  # fmt: skip
def test_each_criterion_of_the_list_by_itself(what, change, met):
    trial, solo = made_before()
    change(trial, solo)
    text = decide(trial, solo)
    found = {name: so for name, (_, _, so) in go_list(text).items() if so != "yes"}
    assert found == ({} if met else {name: "**no**" for name in go_list(text) if name.startswith(what)})
    assert ("**1 of 7 do not hold, so the study is not made as it is:**" in text) != met and ("All hold." in text) == met


def test_what_is_not_complete_is_not_known_yet_but_can_have_failed():
    trial, solo = made_before()
    del solo.rows[3]
    text = decide(trial, solo)
    assert "Solo runs are missing" in text and "All hold" not in text
    assert [met for *_, met in go_list(text).values()] == [*["not known yet"] * 3, "yes", *["not known yet"] * 3]
    trial, solo = made_before()
    trial.rows.pop()
    trial.rows[0]["people"]["C"]["stop_reason"] = "rate_limit"
    text = decide(trial, solo)
    assert "The trial is not complete: 3 runs count" in text and "**1 of 7 do not hold" in text
    assert [met for *_, met in go_list(text).values()] == ["yes", "**no**", *["not known yet"] * 2, "yes", *["not known yet"] * 2]


def test_the_list_refuses_solo_runs_with_other_settings(tiny, capsys):
    config = {"model": "m", "study": "deepseek", "trial": {"name": "first", "pairs": [f"{TASK}:1+3"], "conditions": list(STUDY.conditions)},
              "options": {"model_profile": {}}, "server": {"provider": "baidu"}, "repetitions": 1}  # fmt: skip
    for name, its in (("trial-first", config), ("pilot", {"model": "other", "features": []})):
        store.write(tiny.path / f"mock/reference/{name}/config.json", its)
        (tiny.path / f"mock/reference/{name}/raw").mkdir()
    assert call(tiny, "summary", "--trial", "first") == 2 and "the solo runs and this trial were made with different settings (model)" in capsys.readouterr().err
