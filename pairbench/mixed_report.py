"""What the runs of ``pairbench mixed`` say. The comparisons and their statistics were fixed before the first run."""

from __future__ import annotations

import math
import random
from collections.abc import Callable
from statistics import fmean, mean, median

from pairbench import plan, report
from pairbench.audit import Answer
from pairbench.mixed import CHOICE, CONDITIONS, LATE, LOAD, conditions, schedule
from pairbench.settings import PARALLEL, SERIAL

RESAMPLES, SEED = 10_000, 20261229
#: A run's early output speed may differ this much from the median of all runs that count (``study/analyse.py``).
SPEED_TOLERANCE = 0.25
ALPHA = 0.05
#: What counts against a way to work: the features take longer than without it by more than this, or without it the
#: agent writes the right file, to whomever, less than so many seconds after the answer.
CLEARLY_LONGER, ABOUT_AS_EARLY_S = 1.10, 10.0
LONG_WAITS_S = (60, 120)
#: The tasks of the probes that this comparison was designed after.
PROBED = ("go_chi_task/task26", "pallets_jinja_task/task1559", "pallets_jinja_task/task1621")

Key = tuple[str, int, int]  # a pair
Runs = dict[tuple[Key, str, int], dict]  # pair, condition, repetition -> row


# ------------------------------------------------------------------------------ statistics


def signed_rank(differences: list[float]) -> float:
    """Wilcoxon's signed-rank test, two-sided and exact: over all signs that the ranks could have had, ties included.
    Differences of zero are left out, as Wilcoxon did."""
    values = sorted((d for d in differences if d), key=abs)
    doubled: list[int] = []  # twice the rank, so that the middle of a tie is a whole number
    while len(doubled) < len(values):
        first = len(doubled)
        same = sum(math.isclose(abs(d), abs(values[first]), rel_tol=1e-12) for d in values[first:])
        doubled += [2 * first + same + 1] * same
    ways = [1] + [0] * sum(doubled)
    for rank in doubled:
        for total in range(len(ways) - 1, rank - 1, -1):
            ways[total] += ways[total - rank]
    seen = sum(r for r, d in zip(doubled, values, strict=True) if d > 0)
    tail = min(sum(ways[: seen + 1]), sum(ways[seen:]))
    return min(1.0, 2 * tail / 2 ** len(doubled))


def holm(values: list[float]) -> list[float]:
    """Each p-value corrected for all of them."""
    corrected, highest = [0.0] * len(values), 0.0
    for n, index in enumerate(sorted(range(len(values)), key=values.__getitem__)):
        highest = max(highest, min(1.0, (len(values) - n) * values[index]))
        corrected[index] = highest
    return corrected


def interval(values: list[float], of: Callable[[list[float]], float] = median) -> tuple[float, float]:
    """A 95 % bootstrap interval of the median, or of the mean, over pairs."""
    draw = random.Random(SEED)
    drawn = sorted(of(draw.choices(values, k=len(values))) for _ in range(RESAMPLES))
    out = RESAMPLES // 40
    return drawn[out], drawn[-1 - out]


# -------------------------------------------------------------------------------- measures


def asked(role: str, what: str) -> Callable[[dict, dict], float]:
    """Seconds from sending. What never came counts as the longest: from sending until the time limit."""

    def seconds(row: dict, config: dict) -> float:
        value = row["asked"][role][what]
        return config["options"]["time_limit_s"] - config["delays_s"][role] if value is None else value

    return seconds


def finished(what: str) -> Callable[[dict, dict], float]:
    return lambda row, config: config["options"]["time_limit_s"] if row[what] is None else row[what]


def named(row: dict, config: dict) -> float:
    """From A's request to the answer that names it; the turn can go on for others."""
    a = row["people"]["A"]
    return config["options"]["time_limit_s"] if a["named_s"] is None else a["named_s"] - a["sent_s"]


def tokens(what: str) -> Callable[[dict, dict], float]:
    return lambda row, config: row["tokens"][what]


