"""Compute three more groups of the paper's numbers from the published files. Standard library only; takes a few seconds.

    python study/more.py

The ways of counting (`harness`, `originals`, `kept`) are those of analyse.py.

1. Steps of `serial` runs. A step is one model call and the tools it asks for: from one line of turns.jsonl, which is
   written when the tools are done, to the next. A message that arrives during a step waits for its end. The first step of
   a run is left out, because no line marks its beginning.

2. The gate on shared files in `parallel` runs: requests for the lock, how long they waited, and the whole-file writes it
   refused. The tool refuses a write_file for one of two reasons. `stale` (the log calls it `changed`): the turn knew an
   older version, because the file is not as this turn last read or wrote it. `blind`: this turn has never read or written
   the file as a whole, and since the conversation began another turn wrote it or ran a shell command. For each refusal,
   history.jsonl says what changed the file in the meantime.

3. An ESTIMATE of how long `parallel` would have taken if model calls that overlap had not slowed each other. Each run is
   replayed with the calls it really made. A turn starts its first call when it really did; then its calls and tools
   follow each other without a gap, and the run ends with its last turn. Tools take their measured time, waits for the
   lock included. A model call takes the time that a call of its size takes alone: a straight line for the time to the
   first token over the uncached input tokens, plus the output tokens at one speed. Both are fitted to the `serial` calls of
   the kept blocks, which never overlap another call of the same run. Replaying the `serial` runs in the same way shows
   the error of the method. It assumes that the agent would have done the same steps at any speed, and that a call's time
   depends on its size only; other users of the server and the length of the cached input are left out. A run that did not
   finish cannot be replayed, because its missing calls are unknown. Three kept blocks fall away for this: two `parallel`
   runs hit the time limit and one `separate` run ended with an error. Every call of the other runs belongs to a known turn.
"""

import bisect
import collections
import contextlib
import io
import json
import posixpath
import re
import statistics
import tarfile

import analyse
from analyse import CONDITIONS, call_of, folder, long_enough, median, seconds

LONG_STEP_S = 30
WAITED_MS = 50  # shorter waits are the lock's own work
REASONS = {"changed": "stale", "blind": "blind"}
STAMP_S = 0.0002  # a history line may carry a time this much after that of its line in turns.jsonl


def count_runs():
    """The blocks of each way of counting, and all attempts. analyse.main() hands them to report(): taken there, so that
    the counting rules stay in one place."""
    ways, attempts = {}, {}

    def take(name, blocks, rows, *_):
        ways[name.split()[0]] = blocks
        attempts.update(rows)

    original, analyse.report = analyse.report, take
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            analyse.main()
    finally:
        analyse.report = original
    return ways, attempts


def run_of(block, blocks, condition):
    """(run folder, attempt) of one run of a block."""
    task, first, second, repetition = block
    return folder(("run", task, first, second, condition, repetition)), blocks[block][condition]["attempt"]


def read_sessions(wanted):
    """(run folder, attempt) -> file name -> its lines, for runs with one room."""
    sessions = collections.defaultdict(dict)
    with tarfile.open(analyse.HERE / "raw.tar.xz") as archive:
        for member in archive:
            name = posixpath.basename(member.name)
            if name not in ("turns.jsonl", "concurrency.jsonl", "history.jsonl"):
                continue
            _, run, attempt = member.name.split("/")[:3]
            key = run, int(attempt.split("-")[1])
            if key in wanted:
                assert name not in sessions[key], f"two sessions in {key}"
                # not splitlines(): the conversation holds other characters that it takes for the end of a line
                lines = archive.extractfile(member).read().decode("utf-8").split("\n")
                sessions[key][name] = [json.loads(line) for line in lines if line.strip()]
    return sessions


# 1. steps


def report_steps(name, runs):
    steps = []
    for session in runs:
        ends = [seconds(e["timestamp"]) for e in session["turns.jsonl"]]
        steps += [following - end for end, following in zip(ends, ends[1:], strict=False)]
    at = statistics.quantiles(steps, n=100, method="inclusive")
    long = [s for s in steps if s > LONG_STEP_S]
    print(f"  {name}, {len(runs)} runs: {len(steps)} steps, median {median(steps):.1f} s, p75 {at[74]:.1f}, p90 {at[89]:.1f}", end="")
    print(f", p95 {at[94]:.1f}, max {max(steps):.1f}; over {LONG_STEP_S} s: {100 * len(long) / len(steps):.1f} % of the steps", end="")
    print(f", {100 * sum(long) / sum(steps):.1f} % of the time")


# 2. the gate


def report_lock(name, runs):
    requests, waits, waiting_runs, refused = 0, [], 0, []
    for session in runs:
        locks = [e for e in session["concurrency.jsonl"] if e["event"] == "lock"]
        waited = [e["wait_ms"] / 1000 for e in locks if e["wait_ms"] > WAITED_MS]
        requests += len(locks)
        waits += waited
        waiting_runs += bool(waited)
        refused.append([REASONS[e["reason"]] for e in session["concurrency.jsonl"] if e["event"] == "stale_write"])
    reasons = collections.Counter(reason for run in refused for reason in run)
    print(f"  {name}, {len(runs)} runs: {requests} requests; {len(waits)} waited over {WAITED_MS} ms, in {waiting_runs} runs", end="")
    print(f", median {median(waits):.2f} s, max {max(waits):.1f} s", end="; ")
    print(f"{sum(map(len, refused))} writes refused, in {sum(map(bool, refused))} runs: ", end="")
    print(f"{reasons['stale']} stale (knew an older version), {reasons['blind']} blind (had never read the file)")


