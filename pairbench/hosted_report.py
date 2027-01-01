"""What the report of a study with a hosted model says about the service (see :mod:`pairbench.mixed_report`), and what
its trial and solo runs say about whether it can be made."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import replace
from statistics import fmean, median
from typing import NamedTuple

from pairbench import collect, costs, load, mixed, plan
from pairbench.inroom.driver import REFUSED, TOO_MANY, TOOL_ERROR
from pairbench.relay import is_expected
from pairbench.report import _count, _table
from pairbench.stats import Key, interval
from pairbench.studies import Study

#: H4 speaks about more machines only if calls at once take less than this many times as long as one alone.
SLOWED = 1.10
#: The study is made only if at least this share of the solo runs passes, less than this share of the calls is refused,
#: B's delay is at least so long, and everything takes at most so many hours; if it would take more with two repetitions,
#: there is one. It has to cost less than the ``spending_limit`` of the server file.
PASSING, REFUSALS, SHORTEST_DELAY_S, MOST_HOURS = 0.5, 0.05, 10, 72

#: The service's list prices in dollars per million tokens: read from the cache, other input (it is all written to the
#: cache), output. And how many tokens of a call it reads back without the mark of :func:`pairbench.relay.with_cache_mark`.
LIST_PRICES = {"openai/gpt-6-luna": (0.01, 0.125, 0.50)}
READ_WITHOUT_MARK = 4000

Runs = dict[tuple[Key, str, int], dict]  # pair, condition, repetition -> row


def so_far(calls: list[dict]) -> list[str]:
    """What may be seen before the end: sums over all calls, whatever they were for, and nothing by condition."""
    tokens = {k: sum(c[k] or 0 for c in calls) for k in ("input", "cached", "output", "reasoning")}
    return [
        f"- cost of all {len(calls)} calls, those of discarded attempts and before the blocks included: {costs.add_up(calls)}",
        f"- their tokens: {tokens['input']:,} input, {tokens['cached']:,} of them cached, {tokens['output']:,} output, {tokens['reasoning']:,} of them reasoning",
        f"- calls refused as too many (HTTP 429 or 529): {sum(c['limited'] for c in calls)}", "",
    ]  # fmt: skip


def overlapping(blocks: list[dict], among: set[tuple], study: Study) -> list[str]:
    """The condition of H4, from the calls before the blocks: whole times, the waiting after a refusal included. After an
    answer of another provider the command stops and writes no block, so such a block is one without its calls. One whose
    calls all failed would give a ratio of 1, although it compares nothing."""
    whole = [g for block, g in {tuple(b["block"]): b["groups"] for b in blocks if b["whole"]}.items() if block in among]
    groups = [g for g in whole if not all(c["failure"] for calls in g.values() for c in calls)]
    said = f"{len(groups)} of {len(among)} blocks are compared."
    if out := len(among) - len(whole):
        said += f" Left out here: {out}, in which a call was never made or was not answered by the pinned provider."
    if out := len(whole) - len(groups):
        why = _count([c["failure"] for g in whole if g not in groups for calls in g.values() for c in calls])
        said += f" Left out here: {out}, in which all six calls failed ({why})."
    if not groups:
        return [f"{said} So the condition is **not established**.", ""]

    def longer(counts: tuple[str, ...]) -> list[float]:
        """For each block the logarithm of (at once / alone); of several calls the mean."""
        return [
            fmean(math.log(load.counts_as(c)) for n in counts for c in g[n]) - fmean(math.log(load.counts_as(c)) for c in g["1"])
            for g in groups
        ]

    table = []
    for n in ("1", "2", "3"):
        mine = [c for g in groups for c in g[n]]
        wrote, failed = [c["output"] for c in mine if not c["failure"]], [c["failure"] for c in mine if c["failure"]]
        table.append([f"{n} at once" if n != "1" else "alone", len(mine), f"{median(map(load.counts_as, mine)):.2f}",
                      f"{median(wrote):,.0f}" if wrote else "-", sum(c["refused"] for c in mine), len(failed), _count(failed)])  # fmt: skip
    ratios = []
    for name, counts in (("two at once / alone", ("2",)), ("three at once / alone", ("3",)), ("**at once / alone**", ("2", "3"))):
        logs = longer(counts)
        low, high = interval(logs, seed=study.seed)
        ratios.append([name, f"{math.exp(median(logs)):.2f} [{math.exp(low):.2f}, {math.exp(high):.2f}]"])
    if math.exp(high) < SLOWED:
        found = "**holds**: this service hardly slows calls that overlap, so H4 says something about more machines, too"
    elif math.exp(low) > SLOWED:
        found = "**does not hold**: this service slows calls that overlap, too, and H4 says nothing about more machines"
    else:
        found = "is **not established**, and H4 says nothing about more machines"
    return [
        *_table(["calls of the same size", "calls", "whole time, median (s)", "output tokens, median", "refused (HTTP 429 or 529)", "failed", "reasons"], table),
        "", f"Each call has {load.ANSWER_S:g} s in all. One that failed counts as {load.ANSWER_S:g} s, alone or at once.", "",
        *_table(["whole time", "median ratio over blocks [95 % interval]"], ratios), "",
        f"{said} The condition holds if the interval of the last line lies below "
        f"{SLOWED:.2f}, and does not if it lies above. It {found}.", "",
    ]  # fmt: skip


def without_refusals(runs: Runs) -> tuple[Runs, int, int]:
    """The runs of the blocks in which no call of a run was refused, and how many blocks those are, of how many."""
    refused = {(pair, n) for (pair, _, n), r in runs.items() if r["tokens"]["http_429"]}
    every = {(pair, n) for pair, _, n in runs}
    return {k: r for k, r in runs.items() if (k[0], k[2]) not in refused}, len(every - refused), len(every)


def met_no_turn(row: dict, role: str) -> bool:
    """The question came when nobody's request was being worked on."""
    asked = mixed.asked_at(row["people"][role])
    others = [p for r, p in row["people"].items() if r != role and p["sent_s"] is not None]
    return asked is not None and not any(p["sent_s"] <= asked < p["ended_s"] for p in others)