C_ANSWER, D_ANSWER, BOTH = "C's answer (code), s", "D's answer (progress), s", "A and B both finished, s"
C_SEEN = "C's file first named in the agent's words, s"
MEASURES: dict[str, Callable[[dict, dict], float]] = {
    C_ANSWER: asked("C", "answered_s"),
    D_ANSWER: asked("D", "answered_s"),
    BOTH: finished("both_finished_s"),
    "A finished, s": finished("a_finished_s"),
    "A's answer (feature 1), s": named,
    "C's first token, s": asked("C", "first_token_s"),
    "D's first token, s": asked("D", "first_token_s"),
    C_SEEN: asked("C", "seen_s"),
    "C's file first named in its words or calls, s": asked("C", "seen_with_calls_s"),
    "model calls": tokens("calls"),
    "input tokens": tokens("input"),
    "output tokens": tokens("output"),
}
#: Named before the first run: ``(name, measure, first condition, against, whether less is expected of the first)``.
PRIMARY = (
    ("1. answering early, code question", C_ANSWER, SERIAL, LATE, True),
    ("2. answering early, progress question", D_ANSWER, SERIAL, LATE, True),
    ("3. an own turn, code question", C_ANSWER, CHOICE, SERIAL, False),
    ("4. an own turn, progress question", D_ANSWER, CHOICE, SERIAL, False),
    ("5. related work in one turn, both features", BOTH, CHOICE, PARALLEL, True),
)


COLUMNS = (*CONDITIONS, LATE)


def matched(runs: Runs, first: str, second: str) -> list[tuple[Key, dict, dict]]:
    """The runs of two conditions in the same pair and repetition; ``serial-late`` is in the first repetition only."""
    return [(p, r, runs[p, second, n]) for (p, c, n), r in runs.items() if c == first and (p, second, n) in runs]


def by_pair(values: list[tuple[Key, float]]) -> list[float]:
    """The mean of each pair over its repetitions."""
    pairs: dict[Key, list[float]] = {}
    for pair, value in values:
        pairs.setdefault(pair, []).append(value)
    return [mean(v) for v in pairs.values()]


def ratios(runs: Runs, config: dict, measure: str, first: str, second: str) -> list[float]:
    """The logarithm of first / second, one for each pair: its mean over the repetitions that have both."""

    def log(row: dict) -> float:
        return math.log(max(MEASURES[measure](row, config), 0.001))

    return by_pair([(pair, log(a) - log(b)) for pair, a, b in matched(runs, first, second)])


def even_blocks(runs: Runs, of: tuple[str, ...] = CONDITIONS) -> tuple[Runs, float]:
    """The blocks (a pair in one repetition) in which the model server was about as fast in every run ``of`` these
    conditions, and the median speed of the three main ones."""
    speeds = [r["early_speed"] for k, r in runs.items() if k[1] in CONDITIONS and r["early_speed"]]
    if not speeds:
        return {}, 0.0
    middle = median(speeds)
    near = {k: r for k, r in runs.items() if abs((r["early_speed"] or 0) / middle - 1) <= SPEED_TOLERANCE}
    return {k: r for k, r in near.items() if k[1] in of and all((k[0], c, k[2]) in near for c in of)}, middle


# ---------------------------------------------------------------------------------- report


def _p(value: float) -> str:
    return "< 0.0001" if value < 0.0001 else f"{value:.4f}"


def _ratio(logs: list[float]) -> str:
    if not logs:
        return "-"
    low, high = interval(logs)
    return f"{math.exp(median(logs)):.2f} [{math.exp(low):.2f}, {math.exp(high):.2f}]"


def primary(runs: Runs, config: dict, late: Runs | None = None) -> list[str]:
    """The comparisons that were named in advance, as a table and in words; those with ``serial-late`` can rest on
    other runs, ``late``."""
    named = []
    for comparison in PRIMARY:
        _, measure, a, b, _ = comparison
        if logs := ratios(runs if late is None or b != LATE else late, config, measure, a, b):
            named.append((comparison, logs))
    if not named:
        return ["No pair has runs to compare.", ""]
    raw = [signed_rank(logs) for _, logs in named]
    table, words = [], []
    for ((name, measure, a, b, less), logs), p, corrected in zip(named, raw, holm(raw), strict=True):
        ratio = math.exp(median(logs))
        shorter, longer = sum(x < 0 for x in logs), sum(x > 0 for x in logs)
        table.append([name, measure, f"{a} / {b}", _ratio(logs), f"{shorter} / {longer} / {len(logs)}", _p(p), _p(corrected)])
        found = "no difference shown" if corrected >= ALPHA or ratio == 1 else "sooner" if ratio < 1 else "later"
        if not less:
            found += "; no direction was predicted"
        elif ratio > 1:
            found += ", **the other way**" if found == "later" else ", though the median points **the other way**"
        elif found == "sooner":
            found += ", as expected"
        words.append(f"- {name}: `{a}` took {ratio:.2f} times as long as `{b}` (median over pairs): {found}.")
    head = ["comparison", "measure", "conditions", "median ratio [95 % interval]", "pairs shorter / longer / all",
            "p", "p, Holm"]  # fmt: skip
    return [*report._table(head, table), "", *words, ""]


