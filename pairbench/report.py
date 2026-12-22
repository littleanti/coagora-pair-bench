"""What the results say - and what they do not."""

from __future__ import annotations

import math
from collections import Counter
from statistics import median

from pairbench.inroom.driver import FINISHED
from pairbench.plan import MIN_PAIRS, schedule, solvable, usable
from pairbench.settings import CONDITIONS, SEPARATE, UsageError

MIN_REPETITIONS = 5
LEGEND = """\
- **separate**: two rooms, each with its own copy of the repository and one person; the two patches are combined afterwards.
- **serial**: one room with two people; requests are worked on one after the other.
- **parallel**: one room with two people; requests are worked on at the same time.
- A pair **passes** if the tests of both features pass on the final code. One repetition is one pass over all pairs.
- Times start when a request is sent. A request that was not answered counts as longer than every answered one; \
"not reached" means that this is so for at least half of the runs. Combining time is not part of the other times."""


def compare(first: str, a: list[int], second: str, b: list[int]) -> str:
    """The rule fixed before the measurement: every repetition above every repetition, or nothing."""
    for high, x, low, y in ((first, a, second, b), (second, b, first, a)):
        if min(x) > max(y):
            return (
                f"{high} passed more pairs than {low}: its lowest repetition ({min(x)}) is above the "
                f"highest of {low} ({max(y)})."
            )
    return f"{first} and {second} are not distinguishable: their repetitions overlap ({_range(a)} and {_range(b)})."


def _range(values: list[int]) -> str:
    return f"{min(values)}-{max(values)}"


def _seconds(values: list[float | None]) -> str:
    if not values:
        return "-"
    middle = median(math.inf if v is None else v for v in values)
    return "not reached" if math.isinf(middle) else f"{middle:.1f}"


def _count(values: list) -> str:
    return ", ".join(f"{name} {n}" for name, n in sorted(Counter(values).items())) or "none"


def _table(head: list[str], rows: list[list]) -> list[str]:
    lines = [head, ["---"] * len(head), *rows]
    return ["| " + " | ".join(str(c) for c in line) + " |" for line in lines]


def pilot_section(features: dict[str, list[int]], rows: list[dict]) -> list[str]:
    done = usable(rows)
    alone = solvable(features, rows)
    total, kept = sum(map(len, features.values())), sum(map(len, alone.values()))
    lines = ["## Pilot: each feature alone", "", f"{total} features tried, {kept} solvable alone.", ""]
    table = []
    for task, tried in sorted(features.items()):
        runs = [r for k, r in done.items() if k[1] == task]
        table.append([task, len(tried), len(alone[task]), len(runs), sum(r["passed"] for r in runs)])
    return lines + _table(["task", "features", "solvable", "runs", "runs passed"], table)


def check_rows(rows: list[dict], config_sha: str) -> None:
    """Rows of another configuration, or of another image of the same task, must not be mixed in."""
    if any(r["config"] != config_sha for r in rows):
        raise UsageError("some result lines were made with other settings; refusing to mix them")
    images: dict[str, set] = {}
    for r in rows:
        if r.get("image"):
            images.setdefault(r["task"], set()).add(r["image"])
    mixed = sorted(t for t, i in images.items() if len(i) > 1)
    if mixed:
        raise UsageError(f"results of {', '.join(mixed)} come from different images; refusing to mix them")