def by_condition(runs: Runs, study: Study) -> list[str]:
    """What the service did and what it cost."""
    table = []
    for condition in study.conditions:
        tokens = [r["tokens"] for (_, c, _), r in runs.items() if c == condition]
        if not tokens:
            continue
        given = sum(t["input"] for t in tokens)
        table.append([
            condition, len(tokens), sum(t["http_429"] for t in tokens), sum(t["http_429"] > 0 for t in tokens),
            f"{sum(t['waited_s'] for t in tokens):,.0f}", f"{max(t['waited_s'] for t in tokens):,.0f}",
            *(f"{median(t[k] for t in tokens):,.0f}" for k in ("calls", "input", "output", "reasoning")),
            f"{sum(t['written'] for t in tokens) / writing:.1f}" if (writing := sum(t["writing_s"] for t in tokens)) else "-",
            f"{sum(t['cached'] for t in tokens) / given:.1%}" if given else "-",
            costs.dollars(median(t["cost"] for t in tokens)), costs.dollars(fmean(t["cost"] for t in tokens)),
        ])  # fmt: skip
    head = ["condition", "runs", "calls refused (HTTP 429 or 529)", "runs with one", "waited after them in all, s", "longest in a run, s",
            "calls, median", "input tokens, median", "output tokens, median", "of them reasoning, median",
            "output tokens/s while writing", "cached share of the input", "$ per run, median", "$ per run, mean"]  # fmt: skip
    return [
        *_table(head, table), "",
        "Runs that count. The waiting is from a refusal until the same turn calls again. A call that the tool gave up has no "
        "tokens and no cost here.", "",
    ]  # fmt: skip


