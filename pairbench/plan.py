"""Which features, which pairs, which order. Pure functions: same input, same output."""

from __future__ import annotations

import hashlib
from collections import defaultdict

from pairbench.settings import CONDITIONS, UsageError, digest

MIN_PAIRS = 6
PILOT_RUNS = 3
PILOT_PASSES = 2
RULE = (
    "A feature counts as solvable alone if at least 2 of its 3 pilot runs pass. A pair is eligible "
    "if both features are solvable alone. Pairs are taken in rounds: one per repository "
    "(alphabetical), within a repository from the task used least so far, within a task in the "
    "order of the SHA-256 of 'pair-bench/1 <task> <feature> <feature>'. Paired results are not "
    "looked at."
)


def usable(rows: list[dict]) -> dict[tuple, dict]:
    """The first run of each key that says something (harness errors are run again)."""
    kept: dict[tuple, dict] = {}
    for row in rows:
        if not row["harness_error"]:
            kept.setdefault(tuple(row["key"]), row)
    return kept


def pilot_todo(features: dict[str, list[int]], rows: list[dict]) -> list[tuple[str, int, int]]:
    """``(task, feature, run)`` still to do: one run each, then two more for those that passed."""
    done = usable(rows)
    every = [(t, f) for t, fs in sorted(features.items()) for f in fs]
    first = [(t, f, 1) for t, f in every if ("pilot", t, f, 1) not in done]
    if first:
        return first
    passed = [(t, f) for t, f in every if done["pilot", t, f, 1]["passed"]]
    return [
        (t, f, n)
        for n in range(2, PILOT_RUNS + 1)
        for t, f in passed
        if ("pilot", t, f, n) not in done
    ]


def solvable(features: dict[str, list[int]], rows: list[dict]) -> dict[str, list[int]]:
    if pilot_todo(features, rows):
        raise UsageError("the pilot is not complete: run 'pairbench pilot' again")
    done = usable(rows)

    def passes(task: str, feature: int) -> int:
        runs = [done.get(("pilot", task, feature, n)) for n in range(1, PILOT_RUNS + 1)]
        return sum(bool(r and r["passed"]) for r in runs)

    return {t: [f for f in fs if passes(t, f) >= PILOT_PASSES] for t, fs in features.items()}


def choose(eligible: list[tuple[str, int, int]], count: int) -> list[tuple[str, int, int]]:
    queues: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for pair in sorted(eligible, key=lambda p: hashlib.sha256(f"pair-bench/1 {p[0]} {p[1]} {p[2]}".encode()).digest()):
        queues[pair[0].split("/")[0]][pair[0]].append(pair)
    used: dict[str, int] = defaultdict(int)
    chosen: list[tuple[str, int, int]] = []
    while len(chosen) < count and any(any(q.values()) for q in queues.values()):
        for repo in sorted(queues):
            tasks = [t for t in queues[repo] if queues[repo][t]]
            if not tasks or len(chosen) == count:
                continue
            task = min(tasks, key=lambda t: (used[t], t))
            used[task] += 1
            chosen.append(queues[repo][task].pop(0))
    return chosen


def freeze(body: dict) -> dict:
    return {**body, "sha256": digest(body)}


def check_frozen(frozen: dict, allow_few: bool = False) -> list[tuple[str, int, int]]:
    body = {k: v for k, v in frozen.items() if k != "sha256"}
    if frozen.get("sha256") != digest(body):
        raise UsageError("the pair list was changed after it was frozen (its hash does not match)")
    pairs = [(p["task"], *p["features"]) for p in body["pairs"]]
    if not pairs:
        raise UsageError("the pair list is empty")
    if len(pairs) < MIN_PAIRS and not allow_few:
        raise UsageError(
            f"only {len(pairs)} pairs, the comparison needs {MIN_PAIRS}; --allow-few-pairs runs them "
            "anyway, and the report will not compare the conditions"
        )
    return pairs


def schedule(pairs: list[tuple[str, int, int]], repetitions: int) -> list[tuple]:
    """``(task, a, b, condition, repetition)`` in the order of running.

    One repetition is one pass over all pairs. The order of the three conditions moves on by one
    with each pair and each repetition, so none is always first and slow drift of the model server
    falls on all of them."""
    plan = []
    for repetition in range(1, repetitions + 1):
        for index, (task, a, b) in enumerate(pairs):
            shift = (repetition - 1 + index) % len(CONDITIONS)
            for condition in CONDITIONS[shift:] + CONDITIONS[:shift]:
                plan.append((task, a, b, condition, repetition))
    return plan
