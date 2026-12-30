"""One run: rooms, evaluation, one result row."""

from __future__ import annotations

import datetime
import hashlib
import json
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, ClassVar

from pairbench import builds, clock, collect, containers, costs, evaluate, mock_model, store
from pairbench.inroom.driver import FINISHED, HARNESS_ERROR
from pairbench.relay import Relay, RelayError, scrub
from pairbench.settings import RESOLVE, SEPARATE, Settings, UsageError, digest, make_job
from pairbench.upstream import Task

#: The address is that of a scripted model that each run starts for itself.
MOCK_ACCESS = {
    "base_url": "http://127.0.0.1:{port}/pairbench-mock-path/v1",
    "api_key": "sk-pairbench-mock-7c1e55d0",
    "model": "pairbench-mock/scripted-model",
}
#: ``stubborn`` is ``reference`` that leaves merge conflicts as they are.
MOCKS = ("reference", "stubborn", "nothing", "hang", "crash")
#: So many harness errors in a row mean that something is wrong with this machine.
GIVE_UP_AFTER = 3
#: How far the time between the two requests may be off.
DELAY_TOLERANCE_S = 0.5


def _shell(command: str) -> dict:
    return {"op": {"action": "shell", "command": command}}


def _apply(patch: str, before: str = "", options: str = "") -> dict:
    return _shell(f"{before}git apply {options} --whitespace=nowarn - <<'PAIRBENCH_END'\n{patch}\nPAIRBENCH_END")


def mock_steps(kind: str, task: Task, feature: int) -> list[dict]:
    if kind in ("reference", "stubborn"):
        # Long enough that the other request arrives in between. Three-way, like a person who fits
        # a change into code that has moved on meanwhile.
        return [_shell("sleep 3; git status --short | head"), _apply(task.reference(feature), options="--3way")]
    if kind == "hang":
        return [{"hang_s": 100000}]
    if kind == "crash":
        return [_shell("kill -ABRT $PPID")]
    return []


def mock_resolution(kind: str, task: Task) -> list[dict]:
    """What the scripted model does about merge conflicts: put CooperBench's own solution with all
    features in place of the half-merged files, or nothing."""
    if kind != "reference":
        return []
    return [_shell("git status --short | head"), _apply(task.solution(), "git read-tree -u --reset HEAD~1 && ")]


def source_hash() -> str:
    """Which harness code wrote a row."""
    folder = Path(__file__).parent
    whole = hashlib.sha256()
    for path in sorted(folder.rglob("*.py")):
        whole.update(path.relative_to(folder).as_posix().encode() + path.read_bytes())
    return whole.hexdigest()[:16]