def cache_mark(config: dict) -> list[str]:
    """What a reader has to know about the dollars of a study in which the relay marks the requests."""
    if not config.get("server", {}).get("cache_mark"):
        return []
    return [
        "**The harness changed the requests, in every condition in the same way:** its relay marked in each one up to where the "
        "prompt stays the same from call to call (`cache_mark` in the server file), because this service keeps a prompt only up to the "
        "end of the newest message or such a mark, and the tool's newest message is another one in every call. The tool sets no mark. The text that "
        "the model gets is the same with and without it. **So the dollars here are not what the tool costs by itself with this service.** "
        "The times may differ from those without the mark, too; this was not measured.", "",
    ]  # fmt: skip


def without_the_mark(runs: Runs, config: dict, study: Study) -> list[str]:
    """What the runs would have cost without the relay's mark, from their tokens."""
    server = config.get("server", {})
    if not server.get("cache_mark") or server.get("model") not in LIST_PRICES:
        return []
    read, other, output = LIST_PRICES[server["model"]]
    table = []
    for condition in study.conditions:
        mine = [r["tokens"] for (_, c, _), r in runs.items() if c == condition]
        kept = [min(READ_WITHOUT_MARK * (t["calls"] - t.get("http_429", 0)), t["input"]) for t in mine]
        without = [(k * read + (t["input"] - k) * other + t["output"] * output) / 1e6 for t, k in zip(mine, kept, strict=True)]
        if mine:
            paid = sum(t["cost"] for t in mine)
            table.append([condition, len(mine), f"{paid:.2f}", f"{sum(without):.2f}", f"{sum(without) / paid:.1f}" if paid else "-"])
    return [
        "### What the runs would have cost without the mark", "",
        *_table(["condition", "runs", "cost, $", "without the mark, $", "times as much"], table), "",
        f"Calculated, not measured: the same tokens at the list prices, ${read:g} per million for the first {READ_WITHOUT_MARK:,} of each call, ${other:g} "
        f"for the rest of the input (the price for writing it to the cache), ${output:g} for the output. In calls without the mark the service read only "
        "about so many back. A prompt above 272,000 tokens costs more; this is left out.", "",
    ]  # fmt: skip


def calls_as_text(runs: Runs, count: Callable[[dict], int | None], study: Study) -> list[str]:
    """How often the model wrote a call of a tool as text. ``count``: for a row (:func:`pairbench.collect.calls_as_text`)."""
    if not study.marks_calls_as_text:
        return [
            "### Calls of tools that the model wrote as text", "",
            f"Not counted: they are recognised by a mark of DeepSeek's models (`{collect.AS_TEXT}`), and this study has another model.", "",
        ]  # fmt: skip
    table, missing = [], []
    for condition in study.conditions:
        mine = [(r, count(r)) for (_, c, _), r in runs.items() if c == condition]
        if not mine:
            continue
        found = [(n, r["tokens"]["calls"]) for r, n in mine if n is not None]
        if len(found) < len(mine):
            missing.append(f"{condition} {len(mine) - len(found)}")
        such, every, some = sum(n for n, _ in found), sum(calls for _, calls in found), sum(n > 0 for n, _ in found)
        ended = sum(len({p["turn"] for p in r["people"].values() if p["stop_reason"] == TOOL_ERROR}) for r, _ in mine)
        known = [such, f"{such / every:.1%}" if every else "-", f"{median(n for n, _ in found):g}", f"{some} of {len(found)}"] if found else ["-"] * 4
        table.append([condition, len(mine), *known, ended])
    head = ["condition", "runs", "calls written as text", "of all calls", "in a run, median", "runs with at least one", "turns that ended by `tool_error`"]
    return [
        "### Calls of tools that the model wrote as text", "", *_table(head, table), "",
        f"Runs that count. The model wrote these calls as plain text (`{collect.AS_TEXT} calls> ...`) instead of in the form that the service "
        "understands, and the tool asked again, in every condition in the same way. They are counted in the tool's own records "
        "(`failures.jsonl` in the raw data of a run). A turn can end by `tool_error` for another reason, too."
        + (f" **The raw data of some runs are missing** ({', '.join(missing)}): these runs count only in the last column." if missing else ""), "",
    ]  # fmt: skip


