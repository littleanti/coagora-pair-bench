"""Compute the paired-task numbers of the paper from the published files. Standard library only; takes a few seconds.

    python study/analyse.py            # every number, for three ways of counting
    python study/analyse.py --blocks   # also one line per block: speeds, results, kept or not

The three ways of counting (README.md in this folder says why):
  harness    the harness's own rule: every attempt it threw away was made again, and the later one counts
  originals  the eight first attempts thrown away only because the clock drifted slowly count instead of their repeats
  kept       originals, but only blocks during which the model server had about the same speed (the paper's Table I)
"""

import collections
import datetime
import json
import math
import re
import statistics
import sys
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONDITIONS = ("separate", "serial", "parallel")
REPETITIONS = range(1, 6)
TOLERANCE = 0.25  # a run's early output speed may differ this much from the median of all counted runs
EARLY_S = 38  # calls that end this long after A's first call began: before B's request, which comes at 40 s
median = statistics.median


def read_lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def folder(key):
    return "_".join(str(part).replace("/", "-") for part in key)


def seconds(stamp):
    time = datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    return (time if time.tzinfo else time.replace(tzinfo=datetime.timezone.utc)).timestamp()


def call_of(e):
    """A model call, from its line in turns.jsonl. The tool writes the line after it has run the tools that the call asked
    for, so the call itself ended `tool_ms` before the line's time (README.md, Corrections)."""
    tools_s = (e.get("tool_ms") or 0) / 1000
    end = seconds(e["timestamp"]) - tools_s
    return {
        "start": end - e["llm_ms"] / 1000,
        "end": end,
        "tools_s": tools_s,
        "first_token_s": e["ttft_ms"] / 1000,
        "writing_s": (e["llm_ms"] - e["ttft_ms"]) / 1000,
        "input": (e["input_tokens"] or 0) + (e["cache_read_input_tokens"] or 0),
        "uncached": e["input_tokens"] or 0,
        "output": e["output_tokens"] or 0,
    }


def read_archive():
    """Three tables by (run folder, attempt): the model calls, from every room's turns.jsonl; how many calls had no answer
    (no first token), which have no speed and are left out; and how long B waited for the first token of an answer, from
    concurrency.jsonl."""
    calls = collections.defaultdict(list)
    unanswered = collections.Counter()
    b_waits = {}
    with tarfile.open(HERE / "raw.tar.xz") as archive:
        for member in archive:
            if not member.name.endswith(("/turns.jsonl", "/concurrency.jsonl")):
                continue
            _, run, attempt, room = member.name.split("/")[:4]
            entries = [json.loads(line) for line in archive.extractfile(member).read().decode("utf-8").splitlines()]
            if member.name.endswith("/concurrency.jsonl"):
                people = first_token_waits(entries)
                if room == "room-2":
                    b_waits[run, int(attempt.split("-")[1])] = people[0]
                elif len(people) > 1:
                    b_waits[run, int(attempt.split("-")[1])] = people[1]
                continue
            for e in entries:
                if e.get("llm_ms") and e.get("ttft_ms") is not None:
                    calls[run, int(attempt.split("-")[1])].append(call_of(e))
                else:
                    unanswered[run, int(attempt.split("-")[1])] += 1
    return calls, unanswered, b_waits


def first_token_waits(entries):
    """Per person of a room, in the order of their first requests: seconds until the first token generated for it."""
    asked, answered, people = {}, {}, {}
    for e in entries:
        if e["event"] == "turn" and e["phase"] == "enqueue":
            asked.setdefault(e["request"], e)
        if e["event"] == "turn" and e["phase"] == "first_token":
            answered.setdefault(e["request"], e)
    for request, e in sorted(asked.items(), key=lambda item: item[1]["mono_ms"]):
        people.setdefault(e["conn"], (answered[request]["mono_ms"] - e["mono_ms"]) / 1000 if request in answered else None)
    return list(people.values())


def overlapping(calls):
    """The share of all call time during which another call of the same run was open."""
    shared = 0.0
    for call in calls:
        reached = call["start"]
        for other in sorted((c for c in calls if c is not call), key=lambda c: c["start"]):
            begin, end = max(other["start"], reached), min(other["end"], call["end"])
            if end > begin:
                shared += end - begin
                reached = end
    return shared / sum(c["end"] - c["start"] for c in calls)


