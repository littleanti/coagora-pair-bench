"""Scoring with CooperBench's own evaluator, inside labelled and limited containers.

The evaluator decides what passes and whether two changes merge. This module adds what it does not
have: resource limits and labels, and a control that tells "this patch fails its tests" from "the
tests could not run at all today".
"""

from __future__ import annotations

import contextlib
import threading
import time

import docker

from pairbench import containers, testoutput, upstream
from pairbench.settings import PARALLEL, REPO, SEPARATE, SERIAL, Settings

#: ``test_merged`` made one tree of the two changes (``identical``: both changes are the same).
MERGED = ("clean", "identical")
#: How often a scoring that went wrong is done again before the run is given up.
TRIES = 3

#: CooperBench's test scripts install packages before they test, most of them with ``set -e``. The
#: evaluation has no network, like the rooms, and the images have the packages. So an installer works
#: with what is there, and if it cannot, the tests run all the same. The same for every project;
#: whether a feature can be tested like this is checked with its reference solution (hiding.py). What
#: was not installed is written down: a change that needs a new package fails, and one can see why.
OFFLINE_DIR = "/opt/pairbench-offline"
_LOG = f"{OFFLINE_DIR}/log"
#: Linux takes no single argument of 128 KiB or more.
_LONGEST_ARGUMENT = 1 << 17
_INSTALLER = f"""#!/bin/sh
name=${{0##*/}}
note() {{ echo "offline: $*"; echo "$*" >> {_LOG}; }}
PATH=$(echo "$PATH" | sed 's#{OFFLINE_DIR}:##g')
# (For pip, 0 means: no separate build environment.)
export PATH PIP_NO_INDEX=1 PIP_NO_BUILD_ISOLATION=0 PIP_DISABLE_PIP_VERSION_CHECK=1
export UV_OFFLINE=1 UV_NO_BUILD_ISOLATION=1
case " $* " in
  *" uninstall "*) note "skipped: $name $*"; exit 0;;  # it could not be put back
esac
"$name" "$@" || note "failed: $name $*"
"""

#: Most test scripts begin with ``git clean -x``, which also deletes the files that the image's build made
#: and git ignores (a generated ``_version.py``). Installing the project again brings them back, but not
#: without a network. So they come back from a copy that is made before any change is applied; what a
#: change or a test run made is gone. The same for every project.
_IGNORED = f"{OFFLINE_DIR}/ignored"  # a list of the files, and .tar
_GIT = f"""#!/bin/sh
PATH=$(echo "$PATH" | sed 's#{OFFLINE_DIR}:##g')
export PATH
git "$@" || exit
clean= all=
for word do
  case $word in clean) clean=1;; --*) ;; -*[xX]*) all=1;; esac
done
if [ "$clean$all" = 11 ] && [ "$(git rev-parse --show-toplevel)" = {REPO} ]; then
  [ -f {_IGNORED} ] && {{ [ ! -s {_IGNORED} ] || tar -xf {_IGNORED}.tar -C {REPO}; }} ||
    {{ echo "offline: the ignored files are lost"; exit 1; }}
fi
"""
#: (Only if the project's script deletes them: some images have gigabytes of build output, which their
#: scripts leave alone.)
_KEEP_IGNORED = (
    f"cd {REPO} && if grep -qE 'git clean -[a-zA-Z]*[xX]' /usr/local/bin/runner.sh; then "
    f"git -c core.quotePath=off ls-files --others --ignored --exclude-standard > {_IGNORED} && "
    f"{{ [ ! -s {_IGNORED} ] || tar -cf {_IGNORED}.tar -T {_IGNORED}; }}; fi"
)

#: A change that changes nothing: how the hidden tests do on the starting state.
NOTHING = """diff --git a/pairbench.txt b/pairbench.txt
new file mode 100644
--- /dev/null
+++ b/pairbench.txt
@@ -0,0 +1 @@
+no change
"""

_backend = None


def current_backend(name: str = "docker"):
    return _backend