def told_to_answer(runs: Runs, count: Callable[[dict], int | None], study: Study) -> list[str]:
    """In how many runs the tool itself told the agent to answer now. ``count``: for a row (:func:`pairbench.collect.told_to_answer`)."""
    table = []
    for condition in study.conditions:
        found = [n for n in (count(r) for (_, c, _), r in runs.items() if c == condition) if n is not None]
        table.append([condition, len(found), sum(n > 0 for n in found), sum(found)])
    return [
        "### Runs in which the tool told the agent to answer now", "",
        *_table(["condition", "runs with raw data", "runs in which it did", "times"], table), "",
        "If the agent wants to `wait` and somebody has just written, the tool refuses in every condition, with the words \"Answer the user now with "
        "`complete`\". So in these runs the agent was told when to answer without the instruction, too.", "",
    ]  # fmt: skip


def by_place(runs: Runs, order: list[tuple]) -> list[str]:
    """How much of A's first call the service had in its cache, by the place of the run in its block. ``order``: the
    schedule."""
    seen: Counter[tuple] = Counter()
    places: dict[int, list[dict]] = {}
    for task, a, b, condition, n in order:
        block = (task, a, b), n
        seen[block] += 1
        row = runs.get(((task, a, b), condition, n))
        if row and row.get("first_call"):
            places.setdefault(seen[block], []).append(row["first_call"])
    table = [
        [place, len(calls), f"{median(c['cached'] for c in calls):,.0f}", f"{max(c['cached'] for c in calls):,}",
         f"{median(c['input'] for c in calls):,.0f}"]
        for place, calls in sorted(places.items())
    ]  # fmt: skip
    head = ["place in the block", "runs", "cached tokens of A's first call, median", "most", "its input tokens, median"]
    return [*_table(head, table), ""]


# ------------------------------------------------------------------------ can the study be made?


class Part(NamedTuple):
    """The files of one folder of results: a trial, or the solo runs."""

    rows: list[dict]
    calls: list[dict]
    blocks: list[dict]


class Before(NamedTuple):
    """What was made before the study."""

    config: dict  #: of the trial
    trial: Part
    solo: tuple[dict, Part] | None  #: the solo runs with their configuration
    everything: list[Part]  #: these included
    pairs: int  #: how many the study will have
    #: For each other study of the same plan: its trial, and how many times its size is still to be made. None: no trial yet.
    rest: Sequence[tuple[Part, float] | None] = ()
    #: Dollars for another study of the plan that has no trial yet: as many as it may cost (``Study.most_dollars``).
    reserved: float = 0
    of_study: list[Part] = []  #: what of ``everything`` was made for this study


def _ended_by_refusals(part: Part) -> int:
    """How many requests ended because calls were refused (HTTP 429 or 529), those of discarded attempts included: as the room
    said, or for a solo run, of which it does not always say so, if the last call of the attempt was refused."""
    last = {(tuple(c["key"]), c["attempt"]): c["limited"] for c in part.calls if c.get("key") and c["kind"] != "check"}
    ended = 0
    for r in part.rows:
        said = sum(p["stop_reason"] == REFUSED or any(f"HTTP {c}" in p["detail"] for c in TOO_MANY) for p in r.get("people", {}).values())
        ended += said or (r["condition"] == "alone" and last.get((tuple(r["key"]), r["attempt"]), False))
    return ended


def _strayed(part: Part, server: dict) -> int:
    """Whole answers of another provider, or of one that did not say its name."""
    answers = [c for c in part.calls if c["status"] == 200]
    return sum(not is_expected(c["provider"], server) if c["provider"] else c["over"] and not (c["failure"] or c["abandoned"]) for c in answers)