def against(runs: Runs, config: dict, read: bool) -> list[str]:
    """What would count against each of the three ideas besides the comparisons themselves, with the limits set in
    advance; ``read``: there was a second reading, without which nothing is said about right answers."""
    table: list[list[str]] = []

    def fewer(idea: str, what: str, first: str, second: str, is_so: Callable[[dict], object]) -> None:
        both = [(pair, bool(is_so(a)), bool(is_so(b))) for pair, a, b in matched(runs, first, second)]
        apart = by_pair([(pair, float(a) - float(b)) for pair, a, b in both])
        low, high = interval(apart, fmean)
        found = f"{sum(a for _, a, _ in both)} against {sum(b for *_, b in both)}, of {len(both)} each; "
        found += f"{100 * fmean(apart):+.0f} points [{100 * low:+.0f}, {100 * high:+.0f}]"
        table.append([idea, f"{what} than in `{second}`", found, "yes" if high < 0 else "no"])

    def longer(idea: str, first: str, second: str) -> None:
        logs = ratios(runs, config, BOTH, first, second)
        so = math.exp(median(logs)) > CLEARLY_LONGER and interval(logs)[0] > 0
        what = f"both features take over {CLEARLY_LONGER:.2f} times as long as in `{second}`, and the interval is above 1"
        table.append([idea, what, _ratio(logs), "yes" if so else "no"])

    for idea, first, second in (("answering early", SERIAL, LATE), ("an own turn", CHOICE, SERIAL)):
        if read:
            fewer(idea, "fewer right answers to the code question", first, second, lambda r: r["asked"]["C"]["right"])
            fewer(idea, "fewer right answers to the progress question", first, second, lambda r: r["asked"]["D"]["right"])
        else:
            table.append([idea, f"fewer right answers than in `{second}`", "the audit is missing", "-"])
        both = matched(runs, first, second)
        later = median(by_pair([(p, MEASURES[C_SEEN](b, config) - MEASURES[C_ANSWER](a, config)) for p, a, b in both]))
        what = f"`{second}` shows the right file less than {ABOUT_AS_EARLY_S:g} s after `{first}` has answered"
        table.append([idea, what, f"{later:+,.1f} s, median over pairs", "yes" if later < ABOUT_AS_EARLY_S else "no"])
        longer(idea, first, second)
        fewer(idea, "fewer runs pass", first, second, lambda r: r["passed"])
    edits = [any(r["asked"][q]["edits"] for q in "CD") for (_, c, _), r in runs.items() if c == CHOICE]
    table.append(["an own turn", "the turn of a question edited a file", f"{sum(edits)} of {len(edits)} runs",
                  "yes" if any(edits) else "no"])  # fmt: skip
    fewer("related work in one turn", "fewer runs pass", CHOICE, PARALLEL, lambda r: r["passed"])
    return [*report._table(["against", "would count", "found", "is it so?"], table), ""]


def described(runs: Runs, config: dict) -> list[str]:
    """Every measure: the median of each condition, and the ratios. No test."""
    table = []
    compared = ((SERIAL, LATE), (CHOICE, SERIAL), (CHOICE, PARALLEL))
    for measure, value in MEASURES.items():
        middle = [[value(r, config) for (_, c, _), r in runs.items() if c == condition] for condition in COLUMNS]
        table.append([measure, *(f"{median(v):,.1f}" if v else "-" for v in middle),
                      *(_ratio(ratios(runs, config, measure, a, b)) for a, b in compared)])  # fmt: skip
    head = ["median over runs", *COLUMNS, *(f"{a} / {b}, over pairs [95 %]" for a, b in compared)]
    return [*report._table(head, table), ""]


