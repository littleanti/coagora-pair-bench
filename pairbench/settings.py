"""Everything that must be the same in every condition, and its fingerprint."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass, field
from urllib.parse import urlsplit

SEPARATE, SERIAL, PARALLEL = "separate", "serial", "parallel"
CONDITIONS = (SEPARATE, SERIAL, PARALLEL)

#: What a person types. It is the same text in the pilot and in every condition, and says nothing
#: about another person or about an experiment.
REQUEST = "Please implement the feature described below in this repository.\n\n{feature}"
#: Sent once by B in ``separate`` if git cannot merge A's change into B's copy. It says what
#: happened and what is wanted, and nothing about tests or an experiment.
RESOLVE = (
    "Another change to this repository was just merged into this working copy with git, and the merge "
    "stopped with conflicts. Please resolve all conflicts so that both features are kept: the one you "
    "implemented and the one from the other change. Leave the result in the working copy."
)
#: Display names in the room, by role. Neutral words; the tool shows them to the model.
NAMES = {"A": "alder", "B": "birch"}
#: The fixed answer to every confirmation (run this command once) and to every question.
CONFIRM_ANSWER = "approve"
QUESTION_ANSWER = "Please use your own judgement and go on. I have nothing to add to my request."

#: Where the tool lives in a task container (a read-only volume; see toolbundle.py).
TOOL_DIR = "/opt/pairbench-tool"
IN_DIR = "/pairbench/in"
REPO = "/workspace/repo"  # where CooperBench's images have the project
OUT_DIR = "/pairbench/out"

#: A project whose image holds more files that git ignores is left out. Before a command and at the end of
#: a request the tool takes a snapshot of the whole folder, these files included. With gigabytes of build
#: output that takes longer than the work, and who waits for it differs between the conditions.
LARGEST_IGNORED_MB = 1024

#: The one difference between ``serial`` and ``parallel``: the tool's option for turns that overlap.
#: Everything else of the parallel mode (locks, number of turns) is as the tool sets it.
PARALLEL_OPTIONS = ("--concurrency-contract", "parallel")

ACCESS_VARIABLES = {
    "base_url": "AGENT_CLI_BASE_URL",
    "api_key": "AGENT_CLI_API_KEY",
    "model": "AGENT_CLI_MODEL",
}
#: Options the harness sets itself, that would carry an address, a key or a model name, or that
#: change only one of the conditions.
_RESERVED = {
    "--api-key", "--base-url", "--concurrency-contract", "--concurrency-metrics", "--endpoint",
    "--host", "--idle-timeout", "--lock-scope", "--max-concurrent-turns", "--max-turns", "--model", "--port", "--provider", "--resume",
    "--no-turn-scoping", "--token", "--turn-scoping", "-m", "-n", "-p",
}  # fmt: skip


class UsageError(Exception):
    """Something the person running the harness can fix; printed without a traceback."""


@dataclass(frozen=True)
class Settings:
    time_limit_s: float = 3600.0
    step_limit: int = 0
    answer_delay_s: float = 2.0
    memory: str = "4g"
    cpus: float = 4.0
    eval_timeout_s: int = 1800
    tool_args: tuple[str, ...] = ()
    model_profile: dict = field(default_factory=dict)
    #: Marks this work folder's containers; not a setting that results depend on.
    work_id: str = ""

    def __post_init__(self) -> None:
        for arg in self.tool_args:
            if arg.partition("=")[0] in _RESERVED:
                raise UsageError(f"{arg.partition('=')[0]} is set by the harness, not with --tool-arg")
        if not self.model_profile.get("dialect") or not self.model_profile.get("context_window"):
            raise UsageError("the model profile needs at least 'dialect' and 'context_window'")

    def as_dict(self) -> dict:
        fixed = {
            "request": REQUEST,
            "resolve": RESOLVE,
            "names": NAMES,
            "confirm_answer": CONFIRM_ANSWER,
            "question_answer": QUESTION_ANSWER,
            "largest_ignored_mb": LARGEST_IGNORED_MB,
        }
        options = {k: v for k, v in asdict(self).items() if k != "work_id"}
        return {**options, "tool_args": list(self.tool_args), **fixed}


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def read_access(environ=os.environ) -> dict:
    """The model server's address, key and model id - from the environment only.

    Other ``AGENT_CLI_*`` variables would change the tool without leaving a trace in the results,
    so they are refused; only their names are printed."""
    known = {*ACCESS_VARIABLES.values(), "AGENT_CLI_PROVIDER"}
    extra = sorted(n for n in environ if n.startswith("AGENT_CLI_") and n not in known)
    if extra:
        raise UsageError(f"unset {', '.join(extra)}: pass tool options with --tool-arg instead")
    access = {name: environ.get(variable, "") for name, variable in ACCESS_VARIABLES.items()}
    missing = [ACCESS_VARIABLES[n] for n in ("base_url", "model") if not access[n]]
    if missing:
        raise UsageError(f"set {' and '.join(missing)} in the environment")
    if not access["base_url"].startswith(("http://", "https://")):
        raise UsageError("AGENT_CLI_BASE_URL must start with http:// or https://")
    try:
        usable = bool(urlsplit(access["base_url"]).hostname) and urlsplit(access["base_url"]).port != 0
    except ValueError:
        usable = False
    if not usable:
        raise UsageError("AGENT_CLI_BASE_URL has no valid host and port")
    return access


def check_label(label: str, access: dict) -> None:
    """The label is written into every result, so it must not be one of the private values."""
    if not label or not all(c.isalnum() or c in "._-" for c in label):
        raise UsageError("--model-label: letters, digits, '.', '_' and '-' only")
    private = [v for value in access.values() for v in (value, *value.split("/")) if v]
    if label in private or any(v in label for v in private if len(v) >= 8):
        raise UsageError(
            "--model-label contains the value of an AGENT_CLI_* variable or a part of it, which is "
            "never written to a file; choose another label"
        )


def make_job(
    settings: Settings, label: str, requests: list[tuple[str, str, float]], condition: str
) -> dict:
    """The job file of one container. ``requests``: ``(role, feature text, delay)``."""
    parallel = condition == PARALLEL
    command = [
        f"{TOOL_DIR}/venv/bin/agent-cli", "web", "--host", "127.0.0.1", "--port", "{port}",
        "--token", "{token}", "--no-browser", "--concurrency-metrics",
        *(["--max-turns", str(settings.step_limit)] if settings.step_limit else []),
        *settings.tool_args,
        *(PARALLEL_OPTIONS if parallel else ()),
    ]  # fmt: skip
    return {
        "room_cmd": command,
        "cwd": "/workspace/repo",
        "env": {
            "AGENT_CLI_SESSIONS_DIR": f"{OUT_DIR}/sessions",
            "AGENT_CLI_NO_INPUT": "1",
            "NO_COLOR": "1",
            "TERM": "dumb",
        },
        "out": OUT_DIR,
        "parallel": parallel,
        "model_label": label,
        "model_profile": settings.model_profile,
        "people": [
            {"role": r, "name": NAMES[r], "delay_s": d, "text": REQUEST.format(feature=text)}
            for r, text, d in requests
        ],
        "answers": {
            "confirms": CONFIRM_ANSWER,
            "questions": QUESTION_ANSWER,
            "delay_s": settings.answer_delay_s,
        },
        "time_limit_s": settings.time_limit_s,
        "ready_timeout_s": 180,
        "connect_grace_s": 30,
        "rest_s": 60,
        # The tool wakes a turn that waits for background work after 5 minutes at the latest.
        "hold_s": {"always": 1, "jobs": 60, "unanswered": 330},
    }
