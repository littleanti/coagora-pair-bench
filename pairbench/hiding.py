"""Which features can be used: no answer within the agent's reach, and testable without a network.

CooperBench's images hold the project's whole git history, in which later commits contain features
and hidden tests. A room therefore gets a repository with one commit, the starting state, and no
network. The rest is checked once, when an image is prepared, in the same way for every project:

* No file, archive or git object of the image may hold a solution or a hidden test; else the task is
  left out. The tool's own files are searched too; else the feature is left out.
* Other copies of the project (an installed release, a library that the tool brings along) must not
  pass a feature's hidden tests; else the feature is left out.
* The reference solution must pass the hidden tests every time; else the feature is left out.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from pairbench import containers, evaluate
from pairbench.inroom import scan
from pairbench.settings import IN_DIR, REPO, TOOL_DIR, Settings
from pairbench.upstream import Task

#: A place gives a text away if it holds at least this part of its lines.
SHARE = 0.5
#: Shorter lines (``else:``, ``return x``) stand in any code.
MIN_LINE = 12
#: So often the reference solution must pass.
REFERENCE_RUNS = 3


def telling_lines(patch: str, known: set[str]) -> list[str]:
    """The lines that a patch adds and that are not in the starting state."""
    added = {
        line[1:].strip() for line in patch.splitlines() if line.startswith("+") and not line.startswith("+++")
    }
    return sorted(line for line in added - known if len(line) >= MIN_LINE)


def leaks(answers: dict[str, dict]) -> list[dict]:
    return [{"text": name, **place} for name, place in sorted(answers.items()) if place["share"] >= SHARE]


def look(client, image: str, volume: str, settings: Settings, task: Task, features: list[int],
         history: bool = False) -> dict:  # fmt: skip
    """What a room of this task holds: ``answers`` (the best place for each solution and test) and
    ``copies`` of the project, ``{place: change from the starting state}``. With ``history`` the
    repository stays as it is in the image (to check the check)."""
    box = containers.start(client, image, settings, "check", REPO, {volume: {"bind": TOOL_DIR, "mode": "ro"}})
    try:
        known = {line.strip() for line in containers.sh(box, f"cd {REPO} && git grep -hI ''").splitlines()}
        texts = {}
        for feature in features:
            for name, patch in (("solution", task.reference(feature)), ("tests", task.hidden_tests(feature))):
                if lines := telling_lines(patch, known):
                    texts[f"{name} {feature}"] = lines
        changed = {f for n in features for f in re.findall(r"^\+\+\+ b/(.+?)\s*$", task.reference(n), re.M)}
        if not history:
            containers.sh(box, containers.one_commit_script(REPO))
        job = {
            "repo": REPO, "skip": [IN_DIR], "texts": texts, "changed": sorted(changed),
            "tracked": containers.sh(box, f"cd {REPO} && git -c core.quotePath=off ls-files").splitlines(),
        }  # fmt: skip
        containers.sh(box, f"mkdir -p {IN_DIR}")
        containers.put(box, IN_DIR, {"scan.py": Path(scan.__file__).read_bytes()})
        process = containers.Process(client, box, [f"{TOOL_DIR}/venv/bin/python", "-I", f"{IN_DIR}/scan.py"])
        # The answers go in through stdin: a file would be found.
        process.write((json.dumps(job) + "\n").encode())
        found = json.loads(process.line(settings.eval_timeout_s))
        copies = {theirs: _as_change(box, ours, theirs) for ours, theirs in found["copies"]}
        return {"answers": found["answers"], "copies": copies}
    finally:
        box.remove(force=True, v=True)


def _as_change(box, ours: str, theirs: str) -> str:
    """The other copy as a patch: what changes if its files take the place of the repository's."""
    command = (
        f"cd {REPO} && git reset -q --hard && git clean -fdq && cp -RL '{theirs}/.' './{ours}/' && "
        "git add -A -- . ':(exclude,glob)**/__pycache__/**' && git diff --cached --binary --no-color HEAD"
    )
    return containers.sh(box, command)


def check(client, images: dict[str, str], volume: str, settings: Settings, dataset: Path, task: Task,
          features: list[int]) -> dict:  # fmt: skip
    """``{"answers", "copies", "left_out"}``; ``left_out`` is ``[{"feature": number or None, "reason"}]``,
    None for the whole task."""
    found = look(client, images[task.image], volume, settings, task, features)
    left_out: dict[int | None, str] = {}
    for leak in leaks(found["answers"]):
        feature = int(leak["text"].split()[1]) if leak["place"].startswith(f"{TOOL_DIR}/") else None
        left_out.setdefault(feature, f"{leak['share']:.0%} of the lines of {leak['text']} are in {leak['place']}")

    def passes(feature: int, patch: str | None) -> bool:
        return evaluate.passes(client, images, settings, dataset, task, feature, patch)

    for feature in [] if None in left_out else [f for f in features if f not in left_out]:
        for run in range(1, REFERENCE_RUNS + 1):
            if not passes(feature, None):
                left_out[feature] = f"its reference solution fails without a network (run {run} of {REFERENCE_RUNS})"
                break
        else:
            for place, patch in found["copies"].items():
                if patch and passes(feature, patch):
                    left_out[feature] = f"the copy of the project in {place} passes its hidden tests"
                    break
    return {
        "answers": found["answers"],
        "copies": sorted(found["copies"]),
        "left_out": [{"feature": f, "reason": r} for f, r in left_out.items()],
    }