def long_waits(runs: Runs, config: dict) -> list[str]:
    """The rare long wait, which a median does not show, for C and D together. No test, and no verdict rests on it."""

    def far(values: list[float]) -> list[str]:
        """The 90th percentile (nearest rank) and the longest."""
        return [f"{sorted(values)[math.ceil(0.9 * len(values)) - 1]:,.1f}", f"{max(values):,.1f}"] if values else ["-", "-"]

    asked_ = [(c, q, row) for (_, c, _), row in runs.items() for q in "CD"]
    table = []
    for condition in (LATE, *CONDITIONS):
        waits = [asked(q, "answered_s")(row, config) for c, q, row in asked_ if c == condition]
        over = (f"{sum(w > limit for w in waits) / len(waits):.0%}" if waits else "-" for limit in LONG_WAITS_S)
        table.append([condition, len(waits), *far(waits), *over])
    until_read, after = [], []
    for c, q, row in asked_:
        read, answered = row["asked"][q]["read_s"], row["asked"][q]["answered_s"]
        if c == SERIAL and (read is not None or answered is None):
            until_read.append(asked(q, "read_s")(row, config))
            if read is not None:
                after.append(asked(q, "answered_s")(row, config) - read)
    parts = [[name, len(values), f"{median(values):,.1f}" if values else "-", *far(values)]
             for name, values in (("sent until the model read it", until_read), ("read until answered", after))]  # fmt: skip
    head = ["C and D together", "questions", "90th percentile, s", "longest, s", *(f"over {s:g} s" for s in LONG_WAITS_S)]
    return [
        "### Long waits for an answer", "",
        "Looked at because the benefit of an own turn may lie in the rare long wait: a message that joins a turn waits for the "
        "end of the running step. No verdict rests on this. The more questions, the longer the longest wait: "
        f"`{LATE}` is in the first repetition only.", "", *report._table(head, table), "",
        *report._table([f"`{SERIAL}`", "questions", "median, s", "90th percentile, s", "longest, s"], parts), "",
    ]  # fmt: skip


def counted(runs: Runs, read: bool) -> list[str]:
    """Passing runs, what the questions did and, if there was a second reading (``read``), the right answers."""
    by = {c: [r for (_, k, _), r in runs.items() if k == c] for c in COLUMNS}

    def share(rows: list[dict], is_so: Callable[[dict], object]) -> str:
        return f"{sum(bool(is_so(r)) for r in rows)} of {len(rows)}"

    lines: list[tuple[str, Callable[[dict], object]]] = [
        ("both features pass their tests", lambda r: r["passed"]),
        ("A and B both finished", lambda r: r["both_finished_s"] is not None),
    ]
    for role, what in (("C", "code"), ("D", "progress")):
        lines += [(f"{what} question answered", lambda r, q=role: r["asked"][q]["answered_s"] is not None)]
        if read:
            lines += [
                (f"{what} answer right: it names what it must", lambda r, q=role: r["asked"][q]["right"]),
                ("... for the code", lambda r, q=role: r["asked"][q]["right_by_code"]),
                ("... for the code, and nothing wrong beside it (strict)", lambda r, q=role: r["asked"][q]["strict"]),
            ]
        lines += [
            (f"{what} answer is also the answer to somebody else", lambda r, q=role: r["asked"][q]["shared_answer"]),
            (f"{what} question sent while A or B was not finished", lambda r, q=role: r["asked"][q]["during_work"]),
            (f"{what} question had a turn of its own", lambda r, q=role: r["asked"][q]["own_turn"]),
            ("... which edited a file", lambda r, q=role: r["asked"][q]["edits"]),
            ("... which ran shell commands (a person has to look)", lambda r, q=role: r["asked"][q]["shell_commands"]),
        ]
    lines += [
        ("B sent before A was finished", lambda r: r["overlap"]),
        ("B's request was handled in A's turn", lambda r: r["b_joined_a_turn"]),
        ("B's request into A's turn was accepted", lambda r: r["join"] and r["join"]["accepted"]),
        ("... but A's turn ended before it read it", lambda r: r["join"] and r["join"]["accepted"] and not r["join"]["read_by_that_turn"]),
        ("... or was refused, and sent as an ordinary message", lambda r: r["join"] and not r["join"]["accepted"]),
    ]  # fmt: skip
    return [*report._table(["runs in which", *COLUMNS], [[name, *(share(by[c], f) for c in COLUMNS)] for name, f in lines]), ""]


