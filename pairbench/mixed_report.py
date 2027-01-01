"""What the runs of ``pairbench mixed`` say. The comparisons and their statistics were fixed before the first run."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from statistics import fmean, mean, median
from typing import NamedTuple

from pairbench import hosted_report, mixed, plan, report, studies
from pairbench.audit import Answer
from pairbench.settings import PARALLEL, SERIAL
from pairbench.stats import RESAMPLES, Key, Values, hodges_lehmann, holm, interval_of, p_of, ratio_cell
from pairbench.studies import BOTH, C_ANSWER, CHOICE, CONDITIONS, D_ANSWER, LATE, LOAD, PLAIN, QUEUE, Comparison, Study

#: A run's early output speed may differ this much from the median of all runs that count (``study/analyse.py``).
SPEED_TOLERANCE = 0.25
ALPHA = 0.05
#: What counts against a way to work: the features take longer than without it by more than this, or without it the
#: agent writes the right file, to whomever, less than so many seconds after the answer.
CLEARLY_LONGER, ABOUT_AS_EARLY_S = 1.10, 10.0

Runs = dict[tuple[Key, str, int], dict]  # pair, condition, repetition -> row


# -------------------------------------------------------------------------------- measures


def asked(role: str, what: str) -> Callable[[dict, dict], float]:
    """Seconds from asking. What never came counts as the longest: from asking until the time limit."""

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
#: These have no part in a study without a hosted model.
OF_THE_SERVICE: dict[str, Callable[[dict, dict], float]] = {
    "cached input tokens": tokens("cached"),
    "cost, $0.000001": lambda row, config: 1e6 * row["tokens"]["cost"],
}


def matched(runs: Runs, first: str, second: str) -> list[tuple[Key, dict, dict]]:
    """The runs of two conditions in the same pair and repetition; in the mixed study ``serial-late`` is in the first
    repetition only."""
    return [(p, r, runs[p, second, n]) for (p, c, n), r in runs.items() if c == first and (p, second, n) in runs]


def by_pair(values: list[tuple[Key, float]]) -> Values:
    """The mean of each pair over its repetitions."""
    pairs: dict[Key, list[float]] = {}
    for pair, value in values:
        pairs.setdefault(pair, []).append(value)
    return {pair: mean(v) for pair, v in pairs.items()}


def ratios(runs: Runs, config: dict, measure: str, first: str, second: str) -> Values:
    """The logarithm of first / second, one for each pair: its mean over the repetitions that have both."""

    def log(row: dict) -> float:
        return math.log(max((MEASURES | OF_THE_SERVICE)[measure](row, config), 0.001))

    return by_pair([(pair, log(a) - log(b)) for pair, a, b in matched(runs, first, second)])


def even_blocks(
    runs: Runs, of: tuple[str, ...] = CONDITIONS, by: tuple[str, ...] = CONDITIONS
) -> tuple[Runs, float]:
    """The blocks (a pair in one repetition) in which the model server was about as fast in every run ``of`` these
    conditions, and the median speed that this goes ``by``."""
    speeds = [r["early_speed"] for k, r in runs.items() if k[1] in by and r["early_speed"]]
    if not speeds:
        return {}, 0.0
    middle = median(speeds)
    near = {k: r for k, r in runs.items() if abs((r["early_speed"] or 0) / middle - 1) <= SPEED_TOLERANCE}
    return {k: r for k, r in near.items() if k[1] in of and all((k[0], c, k[2]) in near for c in of)}, middle


# ---------------------------------------------------------------------------------- report


def _p(value: float) -> str:
    return "< 0.0001" if value < 0.0001 else f"{value:.4f}"


class Other(NamedTuple):
    """Another study of the same plan: whether it is over, and the p-values of its primary comparisons, uncorrected."""

    name: str
    over: bool
    p: list[float]


def other_part(config: dict, pairs: list[Key], rows: list[dict], ended: dict | None) -> Other:
    """What the report of a study has to know about another one of its plan. One that ended too early for a test has no
    p-values, and the correction goes without it."""
    study = studies.of(config)
    done = plan.usable(until_the_end(rows, ended))
    if any((study.name, *p) not in done for p in study.schedule(pairs, config["repetitions"])):
        done = whole_blocks(study, done)
        if not ended or len({k[1:4] for k in done}) < study.least_pairs:
            return Other(study.name, ended is not None, [])
    runs = {((k[1], k[2], k[3]), k[4], k[5]): r for k, r in done.items()}
    return Other(study.name, True, [p_of(ratios(runs, config, measure, a, b), study) for _, measure, a, b, _ in study.primary])


def corrected_ps(raw: list[float], others: Sequence[Other]) -> list[float]:
    """Holm's correction; the comparisons of the ``others`` of the same plan count, too."""
    return holm([*raw, *(p for o in others for p in o.p)])[: len(raw)]