class Backend:
    """CooperBench's Docker sandbox on our containers."""

    def __init__(self, client, images: dict[str, str], settings: Settings) -> None:
        self.client, self.images, self.settings = client, images, settings
        self.timed_out = False
        self.installs: list[str] = []  # what the installers could not do

    def create_sandbox(self, image: str, timeout: int = 600, workdir: str = "/workspace"):
        from cooperbench.eval.backends.docker import DockerExecResult, DockerSandbox

        backend = self

        class Limited(DockerSandbox):
            """CooperBench's own waits for the command even after its time limit."""

            def exec(self, *args: str):
                if args[:2] == ("bash", "-c") and len(args[2].encode()) >= _LONGEST_ARGUMENT:
                    # CooperBench writes a patch with a command that contains it.
                    containers.put(self._container, OFFLINE_DIR, {"command": args[2].encode()})
                    args = ("bash", f"{OFFLINE_DIR}/command")
                expired, restarted = threading.Event(), threading.Event()

                def stop() -> None:  # ends every process of the command; the files stay
                    expired.set()
                    self._container.restart(timeout=0)
                    restarted.set()

                timer = threading.Timer(self._timeout, stop)
                timer.start()
                try:
                    code, output = self._container.exec_run(list(args), workdir=self._workdir, environment=path)
                except containers.DOCKER_TROUBLE:
                    if not expired.is_set():
                        raise
                    code, output = -1, b""
                finally:
                    timer.cancel()
                if expired.is_set():
                    restarted.wait(120)
                    backend.timed_out = True
                    return DockerExecResult(-1, (output or b"") + b"\ntime limit reached")
                if code != 0:  # what a stopped container leaves behind looks like failed tests
                    self._container.reload()
                    if self._container.status != "running":
                        raise docker.errors.DockerException("the container stopped while a command ran in it")
                return DockerExecResult(code, output or b"")

            def terminate(self) -> None:
                try:
                    code, output = self._container.exec_run(["cat", _LOG])
                    backend.installs += output.decode("utf-8", "replace").splitlines() if code == 0 else []
                except containers.DOCKER_TROUBLE:
                    backend.installs.append("not known: the container was gone")
                finally:
                    super().terminate()

        client = containers.connect(self.settings.eval_timeout_s + 120)  # tests may be silent for long
        container = containers.start(client, self.images[image], self.settings, "evaluation", workdir)
        try:
            containers.sh(container, f"mkdir -p {OFFLINE_DIR}")
            containers.sh(container, _KEEP_IGNORED)
            tools = {**dict.fromkeys(("pip", "pip3", "uv"), _INSTALLER.encode()), "git": _GIT.encode()}
            containers.put(container, OFFLINE_DIR, tools, 0o755)
            path = {"PATH": f"{OFFLINE_DIR}:" + containers.sh(container, 'printf %s "$PATH"')}
            sandbox = Limited(container, workdir, timeout)
            sandbox.exec("mkdir", "-p", "/patches")
        except BaseException:  # nobody else knows this container yet
            with contextlib.suppress(*containers.DOCKER_TROUBLE):
                container.remove(force=True, v=True)
            raise
        return sandbox


class EvaluationError(Exception):
    """The evaluation says nothing about the patches."""


def as_scored(patch: str) -> str:
    """A patch the way ``test_merged`` uses it: cleaned up, and without test files."""
    evaluator = upstream.load_evaluator()
    return evaluator._filter_test_files(evaluator._load_patch(patch) or "")


def score(client, images, settings: Settings, dataset, task, features: list[int], condition: str,
          patches: list[str], joined: str | None = None) -> dict:  # fmt: skip
    """Test the outcome of one run; an evaluation that went wrong is repeated.

    ``patches`` holds one patch per room; ``joined``, for ``separate``, all changes in B's copy after
    the merge and, if there were conflicts, after B's agent was asked to resolve them."""
    started = time.monotonic()
    for tries in range(1, TRIES + 1):
        try:
            scored = _score(client, images, settings, dataset, task, features, condition, patches, joined)
        except (EvaluationError, *containers.DOCKER_TROUBLE) as e:
            if tries == TRIES:
                raise EvaluationError(str(e) if isinstance(e, EvaluationError) else containers.trouble(e)) from None
        else:
            break
    return {**scored, "tries": tries, "seconds": round(time.monotonic() - started, 3)}


