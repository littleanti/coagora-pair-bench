"""What the calls to the model server cost, from ``calls.jsonl``, and the summary of a trial."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path
from statistics import fmean, median

from pairbench import load, plan, store
from pairbench.report import _table


#: Dollars for a call without a stated cost, as long as no other call has one.
UNKNOWN_COST = 0.01


def dollars(value: float, decimals: int = 4) -> str:
    """With more decimals where these would leave fewer than three digits: a call can cost $0.00000039."""
    return f"{value:.{max(decimals, 2 - math.floor(math.log10(value))) if value > 0 else decimals}f}"


def calls(path: Path) -> list[dict]:
    """The calls in a ``calls.jsonl``. Each has a line from when it left and one from when it was over; without the
    second one the harness was gone before."""
    return list({c["call"]: c for c in store.read(path)[0]}.values())


def _unknown(call: dict) -> bool:
    """The server may charge for it but has not said how much."""
    return call["cost"] is None and call["sent"] and call["status"] in (None, 200)


@dataclass(frozen=True)
class Spent:
    known: float  # what the server stated
    unknown: int  # calls that it may charge for without having said how much
    highest: float | None  # the dearest call; the small one before a run says nothing about the others

    @property
    def at_most(self) -> float:
        """With the price of the dearest call for each unknown one."""
        return self.known + self.unknown * (UNKNOWN_COST if self.highest is None else self.highest)

    def __str__(self) -> str:
        more = f", at most about ${dollars(self.at_most)} with {self.unknown} calls whose cost is not known" if self.unknown else ""
        return f"${dollars(self.known)}{more}"


def add_up(some: list[dict]) -> Spent:
    known = [c["cost"] for c in some if c["cost"] is not None]
    dearest = max((c["cost"] for c in some if c["cost"] is not None and c["kind"] != "check"), default=None)
    return Spent(sum(known), sum(map(_unknown, some)), dearest)


def spent(root: Path) -> Spent:
    """Over all calls in a work folder, those of discarded attempts included."""
    return add_up([c for path in sorted(root.glob("*/calls.jsonl")) for c in calls(path)])


def _before_blocks(blocks: list[dict], made: list[dict], runs: int) -> tuple[list[str], float]:
    """What the calls of one size before the blocks took, and what those of ``runs`` blocks would cost."""
    lines = []
    for n in ("1", "2", "3"):
        mine = [c for b in blocks if b["whole"] for c in b["groups"][n]]
        if mine:
            lines.append(f"- {n} at once: {median(map(load.counts_as, mine)):.2f} s each (median of {len(mine)}, waiting included), "
                         f"{sum(c['refused'] for c in mine)} refusals, {sum(bool(c['failure']) for c in mine)} failed (count as {load.ANSWER_S:g} s)")  # fmt: skip
    cost = add_up([c for c in made if c.get("block")]).known / len(blocks) * runs
    return ["", f"Calls of one size before {len(blocks)} blocks:", *lines, f"- before {runs} blocks they would cost ${dollars(cost, 2)}"], cost


def _reasoning(profile: dict, made: list[dict]) -> list[str]:
    """Whether the server kept to a profile that turns reasoning off."""
    asked = (profile.get("request_fields") or {}).get("reasoning")
    if not isinstance(asked, dict) or (asked.get("enabled") is not False and asked.get("effort") != "none"):
        return []
    known = [c for c in made if c["reasoning"] is not None]
    if not (some := [c for c in known if c["reasoning"]]):
        return ["", f"The profile turns reasoning off, and none of the {len(known)} calls with token counts had reasoning tokens."]
    where = Counter(" ".join(map(str, c["key"][1:])) if c.get("key") else "outside the runs" for c in some)
    return ["", f"**The profile turns reasoning off, but {len(some)} of the {len(known)} calls with token counts had reasoning tokens, "
            f"{sum(c['reasoning'] for c in some):,} in all:** {'; '.join(f'{k}: {n} calls' for k, n in where.items())}."]  # fmt: skip


def summary(config: dict, rows: list[dict], made: list[dict], runs: int, blocks: list[dict]) -> str:
    """By condition. Tokens and times are of the runs that count and of the room's own calls; money is for all calls,
    also those of discarded attempts, which a longer study would have, too."""
    conditions = config["trial"]["conditions"]
    done = list(plan.usable(rows).values())
    lines: dict[str, list[str]] = {}

    def line(name: str, value: str) -> None:
        lines.setdefault(name, []).append(value)

    total: float | None = 0.0
    for condition in conditions:
        mine = [r for r in done if r["condition"] == condition]
        paid = [c for c in made if c.get("key") and c["key"][-2] == condition]
        tests = [t["passed"] for r in mine for t in r["tests"]]
        sums = {k: sum(r["tokens"].get(k, 0) for r in mine) for k in ("input", "cached", "written", "writing_s")}
        money = replace(add_up(paid), highest=add_up(made).highest)
        cost = money.known if any(c["cost"] is not None for c in paid) else None
        each = cost / len(mine) if cost is not None and mine else None
        line("runs that count", str(len(mine)))
        line("discarded attempts", str(sum(r["condition"] == condition for r in rows) - len(mine)))
        line("features passed", f"{sum(tests)} of {len(tests)}")
        for name, key in (("calls", "calls"), ("input tokens", "input"), ("of them cached", "cached"),
                          ("output tokens", "output"), ("of them reasoning", "reasoning")):  # fmt: skip
            line(f"{name}, per run", f"{fmean(r['tokens'].get(key, 0) for r in mine):,.0f}" if mine else "-")
        line("cache share of the input", f"{sums['cached'] / sums['input']:.1%}" if sums["input"] else "-")
        line("output tokens/s while writing", f"{sums['written'] / sums['writing_s']:.1f}" if sums["writing_s"] else "-")
        line("HTTP 429 or 529, all calls", str(sum(c["limited"] for c in paid)))
        line("waited after them, per run, s", f"{fmean(r['tokens'].get('waited_s', 0) for r in mine):,.0f}" if mine else "-")
        line("wall time per run, s", f"{fmean(r['wall_s'] for r in mine):,.0f}" if mine else "-")
        line("calls whose cost is not known", str(money.unknown))
        line("cost of all calls, $", "-" if cost is None else dollars(cost))
        line("... with the dearest call's for each unknown one, $", "-" if cost is None else dollars(money.at_most))
        line("cost for each run that counts, $", "-" if each is None else dollars(each))
        line(f"cost of {runs} runs, $", "-" if each is None else dollars(runs * each, 2))
        total = None if each is None or total is None else total + runs * each
    trial = config["trial"]
    text = [f"Trial {trial['name']}: {', '.join(trial['pairs'])}; model `{config['model']}`", ""]
    text += _table(["", *conditions], [[name, *values] for name, values in lines.items()])
    if blocks:
        said, cost = _before_blocks(blocks, made, runs)
        text += said
        total = None if total is None else total + cost
    text += _reasoning(config["options"]["model_profile"], made)
    if total is not None:
        text += ["", f"{runs} runs of each of these conditions would cost about ${dollars(total, 2)}{', with these calls' if blocks else ''}."]
    return "\n".join(text) + "\n"
