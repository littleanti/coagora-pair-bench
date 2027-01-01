"""What tells one study of ``pairbench mixed`` from another: its conditions and their order, its comparisons, how its
report counts, and which failures of the model server are results. The code is the same for all.

A condition is a name here; what it means for a room is in :func:`pairbench.mixed.make_job`."""

from __future__ import annotations

from dataclasses import dataclass

from pairbench import plan
from pairbench.settings import PARALLEL, SERIAL, UsageError

CHOICE = "choice"
CONDITIONS = (SERIAL, PARALLEL, CHOICE)
LATE, LOAD, QUEUE, PLAIN = "serial-late", "serial-load", "queue", "serial-plain"

C_ANSWER, D_ANSWER, BOTH = "C's answer (code), s", "D's answer (progress), s", "A and B both finished, s"

#: What can count against a way to work, besides that it is not faster (:func:`pairbench.mixed_report.against`).
RIGHT, SEEN, LONGER, PASSED, EDITS = "right answers", "seen as early", "features take longer", "passing runs", "edits"

SOONER, LATER = "sooner", "later"

#: The tasks of the probes after which early answers were developed (``study-mixed/PLAN.md``).
PROBED = ("go_chi_task/task26", "pallets_jinja_task/task1559", "pallets_jinja_task/task1621")

#: ``(name, measure, first condition, against, what the first is expected to be)``; ``""``: no direction is predicted.
Comparison = tuple[str, str, str, str, str]


@dataclass(frozen=True)
class Study:
    """Fixed before its first run. A field that is not set stands for what the mixed study does."""

    name: str  #: of its folder, and the first part of its runs' keys
    title: str
    #: The columns of its tables.
    conditions: tuple[str, ...]
    #: Corrected together, by Holm's method.
    primary: tuple[Comparison, ...]
    #: ``(first condition, against)``: what is described without a test.
    described: tuple[tuple[str, str], ...]
    #: ``(idea, first condition, against, what would count against it)``
    against: tuple[tuple[str, str, str, tuple[str, ...]], ...]
    seed: int
    repetitions: int = 2
    #: Given with their intervals and without a test. The sentence for an interval that lies wholly on the side of the
    #: first condition was fixed in advance (:func:`pairbench.mixed_report.sides`).
    worded: tuple[Comparison, ...] = ()
    #: The conditions of a block (a pair in one repetition), used in turn over the blocks. ``()``: :func:`_moving_on`.
    orders: tuple[tuple[str, ...], ...] = ()
    #: Pairs of one task are alike: tests flip the signs of whole tasks, and intervals draw tasks.
    by_task: bool = False
    #: The model is another party's service: ``--server`` with a pinned provider and a limit is needed, a request that
    #: ends because of too many calls (HTTP 429 or 529) is a result, and all usable pairs run, in an order drawn with the
    #: seed and with delays from solo runs.
    hosted: bool = False
    #: If it ends early, this many pairs with a complete block are needed for a test.
    least_pairs: int = 0
    #: Seconds: the share of the questions that waited longer than each of these is told.
    long_waits: tuple[int, ...] = (60, 120)
    #: The tasks of the probes: their pairs are left out of a second look.
    probed: tuple[str, ...] = ()
    #: Pairs, questions and delays are those of an earlier study, so there are no solo runs.
    same_questions: bool = False
    #: The other studies of the same plan: the primary comparisons of all are corrected together, and none is reported on
    #: before all are over.
    together: tuple[str, ...] = ()
    #: If the forecast says more hours for everything (default: :data:`pairbench.hosted_report.MOST_HOURS`), or more dollars
    #: for the whole of this study, its questions are not frozen, and the authors decide anew.
    most_hours: int | None = None
    most_dollars: int | None = None
    #: A primary comparison shows no relevant difference only if all of its interval lies between 1 / this and this.
    relevant: float | None = None
    #: The report has a second look in which a wrong answer counts as the longest time.
    wrong_as_longest: bool = False
    #: The model is DeepSeek's: a call that it writes as text has a mark by which it can be counted.
    marks_calls_as_text: bool = True

    def schedule(self, pairs: list[plan.Pair], repetitions: int, with_load: bool = False) -> list[tuple]:
        """``(task, a, b, condition, repetition)`` in the order of running: one repetition is one pass over all pairs."""
        if not self.orders:
            return _moving_on(pairs, repetitions, with_load)
        blocks = [(pair, n) for n in range(1, repetitions + 1) for pair in pairs]
        return [(*pair, c, n) for i, (pair, n) in enumerate(blocks) for c in self.orders[i % len(self.orders)]]


def conditions(with_load: bool) -> tuple[str, ...]:
    """Those of the mixed study's first repetition."""
    return (LATE, *CONDITIONS, LOAD) if with_load else (LATE, *CONDITIONS)


def _moving_on(pairs: list[plan.Pair], repetitions: int, with_load: bool) -> list[tuple]:
    """The order of ``run``, over more conditions in the first repetition than in the others."""
    later = [r for r in plan.schedule(pairs, repetitions, CONDITIONS) if r[4] > 1]
    return plan.schedule(pairs, 1, conditions(with_load)) + later


