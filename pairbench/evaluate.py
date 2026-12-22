"""Scoring with CooperBench's own evaluator, inside labelled and limited containers.

The evaluator decides what passes. This module adds what it does not have: resource limits and
labels, the time spent combining two patches, and a control that tells "this patch fails its tests"
from "the tests could not run at all today".
"""

from __future__ import annotations

import time

from pairbench import containers, upstream
from pairbench.settings import PARALLEL, SEPARATE, SERIAL, Settings

#: Marks of the evaluator's two combining steps at the pinned commit (tests check they are there).
COMBINE_MARKS = ("SETUP_COMPLETE", "MERGE_STATUS=")

_backend = None


def current_backend(name: str = "docker"):
    return _backend


class Backend:
    """CooperBench's Docker sandbox on our containers; notes how long each command took."""

    def __init__(self, client, images: dict[str, str], settings: Settings) -> None:
        self.client, self.images, self.settings = client, images, settings
        self.commands: list[tuple[str, float]] = []
        self.timed_out = False

    def create_sandbox(self, image: str, timeout: int = 600, workdir: str = "/workspace"):
        from cooperbench.eval.backends.docker import DockerSandbox

        backend = self

        class Timed(DockerSandbox):
            def exec(self, *args: str):
                start = time.monotonic()
                result = super().exec(*args)
                backend.commands.append((" ".join(args), time.monotonic() - start))
                backend.timed_out |= result.returncode == -1
                return result

        container = containers.start(self.client, self.images[image], self.settings, "evaluation", workdir)
        sandbox = Timed(container, workdir, timeout)
        sandbox.exec("mkdir", "-p", "/patches")
        return sandbox

    def combine_seconds(self) -> float:
        return round(sum(s for c, s in self.commands if any(m in c for m in COMBINE_MARKS)), 3)


class EvaluationError(Exception):
    """The evaluation says nothing about the patches."""


def _ran(output: str) -> bool:
    parsed = upstream.load_evaluator()._parse_results(output)
    return parsed["passed"] + parsed["failed"] > 0


def score(client, images, settings: Settings, dataset, task, features: list[int], condition: str,
          patches: list[str]) -> dict:  # fmt: skip
    """Test the outcome of one run.

    ``patches`` holds one patch per room. Two rooms are combined and tested by ``test_merged``, one
    room with two people by ``test_solo``, a pilot run (one feature) by ``run_patch_test``."""
    global _backend
    evaluator = upstream.load_evaluator()
    _backend = backend = Backend(client, images, settings)
    common = {"timeout": settings.eval_timeout_s, "backend": "docker", "dataset_dir": dataset}
    started = time.monotonic()
    combine = None
    if len(features) == 1:
        one = evaluator.run_patch_test(task.repo, task.number, features[0], patches[0] or "\n", **common)
        # An empty patch is reported as an error there; for us it is a request nobody worked on.
        result = {"error": None if not patches[0] else one["error"]}
        tests = [{"passed": one["passed"], "output": one["output"]}]
    elif condition == SEPARATE:
        result = evaluator.test_merged(task.repo, task.number, *features, *patches, **common)
        tests = _two(result)
        combine = {
            "status": result["merge"]["status"],
            "strategy": result["merge"]["strategy"],
            "applied": [result["apply_status"][a] for a in ("agent1", "agent2")],
            "seconds": backend.combine_seconds(),
        }
    elif condition in (SERIAL, PARALLEL):
        result = evaluator.test_solo(task.repo, task.number, *features, patches[0], **common)
        tests = _two(result)
    else:
        raise ValueError(condition)
    if result["error"]:
        raise EvaluationError(f"evaluation: {result['error'][:300]}")
    timed_out = backend.timed_out

    combined = combine is None or combine["status"] in ("clean", "identical")
    for feature, test in zip(features, tests, strict=True):
        test["feature"] = feature
        test["ran"] = _ran(test["output"])
        if not test["passed"] and not test["ran"] and combined and any(patches):
            # No test result at all: broken by the patch, or by the machine? The reference
            # solution, tested now in the same way, tells.
            control = evaluator.run_patch_test(task.repo, task.number, feature, None, **common)
            if not control["passed"]:
                raise EvaluationError(f"the reference solution of feature {feature} fails here too")
            test["control_passed"] = True
    return {
        "tests": tests,
        "both_passed": all(t["passed"] for t in tests),
        "combine": combine,
        "timed_out": timed_out,
        "seconds": round(time.monotonic() - started, 3),
    }


def _two(result: dict) -> list[dict]:
    return [
        {"passed": result[k]["passed"], "output": result[k]["test_output"]}
        for k in ("feature1", "feature2")
    ]