@dataclass
class Lab:
    """Everything a run needs besides its own key."""

    client: Any
    dataset: Path
    prepared: dict
    settings: Settings
    label: str
    access: dict
    folder: Path  # results.jsonl, config.json, raw/
    config: dict
    mock: str = ""
    max_attempts: int = 3
    say: Callable[[str], None] = print
    harness: str = field(default_factory=source_hash)
    failures_in_a_row: int = 0

    def open(self) -> list[dict]:
        """The rows so far, or a refusal if they were made with another configuration. Writes nothing."""
        if bound(self.folder):
            check_same(read_config(self.folder), self.config, f"results in {self.folder}")
        return self.rows()

    def bind(self) -> None:
        """Bind the folder to this configuration. Last before the first run, when nothing refuses any more."""
        if not bound(self.folder):
            store.write(self.folder / "config.json", self.config, new=False)

    def rows(self) -> list[dict]:
        rows, broken = store.read(self.folder / "results.jsonl")
        if broken:
            self.say(f"note: {broken} unreadable line(s) in {self.folder / 'results.jsonl'} skipped")
        return rows

    def check_clock(self) -> None:
        """Before the first run. A mock measures nothing, so there it is only said."""
        wrong = clock.check(clock.MOCK_CHECK_S if self.mock else clock.CHECK_S, self.say)
        if wrong and not self.mock:
            raise UsageError(f"{wrong} just now, so the results would be wrong. {clock.ADVICE}")
        if wrong:
            self.say(f"warning: {wrong} just now. {clock.ADVICE}")

    def log(self, call: dict, **where) -> None:
        """Every call to the model server is written to ``calls.jsonl``, also those of attempts that are cut off: a line
        when it leaves and one when it is over (:func:`pairbench.costs.calls`)."""
        store.append(self.folder / "calls.jsonl", {**where, **call})

    def before(self, key: tuple) -> None:
        """Called once before the attempts of each run."""

    def check_spending(self) -> None:
        """Before every run: no further one once the calls of the whole work folder have cost the limit."""
        if not (limit := self.access.get("server", {}).get("spending_limit")):
            return
        spent = costs.spent(self.folder.parent)
        if spent.at_most >= limit:
            raise UsageError(
                f"the spending limit of ${limit:g} is reached: the calls of this work folder cost {spent}. No new run "
                "starts. To go on, raise spending_limit in the server file and start the same command again."
            )

    def check_server(self) -> None:
        """Before the first run, for a server named in a file: a small call shows a wrong key, model or provider."""
        if not (server := self.access.get("server")):
            if not self.mock:
                self.say("model server: that of AGENT_CLI_BASE_URL, with no check of the provider and no spending limit")
            return
        self.check_spending()
        limit = f"the limit is ${server['spending_limit']:g}" if server.get("spending_limit") else "there is no limit"
        self.say(f"model server {server['base_url']}; spent so far: {costs.spent(self.folder.parent)}; {limit}")
        if self.mock:
            return  # it runs only during a run
        try:
            Relay(self.access, self.label, self.settings.model_profile.get("request_fields"), self.log, self.say).preflight()
        except RelayError as e:
            raise UsageError(scrub(str(e), self.access)) from None

    # ------------------------------------------------------------------ one run

    def attempt(self, key: tuple, task_id: str, features: list[int], condition: str) -> dict:
        raw = raw_folder(self.folder, key)
        number = 1 + sum(1 for _ in raw.glob("attempt-*"))
        folder = raw / f"attempt-{number}"
        folder.mkdir(parents=True)
        row = {
            "key": list(key),
            "task": task_id,
            "features": features,
            "condition": condition,
            "attempt": number,
            "started_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "config": digest(self.config),
            "harness": self.harness,
            "mock": self.mock,
            "harness_error": "",
        }
        started = time.monotonic()
        with clock.Watch() as watch:
            try:
                self._run(row, folder, Task(self.dataset, task_id), features, condition, watch)
            except (containers.RoomError, evaluate.EvaluationError) as e:
                row["harness_error"] = str(e)
            except UsageError:  # before anything was run
                folder.rmdir()
                raise
            row.update(watch.seen())  # with the scoring: a hidden test can depend on the time of day
        if not self.mock and not row["harness_error"]:
            row["harness_error"] = self._clock_trouble(row, watch)
        row["wall_s"] = round(time.monotonic() - started, 1)
        store.append(self.folder / "results.jsonl", row)
        return row

    def _run(self, row: dict, folder: Path, task: Task, features: list[int], condition: str,
             watch: clock.Watch) -> None:  # fmt: skip
        image = self.prepared["images"].get(task.image)
        if image is None:
            raise UsageError(f"{task.id} is not prepared: run 'pairbench prepare' for it")
        row["image"] = image["id"]
        volume = self.prepared["tools"][image["flavour"]]["volume"]
        jobs = self._jobs(task, features, condition)
        row["commands"] = [" ".join(job["room_cmd"]) for job in jobs]
        keep = [folder / f"room-{n}" for n in range(1, len(jobs) + 1)]
        with self._model(self._steps(jobs, task, features), mock_resolution(self.mock, task)) as access:
            done = containers.session(
                self.client, image["id"], volume, self.settings, jobs, access, keep,
                evaluate.as_scored if condition == SEPARATE else None,
                partial(self.log, key=row["key"], attempt=row["attempt"]), self.say,
            )  # fmt: skip
        row.update(watch.seen())
        self._describe(row, folder, task, features, done, watch)
        if row["harness_error"]:
            return
        images = {name: entry["id"] for name, entry in self.prepared["images"].items()}
        scored = evaluate.score(
            self.client, images, self.settings, self.dataset, task, features,
            self.SCORED_AS.get(condition, condition), done.patches, done.joined,
        )  # fmt: skip
        # A step that fails here but not with the reference solutions: a broken build, or a new package.
        seen = self.prepared["seen"].get(task.id, {})
        usual = {line for f in features for line in seen.get(str(f), {}).get("installs", [])}
        change = done.joined if condition == SEPARATE else done.patches[0]
        builds.check(self.client, images, self.settings, task, change, scored, usual)
        for test in scored["tests"]:
            (folder / f"tests-{test['feature']}.txt").write_text(test.pop("output"), encoding="utf-8")
        row.update(tests=scored["tests"], passed=scored["passed"])
        row["evaluation"] = {k: scored[k] for k in ("seconds", "tries", "timed_out", "installs")}
        if done.merge and scored["merge"]:
            row["merge"].update(scored["merge"])
            in_copy, by_evaluator = done.merge["status"], scored["merge"]["status"]
            if in_copy != ("clean" if by_evaluator in evaluate.MERGED else by_evaluator):
                # B's agent was, or was not, asked on the ground of another result.
                raise evaluate.EvaluationError(
                    f"the merge in B's copy ({in_copy}) and test_merged ({by_evaluator}) disagree"
                )

    # What :mod:`pairbench.mixed` does in another way.

    #: Conditions that the evaluation knows by another name.
    SCORED_AS: ClassVar[dict[str, str]] = {}

    def _jobs(self, task: Task, features: list[int], condition: str) -> list[dict]:
        """One job for each room."""
        delays = (0.0, self.config.get("b_delay_s", 0.0))
        requests = [
            (role, task.text(f), delay)
            for role, f, delay in zip("AB", features, delays, strict=False)
        ]
        rooms = [[r] for r in requests] if condition == SEPARATE else [requests]
        return [make_job(self.settings, self.label, people, condition) for people in rooms]

    def _steps(self, jobs: list[dict], task: Task, features: list[int]) -> dict[str, list[dict]]:
        """What the scripted model does for each person."""
        people = (p for j in jobs for p in j["people"])
        return {p["name"]: mock_steps(self.mock, task, f) for p, f in zip(people, features, strict=True)}

    def _describe(self, row: dict, folder: Path, task: Task, features: list[int], done: containers.Outcome,
                  watch: clock.Watch) -> None:  # fmt: skip
        describe(row, folder, features, done, self.config.get("b_delay_s", 0.0))

    def _clock_trouble(self, row: dict, watch: clock.Watch) -> str:
        return clock.trouble(row)

    def _line(self, row: dict) -> str:
        """What is said about an attempt when it is over."""
        return summary(row)

    @contextmanager
    def _model(self, steps: dict, further: list[dict] | None = None) -> Iterator[dict]:
        """The model server's address, key and model id; for a mock, of one that runs meanwhile."""
        if not self.mock:
            yield self.access
            return
        server = mock_model.serve(
            {
                "key_sha256": hashlib.sha256(self.access["api_key"].encode()).hexdigest(),
                "model": self.access["model"],
                "people": steps,
                "further": {"head": RESOLVE[:40], "steps": further or []},
                "provider": self.access.get("server", {}).get("provider"),  # then it answers as that server would
            },
            0,
        )
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield {**self.access, "base_url": self.access["base_url"].format(port=server.server_address[1])}
        finally:
            server.shutdown()
            server.server_close()

    # ------------------------------------------------------------------ many runs

    def work_through(self, todo: list[tuple], limit: int | None, label: str = "") -> tuple[int, bool]:
        """Run ``(key, task, features, condition)`` in order; ``(runs done, all done)``.

        A harness error is written down and the run repeated at once, so that a repetition stays
        together in time."""
        count = 0
        complete = True
        for index, (key, task, features, condition) in enumerate(todo, 1):
            for n in range(self.max_attempts):
                if limit is not None and count >= limit:
                    return count, False
                check_ended(self.folder)
                self.check_spending()
                if n == 0:
                    self.before(key)
                row = self.attempt(key, task, features, condition)
                count += 1
                self.say(f"[{label or f'{index}/{len(todo)}'}] {self._line(row)}")
                if not row["harness_error"]:
                    self.failures_in_a_row = 0
                    break
                self.failures_in_a_row += 1
                if self.failures_in_a_row >= GIVE_UP_AFTER:
                    raise UsageError(
                        f"{self.failures_in_a_row} harness errors in a row, stopping. Nothing is lost: fix the "
                        "cause and start the same command again."
                    )
            else:
                complete = False
        return count, complete