LOAD_HEAD = ["call time that overlaps another call", "output tokens/s of a call", "extra calls", "their input tokens",
             "their output tokens", "failed"]  # fmt: skip


def load_cells(rows: list[dict]) -> list[str]:
    """How busy the model server was."""
    extra = [r["load"] for r in rows if r.get("load")]

    def middle(values: list, form: str) -> str:
        known = [v for v in values if v is not None]
        return format(median(known), form) if known else "-"

    return [
        middle([r["call_overlap"] for r in rows], ".0%"), middle([r["speed"] for r in rows], ".1f"),
        middle([x["calls"] for x in extra], ".0f"), middle([x["input"] for x in extra], ",.0f"),
        middle([x["output"] for x in extra], ",.0f"),
        f"{sum(x['failed'] for x in extra)} of {sum(x['calls'] for x in extra)}" if extra else "-",
    ]  # fmt: skip


def diagnosis(runs: Runs, config: dict) -> list[str]:
    """How much of the gap between ``serial`` and ``parallel`` is left when ``serial``, too, has to share the model
    server. Only blocks of the first repetition with all three."""
    three = (SERIAL, LOAD, PARALLEL)
    first = {k: r for k, r in runs.items() if k[2] == 1 and all((k[0], c, 1) in runs for c in three)}
    if not first:
        return ["No block has all three.", ""]
    table = []
    for c in three:
        mine = [r for (_, k, _), r in first.items() if k == c]
        times = f"{median(MEASURES[BOTH](r, config) for r in mine):,.1f}"
        table.append([c, times, f"{sum(r['passed'] for r in mine)} of {len(mine)}", *load_cells(mine)])
    lines = [*report._table(["median over runs", BOTH, "passed", *LOAD_HEAD], table), ""]
    logs = {(a, b): ratios(first, config, BOTH, a, b) for a, b in ((LOAD, SERIAL), (PARALLEL, LOAD), (PARALLEL, SERIAL))}
    compared = [[f"{a} / {b}", _ratio(x), f"{sum(v > 0 for v in x)} of {len(x)}"] for (a, b), x in logs.items()]
    lines += [*report._table([BOTH, "median ratio [95 % interval]", "pairs in which the first took longer"], compared), ""]
    gap, rest = median(logs[PARALLEL, SERIAL]), median(logs[PARALLEL, LOAD])
    said = f"`parallel` took {math.exp(gap):.2f} times as long as `serial` and {math.exp(rest):.2f} times as long as `serial-load`"
    if gap <= 0:
        return [*lines, f"{said}: there is no gap to split.", ""]
    share = rest / gap
    much = "nothing" if share <= 0 else "all" if share >= 1 else f"{share:.0%}"
    return [
        *lines,
        f"{said}: **{much} of the gap remains under equal load** (as a share of its logarithm). What remains is more work; "
        "what is gone is the shared server. This holds as far as the load was like that of `parallel`: compare the overlap "
        "and the speed above (in the first study 88 % and 33 tokens/s).", "",
    ]  # fmt: skip


def second_reading(done: dict[tuple, dict], read: dict[Answer, bool]) -> tuple[dict[tuple, dict], list[str]]:
    """The rows with the reader's verdicts in place of the code's, and what the reader changed."""
    again: dict[tuple, dict] = {}
    for key, row in done.items():
        asked_ = {q: {**a, "right": read.get((key, q), a["right"]), "right_by_code": a["right"]} for q, a in row["asked"].items()}
        again[key] = {**row, "asked": asked_}
    table = []
    for condition in COLUMNS:
        mine = [(again[k]["asked"][q]["right_by_code"], v) for (k, q), v in read.items() if again[k]["condition"] == condition]
        by_code, by_reader = sum(c for c, _ in mine), sum(v for _, v in mine)
        table.append([condition, len(mine), by_code, by_reader, sum(c and not v for c, v in mine), sum(v and not c for c, v in mine)])
    head = ["condition", "answers", "right for the code", "right for the reader", "only for the code", "only for the reader"]
    return again, [
        "The reader got every answer, and neither its condition nor the code's grade. The reader's verdict decides.", "",
        *report._table(head, table), "",
    ]  # fmt: skip