def operations(history):
    """Every tool operation in the order of the answers: when, by which turn, what, on which file, and how it went."""
    asked, found = {}, []
    for h in history:
        turn = h.get("origin_turn")
        if h["role"] == "assistant":
            asked[turn] = h.get("ops") or []
        elif h.get("kind") == "observation" and asked.get(turn):
            ops, text = asked.pop(turn), h["content"].removeprefix("Observation: ")
            # several operations of one call: "[1/2] edit_file — OK", then the answer
            answers = re.split(r"^\[\d+/\d+\] \w+ — (?:OK|FAILED)\n", text, flags=re.M)[1:] if len(ops) > 1 else [text]
            for op, answer in zip(ops, answers, strict=True):
                tool, given = op["action"], op["action_input"]
                lines = given.get("content", "").split("\n") if tool == "write_file" else given.get("lines") or []
                wrote = re.match(r"Edit complete|File saved|\w+ \S+: (replaced|deleted|inserted)", answer)
                refused = answer.startswith("write_file rejected")
                found.append(
                    {
                        "time": seconds(h["ts"]),
                        "turn": turn,
                        "tool": tool,
                        "path": posixpath.normpath(given["path"]) if given.get("path") else None,
                        "command": given.get("command") or "",
                        "lines": lines.split("\n") if isinstance(lines, str) else lines,
                        "changed": bool(wrote) or answer.startswith("restored"),
                        # what the gate takes for "this turn knows the file"; the refusal, too, shows the whole file
                        "knows": bool(wrote) or refused or bool(re.match(r"\[read\] .*: all \d+ lines", answer)),
                        "refused": refused,
                        "answer": answer,
                    }
                )
    return found


def explain_refusals(session, people):
    """Per refused write a list of texts: what the turn knew of the file, who changed it since, what the turn did next."""
    started = {h["origin_turn"]: seconds(h["ts"]) for h in session["history.jsonl"] if h.get("kind") == "query"}
    done = operations(session["history.jsonl"])
    refusals = [i for i, op in enumerate(done) if op["refused"]]
    events = [e for e in session["concurrency.jsonl"] if e["event"] == "stale_write"]
    for i, event in zip(refusals, events, strict=True):
        write, before, after = done[i], done[:i], done[i + 1 :]
        turn, path, name = write["turn"], write["path"], posixpath.basename(write["path"])
        assert turn == event["owner"]

        def told(ops, now=write["time"]):
            return ", ".join(f"{people[op['turn']]}'s {op['tool']} {now - op['time']:.1f} s before" for op in ops) or "none"

        known = [op for op in before if op["turn"] == turn and op["path"] == path and op["knows"]]
        since = before[before.index(known[-1]) + 1 :] if known else [op for op in before if op["time"] >= started[turn]]
        changes = [op for op in since if op["path"] == path and op["changed"]]
        shells = [op for op in since if op["tool"] == "shell"]
        # the refusal shows the file as it was then, a line as "12#KN:text"
        shown = set(re.findall(r"^\d+#[A-Z]{2}:(.*)$", write["answer"], flags=re.M))
        put_in = {line for op in changes for line in op["lines"] if line.strip()}
        steps = []
        for op in after:
            if op["turn"] == turn and (op["path"] == path or name in op["command"]):
                what = f"shell `{op['command'][:80]}`" if op["command"] else op["tool"]
                steps.append(f"{what} {op['time'] - write['time']:.0f} s later{', changed it' if op['changed'] else ''}")
                if op["changed"]:
                    break
        yield [
            f"{people[turn]}'s write_file of {path}, {REASONS[event['reason']]}",
            f"{people[turn]} last read or wrote the whole file: {told(known[-1:]) if known else 'never in this turn'}",
            f"changed since by a file tool: {told(changes)}",
            f"shell commands since: {len(shells)}; that name the file: {told([op for op in shells if name in op['command']])}",
            f"different lines in these changes: {len(put_in)}; in the file shown with the refusal: {len(put_in & shown)};"
            f" of those missing in the refused text: {len((put_in & shown) - set(write['lines']))}",
            f"{people[turn]}'s next steps on the file: {', '.join(steps) or 'none'}",
        ]


# 3. the replay