def record(row: dict, folder: Path, features: list[int], done: containers.Outcome) -> tuple[dict, list[str]]:
    """Write down what the rooms report: ``(people by role, what went wrong)``."""
    results = done.results
    trouble = [r["failure"] for r in results if r["failure"]]
    people = {role: p for result in results for role, p in result["people"].items()}
    trouble += [p["detail"] for p in people.values() if p["stop_reason"] == HARNESS_ERROR]
    trouble += [s for r in results for s in r.get("strays", ())]
    for (_, person), feature in zip(sorted(people.items()), features, strict=False):
        person["feature"] = feature
    row["people"] = people
    row["confirmations"] = [c for r in results for c in r["confirmations"]]
    row["questions"] = [q for r in results for q in r["questions"]]
    row["model_failures"] = [f for r in results for f in r["model_failures"]]
    row["model_failure_count"] = sum(r["model_failure_count"] for r in results)
    row["tokens"] = {k: round(sum(r["tokens"][k] for r in results), 12) for k in results[0]["tokens"]}
    if "providers" in results[0]:
        row["first_call"] = results[0]["first_call"]
        row["strays"] = list(dict.fromkeys(s for r in results for s in r["strays"]))
        row["providers"] = dict(sum((Counter(r["providers"]) for r in results), Counter()))
    row["concurrency"] = collect.concurrency(folder)
    row["patch_bytes"] = [len(p.encode()) for p in done.patches]
    for name in ("patch_is_utf8", "patch_saved_as_is"):
        row[name] = all(r[name] for r in results)
    row["parallel_seen"] = [r["parallel"] for r in results]
    row["way_ms"] = [r["way_ms"] for r in results]
    return people, trouble


