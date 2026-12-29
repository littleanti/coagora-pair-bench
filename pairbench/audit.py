"""``pairbench mixed audit``: a blind second reading of the answers, because code cannot read every phrasing.

Every answer is read again, and the reader's verdict decides. The reader sees the question, the answer and what makes it
right, and not the condition, the run or the code's grade.
"""

from __future__ import annotations

import random
from collections.abc import Callable

from pairbench import questions
from pairbench.mixed import LOAD
from pairbench.settings import UsageError

SEED = 20261229
VERDICTS = ("right", "wrong")
READ_FIRST = (
    "Write right or wrong as the verdict of every answer. An answer is right if it does what right_if says, in any words "
    "and in any language. Other files that it names do not make it wrong. To name a file, the ending of its path that is "
    "given in brackets is enough. What an answer says of its own work ('no changes made by me', 'read-only') says nothing "
    "about the session. Do not look up where an answer comes from, and do not change anything else in this file."
)

Answer = tuple[tuple, str]  # the key of a run, and who asked: C or D


def to_read(done: dict[tuple, dict]) -> list[Answer]:
    """All answers, in a random order that is always the same for the same results. A question that got no answer has
    nothing to read and stays wrong; ``serial-load`` is in no comparison of answers."""
    given = [
        (key, role) for key, row in sorted(done.items()) if row["condition"] != LOAD
        for role in ("C", "D") if row["asked"][role]["answered_s"] is not None
    ]  # fmt: skip
    random.Random(SEED).shuffle(given)
    return given


def _called(path: str, files: set[str]) -> str:
    """A path and the shortest ending of it that names no other file."""
    parts = path.split("/")
    endings = ("/".join(parts[-n:]) for n in range(1, len(parts) + 1))
    short = next((e for e in endings if questions.named_files(f"`{e}`", files) == {path}), path)
    return path if short == path else f"{path} ({short})"


def right_if(role: str, answer: dict, files: list[str]) -> str:
    """The rule of :mod:`pairbench.questions` in words, for one answer of ``answers.json``."""
    now = set(answer["changed_when_answered"])
    known = {*files, *now}
    if role == "C":
        return f"it names {_called(answer['path'], known)}"
    before = set(answer["changed_when_sent"])
    if must := before & now:
        named = ", ".join(_called(p, known) for p in sorted(must))
        return f"it names each of these as changed, and does not say that nothing was changed in the session: {named}"
    some = ", ".join(_called(p, known | before) for p in sorted(before | now))
    if before:
        return f"it names one of these as changed, and does not say that nothing was changed in the session: {some}"
    nothing = "it says that nothing has been changed in the session so far"
    return f"{nothing}, or names one of these as changed: {some}" if some else nothing


def sheet(read: list[Answer], answers: Callable[[tuple], dict], files: dict[str, list[str]]) -> dict:
    """What the reader fills in. ``answers(key)``: the ``answers.json`` of a run; ``files``: those of each task."""
    entries = []
    for number, (key, role) in enumerate(read, 1):
        answer = answers(key)[role]
        entries.append(
            {
                "number": number, "question": answer["question"], "right_if": right_if(role, answer, files[key[1]]),
                "answer": answer["answer"].split("\n"), "verdict": "",
            }
        )  # fmt: skip
    return {"READ_FIRST": READ_FIRST, "answers": entries}


def verdicts(read: list[Answer], made: dict, filled: dict) -> dict[Answer, bool]:
    """The reader's verdicts, if ``filled`` is ``made`` with a verdict for every answer."""
    entries = filled.get("answers") if isinstance(filled, dict) else None
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise UsageError("this is no file of 'pairbench mixed audit': it has no list of answers, or something else is in it")
    if [{**e, "verdict": ""} for e in entries] != made["answers"]:
        raise UsageError("these are not the answers that 'pairbench mixed audit' writes for these results")
    said = [str(e.get("verdict", "")).strip().lower() for e in entries]
    if open_ := [str(n) for n, v in enumerate(said, 1) if v not in VERDICTS]:
        raise UsageError(f"{len(open_)} answers have no verdict 'right' or 'wrong': number {', '.join(open_[:20])}")
    return {answer: v == "right" for answer, v in zip(read, said, strict=True)}