def calls_of(session, by_turn):
    """The model calls of a run, with their turn and the seconds from the first request to their start. The turn is that of
    the last history line written before the call's own line; the calls of one turn must then follow each other."""
    asked = [e for e in session["concurrency.jsonl"] if e["event"] == "turn" and e["phase"] == "enqueue"]
    zero = min(seconds(e["timestamp"]) for e in asked)
    history = [h for h in session["history.jsonl"] if h.get("kind") != "query"] if by_turn else []
    history = sorted(((seconds(h["ts"]), h["origin_turn"]) for h in history), key=lambda line: line[0])
    written = [time for time, _ in history]
    calls = []
    for e in session["turns.jsonl"]:
        call = call_of(e)
        call["after_s"] = call["start"] - zero
        call["turn"] = history[bisect.bisect(written, seconds(e["timestamp"]) + STAMP_S) - 1][1] if by_turn else None
        calls.append(call)
    for turn in {c["turn"] for c in calls}:
        mine = [c for c in calls if c["turn"] == turn]
        for a, b in zip(mine, mine[1:], strict=False):
            assert b["start"] > a["end"] + a["tools_s"] - 0.1, "calls of one turn overlap"
    return calls


def fit_alone(calls):
    """The time a call takes alone, as a function of the call."""
    line = statistics.linear_regression([c["uncached"] for c in calls], [c["first_token_s"] for c in calls])
    measured = [c for c in calls if long_enough(c)]
    speed = sum(c["output"] for c in measured) / sum(c["writing_s"] for c in measured)
    print(f"  a call alone, fitted to {len(calls)} calls: {line.intercept:.2f} s + uncached input tokens / {1 / line.slope:.0f} per s", end="")
    print(f" + output tokens / {speed:.1f} per s")
    return lambda c: line.intercept + line.slope * c["uncached"] + c["output"] / speed


def replay(calls, alone):
    """When the last turn ends if every call takes the time it takes alone."""
    ends = {}
    for c in calls:
        ends[c["turn"]] = ends.get(c["turn"], c["after_s"]) + alone(c) + c["tools_s"]
    return max(ends.values())


def report_replay(name, blocks, calls, alone):
    measured = {c: [b[c]["both_finished_s"] for b in blocks.values()] for c in ("serial", "parallel")}
    replayed = {c: [replay(calls[run_of(k, blocks, c)], alone) for k in blocks] for c in ("serial", "parallel")}
    print(f"  {name}, {len(blocks)} blocks: median seconds until both requests are finished")
    print(f"    measured            serial {median(measured['serial']):.0f}, parallel {median(measured['parallel']):.0f}")
    print(f"    replayed, ESTIMATE  serial {median(replayed['serial']):.0f}, parallel {median(replayed['parallel']):.0f}")
    for what, top, base in (
        ("measured parallel / measured serial", measured["parallel"], measured["serial"]),
        ("ESTIMATE replayed parallel / measured serial", replayed["parallel"], measured["serial"]),
        ("ESTIMATE replayed parallel / replayed serial", replayed["parallel"], replayed["serial"]),
        ("error of the method: replayed / measured serial", replayed["serial"], measured["serial"]),
    ):
        ratios = [t / b for t, b in zip(top, base, strict=True)]
        print(f"    {what:49}median ratio {median(ratios):.2f}, below 1 in {sum(r < 1 for r in ratios)} of {len(ratios)}")


def main():
    ways, attempts = count_runs()
    runs = {(w, c): [run_of(k, ways[w], c) for k in ways[w]] for w in ways for c in ("serial", "parallel")}
    sessions = read_sessions({run for some in runs.values() for run in some})

    print("1. Steps of serial runs; a step is one model call and the tools it asks for")
    for way in ("originals", "kept"):
        report_steps(way, [sessions[run] for run in runs[way, "serial"]])

    print("\n2. The gate on shared files in parallel runs")
    for way in ("originals", "harness", "kept"):
        report_lock(way, [sessions[run] for run in runs[way, "parallel"]])
    print("  Every refused write; A and B are the two people's turns:")
    seen = {}
    for way, blocks in ways.items():
        for k, b in blocks.items():
            seen.setdefault(run_of(k, blocks, "parallel"), (k, b["parallel"], []))[2].append(way)
    for run, (k, result, counted_by) in seen.items():
        row = attempts[("run", *k[:3], "parallel", k[3]), result["attempt"]]
        people = {p["turn"]: person for person, p in row["people"].items()}
        for facts in explain_refusals(sessions[run], people):
            where = f"{k[0]} {k[1]}+{k[2]}, repetition {k[3]}, attempt {result['attempt']}, counted by {', '.join(counted_by)}"
            print("  -", where, *facts, f"tests: {'passed' if result['passed'] else 'failed'}", sep=" | ")

    print("\n3. ESTIMATE: parallel, if overlapping model calls had not slowed each other")
    blocks = ways["originals"]
    calls = {run_of(k, blocks, c): calls_of(sessions[run_of(k, blocks, c)], c == "parallel") for k in blocks for c in ("serial", "parallel")}
    alone = fit_alone([c for run in runs["kept", "serial"] for c in calls[run]])
    for need, conditions in (("all three runs", CONDITIONS), ("serial and parallel", ("serial", "parallel"))):
        for way in ("kept", "originals"):
            finished = {k: b for k, b in ways[way].items() if all(b[c]["both_finished_s"] is not None for c in conditions)}
            report_replay(f"{way}, {need} finished", finished, calls, alone)


if __name__ == "__main__":
    main()