def describe(
    row: dict, folder: Path, features: list[int], done: containers.Outcome, b_delay_s: float = 0.0
) -> None:  # fmt: skip
    """The part of a result row that comes from the rooms.

    Times are in seconds. A request is over when the last turn that handled it ends. Both finish
    times count from A's request. Merging and resolving count for "both", not for A; the harness's
    own steps and the scoring count for neither."""
    people, trouble = record(row, folder, features, done)
    results = done.results
    sent = {role: p["sent_s"] for role, p in people.items() if p["sent_s"] is not None}
    if len(sent) == 2:
        row["b_off_s"] = round(sent["B"] - sent["A"] - b_delay_s, 3)
        if abs(row["b_off_s"]) > DELAY_TOLERANCE_S:
            trouble.append(f"B's request came {sent['B'] - sent['A']:.1f} s after A's, not {b_delay_s:g} s")
    trouble.append("" if row["mock"] else clock.trouble(row))
    further = results[-1]["further"].get("B")
    trouble += [further["detail"]] if further and further["stop_reason"] == HARNESS_ERROR else []
    row["harness_error"] = "; ".join(dict.fromkeys(t for t in trouble if t))
    if row["harness_error"]:
        return

    a, last = people["A"], containers.last_end(list(people.values()))
    finished = all(p["stop_reason"] == FINISHED for p in people.values())
    extra = 0.0
    row["merge"] = row["resolution"] = None
    if done.merge:
        row["merge"] = dict(done.merge)
        extra = done.merge["seconds"]
        if done.merge["status"] == "conflicts":
            row["resolution"] = further
            if further:
                further["seconds"] = round(further["ended_s"] - further["sent_s"], 3)
                extra += further["seconds"]
            finished = finished and bool(further) and further["stop_reason"] == FINISHED
    row["a_finished_s"] = round(a["ended_s"] - a["sent_s"], 3) if a["stop_reason"] == FINISHED else None
    row["both_finished_s"] = round(last + extra - a["sent_s"], 3) if finished else None
    if len(people) == 2:
        b = people["B"]
        # Without overlap a run says nothing about sharing: A was done before B began.
        row["overlap"] = b["sent_s"] is not None and b["sent_s"] < a["ended_s"]
        row["b_joined_a_turn"] = len(results) == 1 and b["turn"] is not None and b["turn"] == a["turn"]


