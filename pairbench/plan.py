"""Which features, which pairs, which order. Pure functions: same input, same output."""

from __future__ import annotations

from itertools import combinations
from math import floor
from statistics import median

from pairbench.settings import CONDITIONS, UsageError, digest

Pair = tuple[str, int, int]  # task, A's feature, B's feature
Feature = tuple[str, int]  # task, number

MIN_PAIRS = 6
#: What the configuration of the pilot has from ``prepare``, besides what those of all runs share.
FROM_PREPARE = ("candidates", "pairs", "features", "left_out", "usable_table")
PILOT_RUNS = 3
PILOT_PASSES = 2
RULE = (
    "Candidate pairs are tried in the order of CooperBench's subset file. Each of their features is "
    "tried alone once; one that fails is dropped, one that passes is tried twice more and counts as "
    "solvable alone if at least 2 of the 3 runs pass. A pair is kept if both features are solvable "
    "alone. If fewer than 6 of the subset's pairs are left, CooperBench's other pairs of the same "
    "features are added, after them. If fewer pairs are asked for than are left, they are taken in "
    "rounds, one per repository, "
    "repositories and pairs in the order of the file. Paired results are not looked at."
)


def b_delay(times: list[float]) -> int:
    """How long after A's request B sends, from the times of the pilot's runs that passed: a quarter of
    their median, rounded to 5 s, at least 5 s. In the middle between two it is the larger one."""
    return max(5, 5 * floor(median(times) / 20 + 0.5))


def usable(rows: list[dict]) -> dict[tuple, dict]:
    """The first run of each key that says something (harness errors are run again)."""
    kept: dict[tuple, dict] = {}
    for row in rows:
        if not row["harness_error"]:
            kept.setdefault(tuple(row["key"]), row)
    return kept


def features_of(pairs: list[Pair]) -> list[Feature]:
    """The features of these pairs, each once, in the order in which the pairs name them."""
    return list(dict.fromkeys((t, f) for t, a, b in pairs for f in (a, b)))


def usable_features(pairs: list[Pair], left_out: list[dict]) -> list[Feature]:
    """The features of these pairs without those that were left out."""
    gone = {(e["task"], e["feature"]) for e in left_out}
    return [f for f in features_of(pairs) if f not in gone]


def usable_table(pairs: list[Pair], left_out: list[dict], reasons: tuple[str, ...]) -> list[list]:
    """``[what, features, pairs]``: all, left out by reason, left. A pair whose features were left out
    for two reasons counts for the first of them."""
    why = {(e["task"], e["feature"]): reasons.index(e["reason"]) for e in left_out}
    of_pairs = [min((why[f] for f in ((t, a), (t, b)) if f in why), default=None) for t, a, b in pairs]
    of_features = [why.get(f) for f in features_of(pairs)]
    rows = [(name, n) for n, name in enumerate(reasons)] + [("usable", None)]
    return [["in the list", len(of_features), len(pairs)]] + [
        [name, of_features.count(n), of_pairs.count(n)] for name, n in rows
    ]


def of_features(pairs: list[Pair], features: list[Feature]) -> list[Pair]:
    kept = set(features)
    return [(t, a, b) for t, a, b in pairs if (t, a) in kept and (t, b) in kept]


def other_pairs(pairs: list[Pair], features: list[Feature]) -> list[Pair]:
    """CooperBench's other pairs of these features: any two features of one task are a pair."""
    tasks = dict.fromkeys(t for t, _ in features)
    every = [(t, a, b) for t in tasks for a, b in combinations(sorted(f for u, f in features if u == t), 2)]
    return [p for p in every if p not in set(pairs)]


def _passes(done: dict[tuple, dict], task: str, feature: int, at_most: int = PILOT_RUNS) -> tuple[int, int]:
    """``(runs that passed, runs still to do)``; a failed first run ends it."""
    runs = [done.get(("pilot", task, feature, n)) for n in range(1, at_most + 1)]
    if runs[0] is not None and not runs[0]["passed"]:
        return 0, 0
    return sum(bool(r and r["passed"]) for r in runs), sum(r is None for r in runs)


def pilot_next(features: list[Feature], rows: list[dict], at_most: int = PILOT_RUNS) -> tuple[str, int, int] | None:
    """``(task, feature, run)`` to do next: one feature after the other."""
    done = usable(rows)
    for task, feature in features:
        for n in range(1, at_most + 1):
            if ("pilot", task, feature, n) not in done and _passes(done, task, feature, at_most)[1]:
                return task, feature, n
    return None


def pilot_left(features: list[Feature], rows: list[dict], at_most: int = PILOT_RUNS) -> tuple[int, int]:
    """How many runs are left: at least (all first runs fail), at most (all of them pass)."""
    done = usable(rows)
    least = most = 0
    for task, feature in features:
        left = _passes(done, task, feature, at_most)[1]
        most += left
        least += 1 if left == at_most else left
    return least, most


def solvable(features: list[Feature], rows: list[dict]) -> set[Feature]:
    if pilot_next(features, rows):
        raise UsageError("the pilot is not complete: run 'pairbench pilot' again")
    done = usable(rows)
    return {f for f in features if _passes(done, *f)[0] >= PILOT_PASSES}


def tally(pairs: list[Pair], features: list[Feature], rows: list[dict]) -> dict:
    """What was tried, dropped and left."""
    alone, done = solvable(features, rows), usable(rows)
    first = sum(not done["pilot", t, f, 1]["passed"] for t, f in features)
    return {
        "pairs_tried": len(pairs),
        "pairs_left": len(eligible(pairs, alone)),
        "features_tried": len(features),
        "features_dropped_after_first_run": first,
        "features_dropped_after_three_runs": len(features) - first - len(alone),
        "features_solvable": len(alone),
    }


def eligible(pairs: list[Pair], alone: set[tuple[str, int]]) -> list[Pair]:
    return [(t, a, b) for t, a, b in pairs if (t, a) in alone and (t, b) in alone]


def choose(left: list[Pair], count: int | None) -> list[Pair]:
    """``count`` of the pairs that are left, spread over repositories; all of them if None."""
    if count is None or count >= len(left):
        return left
    queues: dict[str, list[Pair]] = {}
    for pair in left:
        queues.setdefault(pair[0].split("/")[0], []).append(pair)
    chosen: list[Pair] = []
    while len(chosen) < count:
        chosen += [queue.pop(0) for queue in queues.values() if queue]
    kept = set(chosen[:count])
    return [p for p in left if p in kept]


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


def schedule(
    pairs: list[tuple[str, int, int]], repetitions: int, conditions: tuple[str, ...] = CONDITIONS
) -> list[tuple]:
    """``(task, a, b, condition, repetition)`` in the order of running.

    One repetition is one pass over all pairs. The order of the three conditions moves on by one
    with each pair and each repetition, so none is always first and slow drift of the model server
    falls on all of them."""
    plan = []
    for repetition in range(1, repetitions + 1):
        for index, (task, a, b) in enumerate(pairs):
            shift = (repetition - 1 + index) % len(conditions)
            for condition in conditions[shift:] + conditions[:shift]:
                plan.append((task, a, b, condition, repetition))
    return plan
