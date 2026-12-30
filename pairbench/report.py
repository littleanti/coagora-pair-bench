"""What the results say - and what they do not."""

from __future__ import annotations

import math
from collections import Counter
from statistics import median

from pairbench.builds import BUILD, PACKAGE
from pairbench.plan import MIN_PAIRS, Feature, Pair, schedule, solvable, tally, usable
from pairbench.settings import CONDITIONS, SEPARATE, SERIAL, UsageError

MIN_REPETITIONS = 5
LEGEND = """\
- **separate**: two rooms at the same time, each with its own copy of the repository and one person. When both \
are done, A's change is merged into B's copy with git; if that conflicts, B's agent is asked once to resolve it.
- **serial**: one room with two people. B's request joins A's turn at its next step, or waits for it to end.
- **parallel**: one room with two people. Both turns run at the same time.
- A pair **passes** if the tests of both features pass on the final code. One repetition is one pass over all pairs.
- A request is **finished** when the last turn that handled it ends. Both times count from A's request. Merging and \
resolving are part of "both finished", not of "A finished"; scoring is part of neither.
- A request that did not finish counts as longer than every finished one; "not reached" is a median over such runs."""


def compare(first: str, a: list[int], second: str, b: list[int]) -> str:
    """The rule fixed before the measurement: every repetition above every repetition, or nothing."""
    for high, x, low, y in ((first, a, second, b), (second, b, first, a)):
        if min(x) > max(y):
            return (
                f"{high} passed more pairs than {low}: its lowest repetition ({min(x)}) is above the "
                f"highest of {low} ({max(y)})."
            )
    return f"{first} and {second} are not distinguishable: their repetitions overlap ({_range(a)} and {_range(b)})."


def compare_times(what: str, first: str, a: list[float], second: str, b: list[float]) -> str:
    """The same rule for the medians of the repetitions, where less is better."""
    for fast, x, slow, y in ((first, a, second, b), (second, b, first, a)):
        if max(x) < min(y):
            return (
                f"{what}: {fast} was faster than {slow}: its slowest repetition ({_time(max(x))}) is below "
                f"the fastest of {slow} ({_time(min(y))})."
            )
    spans = [f"{_time(min(v))} to {_time(max(v))}" for v in (a, b)]
    return f"{what}: {first} and {second} are not distinguishable ({spans[0]} and {spans[1]})."


def _range(values: list[int]) -> str:
    return f"{min(values)}-{max(values)}"


def _middle(values: list[float | None]) -> float:
    """The median as it is shown: a difference that nobody can see decides nothing."""
    return round(median(math.inf if v is None else v for v in values), 1)


def _time(seconds: float) -> str:
    return "not reached" if math.isinf(seconds) else f"{seconds:.1f}"


def _count(values: list) -> str:
    return ", ".join(f"{name} {n}" for name, n in sorted(Counter(values).items())) or "none"


def _table(head: list[str], rows: list[list]) -> list[str]:
    lines = [head, ["---"] * len(head), *rows]
    return ["| " + " | ".join(str(c) for c in line) + " |" for line in lines]


def pilot_section(pairs: list[Pair], features: list[Feature], rows: list[dict]) -> list[str]:
    done, counts, alone = usable(rows), tally(pairs, features, rows), solvable(features, rows)
    lines = [
        "## Pilot: each feature alone",
        "",
        f"{counts['features_tried']} features tried; {counts['features_dropped_after_first_run']} dropped after a "
        f"failed first run, {counts['features_dropped_after_three_runs']} after three runs, "
        f"{counts['features_solvable']} solvable alone (at least 2 of 3 runs).",
        "",
    ]
    table = []
    for task in dict.fromkeys(t for t, _ in features):
        tried = [f for f in features if f[0] == task]
        runs = [r for f in tried for n in (1, 2, 3) if (r := done.get(("pilot", *f, n)))]
        kept = sum(f in alone for f in tried)
        table.append([task, len(tried), kept, len(runs), sum(r["passed"] for r in runs)])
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