class Verdict(NamedTuple):
    """What the plan's rules make of a comparison."""

    ratio: float
    estimated: float  #: Hodges-Lehmann, or the median ratio again
    points: str  #: where both lie: "sooner", "later" or ""
    found: str
    inside: bool  #: the whole interval lies within the limits of ``study.relevant``


#: The words for it, with the limits after them.
NOT_RELEVANT = "**no relevant difference**"


def limits_of(study: Study) -> str:
    return f"{1 / study.relevant:g} and {study.relevant:g}" if study.relevant else ""


def is_inside(logs: Values, study: Study) -> bool:
    if not study.relevant:
        return False
    low, high = map(math.exp, interval_of(logs, study))
    return 1 / study.relevant < low and high < study.relevant


def verdict(logs: Values, corrected: float, study: Study) -> Verdict:
    ratio = math.exp(median(logs.values()))
    estimated = math.exp(hodges_lehmann(list(logs.values()))) if study.by_task else ratio
    points = "sooner" if max(ratio, estimated) < 1 else "later" if min(ratio, estimated) > 1 else ""
    found = points if corrected < ALPHA and points else "no difference shown"
    if corrected < ALPHA and not points and study.by_task:
        found = "the times differ, but the direction is not clear: the median and the Hodges-Lehmann estimate do not lie on the same side of 1"
    inside, limits = is_inside(logs, study), limits_of(study)
    if study.relevant and found == "no difference shown":
        found = f"{NOT_RELEVANT}: the whole interval lies between {limits}" if inside else f"not shown: the interval does not lie wholly between {limits}"
    return Verdict(ratio, estimated, points, found, inside)


def primary(
    runs: Runs, config: dict, late: Runs | None = None, tested: bool = True, which: tuple[Comparison, ...] = (),
    others: Sequence[Other] = (),
) -> list[str]:  # fmt: skip
    """The comparisons that were named in advance, or ``which``, as a table and in words; those with ``serial-late`` can
    rest on other runs, ``late``. Not ``tested``: only the numbers. Those of the ``others`` count in the correction."""
    study = studies.of(config)
    named = []
    for comparison in which or study.primary:
        _, measure, a, b, _ = comparison
        if logs := ratios(runs if late is None or b != LATE else late, config, measure, a, b):
            named.append((comparison, logs))
    if not named:
        return ["No pair has runs to compare.", ""]
    raw = [p_of(logs, study) if tested else 1.0 for _, logs in named]
    table, words = [], []
    for ((name, measure, a, b, expected), logs), p, corrected in zip(named, raw, corrected_ps(raw, others), strict=True):
        ratio, estimated, points, found, inside = verdict(logs, corrected, study)
        shorter, longer = sum(x < 0 for x in logs.values()), sum(x > 0 for x in logs.values())
        estimate = [f"{estimated:.2f}"] if study.by_task else []
        table.append([name, measure, f"{a} / {b}", ratio_cell(logs, study), *estimate, f"{shorter} / {longer} / {len(logs)}",
                      *([_p(p), _p(corrected)] if tested else [])])  # fmt: skip
        if not expected:
            found += "; no direction was predicted"
        elif points and points != expected:
            found += ", **the other way**" if found == points else ", though the median points **the other way**"
        elif found == expected:
            found += ", as expected"
        if inside and points and corrected < ALPHA:
            found += f", but by less than a factor of {study.relevant:g}: the whole interval lies between {limits_of(study)}"
        words.append(f"- {name}: `{a}` took {ratio:.2f} times as long as `{b}` (median over pairs): {found}.")
    head = ["comparison", "measure", "conditions", "median ratio [95 % interval]",
            *(["Hodges-Lehmann"] if study.by_task else []), "pairs shorter / longer / all",
            *(["p", "p, Holm"] if tested else [])]  # fmt: skip
    return [*report._table(head, table), "", *([*words, ""] if tested else [])]


def without_probes(runs: Runs, config: dict, tested: bool = True, others: Sequence[Other] = ()) -> list[str]:
    """A second look without the pairs of the probes' tasks, if there are any."""
    study = studies.of(config)
    rest = {k: r for k, r in runs.items() if k[0][0] not in study.probed}
    left, of = (len({k[0] for k in some}) for some in (rest, runs))
    if left == of:
        return []
    why = f"This comparison was designed after probes on {', '.join(study.probed)}."
    if study.hosted:
        early = "Early answers, which `serial` has and `serial-late` has not," if LATE in study.conditions else "Early answers"
        why = f"{early} were developed after probes on {', '.join(study.probed)}, with another model."
    return [
        "## The same, without the pairs of the probes' tasks", "",
        f"{left} of {of} pairs. {why} A second look, with no say in the verdict.", "",
        *([] if tested else ["Described, not tested.", ""]), *primary(rest, config, tested=tested, others=others),
    ]  # fmt: skip