def build(config: dict, pairs: list[tuple], rows: list[dict], pilot: list[str], tried: dict) -> str:
    done = usable(rows)
    repetitions = config["repetitions"]
    plan = schedule(pairs, repetitions)
    left = [p for p in plan if ("run", *p) not in done]
    whole = [n for n in range(1, repetitions + 1) if not any(p[4] == n for p in left)]
    errors = [r for r in rows if r["harness_error"]]
    options = config["options"]

    lines = ["# Paired tasks: two people, one coding agent", ""]
    if config["mock"]:
        lines += [f"> **SCRIPTED MOCK MODEL ({config['mock']}). These numbers say nothing about the tool.**", ""]
    lines += [
        f"Tool agent-cli {config['tool']['version']} (wheel {config['tool']['wheel_sha256'][:12]}), "
        f"model `{config['model']}`, CooperBench {config['cooperbench'][:12]}, "
        f"pair list {config['pair_list'][:12]}. B sends {options['b_delay_s']:g} s after A; "
        f"time limit {options['time_limit_s']:g} s; step limit {options['step_limit'] or 'none'}.",
        "",
        f"Pairs: {tried['pairs']} possible, {tried['eligible']} with both features solvable alone, "
        f"{len(pairs)} kept. Runs: {len(plan) - len(left)} of {len(plan)} done, "
        f"{len(whole)} of {repetitions} repetitions complete.",
        f"Harness errors (repeated, not counted): {len(errors)}.",
        "",
        LEGEND,
        "",
    ]
    if len({r["harness"] for r in rows}) > 1:
        lines += ["Note: the harness code changed between runs (see `harness` in the results).", ""]
    if len(pairs) < MIN_PAIRS and not config["mock"]:
        lines += [
            f"**No comparison.** Only {len(pairs)} pairs were left, and {MIN_PAIRS} are needed. Reason: of "
            f"{tried['pairs']} possible pairs only {tried['eligible']} had two features that the model solves "
            "alone in at least 2 of 3 runs. The pilot results follow.",
            "",
        ]
        return "\n".join(lines + pilot) + "\n"

    # A key is ("run", task, feature, feature, condition, repetition).
    by = {c: [r for k, r in sorted(done.items()) if k[4] == c] for c in CONDITIONS}
    passing = {c: [sum(r["passed"] for r in by[c] if r["key"][5] == n) for n in whole] for c in CONDITIONS}
    lines += [f"## Pairs that passed, of {len(pairs)}", ""]
    lines += _table(
        ["condition", "each complete repetition", "min", "median", "max"],
        [
            [c, " ".join(map(str, p)), min(p), f"{median(p):g}", max(p)] if p else [c, "-", "-", "-", "-"]
            for c, p in passing.items()
        ],
    )
    lines += [""]
    if left:
        lines += [f"**No verdict yet:** {len(left)} runs are missing.", ""]
    elif repetitions < MIN_REPETITIONS:
        lines += [f"**No verdict:** {repetitions} repetitions, {MIN_REPETITIONS} are needed.", ""]
    else:
        names = [(CONDITIONS[i], CONDITIONS[j]) for i, j in ((2, 0), (2, 1), (1, 0))]
        lines += [f"- {compare(a, passing[a], b, passing[b])}" for a, b in names] + [""]

    def times(rows: list[dict], role: str) -> str:
        return _seconds([r["people"][role]["seconds"] for r in rows])

    def combining(c: str) -> str:
        return _seconds([r["combine"]["seconds"] for r in by[c]]) if c == SEPARATE else "-"

    def tokens(rows: list[dict], kind: str) -> str:
        return f"{median(r['tokens'][kind] for r in rows):,.0f}" if rows else "-"

    lines += ["## Medians over all runs (seconds, tokens)", ""]
    lines += _table(
        ["condition", "runs", "both finished", "A answered", "B answered", "combining", "input tokens", "output tokens"],
        [
            [c, len(r), _seconds([x["both_finished_s"] for x in r]), times(r, "A"), times(r, "B"),
             combining(c), tokens(r, "input"), tokens(r, "output")]
            for c, r in by.items()
        ],
    )  # fmt: skip
    lines += ["", "## How the runs ended", ""]
    lines += _table(
        ["condition", "requests ended by", "combined", "confirmations", "questions", "refused writes",
         "lock waits (total s)", "model calls without token count"],
        [
            [c, _count([p["stop_reason"] for x in r for p in x["people"].values()]),
             _count([x["combine"]["status"] for x in r if x["combine"]]) if c == SEPARATE else "-",
             sum(len(x["confirmations"]) for x in r), sum(len(x["questions"]) for x in r),
             sum(sum(x["concurrency"]["refused_writes"].values()) for x in r),
             f"{sum(x['concurrency']['lock_waits'] for x in r)} "
             f"({sum(x['concurrency']['lock_wait_ms'] for x in r) / 1000:.1f})",
             sum(x["tokens"]["unreported"] for x in r)]
            for c, r in by.items()
        ],
    )  # fmt: skip
    unfinished_passes = sum(
        r["passed"] and any(p["stop_reason"] != FINISHED for p in r["people"].values()) for r in done.values()
    )
    if unfinished_passes:
        lines += ["", f"{unfinished_passes} run(s) passed although a request had not been answered when time ran out."]
    lines += ["", "## Each pair (runs passed / runs done)", ""]
    lines += _table(
        ["task", "features", *CONDITIONS],
        [
            [t, f"{a} + {b}", *(_share([r for r in by[c] if r["key"][1:4] == [t, a, b]]) for c in CONDITIONS)]
            for t, a, b in pairs
        ],
    )
    return "\n".join([*lines, "", *pilot]) + "\n"


def _share(rows: list[dict]) -> str:
    return f"{sum(r['passed'] for r in rows)}/{len(rows)}"