def _hours(part: Part) -> float:
    """Of all attempts and of the calls before the blocks, of which those of one group run at once."""
    calls = sum(max((c["seconds"] for c in group), default=0.0) for b in part.blocks for group in b["groups"].values())
    return (sum(r["wall_s"] for r in part.rows) + calls) / 3600


def complete(study: Study, config: dict, trial: Part) -> bool:
    """Whether the trial has all of its runs, in every condition of the study."""
    return len(plan.usable(trial.rows)) == len(config["trial"]["pairs"]) * len(study.conditions) * config["repetitions"]


def forecast(before: Before, repetitions: int) -> tuple[float, float]:
    """Hours and dollars for what was made so far and the study, each block of which takes what one of the trial took; and
    the same for what is left of the other studies of its plan."""
    config, spent = before.config, costs.add_up([c for part in before.everything for c in part.calls])
    of_this = replace(costs.add_up(before.trial.calls), highest=spent.highest)
    share = before.pairs * repetitions / (len(config["trial"]["pairs"]) * config["repetitions"])
    hours, dollars = sum(map(_hours, before.everything)) + share * _hours(before.trial), spent.at_most + share * of_this.at_most
    for trial, times in filter(None, before.rest):
        hours += times * _hours(trial)
        dollars += times * replace(costs.add_up(trial.calls), highest=spent.highest).at_most
    return hours, dollars + before.reserved


def whole_cost(before: Before, repetitions: int) -> float:
    """Dollars for the study alone, with its trials and solo runs."""
    nothing_else = before._replace(everything=before.of_study, rest=(), reserved=0)
    return forecast(nothing_else, repetitions)[1]


def too_much(study: Study, before: Before) -> list[str]:
    """Why the plan stops the study before its first run, by the forecast: in hours for everything, in dollars for itself."""
    hours, cost = forecast(before, study.repetitions)[0], whole_cost(before, study.repetitions)
    found = [f"{hours:.1f} hours for everything, and at most {study.most_hours} are planned"] if study.most_hours and hours > study.most_hours else []
    if study.most_dollars and cost > study.most_dollars:
        found.append(f"${costs.dollars(cost, 2)} for the whole of {study.name}, and at most ${study.most_dollars} are planned")
    return found


def repetitions_by_rule(study: Study, before: Before) -> int:
    """The forecast alone decides, unless the plan fixes the number and stops the study instead (:func:`too_much`)."""
    if study.most_hours:
        return study.repetitions
    return study.repetitions if forecast(before, study.repetitions)[0] <= MOST_HOURS else 1