def wrong_as_longest(runs: Runs, config: dict, read: bool, tested: bool, others: Sequence[Other]) -> list[str]:
    """A second look at the times to an answer, in which a wrong answer counts like none: as the longest time. An answer can
    be early and only announce what the agent is going to do."""
    study = studies.of(config)
    head = ["## The same times, if a wrong answer counts as the longest time", ""]
    planned = "set down in the plan before the first counted run" if study.wrong_as_longest else "described after the fact"
    if not read:
        return [*head, "**The audit is missing,** and only its verdicts say which answers are wrong.", ""]
    strict: Runs = {}
    for key, row in runs.items():
        answers = {q: {**a, "answered_s": a["answered_s"] if a["right"] else None} for q, a in row["asked"].items()}
        strict[key] = {**row, "asked": answers}
    answers_ = {C_ANSWER: "code question", D_ANSWER: "progress question"}
    which = [c for c in study.primary if c[1] in answers_]
    known = {frozenset((a, b)) for _, _, a, b, _ in which}
    which += [(f"described, {text}", m, a, b, "") for a, b in study.described if frozenset((a, b)) not in known for m, text in answers_.items()]
    table = []
    for condition in study.conditions:
        mine = [r for (_, c, _), r in runs.items() if c == condition]
        given = [[r["asked"][q] for r in mine if r["asked"][q]["answered_s"] is not None] for q in "CD"]
        wrong = [[a["answered_s"] for a in some if not a["right"]] for some in given]
        table.append([condition, len(mine), *(f"{len(w)} of {len(some)}" for w, some in zip(wrong, given, strict=True)),
                      *(f"{median(w):.1f}" if w else "-" for w in wrong)])  # fmt: skip
    return [
        *head, "The time to an answer ends with the first answer that names the request, right or wrong. An answer that only announces "
        f"what the agent is going to do ends it, too, and is a wrong one. **A second look, {planned}, with no say in "
        "the verdict:** here a wrong answer counts as one that never came. Described, not tested.", "",
        *report._table(["condition", "runs", "wrong answers to C", "wrong answers to D", "their time, median, C", "their time, median, D"], table), "",
        *primary(strict, config, tested=False, which=tuple(which)),
        *(disagreements(runs, strict, config, tested, others) if study.wrong_as_longest else []),
    ]  # fmt: skip


def disagreements(runs: Runs, strict: Runs, config: dict, tested: bool, others: Sequence[Other]) -> list[str]:
    """What the plan of the follow-up study says beforehand of a second look (``strict``) that differs from the result: the
    sentence of the paper that gives the result has to say so. Not ``tested``: then no result is "no relevant difference"."""
    study, words = studies.of(config), []
    named = [(c, logs) for c in study.primary if (logs := ratios(runs, config, c[1], c[2], c[3]))]
    results = corrected_ps([p_of(logs, study) for _, logs in named], others)
    for ((name, measure, a, b, _), first), corrected in zip(named, results, strict=True):
        second = ratios(strict, config, measure, a, b)
        if measure not in (C_ANSWER, D_ANSWER) or not second:
            continue
        (at, (low, high)), (at_2, (low_2, high_2)) = ((median(x.values()), interval_of(x, study)) for x in (first, second))
        why = ["its median does not lie on the same side of 1"] if at * at_2 <= 0 and at != at_2 else []
        why += ["its interval includes 1, and that of the result does not"] if low_2 <= 0 <= high_2 and not low <= 0 <= high else []
        if tested and verdict(first, corrected, study).found.startswith(NOT_RELEVANT) and not is_inside(second, study):
            why.append(f"its interval does not lie wholly between {limits_of(study)}, and the result is \"no relevant difference\"")
        if why:
            words.append(f"- {name}: **the second look does not agree with the result:** {'; '.join(why)}. The paper has to say this in the sentence that "
                         f"gives the result, and in the abstract, too, if the result stands there: \"If a wrong answer counts as the longest time, `{a}` took "
                         f"{math.exp(at_2):.2f} times as long as `{b}` [{math.exp(low_2):.2f}, {math.exp(high_2):.2f}].\"")  # fmt: skip
        else:
            words.append(f"- {name}: by the rule of the plan, the second look does not contradict the result.")
    return [*words, ""]