def summary(row: dict) -> str:
    name = " ".join(str(k) for k in row["key"])
    if row["harness_error"]:
        return f"{name}: HARNESS ERROR (not counted): {row['harness_error']}"
    stops = ", ".join(f"{r} {p['stop_reason']}" for r, p in sorted(row["people"].items()))
    tests = " ".join(f"{t['feature']}:{'pass' if t['passed'] else 'fail'}" for t in row["tests"])
    notes = [tests]
    if row["merge"]:
        notes.append(f"merge {row['merge']['status']}")
    if row["resolution"]:
        notes.append(f"resolving {row['resolution']['stop_reason']}")
    notes += [stops, f"{row['wall_s']:.0f} s"]
    return f"{name}: {'PASS' if row['passed'] else 'FAIL'} ({'; '.join(notes)})"


def make_config(prepared: dict, settings: Settings, label: str, mock: str, **more) -> dict:
    tool = {k: v for k, v in prepared["tool"].items() if k in ("version", "wheel_sha256")}
    packages = {f: t["packages"] for f, t in prepared["tools"].items()}
    return {
        "cooperbench": prepared["cooperbench"],
        "tool": {**tool, "packages": packages},
        "model": label,
        "options": settings.as_dict(),
        "mock": mock,
        **more,
    }


def raw_folder(folder: Path, key: tuple) -> Path:
    """Where the attempts of a run are."""
    return folder / "raw" / "_".join(str(k).replace("/", "-") for k in key)


def bound(folder: Path) -> bool:
    """Whether the folder's configuration has been used; one without any run binds nothing."""
    return (folder / "config.json").is_file() and any((folder / name).exists() for name in ("results.jsonl", "raw"))


def ended(folder: Path) -> dict | None:
    """When and why a study was ended before all its runs were done (``mixed report --ended``); ``None``: it was not."""
    path = folder / "ended.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def check_ended(folder: Path) -> None:
    """Before every run: none is added to a study that was ended."""
    if end := ended(folder):
        raise UsageError(f"the study was ended on {end['at']} ({end['why']}) and its results have been looked at; no run is added")


def read_config(folder: Path) -> dict:
    path = folder / "config.json"
    if not path.is_file():
        raise UsageError(f"no results in {folder}")
    return json.loads(path.read_text(encoding="utf-8"))


def differences(a: object, b: object, name: str = "") -> list[str]:
    if isinstance(a, dict) and isinstance(b, dict):
        return [
            d
            for k in sorted({*a, *b})
            for d in differences(a.get(k), b.get(k), f"{name}.{k}" if name else k)
        ]
    return [] if a == b else [name]


def check_same(a: dict, b: dict, what: str) -> None:
    found = differences(a, b)
    if found:
        raise UsageError(
            f"{what} were made with different settings ({', '.join(found)}); results with different "
            "settings are never mixed. Use another --work folder or the same settings."
        )
