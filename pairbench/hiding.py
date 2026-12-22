"""Which features can be used: no answer within the agent's reach, and testable without a network.

CooperBench's images hold the project's whole git history, in which later commits contain features
and hidden tests. A room therefore gets a repository with one commit, the starting state, and no
network. The rest is checked once, when an image is prepared, without the model and in the same way
for every project. A feature is left out if

* ``answer readable``: its solution or its hidden tests are in anything that a room can read, the
  tool's own files included - as they are, as one function in a file of any name, or in another copy
  of the project that makes tests pass which only the solution should;
* ``fails without a network`` or ``unstable``: its reference solution does not pass every time;
* ``passes without a solution``: its hidden tests do not fail every time on the starting state.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from pairbench import containers, evaluate
from pairbench.inroom import scan
from pairbench.settings import IN_DIR, REPO, TOOL_DIR, Settings
from pairbench.upstream import Task

#: Reasons, in the order in which they are looked at; a feature gets the first that applies.
REASONS = READABLE, OFFLINE, UNSTABLE, NO_SOLUTION_NEEDED = (
    "answer readable", "fails without a network", "unstable", "passes without a solution",
)  # fmt: skip

#: A place gives a text away if it holds at least this part of its lines.
SHARE = 0.5
#: Shorter lines (``else:``, ``return x``) stand in any code.
MIN_LINE = 12
#: How a block is searched for: with its names and texts (``same``), and by its shape alone
#: (``alike``). It must have this size (tokens; ten are about one line of code, and what is repeated in
#: it counts once), and a place gives it away if it holds this part of it. Short pieces of code and
#: tables with equal rows often have the same shape.
MIN_BLOCK = {"same": 20, "alike": 40}
BLOCK_SHARE = {"same": 0.6, "alike": 0.8}
#: So often the hidden tests must fail on the starting state and pass with the reference solution.
RUNS = 3

_DEFINITION = re.compile(
    r"\s*(?:@\w|(?:(?:export|default|pub(?:\([^)]*\))?|async|static|inline|unsafe|abstract|public|private) )*"
    r"(?:def|class|func|function|fn|impl|type|struct|enum|trait|interface) )"
)


def telling_lines(patch: str) -> list[str]:
    """The lines that a patch adds, without short ones."""
    added = {
        line[1:].strip() for line in patch.splitlines() if line.startswith("+") and not line.startswith("+++")
    }
    return sorted(line for line in added if len(line) >= MIN_LINE)


def blocks(patch: str) -> list[str]:
    """The functions, or other blocks of real size, that a patch adds.

    Each run of added lines is cut where a definition begins. What is too small joins the piece before
    it in the same hunk; if that is still too small, it is no block."""
    least = min(MIN_BLOCK.values())
    found: list[str] = []
    for hunk in re.split(r"^(?:@@ |diff --git )", patch, flags=re.M):
        parts: list[list[str]] = [[]]
        after_mark = False  # a decorator belongs to the definition below it
        for line in hunk.split("\n")[1:]:
            if line.startswith("+") and not line.startswith("+++"):
                begins = _DEFINITION.match(line[1:])
                if begins and not after_mark:
                    parts.append([])
                parts[-1].append(line[1:])
                after_mark = line[1:].lstrip().startswith("@")
            elif line.startswith(" ") and line.strip() and parts[-1]:
                parts.append([])
        whole: list[str] = []
        for part in filter(None, parts):
            code = "\n".join(part)
            if whole and min(_size(code), _size(whole[-1])) < least:
                whole[-1] += f"\n{code}"
            else:
                whole.append(code)
        found += [code for code in whole if _size(code) >= least]
    return found


def _size(code: str) -> int:
    return len(scan.tokens(code)["alike"])


def leaks(found: dict) -> list[dict]:
    """The places that give a solution or test away: ``[{"text", "share", "place", "detail"}, ...]``.

    A block that the starting state already has (its own share) says nothing."""
    leaks = [
        {"text": name, **place, "detail": f"{place['share']:.0%} of the lines of {name} are in {place['place']}"}
        for name, place in sorted(found["answers"].items())
        if place["share"] >= SHARE
    ]
    for block in found["blocks"]:
        for form, limit in BLOCK_SHARE.items():
            best = block[form]
            if block["size"][form] >= MIN_BLOCK[form] and best["own"] < limit <= best["share"]:
                what = f"block {block['block'] + 1} of {block['text']}" + ("" if form == "same" else ", without names,")
                detail = f"{best['share']:.0%} of {what} is in {best['place']}"
                leaks.append({"text": block["text"], "share": best["share"], "place": best["place"], "detail": detail})
    return leaks


def look(client, image: str, volume: str, settings: Settings, task: Task, features: list[int],
         history: bool = False) -> dict:  # fmt: skip
    """What a room of this task holds: ``answers`` and ``blocks`` (see scan.py), and ``copies`` of the
    project, ``{place: change from the starting state}``. With ``history`` the repository stays as it is
    in the image (to check the check)."""
    box = containers.start(client, image, settings, "check", REPO, {volume: {"bind": TOOL_DIR, "mode": "ro"}})
    try:
        patches = {
            f"{name} {feature}": patch
            for feature in features
            for name, patch in (("solution", task.reference(feature)), ("tests", task.hidden_tests(feature)))
        }
        changed = {f for n in features for f in re.findall(r"^\+\+\+ b/(.+?)\s*$", task.reference(n), re.M)}
        if not history:
            containers.sh(box, containers.one_commit_script(REPO))
        job = {
            "repo": REPO, "skip": [IN_DIR], "changed": sorted(changed),
            "texts": {name: telling_lines(patch) for name, patch in patches.items()},
            "blocks": {name: blocks(patch) for name, patch in patches.items()},
            "tracked": containers.sh(box, f"cd {REPO} && git -c core.quotePath=off ls-files").splitlines(),
        }  # fmt: skip
        containers.sh(box, f"mkdir -p {IN_DIR}")
        containers.put(box, IN_DIR, {"scan.py": Path(scan.__file__).read_bytes()})
        process = containers.Process(client, box, [f"{TOOL_DIR}/venv/bin/python", "-I", f"{IN_DIR}/scan.py"])
        # The answers go in through stdin: a file would be found.
        process.write((json.dumps(job) + "\n").encode())
        found = json.loads(process.line(2 * settings.eval_timeout_s))
        found["copies"] = {theirs: _as_change(box, ours, theirs) for ours, theirs in found["copies"]}
        return found
    finally:
        box.remove(force=True, v=True)


def _as_change(box, ours: str, theirs: str) -> str:
    """The other copy as a patch: what changes if its files take the place of the repository's."""
    command = (
        f"cd {REPO} && git reset -q --hard && git clean -fdq && cp -RL '{theirs}/.' './{ours}/' && "
        "git add -A -- . ':(exclude,glob)**/__pycache__/**' && git diff --cached --binary --no-color HEAD"
    )
    return containers.sh(box, command)


