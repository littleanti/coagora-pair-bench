"""Why an installation step failed while a run was scored: the project no longer builds, or a package
that it needs is not in the image.

Scoring has no network, so a step that fails does not stop the tests (``evaluate.py``). In a project
with compiled code the tests then run with the files that the image's build made, and a change that
does not even compile could pass. The name of the step does not say why it failed, and some scripts
hide what the installer prints. So a step that works with the reference solutions is repeated with the
same change in a fresh container: once as it was, and once without the packages that the project needs.
"""

from __future__ import annotations

import re
import shlex

from pairbench import containers, evaluate
from pairbench.settings import REPO, Settings
from pairbench.upstream import Task

BUILD, PACKAGE = "build failed", "package not there"
_FAILED = "failed: "
#: Without the project's packages: what the build itself needs is not there. A new requirement of the
#: build looks like this, and so does a mistake in ``setup.py``.
_NEEDS = re.compile(
    r"No module named|BackendUnavailable|build dependencies|No matching distribution|not found in the cache", re.I
)


def check(client, images: dict[str, str], settings: Settings, task: Task, change: str | None,
          scored: dict, usual: set[str]) -> None:  # fmt: skip
    """Say in ``scored["installs"]`` why each step failed, and fail the features if the project does not
    build. ``usual``: the steps that fail with the reference solutions too."""
    found = []
    for line in scored["installs"]:
        why = ""
        if line not in usual and not line.startswith("skipped: "):
            if not line.startswith(_FAILED):
                raise evaluate.EvaluationError(f"what the installer did is {line}")
            why = _why(client, images, settings, task, change or "", line.removeprefix(_FAILED))
        found.append({"what": line, "usual": line in usual, "why": why})
    scored["installs"] = found
    if any(entry["why"] == BUILD for entry in found):
        # All features were tested in this container, with this change.
        for test in scored["tests"]:
            test.update(passed=False, state=BUILD)
        scored["passed"] = False
        if scored["merge"]:
            scored["merge"]["passed_as_merged"] = False


def _why(client, images, settings: Settings, task: Task, change: str, step: str) -> str:
    try:
        sandbox = evaluate.Backend(client, images, settings).create_sandbox(task.image, settings.eval_timeout_s, REPO)
        try:
            containers.put(sandbox._container, "/patches", {"change.patch": evaluate.as_scored(change).encode()})
            if not _fails(sandbox, step)[0]:
                raise _unknown(step, "it works when it is repeated")
            if not _installs_the_project(step):
                raise _unknown(step, "it does not install the project")
            fails, output = _fails(sandbox, f"{step} --no-deps")
        finally:
            sandbox.terminate()
    except containers.DOCKER_TROUBLE as e:
        raise evaluate.EvaluationError(containers.trouble(e)) from None
    if not fails:
        return PACKAGE
    if _NEEDS.search(output):
        raise _unknown(step, "the build misses something: a new requirement, or a mistake")
    return BUILD


def _unknown(step: str, detail: str) -> evaluate.EvaluationError:
    return evaluate.EvaluationError(f"the installation step '{step}' failed, and it is not known why: {detail}")


def _installs_the_project(step: str) -> bool:
    words = step.split()
    return "install" in words and any(re.fullmatch(r"\.(\[[^\]]*\])?", word) for word in words)


def _fails(sandbox, step: str) -> tuple[bool, str]:
    """Run the step with the change, by the same stand-in for the installer as in the evaluation."""
    command = " ".join(shlex.quote(word) for word in step.split())
    patch = "/patches/change.patch"
    apply = f"{{ git apply --ignore-whitespace --ignore-space-change {patch} || git apply --3way {patch}; }}"
    done = sandbox.exec("bash", "-c", f"cd {REPO} && git reset -q --hard && git clean -fdq && {apply} && {command} 2>&1")
    output = done.stdout_read()
    if done.returncode != 0:
        raise _unknown(step, "it could not be repeated")
    return f"offline: {_FAILED}{step}" in output.splitlines(), output