def go(study: Study, before: Before, limit: float) -> str:
    """The list of the plan by which the authors decide: each criterion with its value, and nothing by condition.
    ``limit``: the ``spending_limit`` of the server file."""
    config, trial, solo, pairs = before.config, before.trial, before.solo, before.pairs
    of_solo, whole = solo[1] if solo else Part([], [], []), complete(study, config, trial)
    runs, to_do = mixed.solo_runs(solo[0], of_solo.rows) if solo else ([], 0 if study.same_questions else 1)
    times, ready = mixed.solo_times(runs), whole and not to_do
    table: list[tuple[str, str, str, bool | None]] = []

    def add(what: str, value: str, threshold: str, met: bool, known: bool) -> None:
        """What is not complete can fail already, but not be met."""
        table.append((what, value, threshold, met if known else None))

    passed = sum(r["passed"] for r in runs)
    if not study.same_questions:
        add("solo runs that pass", f"{passed} of {len(runs)}", f"at least {PASSING:.0%}", bool(runs) and passed >= PASSING * len(runs), not to_do)
    ended = _ended_by_refusals(trial) + _ended_by_refusals(of_solo)
    add("requests of the trial and the solo runs that ended because calls were refused (HTTP 429 or 529)", str(ended), "none", not ended, ready or ended > 0)
    made = trial.calls + of_solo.calls
    refused = sum(c["limited"] for c in made)
    add("calls of both that were refused (HTTP 429 or 529)", f"{refused} of {len(made)}{f', {refused / len(made):.1%}' if made else ''}",
        f"under {REFUSALS:.0%}", refused < REFUSALS * len(made), ready)  # fmt: skip
    strays, unpinned = _strayed(trial, config["server"]), sum(any("not pinned" in s for s in r.get("strays", ())) for r in trial.rows)
    add("the pin in the trial", f"{strays} of {sum(c['status'] == 200 for c in trial.calls)} answers from elsewhere, {unpinned} attempts with an unpinned request",
        "held in every call", not strays and not unpinned, whole or strays + unpinned > 0)  # fmt: skip
    delay = plan.b_delay(times) if times else 0
    if not study.same_questions:
        add("B's delay by the solo runs", f"{delay} s" if times else "none, as no run passed", f"at least {SHORTEST_DELAY_S} s", delay >= SHORTEST_DELAY_S, not to_do)
    repetitions = repetitions_by_rule(study, before)
    hours, cost = forecast(before, repetitions)
    known = ready and None not in before.rest
    most_hours = study.most_hours or MOST_HOURS
    add("forecast for everything, hours", f"{hours:.1f}" if known else "-", f"at most {most_hours}", hours <= most_hours, known)
    if study.most_dollars:
        whole_ = whole_cost(before, repetitions)
        add("forecast for the whole of this study, $", costs.dollars(whole_, 2) if ready else "-", f"at most {study.most_dollars}", whole_ <= study.most_dollars, ready)
    add("forecast for everything, $", costs.dollars(cost, 2) if known else "-", f"below {limit:g}", cost < limit, known)

    said = {True: "yes", False: "**no**", None: "not known yet"}
    lines = ["Can the study be made? The list of its plan, which looks at no time by condition:", ""]
    lines += [*_table(["criterion", "value", "threshold", "met"], [[*row[:3], said[row[3]]] for row in table]), ""]
    others = " and ".join(study.together)
    if before.reserved:
        lines += [f"{others} has no complete trial with its solo runs yet. What is left of it: its hours are not in the forecast, and of its dollars the ${before.reserved:g} that it may cost at most.", ""]
    if known:
        rule = f"{study.repetitions} if that takes at most {MOST_HOURS} hours, else one, so here it has {repetitions}"
        if study.most_hours:
            rule = f"{study.repetitions}; if a forecast is too high, the authors decide anew"
        both = " and ".join(f"with {n} {h:.1f} hours and ${costs.dollars(d, 2)}" for n in dict.fromkeys((study.repetitions, 1)) for h, d in [forecast(before, n)])
        lines += [f"The forecast: what was made so far, and {pairs * repetitions} blocks that take what a block of the trial took, with its discarded attempts "
                  f"and the calls before it{f', and what is left of {others} by its own trial' if before.rest else ''}. A call whose cost is not known counts as the dearest one. Repetitions: {both}. The plan has "
                  f"{rule}: pairbench mixed questions "
                  f"--study {study.name} --after-trial {config['trial']['name']} --repetitions {repetitions}", ""]  # fmt: skip
    if failed := [row[0] for row in table if row[3] is False]:
        lines.append(f"**{len(failed)} of {len(table)} do not hold, so the study is not made as it is:** {'; '.join(failed)}.")
    elif known:
        lines.append("All hold.")
    if None in before.rest:
        lines.append(f"The forecast is for the whole plan, so it needs a complete trial of {others}, too.")
    if not whole:
        lines.append(f"The trial is not complete: {len(plan.usable(trial.rows))} runs count, and it needs all {len(study.conditions)} conditions for each of its pairs.")
    if to_do:
        lines.append("Solo runs are missing: run 'pairbench pilot --once' for them.")
    return "\n".join(lines) + "\n"
