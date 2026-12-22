"""End to end on one small Python task, with Docker and the scripted model.

    PAIRBENCH_DOCKER_TESTS=1 PAIRBENCH_WHEEL=<agent-cli wheel> pytest tests/test_docker.py

``PAIRBENCH_WORK`` keeps the prepared folder between test runs (default: a temporary one).
The reference solutions of features 1 and 4 of the task fit together, those of 1 and 2 collide.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from pairbench import cli, containers, evaluate, plan, runner, store

pytestmark = pytest.mark.docker
TASK = "pallets_jinja_task/task1559"


@pytest.fixture(scope="module")
def work(tmp_path_factory):
    folder = Path(os.environ.get("PAIRBENCH_WORK") or tmp_path_factory.mktemp("work"))
    shutil.rmtree(folder / "mock", ignore_errors=True)
    assert cli.main(["prepare", "--work", str(folder), "--wheel", os.environ["PAIRBENCH_WHEEL"], "--task", TASK]) == 0
    return folder


def run_pairs(work: Path, mock: str, pairs: list[tuple[int, int]], *more: str) -> dict[tuple, dict]:
    """The chosen pairs once in every condition; ``{(a, b, condition): row}``."""
    base = ["--work", str(work), "--mock", mock, "--b-delay", "2", *more]
    assert cli.main(["pilot", *base, "--limit", "1"]) == 0
    folder = work / "mock" / mock
    config = runner.read_config(folder / "pilot")
    body = {
        "pairs": [{"task": TASK, "features": list(p)} for p in pairs],
        "pilot": {k: v for k, v in config.items() if k != "features"},
    }
    store.write_new(folder / "pairs.json", plan.freeze(body))
    assert cli.main(["run", *base, "--repetitions", "1", "--allow-few-pairs"]) == 0
    rows = store.read(folder / "run" / "results.jsonl")[0]
    assert [r["harness_error"] for r in rows] == [""] * len(rows)
    return {(*r["features"], r["condition"]): r for r in rows}


def stops(rows: dict) -> set[str]:
    return {p["stop_reason"] for r in rows.values() for p in r["people"].values()}


def test_the_marks_of_the_combining_steps_are_in_the_pinned_evaluator(work):
    source = (work / "cooperbench/src/cooperbench/eval/sandbox.py").read_text(encoding="utf-8")
    assert all(mark in source for mark in evaluate.COMBINE_MARKS)


def test_reference_solutions(work, monkeypatch):
    seen: list[str] = []
    remove = containers.RoomContainer.remove

    def inspect_and_remove(self):
        self.container.reload()
        execs = [self.client.api.exec_inspect(e) for e in self.container.attrs["ExecIDs"] or []]
        seen.append(str(self.container.attrs) + str(execs))
        remove(self)

    monkeypatch.setattr(containers.RoomContainer, "remove", inspect_and_remove)
    rows = run_pairs(work, "reference", [(1, 4), (1, 2)])
    assert stops(rows) == {"finished"}
    for condition in ("separate", "serial", "parallel"):
        row = rows[1, 4, condition]
        assert row["passed"], row
        assert row["tokens"]["input"] > 0 and row["tokens"]["unreported"] == 0
        assert row["people"]["B"]["sent_s"] == pytest.approx(2, abs=0.5)
    assert rows[1, 4, "separate"]["combine"]["status"] == "clean"
    assert rows[1, 4, "separate"]["combine"]["seconds"] > 0
    assert rows[1, 4, "parallel"]["concurrency"]["locks"] > 0
    collision = rows[1, 2, "separate"]
    assert not collision["passed"] and collision["combine"]["status"] == "conflicts"

    secret = [runner.MOCK_ACCESS["api_key"], runner.MOCK_ACCESS["model"], "pairbench-mock.invalid"]
    files = [p for p in work.rglob("*") if p.is_file() and "cooperbench" not in p.relative_to(work).parts[0]]
    assert len(files) > 50
    for value in secret:
        assert not [p for p in files if value.encode() in p.read_bytes()], value
    assert len(seen) == 9 and not any(v in text for text in seen for v in secret[:2])


def test_a_model_that_does_nothing_fails_everywhere(work):
    rows = run_pairs(work, "nothing", [(1, 4)])
    assert len(rows) == 3 and not any(r["passed"] for r in rows.values())
    assert stops(rows) == {"finished"}


def test_time_limit(work):
    rows = run_pairs(work, "hang", [(1, 4)], "--time-limit", "8")
    assert stops(rows) == {"time_limit"} and not any(r["passed"] for r in rows.values())
    assert all(r["tokens"]["unreported"] == r["tokens"]["calls"] > 0 for r in rows.values())


def test_crashed_room(work):
    rows = run_pairs(work, "crash", [(1, 4)], "--time-limit", "60")
    assert stops(rows) == {"tool_error"} and not any(r["passed"] for r in rows.values())


def test_nothing_is_left_running(work):
    assert containers.leftovers(containers.connect(), cli.work_id(work)) == []