def sides(runs: Runs, config: dict) -> list[str]:
    """What is given with its interval and no test, and whether all of the interval lies on the side of the first
    condition: the plan says beforehand what follows from that."""
    study, words = studies.of(config), []
    for what, measure, a, b, _ in study.worded:
        if not (logs := ratios(runs, config, measure, a, b)):
            continue
        if interval_of(logs, study)[1] < 0:
            words.append(f"- {what}: **the whole interval lies on the side of `{a}`. Own turns answered it sooner,** and the abstract has to say so.")
        else:
            words.append(f"- {what}: the interval does not lie wholly on the side of `{a}`.")
    return [*primary(runs, config, tested=False, which=study.worded), *words, ""]


def against(runs: Runs, config: dict, read: bool) -> list[str]:
    """What would count against each idea besides the comparisons themselves, with the limits set in advance;
    ``read``: there was a second reading, without which nothing is said about right answers."""
    study = studies.of(config)
    table: list[list[str]] = []

    def fewer(idea: str, what: str, first: str, second: str, is_so: Callable[[dict], object]) -> None:
        both = [(pair, bool(is_so(a)), bool(is_so(b))) for pair, a, b in matched(runs, first, second)]
        apart = by_pair([(pair, float(a) - float(b)) for pair, a, b in both])
        low, high = interval_of(apart, study, fmean)
        found = f"{sum(a for _, a, _ in both)} against {sum(b for *_, b in both)}, of {len(both)} each; "
        found += f"{100 * fmean(apart.values()):+.0f} points [{100 * low:+.0f}, {100 * high:+.0f}]"
        table.append([idea, f"{what} than in `{second}`", found, "yes" if high < 0 else "no"])

    def longer(idea: str, first: str, second: str) -> None:
        logs = ratios(runs, config, BOTH, first, second)
        so = math.exp(median(logs.values())) > CLEARLY_LONGER and interval_of(logs, study)[0] > 0
        what = f"both features take over {CLEARLY_LONGER:.2f} times as long as in `{second}`, and the interval is above 1"
        table.append([idea, what, ratio_cell(logs, study), "yes" if so else "no"])

    def right(idea: str, first: str, second: str) -> None:
        if read:
            fewer(idea, "fewer right answers to the code question", first, second, lambda r: r["asked"]["C"]["right"])
            fewer(idea, "fewer right answers to the progress question", first, second, lambda r: r["asked"]["D"]["right"])
        else:
            table.append([idea, f"fewer right answers than in `{second}`", "the audit is missing", "-"])

    def as_early(idea: str, first: str, second: str) -> None:
        both = matched(runs, first, second)
        after = by_pair([(p, MEASURES[C_SEEN](b, config) - MEASURES[C_ANSWER](a, config)) for p, a, b in both])
        later = median(after.values())
        what = f"`{second}` shows the right file less than {ABOUT_AS_EARLY_S:g} s after `{first}` has answered"
        table.append([idea, what, f"{later:+,.1f} s, median over pairs", "yes" if later < ABOUT_AS_EARLY_S else "no"])

    def edited(idea: str, first: str, second: str) -> None:
        edits = [any(r["asked"][q]["edits"] for q in "CD") for (_, c, _), r in runs.items() if c == first]
        table.append([idea, "the turn of a question edited a file", f"{sum(edits)} of {len(edits)} runs",
                      "yes" if any(edits) else "no"])  # fmt: skip

    def passing(idea: str, first: str, second: str) -> None:
        fewer(idea, "fewer runs pass", first, second, lambda r: r["passed"])

    checks = {studies.RIGHT: right, studies.SEEN: as_early, studies.LONGER: longer, studies.PASSED: passing, studies.EDITS: edited}
    for idea, first, second, counts in study.against:
        for what in counts:
            checks[what](idea, first, second)
    return [*report._table(["against", "would count", "found", "is it so?"], table), ""]


def described(runs: Runs, config: dict) -> list[str]:
    """Every measure: the median of each condition, and the ratios. No test."""
    table = []
    study = studies.of(config)
    compared = study.described
    for measure, value in (MEASURES | (OF_THE_SERVICE if study.hosted else {})).items():
        middle = [[value(r, config) for (_, c, _), r in runs.items() if c == condition] for condition in study.conditions]
        table.append([measure, *(f"{median(v):,.1f}" if v else "-" for v in middle),
                      *(ratio_cell(ratios(runs, config, measure, a, b), study) for a, b in compared)])  # fmt: skip
    head = ["median over runs", *study.conditions, *(f"{a} / {b}, over pairs [95 %]" for a, b in compared)]
    first = ["What sharing costs the one who was first is in the line \"A's answer\": from A's request to the answer that names it. In a "
             "shared turn \"A finished\" is the end of that turn, which goes on for the others.", ""]  # fmt: skip
    return [*report._table(head, table), "", *(first if study.hosted else [])]