def _added(tried: dict) -> str:
    if not tried["pairs_added"]:
        return ""
    return (
        f"fewer than {MIN_PAIRS}, so the {tried['pairs_added']} other pairs of the same features were added: "
        f"{tried['pairs_left_with_added']} left, "
    )


def _left_out(tried: dict) -> list[str]:
    lines = ["", "Which candidates could be used, by checks that do not involve the model (reasons: see README):", ""]
    lines += _table(["", "features", "pairs"], tried["usable_table"])
    if tried["left_out"]:
        lines += ["", "Left out:", ""]
    for entry in tried["left_out"]:
        lines.append(f"- {entry['task']}, feature {entry['feature']}: {entry['reason']}; {entry['detail']}")
    return lines


def _step_limit(limit: int) -> list[str]:
    if not limit:
        return []
    return [
        "",
        f"> **A step limit of {limit} was set. It does not treat the conditions alike:** it counts per turn, and in "
        "`serial` one turn handles both requests if B's joins A's. Compare the conditions without a step limit.",
    ]


def _even(by: dict[str, list[dict]], errors: list[dict]) -> list[str]:
    """What must be about the same in all conditions for them to be comparable."""

    def failures(rows: list[dict]) -> list:
        counts = [r.get("model_failure_count", 0) for r in rows]
        return [f"{sum(n > 0 for n in counts)} of {len(rows)}", sum(counts)]

    table = []
    for condition, rows in by.items():
        off = [abs(r["b_off_s"]) for r in rows]
        lost = [e for e in errors if e["condition"] == condition]
        times = [f"{median(off):.2f}", f"{max(off):.2f}"] if off else ["-", "-"]
        speed = max((abs(r["clock_ratio"] - 1) for r in rows), default=0.0)
        jump = max((r["clock_jump_s"] for r in rows), default=0.0)
        table.append([condition, *failures(rows), *failures(lost), *times, f"{speed:.2%}", f"{jump:.2f}"])
    head = ["condition", "runs with failures of the model server", "failures", "discarded attempts with them",
            "failures in these", "B's start off by, median (s)", "largest (s)",
            "speed of the clock off by, largest", "clock moved in all by, largest (s)"]  # fmt: skip
    return [
        "### Was it the same for every condition?", "", *_table(head, table), "",
        "The tool repeats a call that fails at the server, so a run with failures can be a good one that took longer. "
        "If the time limit comes while a turn's latest call has failed, the attempt is discarded.", "",
    ]  # fmt: skip


def service(config: dict, rows: list[dict]) -> list[str]:
    """For a hosted model, over all attempts: who answered, and how often there were too many calls at once."""
    if "server" not in config:
        return []
    names = sum((Counter(r.get("providers", {})) for r in rows), Counter())
    refused = [r["tokens"]["http_429"] for r in rows if r.get("tokens", {}).get("http_429")]
    who = ", ".join(f"{name or 'without a name'} {count}" for name, count in names.most_common())
    return [
        f"- answers by upstream provider, all attempts: {who or 'none'}",
        f"- calls refused as too many (HTTP 429 or 529), all attempts: {sum(refused)}, in {len(refused)} of {len(rows)} attempts", "",
    ]  # fmt: skip


