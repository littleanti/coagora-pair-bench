"""What a project's test runner printed: which tests passed, and whether any ran at all.

CooperBench's scripts say whether a run passed. To judge a copy of a project test by test, and to say
what happened on the starting state, the single results are needed as well (``hiding.py``)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

#: What is known about a run. ``chi``'s script prints nothing if ``go test`` fails, whatever the cause.
RAN, NOT_STARTED, UNREAD = "tests ran", "tests could not start", "no test result could be read"

_COLOUR = re.compile(r"\x1b\[[0-9;]*m")
_NAMED = [
    re.compile(pattern, re.M)
    for pattern in (
        r"^(?P<name>\S+::.+?) (?P<result>PASSED|FAILED|ERROR)\b",  # pytest -v
        r"^\[gw\d+\] \[ *\d+%\] (?P<result>PASSED|FAILED|ERROR) (?P<name>.+?)\s*$",  # with xdist
        r"^\s*--- (?P<result>PASS|FAIL): (?P<name>\S+)",  # go test -v
        r"^test (?P<name>.+?) \.\.\. (?P<result>ok|FAILED)\b",  # cargo test
        r"^(?P<result>❌) (?P<name>\S+) \(",  # typst, which names only what fails
    )
]
#: Only next to jest's own total: uv, for one, marks its errors with the same sign.
_JEST = re.compile(r"^\s*(?P<result>[✓√✕×]) (?P<name>.+?)(?: \([\d.]+ m?s\))?\s*$", re.M)
_JEST_TOTAL = re.compile(r"^Tests: +.*\d+ total", re.M)
_GOOD = {"PASSED", "PASS", "ok", "✓", "√"}
#: The runner's own totals; cargo prints one line per test program, and some scripts run pytest twice.
_PYTEST_TOTAL = re.compile(r"^=+ (.*\b\d+ \w+.*) in [\d.:]+m?s\b.*$", re.M)
_CARGO_TOTAL = re.compile(r"^test result: \w+\. (\d+) passed; (\d+) failed", re.M)
_TYPST_TOTAL = re.compile(r"^(\d+) passed, (\d+) failed, \d+ skipped$", re.M)
_BROKEN = re.compile(
    r"errors? during collection|^_* ?ERROR collecting |ImportError while loading conftest|"
    r"\[(?:build|setup) failed\]|^error: could not compile ",
    re.M,
)


class Unreadable(Exception):
    """Tests ran, but this module cannot read which."""


@dataclass(frozen=True)
class Results:
    state: str
    passed: int = 0  # as the runner counts them, else as they were read
    failed: int = 0
    good: frozenset[str] = field(default_factory=frozenset)
    bad: frozenset[str] = field(default_factory=frozenset)
    names_only_failures: bool = False

    def passes(self, name: str) -> bool:
        return name in self.good or (self.names_only_failures and name not in self.bad)

    def numbers(self) -> dict:
        return {"state": self.state, "tests_passed": self.passed, "tests_failed": self.failed}


def read(output: str) -> Results:
    text = _COLOUR.sub("", output)
    results: dict[str, bool] = {}
    for pattern in [*_NAMED, _JEST] if _JEST_TOTAL.search(text) else _NAMED:
        for match in pattern.finditer(text):
            results[match["name"]] = results.get(match["name"], True) and match["result"] in _GOOD
    good = frozenset(name for name, passed in results.items() if passed)
    bad = frozenset(results) - good
    typst = _TYPST_TOTAL.findall(text)
    totals = typst or _CARGO_TOTAL.findall(text)
    passed, failed = (sum(int(t[i]) for t in totals) for i in (0, 1))
    if pytest := _PYTEST_TOTAL.findall(text):
        counts = [(int(n), word) for n, word in re.findall(r"(\d+) (passed|failed|error)", "\n".join(pytest))]
        passed = sum(n for n, word in counts if word == "passed")
        # (An error without any result: a file that could not be loaded, not a test.)
        failed = sum(n for n, word in counts if word == "failed" or (word == "error" and results))
    if not passed + failed:
        passed, failed = len(good), len(bad)
    if passed + failed:
        return Results(RAN, passed, failed, good, bad, bool(typst))
    return Results(NOT_STARTED if _BROKEN.search(text) else UNREAD)


def read_names(output: str) -> Results:
    """The same, for use by name; an error if that is not possible, never an empty list."""
    results = read(output)
    if results.state == RAN and not (results.good or results.bad or results.names_only_failures):
        raise Unreadable(f"{results.passed + results.failed} tests ran, but none of their names could be read")
    return results