def long_waits(runs: Runs, config: dict) -> list[str]:
    """The rare long wait, which a median does not show, for C and D together. No test, and no verdict rests on it."""

    def far(values: list[float]) -> list[str]:
        """The 90th percentile (nearest rank) and the longest."""
        return [f"{sorted(values)[math.ceil(0.9 * len(values)) - 1]:,.1f}", f"{max(values):,.1f}"] if values else ["-", "-"]

    study = studies.of(config)
    asked_ = [(c, q, row) for (_, c, _), row in runs.items() for q in "CD"]
    table = []
    for condition in (c for c in (LATE, PLAIN, *CONDITIONS, QUEUE) if c in study.conditions):
        waits = [asked(q, "answered_s")(row, config) for c, q, row in asked_ if c == condition]
        over = (f"{sum(w > limit for w in waits) / len(waits):.0%}" if waits else "-" for limit in study.long_waits)
        table.append([condition, len(waits), *far(waits), *over])

    def parts(condition: str) -> list[str]:
        """The two parts of a wait. In a queue the first one begins before the room has the message."""
        until_read, after = [], []
        for c, q, row in asked_:
            read, answered = row["asked"][q]["read_s"], row["asked"][q]["answered_s"]
            if c == condition and (read is not None or answered is None):
                until_read.append(asked(q, "read_s")(row, config))
                if read is not None:
                    after.append(asked(q, "answered_s")(row, config) - read)
        lines = [[name, len(values), f"{median(values):,.1f}" if values else "-", *far(values)]
                 for name, values in ((f"{'asked' if condition == QUEUE else 'sent'} until the model read it", until_read), ("read until answered", after))]  # fmt: skip
        return [*report._table([f"`{condition}`", "questions", "median, s", "90th percentile, s", "longest, s"], lines), ""]

    head = ["C and D together", "questions", "90th percentile, s", "longest, s", *(f"over {s:g} s" for s in study.long_waits)]
    return [
        "### Long waits for an answer", "",
        "Looked at because the benefit of an own turn may lie in the rare long wait: a message that joins a turn waits for the "
        "end of the running step" + (", and one in a queue for the end of all work before it" if QUEUE in study.conditions else "")
        + ". No verdict rests on this."
        + ("" if study.hosted else " The more questions, the longer the longest wait: "
           f"`{LATE}` is in the first repetition only."), "", *report._table(head, table), "",
        *parts(SERIAL), *(parts(QUEUE) if QUEUE in study.conditions else []), *(parts(PLAIN) if PLAIN in study.conditions else []),
    ]  # fmt: skip


def counted(runs: Runs, read: bool, study: Study) -> list[str]:
    """Passing runs, what the questions did and, if there was a second reading (``read``), the right answers."""
    by = {c: [r for (_, k, _), r in runs.items() if k == c] for c in study.conditions}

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
            *([(f"{what} question met no running turn", lambda r, q=role: hosted_report.met_no_turn(r, q)),
               (f"{what} answer had come before, word for word, but named nobody: timed at the repeat",
                lambda r, q=role: r["asked"][q]["named_late_s"] is not None)] if study.hosted else []),
            (f"{what} question had a turn of its own", lambda r, q=role: r["asked"][q]["own_turn"]),
            ("... which edited a file", lambda r, q=role: r["asked"][q]["edits"]),
            ("... which ran shell commands (a person has to look)", lambda r, q=role: r["asked"][q]["shell_commands"]),
        ]
    lines += [
        ("B sent before A was finished", lambda r: r["overlap"]),
        ("B's request was handled in A's turn", lambda r: r["b_joined_a_turn"]),
    ]  # fmt: skip
    if QUEUE in study.conditions:
        lines.append(("a message never left the queue", lambda r: any(mixed.asked_at(p) is not None and p["sent_s"] is None for p in r["people"].values())))
    if CHOICE in study.conditions:
        lines += [
            ("B's request into A's turn was accepted", lambda r: r["join"] and r["join"]["accepted"]),
            ("... but A's turn ended before it read it", lambda r: r["join"] and r["join"]["accepted"] and not r["join"]["read_by_that_turn"]),
            ("... or was refused, and sent as an ordinary message", lambda r: r["join"] and not r["join"]["accepted"]),
        ]  # fmt: skip
    again = sum(bool(r.get("recounted")) for r in runs.values())
    note = [f"Edits by a question's turn are counted again from the raw records (`driver.json`). In {again} of {len(runs)} runs this "
            "number differs from the one in `results.jsonl`, which left out steps with several edits.", ""]  # fmt: skip
    return [*report._table(["runs in which", *by], [[name, *(share(rows, f) for rows in by.values())] for name, f in lines]), "", *(note if again else [])]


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
    compared = [[f"{a} / {b}", ratio_cell(x, studies.of(config)), f"{sum(v > 0 for v in x.values())} of {len(x)}"]
                for (a, b), x in logs.items()]  # fmt: skip
    lines += [*report._table([BOTH, "median ratio [95 % interval]", "pairs in which the first took longer"], compared), ""]
    gap, rest = (median(logs[PARALLEL, c].values()) for c in (SERIAL, LOAD))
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