def trial(client, images, settings: Settings, dataset, task, feature: int, patch: str | None) -> dict:
    """The hidden tests of a feature with this change, or with the reference solution (None):
    ``{"passed", "output", "installs"}``. The same way as a run is scored."""
    global _backend
    evaluator = upstream.load_evaluator()
    error = ""
    for _ in range(TRIES):
        _backend = backend = Backend(client, images, settings)
        try:
            result = evaluator.run_patch_test(
                task.repo, task.number, feature, patch,
                timeout=settings.eval_timeout_s, backend="docker", dataset_dir=dataset,
            )  # fmt: skip
        except containers.DOCKER_TROUBLE as e:
            error = containers.trouble(e)
            continue
        if result["error"] in (None, "Agent patch is empty"):  # empty: it changes test files only
            return {"passed": bool(result["passed"]), "output": result["output"], "installs": backend.installs}
        error = f"evaluation: {result['error'][:300]}"
    raise EvaluationError(error)  # says nothing about the feature: nothing is left out for it


def _score(client, images, settings, dataset, task, features, condition, patches, joined) -> dict:
    global _backend
    evaluator = upstream.load_evaluator()
    _backend = backend = Backend(client, images, settings)
    common = {"timeout": settings.eval_timeout_s, "backend": "docker", "dataset_dir": dataset}
    merge = None
    final = patches[0]  # the change that the tests ran on; None: there was no such tree
    if len(features) == 1:
        one = evaluator.run_patch_test(task.repo, task.number, features[0], final or "\n", **common)
        # An empty patch is reported as an error there; for us it is a request nobody worked on.
        result = {"error": None if not final else one["error"]}
        tests = [{"passed": one["passed"], "output": one["output"]}]
    elif condition == SEPARATE:
        result = evaluator.test_merged(task.repo, task.number, *features, *patches, **common)
        _check(result)
        status = result["merge"]["status"]
        if status not in (*MERGED, "conflicts", "missing_input"):
            raise EvaluationError(f"evaluation: unknown merge status {status}")
        merge = {"status": status, "applied": list(result["apply_status"].values())}
        # What test_merged says about the tests is never used. After a failed merge it tests A's change
        # alone against both features, and that can pass; after a clean one it loses binary files.
        _backend = backend = Backend(client, images, settings)
        final, tests = joined, [{"passed": False, "output": ""} for _ in features]
        if joined is not None:
            result = evaluator.test_solo(task.repo, task.number, *features, joined, **common)
            tests = _two(result)
        merge["passed_as_merged"] = status in MERGED and all(t["passed"] for t in tests)
    elif condition in (SERIAL, PARALLEL):
        result = evaluator.test_solo(task.repo, task.number, *features, final, **common)
        tests = _two(result)
    else:
        raise ValueError(condition)
    _check(result)
    timed_out, installs = backend.timed_out, list(dict.fromkeys(backend.installs))

    for feature, test in zip(features, tests, strict=True):
        test["feature"] = feature
        test |= testoutput.read(test["output"]).numbers()
        if not test["passed"] and final and (test["state"] != testoutput.RAN or timed_out):
            # No test result, or not in time: because of the change, or of the machine? The reference
            # solution, tested now in the same way, tells.
            control = evaluator.run_patch_test(task.repo, task.number, feature, None, **common)
            if not control["passed"]:
                raise EvaluationError(f"the reference solution of feature {feature} fails here too")
            test["control_passed"] = True
    passed = all(t["passed"] for t in tests)
    return {"tests": tests, "passed": passed, "merge": merge, "timed_out": timed_out, "installs": installs}


def _check(result: dict) -> None:
    if result["error"]:
        raise EvaluationError(f"evaluation: {result['error'][:300]}")


def _two(result: dict) -> list[dict]:
    return [{"passed": f["passed"], "output": f["test_output"]} for f in (result["feature1"], result["feature2"])]
