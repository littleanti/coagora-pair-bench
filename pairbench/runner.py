"""One run: rooms, evaluation, one result row."""

from __future__ import annotations

import datetime
import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pairbench import collect, containers, evaluate, store
from pairbench.inroom.driver import FINISHED, HARNESS_ERROR
from pairbench.settings import SEPARATE, Settings, UsageError, digest, make_job
from pairbench.upstream import Task

MOCK_ACCESS = {
    "base_url": "http://pairbench-mock.invalid:18080/v1",
    "api_key": "sk-pairbench-mock-7c1e55d0",
    "model": "pairbench-mock/scripted-model",
}
MOCKS = ("reference", "nothing", "hang", "crash")
#: So many harness errors in a row mean that something is wrong with this machine.
GIVE_UP_AFTER = 3


def in_container(access: dict) -> dict:
    """An address on this machine is reached from a container under another name."""
    parts = urlsplit(access["base_url"])
    if parts.hostname not in ("localhost", "127.0.0.1", "0.0.0.0", "::1"):
        return access
    port = f":{parts.port}" if parts.port else ""
    return {**access, "base_url": parts._replace(netloc=f"host.docker.internal{port}").geturl()}


def mock_steps(kind: str, task: Task, feature: int) -> list[dict]:
    if kind == "reference":
        patch = task.reference(feature)
        # Three-way, like a person who fits a change into code that has moved on meanwhile.
        command = f"git apply --3way --whitespace=nowarn - <<'PAIRBENCH_END'\n{patch}\nPAIRBENCH_END"
        return [
            {"op": {"action": "shell", "command": "git status --short | head"}},
            {"op": {"action": "shell", "command": command}},
        ]
    if kind == "hang":
        return [{"hang_s": 100000}]
    if kind == "crash":
        return [{"op": {"action": "shell", "command": "kill -ABRT $PPID"}}]
    return []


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

    def open(self) -> list[dict]:
        """Bind the folder to this configuration, or refuse; returns the rows so far."""
        path = self.folder / "config.json"
        if not path.exists():
            store.write(path, self.config)
        check_same(read_config(self.folder), self.config, f"results in {self.folder}")
        return self.rows()

    def rows(self) -> list[dict]:
        rows, broken = store.read(self.folder / "results.jsonl")
        if broken:
            self.say(f"note: {broken} unreadable line(s) in {self.folder / 'results.jsonl'} skipped")
        return rows

    # ------------------------------------------------------------------ one run

    def attempt(self, key: tuple, task_id: str, features: list[int], condition: str) -> dict:
        raw = self.folder / "raw" / "_".join(str(k).replace("/", "-") for k in key)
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
        try:
            self._run(row, folder, Task(self.dataset, task_id), features, condition)
        except (containers.RoomError, evaluate.EvaluationError) as e:
            row["harness_error"] = str(e)
        row["wall_s"] = round(time.monotonic() - started, 1)
        store.append(self.folder / "results.jsonl", row)
        return row

    def _run(self, row: dict, folder: Path, task: Task, features: list[int], condition: str) -> None:
        image = self.prepared["images"].get(task.image)
        if image is None:
            raise UsageError(f"{task.id} is not prepared: run 'pairbench prepare' for it")
        row["image"] = image["id"]
        volume = self.prepared["tools"][image["flavour"]]["volume"]
        delays = (0.0, self.settings.b_delay_s)
        requests = [
            (role, task.text(f), delay)
            for role, f, delay in zip("AB", features, delays, strict=False)
        ]
        rooms = [[r] for r in requests] if condition == SEPARATE else [requests]
        jobs = [make_job(self.settings, self.label, people, condition) for people in rooms]
        keep = [folder / f"room-{n}" for n in range(1, len(rooms) + 1)]
        steps = {
            person["name"]: mock_steps(self.mock, task, feature)
            for person, feature in zip((p for j in jobs for p in j["people"]), features, strict=True)
        }
        mocks = [self._mock(steps) if self.mock else None for _ in jobs]
        done = containers.session(
            self.client, image["id"], volume, self.settings, jobs, self.access, keep, mocks
        )
        self._describe(row, folder, features, [result for result, _ in done])
        if row["harness_error"]:
            return
        patches = [patch for _, patch in done]
        row["patch_bytes"] = [len(p.encode()) for p in patches]
        row["patch_is_utf8"] = all(result["patch_is_utf8"] for result, _ in done)
        images = {name: entry["id"] for name, entry in self.prepared["images"].items()}
        scored = evaluate.score(
            self.client, images, self.settings, self.dataset, task, features, condition, patches
        )
        for test in scored["tests"]:
            (folder / f"tests-{test['feature']}.txt").write_text(test.pop("output"), encoding="utf-8")
        row.update(tests=scored["tests"], passed=scored["both_passed"], combine=scored["combine"])
        row.update(evaluation_s=scored["seconds"], evaluation_timed_out=scored["timed_out"])

    def _mock(self, steps: dict) -> dict:
        script = {
            "key_sha256": hashlib.sha256(self.access["api_key"].encode()).hexdigest(),
            "model": self.access["model"],
            "people": steps,
        }
        address = urlsplit(self.access["base_url"])
        return {"host": address.hostname, "port": address.port, "script": script}

    @staticmethod
    def _describe(row: dict, folder: Path, features: list[int], results: list[dict]) -> None:
        people = {role: p for result in results for role, p in result["people"].items()}
        for (_, person), feature in zip(sorted(people.items()), features, strict=False):
            answered = person["answered_s"]
            person["feature"] = feature
            person["seconds"] = None if answered is None else round(answered - person["sent_s"], 3)
        row["people"] = people
        ends = [p["answered_s"] for p in people.values()]
        finished = people and all(p["stop_reason"] == FINISHED for p in people.values())
        row["both_finished_s"] = round(max(ends) - people["A"]["sent_s"], 3) if finished else None
        row["confirmations"] = [c for r in results for c in r["confirmations"]]
        row["questions"] = [q for r in results for q in r["questions"]]
        row["model_failures"] = [f for r in results for f in r["model_failures"]]
        row["tokens"] = {k: sum(r["tokens"][k] for r in results) for k in results[0]["tokens"]}
        row["concurrency"] = collect.concurrency(folder)
        trouble = [r["failure"] for r in results if r["failure"]]
        trouble += [p["detail"] for p in people.values() if p["stop_reason"] == HARNESS_ERROR]
        row["harness_error"] = "; ".join(dict.fromkeys(t for t in trouble if t))

    # ------------------------------------------------------------------ many runs

    def work_through(self, todo: list[tuple], limit: int | None) -> tuple[int, bool]:
        """Run ``(key, task, features, condition)`` in order; ``(runs done, all done)``.

        A harness error is written down and the run repeated at once, so that a repetition stays
        together in time."""
        count = in_a_row = 0
        complete = True
        for index, (key, task, features, condition) in enumerate(todo, 1):
            for _ in range(self.max_attempts):
                if limit is not None and count >= limit:
                    return count, False
                row = self.attempt(key, task, features, condition)
                count += 1
                self.say(f"[{index}/{len(todo)}] {summary(row)}")
                if not row["harness_error"]:
                    in_a_row = 0
                    break
                in_a_row += 1
                if in_a_row >= GIVE_UP_AFTER:
                    raise UsageError(
                        f"{in_a_row} harness errors in a row, stopping. Nothing is lost: fix the "
                        "cause and start the same command again."
                    )
            else:
                complete = False
        return count, complete


def summary(row: dict) -> str:
    name = " ".join(str(k) for k in row["key"])
    if row["harness_error"]:
        return f"{name}: HARNESS ERROR (not counted): {row['harness_error']}"
    stops = ", ".join(f"{r} {p['stop_reason']}" for r, p in sorted(row["people"].items()))
    tests = " ".join(f"{t['feature']}:{'pass' if t['passed'] else 'fail'}" for t in row["tests"])
    combine = f"; combine {row['combine']['status']}" if row["combine"] else ""
    return f"{name}: {'PASS' if row['passed'] else 'FAIL'} ({tests}{combine}; {stops}; {row['wall_s']:.0f} s)"


def make_config(prepared: dict, settings: Settings, label: str, mock: str, **more) -> dict:
    tool = {k: v for k, v in prepared["tool"].items() if k in ("version", "wheel_sha256")}
    packages = {f: digest(t["packages"]) for f, t in prepared["tools"].items()}
    return {
        "cooperbench": prepared["cooperbench"],
        "tool": {**tool, "packages": packages},
        "model": label,
        "options": settings.as_dict(),
        "mock": mock,
        **more,
    }


def read_config(folder: Path) -> dict:
    import json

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