def build(
    config: dict, pairs: list[Key], without: list[dict], rows: list[dict], begun: dict[str, int],
    read: dict[Answer, bool] | None = None,
) -> str:  # fmt: skip
    """``read``: the verdicts of the second reading (:mod:`pairbench.audit`), if there was one."""
    done = plan.usable(rows)
    reading = ["**The audit is missing,** so this report says nothing about right answers. `pairbench mixed audit` writes the "
               "answers out for the reader, and `pairbench mixed report --audit FILE` takes the verdicts.", ""]  # fmt: skip
    if read is not None:
        done, reading = second_reading(done, read)
    # A key is ("mixed", task, feature, feature, condition, repetition).
    every: Runs = {((k[1], k[2], k[3]), k[4], k[5]): r for k, r in done.items()}
    runs = {k: r for k, r in every.items() if k[1] != LOAD}
    todo = schedule(pairs, config["repetitions"], bool(config["serial_load"]))
    missing = [c for t, a, b, c, n in todo if ((t, a, b), c, n) not in every]
    left, shown = sum(c != LOAD for c in missing), conditions(bool(config["serial_load"]))
    errors = [r for r in rows if r["harness_error"]]
    options, delays = config["options"], config["delays_s"]
    lines = ["# Two features and two questions in one room", ""]
    if config["mock"]:
        lines += [f"> **SCRIPTED MOCK MODEL ({config['mock']}). These numbers say nothing about the tool.**", ""]
    lines += [
        f"Tool agent-cli {config['tool']['version']} (wheel {config['tool']['wheel_sha256'][:12]}), model "
        f"`{config['model']}`, CooperBench {config['cooperbench'][:12]}, pair list {config['pair_list'][:12]}, questions "
        f"{config['questions'][:12]}. A asks for a feature, B for another after {delays['B']:g} s, C asks where something is "
        f"defined after {delays['C']:g} s, D which files have been changed after {delays['D']:g} s. "
        f"Time limit {options['time_limit_s']:g} s per run.",
        "",
        "- **serial**: messages join the running turn at its next step, and the agent is asked to answer each request as soon "
        "as it can.",
        "- **serial-late**: the same without being asked to; first repetition only.",
        "- **parallel**: everybody has a turn of their own.",
        "- **choice**: as parallel, but B sends the request into A's open turn.",
        *(["- **serial-load**: a diagnosis, no way to work: serial, while from B's request on the harness makes the model calls of a second turn. "
           "In the first repetition only, and in no comparison but its own."] if config["serial_load"] else []),
        "",
        f"{len(pairs)} pairs, {config['repetitions']} repetitions; {len(todo) - len(missing)} of {len(todo)} runs done. "
        f"Attempts that do not count: {len(errors)}.",
        "What did not come counts as the longest: from its request to the time limit. All ratios are medians over pairs; "
        "a pair's value is the mean of the logarithm over its repetitions. Below 1: the one named first took less.",
        *report._step_limit(options["step_limit"]),
        *[f"- without a code question and not run: {w['task']} {w['features']}, {w['reason']}" for w in without],
        "",
    ]
    if len({r["harness"] for r in rows}) > 1:
        lines += ["Note: the harness code changed between runs (see `harness` in the results).", ""]

    if not left:
        lines += ["## The blind second reading of the answers", "", *reading]
    lines += ["## The comparisons named in advance, all blocks", ""]
    (even, speed), (late, _) = even_blocks(runs), even_blocks(runs, (SERIAL, LATE))
    if left:
        lines += [f"**No comparison yet:** {left} runs are missing. Until then this report gives no time and no outcome "
                  "by condition.", ""]  # fmt: skip
    elif len(pairs) < plan.MIN_PAIRS and not config["mock"]:
        lines += [f"**No comparison.** There are only {len(pairs)} pairs, and {plan.MIN_PAIRS} are needed.", ""]
    else:
        lines += primary(runs, config)
        lines += ["### What else would count against each idea", "", "The limits were set in advance. For right answers and "
                  "passing runs: the counts, and the mean difference of the shares over pairs in percentage points with its 95 % "
                  "interval; it counts only if all of the interval is below 0.", "", *against(runs, config, read is not None)]  # fmt: skip
        if probed := [p for p in pairs if p[0] in PROBED]:
            rest = {k: r for k, r in runs.items() if k[0] not in probed}
            lines += [
                "## The same, without the pairs of the probes' tasks", "",
                f"{len(pairs) - len(probed)} of {len(pairs)} pairs. This comparison was designed after probes on "
                f"{', '.join(PROBED)}. A second look, with no say in the verdict.", "", *primary(rest, config),
            ]  # fmt: skip
        blocks, whole = (sum(k[1] == SERIAL for k in r) for r in (even, runs))
        beside, firsts = sum(k[1] == LATE for k in late), sum(k[1] == LATE for k in runs)
        lines += [
            "## The same, only blocks with an even speed of the model server", "",
            f"A second look, with no say in the verdict: the runs whose output speed before B's request is within "
            f"{SPEED_TOLERANCE:.0%} of the median of `serial`, `parallel` and `choice`, {speed:.1f} tokens/s. For comparisons 3 to 5 "
            f"in all three of these conditions: {blocks} of {whole} blocks, from {len({k[0] for k in even})} pairs. For "
            f"comparisons 1 and 2 in `serial` and `serial-late`: {beside} of {firsts} blocks of the first repetition.", "",
            *primary(even, config, late),
        ]  # fmt: skip
    if config["serial_load"]:
        lines += ["## Diagnosis: more work, or a shared server?", ""]
        if missing:
            loaded = [r for k, r in every.items() if k[1] == LOAD]
            lines += [f"**Not yet:** {len(missing)} runs are missing. Whether the load works:", ""]
            lines += [*report._table(["median over runs", "runs", *LOAD_HEAD], [[LOAD, len(loaded), *load_cells(loaded)]]), ""]
        else:
            lines += diagnosis(every, config)
    if not left:
        lines += [
            "## Described, not tested", "", *described(runs, config), *long_waits(runs, config), *counted(runs, read is not None),
        ]  # fmt: skip
        if read is not None:
            lines += [
                "An answer is right if it names what it must, whatever else it names. One that also answers somebody else, which "
                "is common in `serial`, can name files for that reason, and the strict grade does not forgive this. "
                "`answers.json` of each attempt has the full texts.", "",
            ]  # fmt: skip
    by = {c: [r for (_, k, _), r in every.items() if k == c] for c in shown}
    lost = {c: [e["harness_error"].replace("|", "/")[:120] for e in errors if e["condition"] == c] for c in shown}
    if not left:  # a clock that drifts tells how long the runs were
        lines += report._even(by, errors)
        lines += report._table(
            ["condition", "C or D off its time by, largest (s)", "counted although the clock drifted"],
            [[c, f"{max((abs(v) for r in by[c] for v in r['off_s'].values()), default=0.0):.2f}",
              sum(r.get("clock_drifted", False) for r in by[c])] for c in shown],
        )  # fmt: skip
        lines.append("")
    lines += ["### Attempts that do not count", ""]
    lines += report._table(["condition", "attempts", "harness errors", "reasons"],
                           [[c, begun.get(c, 0), len(lost[c]), report._count(lost[c])] for c in shown])  # fmt: skip
    lines += ["", "## Each pair (runs done)" if left else "## Each pair (runs passed / runs done; right answers to C, D)" if read is not None
              else "## Each pair (runs passed / runs done)", ""]  # fmt: skip

    def cell(pair: Key, condition: str) -> str:
        mine = [r for (p, c, _), r in runs.items() if (p, c) == (pair, condition)]
        if left:
            return str(len(mine))
        if read is None:
            return report._share(mine)
        right = [sum(r["asked"][q]["right"] for r in mine) for q in "CD"]
        return f"{report._share(mine)}; {right[0]}, {right[1]}"

    lines += report._table(["task", "features", *COLUMNS], [[p[0], f"{p[1]} + {p[2]}", *(cell(p, c) for c in COLUMNS)] for p in pairs])
    return "\n".join(lines) + "\n"