#: ``study-mixed/PLAN.md``
MIXED = Study(
    name="mixed",
    title="Two features and two questions in one room",
    conditions=(*CONDITIONS, LATE),
    primary=(
        ("1. answering early, code question", C_ANSWER, SERIAL, LATE, SOONER),
        ("2. answering early, progress question", D_ANSWER, SERIAL, LATE, SOONER),
        ("3. an own turn, code question", C_ANSWER, CHOICE, SERIAL, ""),
        ("4. an own turn, progress question", D_ANSWER, CHOICE, SERIAL, ""),
        ("5. related work in one turn, both features", BOTH, CHOICE, PARALLEL, SOONER),
    ),
    described=((SERIAL, LATE), (CHOICE, SERIAL), (CHOICE, PARALLEL)),
    against=(
        ("answering early", SERIAL, LATE, (RIGHT, SEEN, LONGER, PASSED)),
        ("an own turn", CHOICE, SERIAL, (RIGHT, SEEN, LONGER, PASSED, EDITS)),
        ("related work in one turn", CHOICE, PARALLEL, (PASSED,)),
    ),
    seed=20261229,
    probed=PROBED,
)

#: ``study-deepseek/PLAN.md``
DEEPSEEK = Study(
    name="deepseek",
    title="Two features and two questions in one room, with a hosted model",
    conditions=(SERIAL, LATE, PARALLEL, QUEUE),
    primary=(
        *MIXED.primary[:2],
        ("3. one turn or two, both features", BOTH, PARALLEL, SERIAL, LATER),
        ("4. joining or queueing, code question", C_ANSWER, SERIAL, QUEUE, SOONER),
        ("5. joining or queueing, progress question", D_ANSWER, SERIAL, QUEUE, SOONER),
    ),
    described=((LATE, SERIAL), (PARALLEL, SERIAL), (QUEUE, SERIAL)),
    worded=(("the code question", C_ANSWER, PARALLEL, SERIAL, ""), ("the progress question", D_ANSWER, PARALLEL, SERIAL, "")),
    against=(
        ("answering early", SERIAL, LATE, (RIGHT, PASSED, LONGER)),
        ("joining instead of waiting", SERIAL, QUEUE, (RIGHT, PASSED, LONGER)),
    ),
    seed=20261230,
    # A balanced Latin square: each one is once in every place and once right after every other one.
    orders=(
        (SERIAL, LATE, QUEUE, PARALLEL),
        (LATE, PARALLEL, SERIAL, QUEUE),
        (PARALLEL, QUEUE, LATE, SERIAL),
        (QUEUE, SERIAL, PARALLEL, LATE),
    ),
    by_task=True,
    hosted=True,
    least_pairs=24,
    long_waits=(30, 60, 120),
    probed=PROBED,
)

#: ``study-followup/PLAN.md``, part A: is it the instruction that brings the early answer?
FOLLOWUP_A = Study(
    name="followup-deepseek",
    title="Early answers with and without the instruction (follow-up, part A)",
    conditions=(SERIAL, LATE, PLAIN),
    primary=(
        ("A1. the instruction, code question", C_ANSWER, SERIAL, PLAIN, SOONER),
        ("A2. the instruction, progress question", D_ANSWER, SERIAL, PLAIN, SOONER),
    ),
    described=((SERIAL, PLAIN), (SERIAL, LATE), (PLAIN, LATE)),
    against=(("the instruction", SERIAL, PLAIN, (RIGHT, PASSED, LONGER)), ("answering early", SERIAL, LATE, (RIGHT, PASSED, LONGER))),
    seed=20270101,
    # All six. Three conditions need two squares until each one is as often right after every other one.
    orders=(
        (SERIAL, LATE, PLAIN),
        (LATE, PLAIN, SERIAL),
        (PLAIN, SERIAL, LATE),
        (PLAIN, LATE, SERIAL),
        (LATE, SERIAL, PLAIN),
        (SERIAL, PLAIN, LATE),
    ),
    by_task=True,
    hosted=True,
    least_pairs=24,
    long_waits=(30, 60, 120),
    probed=PROBED,
    same_questions=True,
    together=("followup-luna",),
    most_hours=60,
    wrong_as_longest=True,
    relevant=2,
)

#: The same plan, part B: does it go the same way with a model of another company?
FOLLOWUP_B = Study(
    name="followup-luna",
    title="Two features and two questions in one room, with another company's model (follow-up, part B)",
    conditions=(SERIAL, LATE, PLAIN, PARALLEL),
    primary=(
        ("B1. answering early, code question", C_ANSWER, SERIAL, LATE, SOONER),
        ("B2. answering early, progress question", D_ANSWER, SERIAL, LATE, SOONER),
    ),
    described=((SERIAL, LATE), (SERIAL, PLAIN), (PLAIN, LATE), (PARALLEL, SERIAL), (PARALLEL, LATE)),
    against=(("answering early", SERIAL, LATE, (RIGHT, PASSED, LONGER)),),
    seed=20270102,
    repetitions=1,
    # As in the main study: each one is once in every place and once right after every other one.
    orders=(
        (SERIAL, LATE, PLAIN, PARALLEL),
        (LATE, PARALLEL, SERIAL, PLAIN),
        (PARALLEL, PLAIN, LATE, SERIAL),
        (PLAIN, SERIAL, PARALLEL, LATE),
    ),
    by_task=True,
    hosted=True,
    least_pairs=24,
    long_waits=(30, 60, 120),
    probed=PROBED,
    together=("followup-deepseek",),
    most_hours=60,
    most_dollars=16,
    wrong_as_longest=True,
    marks_calls_as_text=False,
)

STUDIES = {s.name: s for s in (MIXED, DEEPSEEK, FOLLOWUP_A, FOLLOWUP_B)}


def of(config: dict) -> Study:
    """The study that a configuration belongs to. That of the mixed study, which came first, does not say so."""
    name = config.get("study", MIXED.name)
    if name not in STUDIES:
        raise UsageError(f"these results are of the study {name}, which this version of the harness does not know")
    return STUDIES[name]