def second_reading(
    done: dict[tuple, dict], read: dict[Answer, bool], conditions: tuple[str, ...]
) -> tuple[dict[tuple, dict], list[str]]:
    """The rows with the reader's verdicts in place of the code's, and what the reader changed."""
    again: dict[tuple, dict] = {}
    for key, row in done.items():
        asked_ = {q: {**a, "right": read.get((key, q), a["right"]), "right_by_code": a["right"]} for q, a in row["asked"].items()}
        again[key] = {**row, "asked": asked_}
    table = []
    for condition in conditions:
        mine = [(again[k]["asked"][q]["right_by_code"], v) for (k, q), v in read.items() if again[k]["condition"] == condition]
        by_code, by_reader = sum(c for c, _ in mine), sum(v for _, v in mine)
        table.append([condition, len(mine), by_code, by_reader, sum(c and not v for c, v in mine), sum(v and not c for c, v in mine)])
    head = ["condition", "answers", "right for the code", "right for the reader", "only for the code", "only for the reader"]
    return again, [
        "The reader got every answer, and neither its condition nor the code's grade. The reader's verdict decides.", "",
        *report._table(head, table), "",
    ]  # fmt: skip


def whole_blocks(study: Study, done: dict[tuple, dict]) -> dict[tuple, dict]:
    """The runs, by their keys, of the blocks that are done in every condition: what counts of a study that ends early."""
    return {k: r for k, r in done.items() if all((*k[:4], c, k[5]) in done for c in study.conditions)}


def until_the_end(rows: list[dict], ended: dict | None) -> list[dict]:
    """What counts of a study that was ``ended``: no attempt that began after that."""
    return [r for r in rows if not ended or r["started_at"] < ended["at"]]