def long_enough(call):
    """Too few tokens or too short a time give no speed."""
    return call["output"] >= 20 and call["writing_s"] > 0.2


def early_speed(calls):
    """Output tokens per second before B's request, so that no condition can change it. None if nothing was measured."""
    begin = min(c["start"] for c in calls)
    early = [c for c in calls if c["end"] <= begin + EARLY_S and long_enough(c)]
    return sum(c["output"] for c in early) / sum(c["writing_s"] for c in early) if early else None


def drifted_slowly(row):
    """Thrown away only because the time of day drifted by over 0.1 s, at under 0.1 ms per second and a normal clock speed."""
    only_clock = re.match(r"^this machine's clock moved by [\d.]+ s in all$", row.get("harness_error") or "")
    return bool(only_clock) and abs(row["clock_ratio"] - 1) <= 0.005 and row["clock_jump_s"] / row["wall_s"] <= 0.0001


def blocks_of(runs):
    """(task, feature, feature, repetition) -> condition -> run."""
    blocks = collections.defaultdict(dict)
    for (_, task, first, second, condition, repetition), run in runs.items():
        blocks[task, first, second, repetition][condition] = run
    assert all(len(b) == len(CONDITIONS) for b in blocks.values())
    return dict(blocks)


def per_repetition(blocks, condition, what):
    """One number per repetition: runs passing, or the median time. A request that never finished counts as longest."""
    out = []
    for repetition in REPETITIONS:
        values = [b[condition][what] for k, b in blocks.items() if k[3] == repetition]
        out.append(sum(values) if what == "passed" else median(math.inf if v is None else v for v in values))
    return out


def shown(value):
    return "unfinished" if value == math.inf else f"{value:.2f}"


def report(name, blocks, rows, rescored, calls, b_waits):
    sizes = [sum(k[3] == r for k in blocks) for r in REPETITIONS]
    print(f"\n== {name}: {len(blocks)} blocks, per repetition {sizes}, from {len({k[:3] for k in blocks})} pairs")
    numbers = {}
    for what in ("passed", "both_finished_s", "a_finished_s"):
        for c in CONDITIONS:
            each = per_repetition(blocks, c, what)
            if what == "passed":
                numbers[what, c] = [n / size for n, size in zip(each, sizes, strict=True)]
                print(f"  {what:16}{c:9}{sum(each)} of {len(blocks)}; per repetition {each}")
            else:
                numbers[what, c] = each
                unfinished = sum(b[c][what] is None for b in blocks.values())
                print(f"  {what:16}{c:9}median {shown(median(each))}; per repetition {[shown(v) for v in each]}; unfinished {unfinished}")
    print("  Two conditions differ only if all five repetitions of one lie on the same side of all five of the other:")
    for what in ("passed", "both_finished_s", "a_finished_s"):
        for x, y in (("serial", "separate"), ("serial", "parallel"), ("separate", "parallel")):
            a, b = numbers[what, x], numbers[what, y]
            verdict = f"{x} is lower" if max(a) < min(b) else f"{y} is lower" if max(b) < min(a) else "not distinguishable"
            print(f"    {what:16}{x} / {y}: {verdict}")
    for other in ("serial", "separate"):
        ratios = []
        for b in blocks.values():
            if b[other]["both_finished_s"] is not None:
                ratios.append((b["parallel"]["both_finished_s"] or math.inf) / b[other]["both_finished_s"])
        print(f"  both finished, parallel / {other}: median {median(ratios):.2f}; parallel later in {sum(r > 1 for r in ratios)} of {len(ratios)}")

    facts = collections.defaultdict(list)
    merged_clean = 0
    for (task, first, second, repetition), b in blocks.items():
        for c in CONDITIONS:
            key = ("run", task, first, second, c, repetition)
            run = calls[folder(key), b[c]["attempt"]]
            facts["model calls", c].append(len(run))
            facts["input tokens per run, thousands", c].append(sum(x["input"] for x in run) / 1000)
            facts["input tokens per call", c].append(median(x["input"] for x in run))
            facts["uncached input tokens per call", c].append(median(x["uncached"] for x in run))
            facts["call time that overlaps, %", c].append(100 * overlapping(run))
            facts["B's request to its first token, s", c].append(b_waits[folder(key), b[c]["attempt"]])
            facts["first token of a call, s", c].append(median(x["first_token_s"] for x in run))
            speeds = [x["output"] / x["writing_s"] for x in run if long_enough(x)]
            if speeds:
                facts["output tokens per second of a call", c].append(median(speeds))
        key = ("run", task, first, second, "separate", repetition)
        attempt = b["separate"]["attempt"]
        scored = rescored.get((key, attempt)) or rows[key, attempt]
        merged_clean += bool(scored["merge"]["passed_as_merged"])
    waits = {c: facts["B's request to its first token, s", c] for c in CONDITIONS}
    sooner = sum(p < s for p, s in zip(waits["parallel"], waits["serial"], strict=True))
    print(f"  B's first token came sooner under parallel than under serial in {sooner} of {len(blocks)}")
    print(f"  separate runs that passed as merged by git, without resolving: {merged_clean}")
    for fact in dict.fromkeys(f for f, _ in facts):
        print(f"  {fact:36}" + "".join(f"{c} {median(facts[fact, c]):.1f}   " for c in CONDITIONS))


