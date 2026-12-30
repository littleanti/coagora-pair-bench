"""Tests and intervals for values by pair. Which of them a study uses is fixed in :mod:`pairbench.studies`."""

from __future__ import annotations

import math
import random
from collections import Counter
from collections.abc import Callable
from itertools import combinations_with_replacement
from statistics import median

from pairbench.studies import MIXED, Study

RESAMPLES = 10_000

Key = tuple[str, int, int]  # a pair
Values = dict[Key, float]  # one for each pair, here mostly the logarithm of a ratio


def _doubled_ranks(values: list[float]) -> list[int]:
    """Twice the rank of each by its size, so that the middle of a tie is a whole number; ``values`` are sorted so."""
    doubled: list[int] = []
    while len(doubled) < len(values):
        first = len(doubled)
        same = sum(math.isclose(abs(d), abs(values[first]), rel_tol=1e-12) for d in values[first:])
        doubled += [2 * first + same + 1] * same
    return doubled


def signed_rank(differences: list[float]) -> float:
    """Wilcoxon's signed-rank test, two-sided and exact: over all signs that the ranks could have had, ties included.
    Differences of zero are left out, as Wilcoxon did."""
    values = sorted((d for d in differences if d), key=abs)
    doubled = _doubled_ranks(values)
    ways = [1] + [0] * sum(doubled)
    for rank in doubled:
        for total in range(len(ways) - 1, rank - 1, -1):
            ways[total] += ways[total - rank]
    seen = sum(r for r, d in zip(doubled, values, strict=True) if d > 0)
    tail = min(sum(ways[: seen + 1]), sum(ways[seen:]))
    return min(1.0, 2 * tail / 2 ** len(doubled))


def signed_rank_by_task(values: Values) -> float:
    """The same sum of signed ranks over pairs, but the signs of all pairs of a task turn together: exact, two-sided,
    over all ways in which the tasks could have had theirs. With one pair in each task it is :func:`signed_rank`."""
    given = sorted(((d, pair[0]) for pair, d in values.items() if d), key=lambda x: abs(x[0]))
    tasks: Counter[str] = Counter()
    for (d, task), rank in zip(given, _doubled_ranks([d for d, _ in given]), strict=True):
        tasks[task] += rank if d > 0 else -rank
    ways = Counter({0: 1})
    for total in tasks.values():
        turned: Counter[int] = Counter()
        for sum_, n in ways.items():
            turned[sum_ + total] += n
            turned[sum_ - total] += n
        ways = turned
    seen = abs(sum(tasks.values()))
    return sum(n for sum_, n in ways.items() if abs(sum_) >= seen) / 2 ** len(tasks)


def holm(values: list[float]) -> list[float]:
    """Each p-value corrected for all of them."""
    corrected, highest = [0.0] * len(values), 0.0
    for n, index in enumerate(sorted(range(len(values)), key=values.__getitem__)):
        highest = max(highest, min(1.0, (len(values) - n) * values[index]))
        corrected[index] = highest
    return corrected


def hodges_lehmann(values: list[float]) -> float:
    """The estimate that belongs to the signed-rank test: the median over the means of all two, each with itself, too."""
    return median((a + b) / 2 for a, b in combinations_with_replacement(values, 2))


def interval(
    values: list[float], of: Callable[[list[float]], float] = median, seed: int = MIXED.seed
) -> tuple[float, float]:
    """A 95 % bootstrap interval of the median, or of the mean, over pairs."""
    draw = random.Random(seed)
    return _middle(sorted(of(draw.choices(values, k=len(values))) for _ in range(RESAMPLES)))


def _middle(drawn: list[float]) -> tuple[float, float]:
    out = RESAMPLES // 40
    return drawn[out], drawn[-1 - out]


def interval_by_task(values: Values, of: Callable[[list[float]], float], seed: int) -> tuple[float, float]:
    """The same, but tasks are drawn, each with all of its pairs."""
    tasks: dict[str, list[float]] = {}
    for pair, value in values.items():
        tasks.setdefault(pair[0], []).append(value)
    groups, draw = list(tasks.values()), random.Random(seed)
    return _middle(sorted(of([v for g in draw.choices(groups, k=len(groups)) for v in g]) for _ in range(RESAMPLES)))


def interval_of(values: Values, study: Study, of: Callable[[list[float]], float] = median) -> tuple[float, float]:
    return interval_by_task(values, of, study.seed) if study.by_task else interval(list(values.values()), of, study.seed)


def p_of(values: Values, study: Study) -> float:
    return signed_rank_by_task(values) if study.by_task else signed_rank(list(values.values()))


def ratio_cell(logs: Values, study: Study) -> str:
    """The median ratio with its interval."""
    if not logs:
        return "-"
    low, high = interval_of(logs, study)
    return f"{math.exp(median(logs.values())):.2f} [{math.exp(low):.2f}, {math.exp(high):.2f}]"
