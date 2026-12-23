"""Changes that do not build, in the projects with compiled code: three tasks of ``pillow``, with Docker.

    PAIRBENCH_DOCKER_TESTS=1 pytest tests/test_builds.py

The images are fetched if they are not there. ``PAIRBENCH_WORK`` is used as in ``test_docker.py``.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from pairbench import builds, cli, containers, evaluate, testoutput, upstream
from pairbench.settings import REPO, Settings

pytestmark = pytest.mark.docker
C, HEADER = "src/_imaging.c", "src/libImaging/Imaging.h"
BROKEN = "echo 'this does not compile;' >>"
#: 290 has everything in setup.py, the others name their packages in pyproject.toml.
NEW_PACKAGE = r"""if grep -q '^\[project\]' pyproject.toml 2>/dev/null; then
  sed -i 's/^\[project\]/&\ndependencies = ["tomli-w"]/' pyproject.toml
else
  sed -i 's/^\( *\)setup($/&\n\1    install_requires=["tomli-w"],/' setup.py
fi; git diff | grep -q '^+.*tomli-w'"""
UNKNOWN = "the build misses something"
#: What is done to the project besides the reference solution, and what comes of it.
CASES = {
    "the solution alone": ("true", True, []),
    "a .c file does not compile": (f"{BROKEN} {C}", False, [builds.BUILD]),
    "a header does not compile": (f"{BROKEN} {HEADER}", False, [builds.BUILD]),
    "setup.py has a syntax error": ("echo 'def (' >> setup.py", False, [builds.BUILD]),
    "setup.py raises": ("echo 'raise RuntimeError(\"no\")' >> setup.py", False, [builds.BUILD]),
    "setup.py imports what is not there": ("echo 'import not_there_at_all' >> setup.py", UNKNOWN, []),
    "a new package": (NEW_PACKAGE, True, [builds.PACKAGE]),
    "a new package, and a .c file does not compile": (f"{NEW_PACKAGE} && {BROKEN} {C}", False, [builds.BUILD]),
    "Python code only": ("echo '# a comment' >> src/PIL/Image.py", True, []),
    "a comment in a .c file": (f"echo '/* a comment */' >> {C}", True, []),
    "it compiles and cannot be imported": (f"sed -i 's/PyInit__imaging(/PyInit__gone(/' {C}", False, []),
}  # fmt: skip


@pytest.fixture(scope="module")
def dataset(tmp_path_factory) -> Path:
    source = Path(os.environ.get("PAIRBENCH_WORK") or tmp_path_factory.mktemp("work")) / "cooperbench"
    upstream.fetch(source)
    upstream.load_evaluator(source)
    return source / "dataset"


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("number, feature", [(290, 5), (25, 1), (68, 1)])
def test_a_build(dataset, number, feature, case):
    how, passes, why = CASES[case]
    client, settings = containers.connect(), Settings(model_profile=cli.MOCK_PROFILE, work_id="test-builds")
    task = upstream.Task(dataset, f"pillow_task/task{number}")
    if not client.images.list(name=task.image):
        client.images.pull(*task.image.split(":"))
    images = {task.image: client.images.get(task.image).id}
    box = containers.start(client, images[task.image], settings, "test", REPO)
    try:
        containers.put(box, "/tmp", {"solution.patch": task.reference(feature).encode()})
        change = f"cd {REPO} && git apply /tmp/solution.patch && {{ {how}\n}} && git add -A && git diff --cached HEAD"
        patch = containers.sh(box, change)
    finally:
        box.remove(force=True, v=True)
    scored = evaluate.score(client, images, settings, dataset, task, [feature], "alone", [patch])
    if passes is UNKNOWN:
        with pytest.raises(evaluate.EvaluationError, match=f"'pip install -e .' failed.*{UNKNOWN}"):
            builds.check(client, images, settings, task, patch, scored, set())
        return
    builds.check(client, images, settings, task, patch, scored, set())
    assert scored["passed"] is scored["tests"][0]["passed"] is passes, scored
    assert [entry["why"] for entry in scored["installs"]] == why
    assert (scored["tests"][0]["state"] == builds.BUILD) is (why == [builds.BUILD])
    assert not passes or scored["tests"][0]["state"] == testoutput.RAN
    assert not client.containers.list(all=True, filters={"label": f"{containers.WORK_LABEL}=test-builds"})