def main():
    rows = {(tuple(r["key"]), r["attempt"]): r for r in read_lines(HERE / "results.jsonl")}
    rescored = {(tuple(e["key"]), e["attempt"]): e for e in json.loads((HERE / "rescored.json").read_text(encoding="utf-8"))}
    calls, unanswered, b_waits = read_archive()

    first_drifted = {}
    for (key, attempt), row in sorted(rows.items(), key=lambda item: item[0][1]):
        if drifted_slowly(row):
            first_drifted.setdefault(key, attempt)
    assert set(first_drifted.items()) == set(rescored), "rescored.json does not hold exactly the attempts the rule selects"

    fields = ("attempt", "passed", "a_finished_s", "both_finished_s")
    harness = {key: {f: r[f] for f in fields} for (key, _), r in rows.items() if not r.get("harness_error")}
    originals = harness | {key: {f: e[f] for f in fields} for (key, _), e in rescored.items()}
    speeds = {key: early_speed(calls[folder(key), run["attempt"]]) for key, run in originals.items()}
    middle = median(s for s in speeds.values() if s)
    near = {key: bool(s) and abs(s / middle - 1) <= TOLERANCE for key, s in speeds.items()}

    print(f"{len(rows)} attempts, {len(harness)} runs counted; {len(rows) - len(harness)} attempts thrown away by the harness or voided")
    print("first attempts that count instead of their repeats:", dict(collections.Counter(key[4] for key in first_drifted)))
    print("model calls without an answer, left out of speeds and counts of calls:", unanswered.total())
    for (run, attempt), number in unanswered.items():
        print(f"  {number} in {run}, attempt {attempt}")
    print(f"early speed: median {middle:.1f} tokens/s; runs without one {sum(s is None for s in speeds.values())}")
    print("runs outside +/-25 %:", dict(collections.Counter(key[4] for key, ok in near.items() if not ok)), end="; ")
    print("faster", sum(bool(s) and s / middle > 1 + TOLERANCE for s in speeds.values()), end=", ")
    print("slower", sum(bool(s) and s / middle < 1 - TOLERANCE for s in speeds.values()))

    all_blocks = blocks_of(originals)
    kept = {k: b for k, b in all_blocks.items() if all(near["run", k[0], k[1], k[2], c, k[3]] for c in CONDITIONS)}
    report("harness", blocks_of(harness), rows, rescored, calls, b_waits)
    report("originals", all_blocks, rows, rescored, calls, b_waits)
    report("kept (Table I)", kept, rows, rescored, calls, b_waits)

    if "--blocks" in sys.argv:
        print("\ntask, features, repetition, kept; per condition: early speed, passed, both finished")
        for k in sorted(all_blocks):
            cells = []
            for c in CONDITIONS:
                speed, run = speeds["run", k[0], k[1], k[2], c, k[3]], all_blocks[k][c]
                time = math.inf if run["both_finished_s"] is None else run["both_finished_s"]
                cells.append(f"{c} {speed or 0:.0f} {'pass' if run['passed'] else 'fail'} {shown(time)}")
            print(*k, "kept" if k in kept else "-", *cells, sep=" | ")


if __name__ == "__main__":
    main()
