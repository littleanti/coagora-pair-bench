"""CooperBench at one pinned commit: fetched, checked, read - never copied into this repository.

Only the evaluator is used from its code. Importing the package normally would pull in every agent
framework and cloud SDK it supports, so :func:`load_evaluator` loads the few modules the evaluator
needs, unmodified, and gives it our Docker backend (same behaviour, plus labels and limits).
"""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
import types
from itertools import combinations
from pathlib import Path

from pairbench.settings import UsageError

URL = "https://github.com/cooperbench/CooperBench"
COMMIT = "5dc92519f5970f441063af6370fd46c52fc7cb6f"


def _git(folder: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True)
    if done.returncode != 0:
        raise UsageError(f"git {args[0]} failed in {folder}: {done.stderr.strip()[-300:]}")
    return done.stdout.strip()


def fetch(folder: Path) -> None:
    """Bring ``folder`` to the pinned commit. Safe to repeat."""
    folder.mkdir(parents=True, exist_ok=True)
    if not (folder / ".git").exists():
        _git(folder, "init", "-q")
    if subprocess.run(
        ["git", "-C", str(folder), "cat-file", "-e", f"{COMMIT}^{{commit}}"], capture_output=True
    ).returncode:
        _git(folder, "fetch", "-q", "--depth", "1", URL, COMMIT)
    # Line endings are part of a patch: take the files exactly as committed.
    _git(folder, "-c", "core.autocrlf=false", "checkout", "-q", "--force", "--detach", COMMIT)
    verify(folder)


def verify(folder: Path) -> None:
    if not (folder / ".git").exists():
        raise UsageError("CooperBench is not there yet: run 'pairbench prepare' first")
    if _git(folder, "rev-parse", "HEAD") != COMMIT or _git(folder, "status", "--porcelain"):
        raise UsageError(f"{folder} is not a clean checkout of {COMMIT[:12]}: run 'pairbench prepare'")


class Task:
    """One CooperBench task: a repository state and its features."""

    def __init__(self, dataset: Path, task_id: str) -> None:
        self.id = task_id  # e.g. "pallets_jinja_task/task1559"
        self.repo, _, number = task_id.partition("/")
        self.number = int(number.removeprefix("task"))
        self.folder = dataset / self.repo / f"task{self.number}"
        if not self.folder.is_dir():
            raise UsageError(f"no such CooperBench task: {task_id}")

    @property
    def image(self) -> str:
        load_evaluator()
        return sys.modules["cooperbench.utils"].get_image_name(self.repo, self.number)

    def features(self) -> list[int]:
        return sorted(int(p.name[7:]) for p in self.folder.glob("feature*") if p.is_dir())

    def text(self, feature: int) -> str:
        return (self.folder / f"feature{feature}" / "feature.md").read_text(encoding="utf-8").strip()

    def reference(self, feature: int) -> str:
        path = self.folder / f"feature{feature}" / "feature.patch"
        return path.read_bytes().decode("utf-8")

    def hidden_tests(self, feature: int) -> str:
        return (self.folder / f"feature{feature}" / "tests.patch").read_bytes().decode("utf-8", "replace")

    def solution(self) -> str:
        """CooperBench's own change with every feature of the task in one tree."""
        return (self.folder / "combined.patch").read_bytes().decode("utf-8")


def candidate_pairs(dataset: Path, subset: str, tasks: list[str]) -> list[tuple[str, int, int]]:
    """``(task, feature, feature)`` in the order in which they are tried: the pairs of a CooperBench
    subset in the order of its file, or every pair of the named tasks."""
    if tasks:
        return [(t, a, b) for t in tasks for a, b in combinations(Task(dataset, t).features(), 2)]
    path = dataset / "subsets" / f"{subset}.json"
    if not path.is_file():
        raise UsageError(f"no such CooperBench subset: {subset}")
    return [
        (f"{entry['repo']}/task{entry['task_id']}", min(pair), max(pair))
        for entry in json.loads(path.read_text(encoding="utf-8"))["tasks"]
        for pair in entry["pairs"]
    ]


def load_evaluator(folder: Path | None = None):
    """``cooperbench.eval.sandbox`` from the pinned checkout, using our backend."""
    if "cooperbench.eval.sandbox" in sys.modules:
        return sys.modules["cooperbench.eval.sandbox"]
    if folder is None:
        raise RuntimeError("load_evaluator() needs the checkout the first time")
    from pairbench import evaluate

    source = folder / "src" / "cooperbench"
    # Packages whose __init__ would import the agent frameworks: same path, no __init__.
    for name in ("cooperbench", "cooperbench.eval", "cooperbench.runner", "cooperbench.eval.backends"):
        package = types.ModuleType(name)
        package.__path__ = [str(source.joinpath(*name.split(".")[1:]))]
        sys.modules[name] = package
    setattr(sys.modules["cooperbench.eval.backends"], "get_backend", evaluate.current_backend)
    importlib.import_module("cooperbench.utils")
    return importlib.import_module("cooperbench.eval.sandbox")
