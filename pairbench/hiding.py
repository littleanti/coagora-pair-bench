"""Keep the answers out of a room.

CooperBench's images hold the project's whole git history, in which later commits contain features
and hidden tests. A room therefore gets a repository with one commit, the starting state. Whether an
image holds answers elsewhere (an installed later release, a package cache) is checked once, when it
is prepared; a task whose image does is left out in every condition and in the pilot.
"""

from __future__ import annotations

import json
from pathlib import Path

from pairbench import containers
from pairbench.inroom import scan
from pairbench.settings import IN_DIR, REPO, TOOL_DIR, Settings
from pairbench.upstream import Task

#: A place gives a text away if it holds at least this part of its lines.
SHARE = 0.5
#: Shorter lines (``else:``, ``return x``) stand in any code.
MIN_LINE = 12


def telling_lines(patch: str, known: set[str]) -> list[str]:
    """The lines that a patch adds and that are not in the starting state."""
    added = {
        line[1:].strip() for line in patch.splitlines() if line.startswith("+") and not line.startswith("+++")
    }
    return sorted(line for line in added - known if len(line) >= MIN_LINE)


def leaks(found: dict[str, dict]) -> list[dict]:
    return [{"text": name, **place} for name, place in sorted(found.items()) if place["share"] >= SHARE]


def look(client, image: str, volume: str, settings: Settings, task: Task, features: list[int],
         history: bool = False) -> dict[str, dict]:  # fmt: skip
    """Where a room of this task could find an answer: the best place for each solution and test.
    With ``history`` the repository stays as it is in the image (to check the check)."""
    box = containers.start(client, image, settings, "check", REPO, {volume: {"bind": TOOL_DIR, "mode": "ro"}})
    try:
        known = {line.strip() for line in containers.sh(box, f"cd {REPO} && git grep -hI ''").splitlines()}
        texts = {}
        for feature in features:
            for name, patch in (("solution", task.reference(feature)), ("tests", task.hidden_tests(feature))):
                if lines := telling_lines(patch, known):
                    texts[f"{name} {feature}"] = lines
        if not history:
            containers.sh(box, containers.one_commit_script(REPO))
        containers.sh(box, f"mkdir -p {IN_DIR}")
        containers.put(box, IN_DIR, {"scan.py": Path(scan.__file__).read_bytes()})
        process = containers.Process(client, box, [f"{TOOL_DIR}/venv/bin/python", "-I", f"{IN_DIR}/scan.py"])
        # The answers go in through stdin: a file would be found.
        process.write((json.dumps({"skip": [TOOL_DIR, IN_DIR], "texts": texts}) + "\n").encode())
        return json.loads(process.line(settings.eval_timeout_s))
    finally:
        box.remove(force=True, v=True)