def build(
    config: dict, pairs: list[tuple], rows: list[dict], pilot: list[str], tried: dict, begun: dict[str, int]
) -> str:  # fmt: skip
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
        f"pair list {config['pair_list'][:12]}. B sends {config['b_delay_s']:g} s after A; "
        f"time limit {options['time_limit_s']:g} s per run; step limit {options['step_limit'] or 'none'} per turn.",
        "",
        f"Each room has {options['memory']} of memory and {options['cpus']:g} processors. `separate` has two rooms, so "
        "twice as much in all, like two people with a machine each. This favours `separate`.",
        "",
        f"Pairs: {tried['candidates']} candidates, {tried['pairs_offered']} usable, {tried['pairs_tried']} tried, {tried['pairs_left']} left "
        f"with both features solvable alone, {_added(tried)}{len(pairs)} kept. Runs: {len(plan) - len(left)} of {len(plan)} done, "
        f"{len(whole)} of {repetitions} repetitions complete.",
        f"Harness errors (repeated, not counted): {len(errors)}, see below.",
        *_step_limit(options["step_limit"]),
        *_left_out(tried),
        "",
        LEGEND,
        "",
    ]
    if len({r["harness"] for r in rows}) > 1:
        lines += ["Note: the harness code changed between runs (see `harness` in the results).", ""]
    if len(pairs) < MIN_PAIRS and not config["mock"]:
        lines += [
            f"**No comparison.** Only {len(pairs)} pairs were left, and {MIN_PAIRS} are needed. Reason: of "
            f"{tried['pairs_tried'] + tried['pairs_added']} pairs only {tried['pairs_left_with_added']} had two features that the model solves "
            "alone in at least 2 of 3 runs. The pilot results follow.",
            "",
        ]
        return "\n".join(lines + pilot) + "\n"

    # A key is ("run", task, feature, feature, condition, repetition).
    by = {c: [r for k, r in sorted(done.items()) if k[4] == c] for c in CONDITIONS}

    def per_repetition(condition: str, value) -> list:
        """``value`` of the rows of each complete repetition."""
        return [value([r for r in by[condition] if r["key"][5] == n]) for n in whole]

    passing = {c: per_repetition(c, lambda rows: sum(r["passed"] for r in rows)) for c in CONDITIONS}
    unresolved = per_repetition(SEPARATE, lambda rows: sum(r["merge"]["passed_as_merged"] for r in rows))
    conflicts = per_repetition(SEPARATE, lambda rows: sum(r["merge"]["status"] == "conflicts" for r in rows))

    def spread(name: str, values: list, show=lambda v: f"{v:g}") -> list:
        if not values:
            return [name, "-", "-", "-", "-"]
        return [name, " ".join(map(show, values)), show(min(values)), show(median(values)), show(max(values))]

    head = ["condition", "each complete repetition", "min", "median", "max"]
    lines += [f"## Pairs that passed, of {len(pairs)}", ""]
    table = [spread(c, passing[c]) for c in CONDITIONS]
    table.insert(1, spread("separate, before conflicts were resolved", unresolved))
    lines += _table(head, table)
    lines += ["", "The number for separate is the one after resolving. Merges that conflicted, per repetition: "
              f"{' '.join(map(str, conflicts)) or '-'} of {len(pairs)}.", ""]  # fmt: skip

    measures = (("Both finished", "both_finished_s"), ("A finished", "a_finished_s"))
    times = {
        (what, c): per_repetition(c, lambda rows, f=f: _middle([r[f] for r in rows]))
        for what, f in measures
        for c in CONDITIONS
    }
    for what, _ in measures:
        lines += [f"## {what}: median of each repetition, seconds from A's request", ""]
        lines += [*_table(head, [spread(c, times[what, c], _time) for c in CONDITIONS]), ""]

    lines += ["## Verdict", ""]
    if left:
        lines += [f"**No verdict yet:** {len(left)} runs are missing.", ""]
    elif repetitions < MIN_REPETITIONS:
        lines += [f"**No verdict:** {repetitions} repetition(s), {MIN_REPETITIONS} are needed.", ""]
    else:
        names = [(CONDITIONS[i], CONDITIONS[j]) for i, j in ((2, 0), (2, 1), (1, 0))]
        lines += [f"- {compare(a, passing[a], b, passing[b])}" for a, b in names]
        lines += [
            f"- {compare_times(what, a, times[what, a], b, times[what, b])}" for what, _ in measures for a, b in names
        ]
        lines += [""]

    lines += ["## How the runs went", ""]
    lines += _table(
        ["condition", "runs", "requests overlapped", "B joined A's turn", "requests ended by", "merges",
         "resolving ended by", "confirmations", "questions", "refused writes", "lock waits (total s)"],
        [
            [c, len(r), f"{sum(x['overlap'] for x in r)} of {len(r)}",
             sum(x["b_joined_a_turn"] for x in r) if c == SERIAL else "-",
             _count([p["stop_reason"] for x in r for p in x["people"].values()]),
             _count([x["merge"]["status"] for x in r]) if c == SEPARATE else "-",
             _resolving(r) if c == SEPARATE else "-",
             sum(len(x["confirmations"]) for x in r), sum(len(x["questions"]) for x in r),
             sum(sum(x["concurrency"]["refused_writes"].values()) for x in r),
             f"{sum(x['concurrency']['lock_waits'] for x in r)} "
             f"({sum(x['concurrency']['lock_wait_ms'] for x in r) / 1000:.1f})"]
            for c, r in by.items()
        ],
    )  # fmt: skip
    lines += ["", "Without overlap A was finished before B sent: such a run is a normal run, but says nothing about sharing."]
    lines += ["", *_even(by, errors), "### Attempts that do not count", ""]
    lines += _table(
        ["condition", "attempts", "harness errors", "interrupted", "reasons of the harness errors", "tests stopped at their time limit",
         "builds that failed", "new packages not installed"],
        [
            [c, begun.get(c, 0), len(mine := [e for e in errors if e["condition"] == c]),
             begun.get(c, 0) - sum(r["condition"] == c for r in rows),
             _count([e["harness_error"].replace("|", "/")[:120] for e in mine]),
             sum(x["evaluation"]["timed_out"] for x in by.get(c, [])),
             *(sum(any(i["why"] == why for i in x["evaluation"]["installs"]) for x in by.get(c, []))
               for why in (BUILD, PACKAGE))]
            for c in CONDITIONS
        ],
    )  # fmt: skip
    lines += [
        "",
        "A harness error says nothing about the tool, so the run is done again. If one condition has many more of "
        "them than the others, its results come from the runs that went well: look at the reasons. The last three columns "
        "are runs that count, in every condition alike: a change that does not build has failed; with one that needs a "
        "package that is not there, the tests run without it.",
    ]
    unfinished = sum(r["passed"] and r["both_finished_s"] is None for r in done.values())
    if unfinished:
        lines += ["", f"{unfinished} run(s) passed although not everything was finished."]

    if about := service(config, rows):
        lines += ["", "## The hosted model", "", *about[:-1]]
    lines += ["", "## Tokens (recorded, not a measure of this comparison)", ""]
    lines += _table(
        ["condition", "input, median per run", "output, median per run", "model calls without a count"],
        [
            [c, *(f"{median(x['tokens'][k] for x in r):,.0f}" if r else "-" for k in ("input", "output")),
             sum(x["tokens"]["unreported"] for x in r)]
            for c, r in by.items()
        ],
    )  # fmt: skip
    lines += ["", "## Each pair (runs passed / runs done)", ""]
    lines += _table(
        ["task", "features", *CONDITIONS],
        [
            [t, f"{a} + {b}", *(_share([r for r in by[c] if r["key"][1:4] == [t, a, b]]) for c in CONDITIONS)]
            for t, a, b in pairs
        ],
    )
    return "\n".join([*lines, "", *pilot]) + "\n"


def _resolving(rows: list[dict]) -> str:
    asked = [r["resolution"]["stop_reason"] for r in rows if r["resolution"]]
    never = sum(r["merge"]["status"] == "conflicts" and not r["resolution"] for r in rows)
    return _count(asked + ["not asked (no time or no room left)"] * never)


def _share(rows: list[dict]) -> str:
    return f"{sum(r['passed'] for r in rows)}/{len(rows)}"
