"""``pairbench mixed``: two people ask for a feature each, two others have a quick question, in one room.

``serial`` and ``parallel`` are the rooms of ``pairbench run``. ``choice`` is the parallel room in which B sends the
request into A's open turn, because both work on the same code, while everybody else has a turn of their own.
``serial-late`` is ``serial`` in which the tool does not ask the agent to answer each request as soon as it can.
``serial-load`` is a diagnosis and no way to work: ``serial`` while the harness, from B's request on, keeps the model
server as busy as a second turn would.
The plan with its reasons is ``study-mixed/PLAN.md``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

from pairbench import clock, collect, containers, load, plan, questions, runner, settings
from pairbench.inroom.driver import FINISHED, TOOL_ERROR
from pairbench.settings import PARALLEL, REPO, SERIAL, Settings, UsageError
from pairbench.upstream import Task

CHOICE = "choice"
CONDITIONS = (SERIAL, PARALLEL, CHOICE)
#: These two are in the first repetition only.
LATE, LOAD = "serial-late", "serial-load"
#: The one difference between ``serial`` and ``serial-late``.
LATE_OPTIONS = ("--early-answers", "off")
#: Names like the two in :mod:`pairbench.settings`, for the two who ask.
NAMES = {"C": "cedar", "D": "dogwood"}
#: Seconds from the common start to each person's request, unless told otherwise.
DELAYS = {"B": 40.0, "C": 80.0, "D": 120.0}
REPETITIONS = 2
#: The server's speed is measured before this many seconds are left until B's request, as in ``study/analyse.py``.
BEFORE_B_S = 2.0

_EDITORS = ("write_file", "edit_file")
#: A request that the tool gave up because a model call failed says nothing about the condition, unless the server
#: refused what the tool had sent (too long, malformed). If the error comes in an answer that began well, the tool asks
#: again at once and stops after ten responses in a row without anything new.
_CUT_OFF = re.compile(
    r"LLM call failed(?!.*\b4(?:00|13|22) Client Error)|No progress: .*\(last: server error\)", re.S
)


# --------------------------------------------------------------------------- the questions


def make_questions(
    frozen: dict, prepared: dict, dataset: Path, state: Callable[[str], tuple[list[str], dict[str, str]]]
) -> dict:
    """The list that ``mixed run`` works through: the pairs with their code questions, and the pairs for which the
    rule finds none, with the reason. ``state(image)``: see :func:`pairbench.questions.starting_state`."""
    pairs, without, files, images = [], [], {}, {}
    known: dict[str, dict[str, str]] = {}
    for task_id, a, b in plan.check_frozen(frozen, allow_few=True):
        task = Task(dataset, task_id)
        image = prepared["images"].get(task.image)
        if image is None:
            raise UsageError(f"{task_id} is not prepared: run 'pairbench prepare' for it")
        if task_id not in known:
            files[task_id], known[task_id] = state(image["id"])
            images[task_id] = image["id"]
        entry = {"task": task_id, "features": [a, b]}
        offered = questions.candidates(
            known[task_id], [task.reference(f) for f in (a, b)], [task.text(f) for f in (a, b)]
        )
        if offered:
            question = {**questions.choose(task_id, [a, b], offered), "of": len(offered)}
            pairs.append({**entry, "question": question})
        else:
            reason = "no name is left" if known[task_id] else "no Python or Go files"
            without.append({**entry, "reason": reason})
    return plan.freeze(
        {
            "rule": questions.RULE, "code_question": questions.CODE, "progress_question": questions.PROGRESS,
            "pair_list": frozen["sha256"], "pairs": pairs, "without": without, "images": images, "files": files,
        }
    )  # fmt: skip


def read_state(client, options: Settings) -> Callable[[str], tuple[list[str], dict[str, str]]]:
    """Reads the starting state out of an image, in a container without a network that runs only git."""

    def state(image: str) -> tuple[list[str], dict[str, str]]:
        box = containers.start(client, image, options, "questions", REPO)
        try:
            return questions.starting_state(lambda command: containers.sh_bytes(box, command))
        finally:
            box.remove(force=True, v=True)

    return state


# ------------------------------------------------------------------------------- the runs


def make_job(
    options: Settings, label: str, requests: list[tuple[str, str, float]],
    asked: list[tuple[str, str, float]], condition: str,
) -> dict:  # fmt: skip
    """The job of :func:`pairbench.settings.make_job` with two more people, ``asked``: ``(role, question, delay)``."""
    job = settings.make_job(options, label, requests, SERIAL if condition in (SERIAL, LATE, LOAD) else PARALLEL)
    if condition == LATE:
        job["room_cmd"] += LATE_OPTIONS
    job["people"] += [
        {"role": r, "name": NAMES[r], "delay_s": d, "text": text, "watch_files": True} for r, text, d in asked
    ]
    if condition == CHOICE:
        next(p for p in job["people"] if p["role"] == "B")["join"] = "A"
    return {**job, "record": True}


def conditions(with_load: bool) -> tuple[str, ...]:
    """Those of the first repetition."""
    return (LATE, *CONDITIONS, LOAD) if with_load else (LATE, *CONDITIONS)


def schedule(pairs: list[tuple[str, int, int]], repetitions: int, with_load: bool) -> list[tuple]:
    """The order of ``run``, over more conditions in the first repetition than in the others."""
    later = [r for r in plan.schedule(pairs, repetitions, CONDITIONS) if r[4] > 1]
    return plan.schedule(pairs, 1, conditions(with_load)) + later


def fixed(frozen: dict, delays: dict[str, float], repetitions: int, with_load: bool) -> dict:
    """What the configuration holds besides what every configuration does."""
    return {
        "questions": frozen["sha256"],
        "pair_list": frozen["pair_list"],
        "delays_s": {"A": 0.0, **delays},
        "names": {**settings.NAMES, **NAMES},
        "conditions": [*CONDITIONS, LATE],
        "repetitions": repetitions,
        # In the first repetition, or not at all; the recorded calls that it draws from.
        "serial_load": settings.digest(json.loads(load.RECORDED.read_text(encoding="utf-8"))) if with_load else None,
    }


@dataclass
class MixedLab(runner.Lab):
    """One room with four people instead of the rooms of ``run``; everything else is done as there."""

    SCORED_AS: ClassVar[dict[str, str]] = {CHOICE: PARALLEL, LATE: SERIAL, LOAD: SERIAL}
    frozen: dict = field(default_factory=dict)  # the questions

    def question(self, task: Task, features: list[int]) -> dict:
        wanted = {"task": task.id, "features": features}
        return next(p["question"] for p in self.frozen["pairs"] if wanted.items() <= p.items())

    def _jobs(self, task: Task, features: list[int], condition: str) -> list[dict]:
        delays, asked = self.config["delays_s"], self.question(task, features)
        requests = [(role, task.text(f), delays[role]) for role, f in zip("AB", features, strict=True)]
        texts = {"C": questions.CODE.format(**asked), "D": questions.PROGRESS}
        job = make_job(self.settings, self.label, requests, [(r, t, delays[r]) for r, t in texts.items()], condition)
        if condition == LOAD:
            job["load"] = f"{task.id} {features[0]}+{features[1]}"  # the seed: the same calls for this pair
        return [job]

    def _steps(self, jobs: list[dict], task: Task, features: list[int]) -> dict[str, list[dict]]:
        steps = {settings.NAMES[r]: runner.mock_steps(self.mock, task, f) for r, f in zip("AB", features, strict=True)}
        if self.mock in ("reference", "stubborn"):
            changed = sorted(set().union(*(questions.touched(task.reference(f)) for f in features)))
            path = self.question(task, features)["path"]
            steps |= {NAMES["C"]: [{"answer": path}], NAMES["D"]: [{"answer": ", ".join(changed)}]}
        return steps

    def _describe(self, row: dict, folder: Path, task: Task, features: list[int], done: containers.Outcome,
                  watch: clock.Watch) -> None:  # fmt: skip
        people, trouble = runner.record(row, folder, features, done)
        trouble += describe_times(row, people, self.config["delays_s"])
        trouble += [f"model server: {p['detail']}" for p in people.values() if was_cut_off(p)]
        extra = done.results[0].get("load", [])
        if row["condition"] == LOAD:
            row["load"], wrong = describe_load(extra, people.get("B", {}).get("sent_s") is not None, not self.mock)
            trouble.append(wrong)
            (folder / "load.json").write_text(json.dumps(extra, indent=1) + "\n", encoding="utf-8")
        row["early_answers"] = collect.early_answers(folder)
        if row["early_answers"] is None and not any(trouble):
            trouble.append("the room does not say whether early answers are on")
        elif row["early_answers"] is (row["condition"] == LATE):
            trouble.append(f"the room works with early answers {'on' if row['early_answers'] else 'off'}")
        trouble.append("" if row["mock"] else self._clock_trouble(row, watch))
        row["harness_error"] = "; ".join(dict.fromkeys(t for t in trouble if t))
        if row["harness_error"]:
            return
        kept = done.results[0]["record"]
        calls = collect.model_calls(folder)
        row["early_speed"] = collect.early_speed(calls, self.config["delays_s"]["B"] - BEFORE_B_S)
        row["speed"], row["call_overlap"] = collect.speed(calls), collect.overlap(calls, extra)
        roles = {c: role for role, conns in kept["conns"].items() for c in conns}
        roles |= {name: role for role, name in self.config["names"].items()}
        phases = collect.requests(folder, roles)
        row["join"] = kept["join"] and {**kept["join"], "read_by_that_turn": people["B"]["turn"] == kept["join"]["turn"]}
        row["asked"], answers = judge(
            people, kept, phases, self.config["names"], self.question(task, features), self.frozen["files"][task.id]
        )
        # For a person who checks the grading.
        (folder / "answers.json").write_text(json.dumps(answers, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    def _clock_trouble(self, row: dict, watch: clock.Watch) -> str:
        """A time of day that only drifts is no reason to repeat a run (see ``study/README.md``, rule 2)."""
        row["clock_step_s"] = round(watch.largest_step(), 3)
        row["clock_drifted"] = clock.only_drifted(row, watch.seconds(), row["clock_step_s"])
        return "" if row["clock_drifted"] else clock.trouble(row)

    def _line(self, row: dict) -> str:
        """No time and no outcome: nobody shall read the comparisons off the screen before all runs are done."""
        if self.mock or row["harness_error"]:
            return runner.summary(row)
        return f"{' '.join(map(str, row['key']))}: counts"


def was_cut_off(person: dict) -> bool:
    return person["stop_reason"] == TOOL_ERROR and bool(_CUT_OFF.match(person["detail"]))


def describe_load(calls: list[dict], expected: bool, real: bool = True) -> tuple[dict, str]:
    """The extra calls of a run in numbers, and what is wrong with them. The last one is cut off when both features
    are finished, so its tokens are not known. None are ``expected`` if the room ended before B's request. Only a
    ``real`` model writes as much as it is asked for."""
    failures = [c["failure"] for c in calls if c["failure"]]
    whole = [c for c in calls if not (c["cut"] or c["failure"])]
    asked = {k: sum(c["asked"][k] for c in whole) for k in ("input", "output")}
    kept = {
        "calls": len(calls), "failed": len(failures), "failures": failures[-20:],
        **{k: sum(c["tokens"].get(k, 0) for c in calls) for k in ("input", "cached", "output")},
        # What the calls that ended by themselves should have had.
        "asked": asked,
    }  # fmt: skip
    if not calls:
        return kept, "no extra call was made" if expected else ""
    if len(failures) > load.MAX_FAILED * len(calls):
        return kept, f"{len(failures)} of {len(calls)} extra calls failed ({failures[-1]})"
    wrote = sum(c["tokens"].get("output", 0) for c in whole)
    if real and wrote < load.MIN_WRITTEN * asked["output"]:
        return kept, f"the extra calls wrote {wrote} of {asked['output']} tokens"
    return kept, ""


def describe_times(row: dict, people: dict[str, dict], delays: dict[str, float]) -> list[str]:
    """When A and B were done, and whether everybody sent on time; what was wrong with that."""
    a = people.get("A")
    if not a or a["sent_s"] is None:
        return []  # the room did not open or fell over at once, and has said so
    trouble = []
    row["off_s"] = {}
    for role in ("B", "C", "D"):
        sent = people[role]["sent_s"]
        if sent is not None:  # else the room ended before
            row["off_s"][role] = off = round(sent - a["sent_s"] - delays[role], 3)
            if abs(off) > runner.DELAY_TOLERANCE_S:
                trouble.append(f"{role}'s request came {sent - a['sent_s']:.1f} s after A's, not {delays[role]:g} s")
    b = people["B"]
    row["b_off_s"] = row["off_s"].get("B", 0.0)
    row["merge"] = row["resolution"] = None
    both = a["stop_reason"] == b["stop_reason"] == FINISHED
    row["a_finished_s"] = round(a["ended_s"] - a["sent_s"], 3) if a["stop_reason"] == FINISHED else None
    row["both_finished_s"] = round(containers.last_end([a, b]) - a["sent_s"], 3) if both else None
    row["overlap"] = b["sent_s"] is not None and b["sent_s"] < a["ended_s"]
    row["b_joined_a_turn"] = b["turn"] is not None and b["turn"] == a["turn"]
    return trouble


def judge(
    people: dict[str, dict], kept: dict, phases: dict[str, dict], names: dict[str, str], question: dict, files: list[str]
) -> tuple[dict, dict]:
    """What became of the two questions: ``(for the row, for a person who checks the grading)``."""
    row, answers = {}, {}
    ends = [people[r]["ended_s"] for r in "AB"]
    for role in ("C", "D"):
        person, name, looks = people[role], names[role], kept["looks"].get(role, {})
        steps = kept["steps"]
        sent = person["sent_s"]
        answer = next((s for s in steps if name in s.get("answers", ())), None)
        now, then = (looks.get(when, {}).get("files", []) for when in ("answered", "sent"))
        text = answer["final"] if answer else ""
        graded: dict = {"right": False, "strict": False}
        if answer and role == "C":
            graded = questions.grade_code(text, question["path"], {*files, *now})
        elif answer:
            graded = questions.grade_progress(text, then, now, files)
        own = person["turn"] is not None and person["turn"] not in (people["A"]["turn"], people["B"]["turn"])
        mine = [s for s in steps if own and s["turn"] == person["turn"]]
        commands = [s["input"] for s in mine if s.get("call") == "shell"]
        phase = phases.get(role, {})
        row[role] = {
            "answered_s": round(answer["at_s"] - sent, 3) if answer else None,
            "right": graded["right"],
            "strict": graded["strict"],
            # The same words answer somebody else too, so they can name files for another reason.
            "shared_answer": answer is not None and len(set(answer["answers"])) > 1,
            "read_s": phase.get("read_s"),
            "first_token_s": phase.get("first_token_s"),
            "during_work": sent is not None and any(sent < end for end in ends),
            "own_turn": own,
            # None: there is no turn that belongs to the question alone.
            "edits": sum(s.get("done") in _EDITORS and s["ok"] for s in mine) if own else None,
            "shell_commands": len(commands) if own else None,
        }
        if role == "C":
            row[role] |= first_seen(steps, question["path"], files, sent)
        answers[role] = {
            "question": questions.CODE.format(**question) if role == "C" else questions.PROGRESS,
            "answer": text, "answers": answer["answers"] if answer else [], "graded": graded,
            **({"path": question["path"]} if role == "C" else {"changed_when_sent": then}),
            "changed_when_answered": now, "shell_commands_of_its_turn": commands,
        }  # fmt: skip
    return row, answers


def first_seen(steps: list[dict], path: str, files: list[str], sent: float | None) -> dict:
    """The first words of the agent in the room, from the moment the question was sent, that name the file, whoever
    they are for, and even if the agent had not read the question yet; and the first words or tool call. The output of
    tools is not the agent's text."""
    seen = {}
    steps = [s for s in steps if sent is not None and s["at_s"] >= sent]
    for field_, parts in (("seen_s", ("words", "final")), ("seen_with_calls_s", ("words", "final", "input"))):
        texts = ((s["at_s"], "\n".join(s.get(p, "") for p in parts)) for s in steps)
        at = next((t for t, text in texts if path in questions.named_files(text, files)), None)
        seen[field_] = None if at is None or sent is None else round(at - sent, 3)
    return seen