def outcomes(output: str) -> dict[str, bool]:
    """Which tests passed, by name, in what pytest, go test, cargo test or jest printed."""
    found: dict[str, bool] = {}
    for pattern in (
        r"^(?P<name>\S+::.+?) (?P<result>PASSED|FAILED|ERROR)\b",  # pytest -v
        r"^\[gw\d+\] \[ *\d+%\] (?P<result>PASSED|FAILED|ERROR) (?P<name>.+?)\s*$",  # with xdist
        r"^\s*--- (?P<result>PASS|FAIL): (?P<name>\S+)",  # go test -v
        r"^test (?P<name>.+?) \.\.\. (?P<result>ok|FAILED)\b",  # cargo test
        r"^\s*(?P<result>[✓√✕×]) (?P<name>.+?)(?: \([\d.]+ m?s\))?\s*$",  # jest
    ):
        for match in re.finditer(pattern, output, re.M):
            good = match["result"] in ("PASSED", "PASS", "ok", "✓", "√")
            found[match["name"]] = found.get(match["name"], True) and good
    return found


def judge(client, images: dict[str, str], settings: Settings, dataset: Path, task: Task, feature: int,
          copies: dict[str, str]) -> tuple[dict | None, list[str]]:  # fmt: skip
    """Run the hidden tests: ``(why the feature is left out or None, installs that did not work)``."""

    def trial(patch: str | None) -> dict:
        done = evaluate.trial(client, images, settings, dataset, task, feature, patch)
        return {**done, "tests": outcomes(done["output"])}

    solved = [trial(None) for _ in range(RUNS)]
    installs = sorted({line for run in solved for line in run["installs"]})
    passes = sum(run["passed"] for run in solved)
    if passes < RUNS:
        failing = sorted({name for run in solved for name, good in run["tests"].items() if not good})
        detail = f"its reference solution passes {passes} of {RUNS} times"
        return _left_out(UNSTABLE if passes else OFFLINE, detail, tests=failing), installs
    bare = [trial(evaluate.NOTHING) for _ in range(RUNS)]
    passes = sum(run["passed"] for run in bare)
    if passes:
        detail = f"its hidden tests pass on the starting state {passes} of {RUNS} times"
        return _left_out(NO_SOLUTION_NEEDED, detail), installs
    # The tests that need the solution. Another release also breaks tests that have nothing to do with
    # the feature, so the verdict on the whole run would hide an answer.
    decisive = {name for name in solved[0]["tests"] if all(run["tests"].get(name) for run in solved)}
    decisive -= {name for run in bare for name, good in run["tests"].items() if good}
    for patch, place in {patch: place for place, patch in copies.items() if patch}.items():
        run = trial(patch)
        reached = {name for name in decisive if run["tests"].get(name)}
        if reached or run["passed"]:
            share = round(len(reached) / len(decisive), 3) if decisive else 1.0
            detail = f"with the copy of the project in {place}, {len(reached)} of the {len(decisive)} tests that need the solution pass"
            return _left_out(READABLE, detail, place=place, share=share), installs
    return None, installs


def _left_out(reason: str, detail: str, **more) -> dict:
    return {"reason": reason, "detail": detail, **more}


def check(client, images: dict[str, str], volume: str, settings: Settings, dataset: Path, task: Task,
          features: list[int], say=lambda text: None) -> dict:  # fmt: skip
    """``left_out``: ``[{"feature", "reason", "detail", ...}, ...]``; ``installs``: what an installer
    could not do although the tests passed, by feature; and what the search found."""
    found = look(client, images[task.image], volume, settings, task, features)
    left_out: dict[int, dict] = {}
    for leak in leaks(found):
        feature = int(leak["text"].split()[1])
        entry = _left_out(READABLE, leak["detail"], place=leak["place"], share=leak["share"])
        if entry["share"] > left_out.get(feature, {"share": 0})["share"]:
            left_out[feature] = entry
    installs: dict[str, list[str]] = {}
    for feature in features:
        if feature not in left_out:
            why, installs[str(feature)] = judge(client, images, settings, dataset, task, feature, found["copies"])
            if why:
                left_out[feature] = why
        say(f"  feature {feature}: {left_out[feature]['reason'] if feature in left_out else 'usable'}")
    return {
        "answers": found["answers"],
        "blocks": found["blocks"],
        "copies": sorted(found["copies"]),
        "installs": installs,
        "left_out": [{"feature": f, **left_out[f]} for f in sorted(left_out)],
    }