def build(
    config: dict, pairs: list[Key], without: list[dict], rows: list[dict], begun: dict[str, int],
    read: dict[Answer, bool] | None = None, calls: list[dict] | None = None, blocks: list[dict] | None = None,
    earlier: list[Key] | None = None, ended: dict | None = None, as_text: Callable[[dict], int | None] = lambda row: None,
    others: Sequence[Other] = (), told: Callable[[dict], int | None] = lambda row: None, strict: bool = False,
) -> str:  # fmt: skip
    """``read``: the verdicts of the second reading (:mod:`pairbench.audit`), if there was one. For a hosted model:
    ``calls`` and ``blocks``, the files of that name; the pairs of the ``earlier`` studies; ``ended``: when and why, if
    it was ended before all runs were done; ``as_text``: how many calls the model wrote as text in the run of a row, None if
    nobody knows, asked for only when the report tells outcomes. ``others``: the other studies of the same plan.
    ``told``: how often the tool told the agent in that run to answer now. ``strict``: add the second look of
    :func:`wrong_as_longest` to the report of a study whose plan does not have it."""
    study = studies.of(config)
    COLUMNS, hosted = study.conditions, study.hosted
    option = f" --study {study.name}" if study != studies.MIXED else ""
    before = until_the_end(rows, ended)
    done = plan.usable(before)
    reading = [f"**The audit is missing,** so this report says nothing about right answers. `pairbench mixed audit{option}` writes the "
               f"answers out for the reader, and `pairbench mixed report{option} --audit FILE` takes the verdicts.", ""]  # fmt: skip
    todo = study.schedule(pairs, config["repetitions"], bool(config["serial_load"]))
    missing = [p[3] for p in todo if (study.name, *p) not in done]
    left, tested, end = sum(c != LOAD for c in missing), True, list[str]()
    if ended:
        kept = whole_blocks(study, done)
        whole, blocks_, of = len(kept) // len(COLUMNS), len(todo) // len(COLUMNS), len({k[1:4] for k in kept})
        end = [f"**Ended{' early' if missing else ''},** on {ended['at']}: {ended['why']}. {whole} of {blocks_} blocks are complete.", ""]
        if missing:
            tested = of >= study.least_pairs
            end[0] += (f" They are of {of} pairs, and each pair counts once, with the mean over its complete blocks. By the rule of the plan "
                       + ("the comparisons are tested on them; " if tested else f"they are only described, as a test takes at least {study.least_pairs} pairs; ")
                       + f"{len(done) - len(kept)} runs of other blocks are left out.")  # fmt: skip
            done, left = kept, 0
        if len(before) < len(rows):
            end[0] += f" {len(rows) - len(before)} attempts that began after the end do not count."
    if read is not None:
        done, reading = second_reading(done, read, COLUMNS)
    # A key is (study, task, feature, feature, condition, repetition).
    every: Runs = {((k[1], k[2], k[3]), k[4], k[5]): r for k, r in done.items()}
    runs = {k: r for k, r in every.items() if k[1] != LOAD}
    shown = COLUMNS if hosted else studies.conditions(bool(config["serial_load"]))
    errors = [r for r in rows if r["harness_error"]]
    # The folder of an attempt is made before it starts, its row is written when it has ended.
    cut, interrupted = {c: begun.get(c, 0) - sum(r["condition"] == c for r in rows) for c in shown} if hosted else {}, "interrupted"
    if left:
        interrupted += " or under way"
    discarded = f"{len(errors) + sum(cut.values())}{f', {sum(cut.values())} of them {interrupted}' if any(cut.values()) else ''}"
    options, delays = config["options"], config["delays_s"]
    lines = [f"# {study.title}", ""]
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
        *([f"- **serial-late**: the same without being asked to{'' if hosted else '; first repetition only'}."] if LATE in COLUMNS else []),
        *(["- **serial-plain**: as serial, and an answer can come before the end of the turn, too, but the agent is told nothing about when to "
           "give it."] if PLAIN in COLUMNS else []),
        *(["- **parallel**: everybody has a turn of their own."] if PARALLEL in COLUMNS else []),
        *(["- **queue**: as serial, but nobody sends into a running turn. A message waits outside the room, first in, first out, until every "
           "earlier one is over. Its times count from the moment it was put into the queue."] if QUEUE in COLUMNS else []),
        *(["- **choice**: as parallel, but B sends the request into A's open turn."] if CHOICE in COLUMNS else []),
        *(["- **serial-load**: a diagnosis, no way to work: serial, while from B's request on the harness makes the model calls of a second turn. "
           "In the first repetition only, and in no comparison but its own."] if config["serial_load"] else []),
        "",
        f"{len(pairs)} pairs, {config['repetitions']} repetition{'' if config['repetitions'] == 1 else 's'}; "
        f"{len(todo) - len(missing)} of {len(todo)} runs done. Attempts that do not count: {discarded}.",
        "What did not come counts as the longest: from its request to the time limit. All ratios are medians over pairs"
        + ("; a pair's value is the mean of the logarithm over its repetitions" if config["repetitions"] > 1 else "")
        + ". Below 1: the one named first took less.",
        *([f"A block is a pair in all {len(COLUMNS)} conditions, back to back. The order of the pairs was drawn with the seed {study.seed}."] if hosted else []),
        *([f"Pairs of one task are alike. So the signed-rank sum is tested by turning the signs of whole tasks (exact, two-sided; pairs without any difference are left out), and "
           f"the 95 % intervals draw tasks ({RESAMPLES:,} resamples, seed {study.seed})."] if study.by_task else []),
        *report._step_limit(options["step_limit"]),
        *[f"- without a code question and not run: {w['task']} {w['features']}, {w['reason']}" for w in without],
        "",
        *end,
    ]
    if len({r["harness"] for r in rows}) > 1:
        lines += ["Note: the harness code changed between runs (see `harness` in the results).", ""]

    waiting = [o.name for o in others if not o.over]
    why = f"{left} runs are missing" if left else f"{' and '.join(waiting)}, of the same plan, is not over"
    left = left or len(waiting)
    if not left:
        lines += ["## The blind second reading of the answers", "", *reading]
    lines += ["## The comparisons named in advance, all blocks", ""]
    (even, speed), (late, _) = even_blocks(runs), even_blocks(runs, (SERIAL, LATE))
    if hosted:
        (even, speed), late = even_blocks(runs, COLUMNS, COLUMNS), {}
    if left:
        lines += [f"**No comparison yet:** {why}. Until then this report gives no time and no outcome "
                  "by condition.", ""]  # fmt: skip
    elif not tested:
        lines += ["**Described, not tested.**", "", *primary(runs, config, tested=False), *without_probes(runs, config, tested=False)]
    elif len(pairs) < plan.MIN_PAIRS and not config["mock"]:
        lines += [f"**No comparison.** There are only {len(pairs)} pairs, and {plan.MIN_PAIRS} are needed.", ""]
    else:
        for other in others:
            lines += [f"The correction counts the {len(other.p)} comparisons of {other.name}, too: both belong to one plan. The second looks below count them as they are over all of its pairs." if other.p else
                      f"{other.name}, of the same plan, was ended too early for a test, so the correction goes without it.", ""]  # fmt: skip
        lines += primary(runs, config, others=others)
        lines += ["### What else would count against each idea", "", "The limits were set in advance. For right answers and "
                  "passing runs: the counts, and the mean difference of the shares over pairs in percentage points with its 95 % "
                  "interval; it counts only if all of the interval is below 0.", "", *against(runs, config, read is not None)]  # fmt: skip
        lines += without_probes(runs, config, others=others)
        near, of_all = (sum(k[1] == SERIAL for k in r) for r in (even, runs))
        beside, firsts = sum(k[1] == LATE for k in late), sum(k[1] == LATE for k in runs)
        if hosted:
            fine, some, all_ = hosted_report.without_refusals(runs)
            lines += [
                "## The same, without the blocks in which a call was refused (HTTP 429 or 529)", "",
                f"A second look, with no say in the verdict, because refusals can depend on the condition: {some} of {all_} blocks.",
                "", *primary(fine, config, others=others),
                "## The same, only blocks with an even speed of the model server", "",
                f"A second look, with no say in the verdict: the runs whose output speed before B's request is within "
                f"{SPEED_TOLERANCE:.0%} of the median of all {len(COLUMNS)} conditions, {speed:.1f} tokens/s, in each of them: {near} of "
                f"{of_all} blocks, from {len({k[0] for k in even})} pairs.", "", *primary(even, config, others=others),
            ]  # fmt: skip
        lines += [] if hosted else [
            "## The same, only blocks with an even speed of the model server", "",
            f"A second look, with no say in the verdict: the runs whose output speed before B's request is within "
            f"{SPEED_TOLERANCE:.0%} of the median of `serial`, `parallel` and `choice`, {speed:.1f} tokens/s. For comparisons 3 to 5 "
            f"in all three of these conditions: {near} of {of_all} blocks, from {len({k[0] for k in even})} pairs. For "
            f"comparisons 1 and 2 in `serial` and `serial-late`: {beside} of {firsts} blocks of the first repetition.", "",
            *primary(even, config, late),
        ]  # fmt: skip
    if runs and not left and (study.wrong_as_longest or strict):
        lines += wrong_as_longest(runs, config, read is not None, tested, others)
    if hosted and not left:
        the_earlier = {k: r for k, r in runs.items() if k[0] in set(earlier or ())}
        lines += [
            "## The condition of H4: do calls that overlap slow each other down?", "",
            *hosted_report.overlapping(blocks or [], {(*pair, n) for pair, _, n in runs}, study),
            *(["## An own turn for a quick question", "", "Described, not tested.", "", *sides(runs, config)] if study.worded else []),
        ]  # fmt: skip
        lines += [] if not earlier else [
            f"## The comparisons named in advance, only the {len({k[0] for k in the_earlier})} pairs of the earlier studies", "",
            "Described, not tested.", "", *primary(the_earlier, config, tested=False),
        ]  # fmt: skip
    if config["serial_load"]:
        lines += ["## Diagnosis: more work, or a shared server?", ""]
        if missing:
            loaded = [r for k, r in every.items() if k[1] == LOAD]
            lines += [f"**Not yet:** {len(missing)} runs are missing. Whether the load works:", ""]
            lines += [*report._table(["median over runs", "runs", *LOAD_HEAD], [[LOAD, len(loaded), *load_cells(loaded)]]), ""]
        else:
            lines += diagnosis(every, config)
    if not left and runs:
        lines += [
            "## Described, not tested", "", *described(runs, config), *long_waits(runs, config), *counted(runs, read is not None, study),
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
        if hosted:
            lines += ["Not so if that call was refused as one too many (HTTP 429 or 529): then the run counts, and the request as the time limit.", ""]
        lines += report._table(
            ["condition", "C or D off its time by, largest (s)", "counted although the clock drifted"],
            [[c, f"{max((abs(v) for r in by[c] for v in r['off_s'].values()), default=0.0):.2f}",
              sum(r.get("clock_drifted", False) for r in by[c])] for c in shown],
        )  # fmt: skip
        lines.append("")
    if about := report.service(config, rows):
        lines += ["### The hosted model", "", *about[:-1], *hosted_report.so_far(calls or [])]
        lines += hosted_report.cache_mark(config)
        if not left:
            lines += hosted_report.without_the_mark(runs, config, study)
            lines += [*hosted_report.by_condition(runs, study), *hosted_report.by_place(runs, todo), *hosted_report.calls_as_text(runs, as_text, study)]
            lines += hosted_report.told_to_answer(runs, told, study) if PLAIN in COLUMNS else []
    lines += ["### Attempts that do not count", ""]
    lines += report._table(["condition", "attempts", "harness errors", *([interrupted] if hosted else []), "reasons"],
                           [[c, begun.get(c, 0), len(lost[c]), *([cut[c]] if hosted else []), report._count(lost[c])] for c in shown])  # fmt: skip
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
