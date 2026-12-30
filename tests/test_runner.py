"""Bookkeeping around a run, with rooms and evaluation replaced by stand-ins."""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import time
import types
from collections import Counter
from pathlib import Path

import pytest
import requests
from local import ACCESS, model_server

from pairbench import (
    builds, cli, clock, collect, containers, costs, evaluate, hiding, mock_model, plan, report, runner, store, testoutput, upstream,
)  # fmt: skip
from pairbench.inroom import scan
from pairbench.relay import Call, Refused, Relay, RelayError
from pairbench.settings import (
    CONDITIONS,
    LARGEST_IGNORED_MB,
    PARALLEL,
    SEPARATE,
    Settings,
    UsageError,
    check_label,
    check_server,
    make_job,
    read_access,
)

ENV = {
    "AGENT_CLI_BASE_URL": "http://model-host.example.net:8123/v1",
    "AGENT_CLI_API_KEY": "sk-fake-3f9a1c77d2",
    "AGENT_CLI_MODEL": "vendor/secret-model-id",
}
PROFILE = {"dialect": "json_fc", "context_window": 65536}
TASK = "lib_task/task1"
PREPARED = {
    "cooperbench": upstream.COMMIT,
    "tool": {"version": "1.0", "wheel_sha256": "ab" * 32},
    "tools": {"glibc": {"volume": "v", "packages": ["x-1"]}},
    "images": {"img:task1": {"id": "sha256:1", "flavour": "glibc"}},
    "pairs": [[TASK, 1, 2]],
    "features": [[TASK, 1], [TASK, 2]],
    "candidates": 1,
    "left_out": [],
    "usable_table": [["in the list", 2, 1], ["usable", 2, 1]],
    "seen": {TASK: {"1": {"installs": ["failed: pip install usual"]}}},
    "largest_ignored_mb": LARGEST_IGNORED_MB,
}


@pytest.fixture
def work(tmp_path, monkeypatch):
    """A prepared work folder; ``state`` decides how the next runs go."""
    for feature in (1, 2):
        folder = tmp_path / "cooperbench/dataset/lib_task/task1" / f"feature{feature}"
        folder.mkdir(parents=True)
        (folder / "feature.md").write_text(f"feature {feature}")
        (folder / "feature.patch").write_text("patch")
    (tmp_path / "cooperbench/dataset/lib_task/task1/combined.patch").write_text("patch")
    (tmp_path / "prepared.json").write_text(json.dumps(PREPARED))
    state = types.SimpleNamespace(path=tmp_path, errors=[], jobs=[], passed=True, merge="clean", scored="clean", late=1,
                                  first=0.5, takes=10, further="finished", speed=1.0, jump=0.0, why=builds.PACKAGE, cost=None)  # A sends half a second after the common start
    now = iter(range(1_000_000))
    monkeypatch.setattr(clock, "read", lambda: ((n := next(now)) * state.speed, n, n % 2 * state.jump))
    monkeypatch.setattr(clock, "CHECK_S", 0)
    monkeypatch.setattr(clock, "MOCK_CHECK_S", 0)
    monkeypatch.setattr(builds, "_why", lambda *a: state.why)

    def session(client, image, volume, settings, jobs, access, keep, as_scored, log, say):
        state.jobs.append(jobs)
        state.access, state.say = access, say
        if state.cost is not None:
            log({"call": str(len(state.jobs)), "kind": "room", "sent": True, "status": 200, "cost": state.cost})
        if state.errors:
            raise containers.RoomError(state.errors.pop(0))
        results = []
        for job in jobs:
            people = {
                p["role"]: {"stop_reason": "finished", "detail": "named", "sent_s": state.first + p["delay_s"] * state.late, "turn": "turn-1",
                            "ended_s": state.first + p["delay_s"] + state.takes, "named_s": 1, "stream_drops": 0}
                for p in job["people"]
            }  # fmt: skip
            tokens = {"calls": 2, "input": 100, "cached": 0, "output": 5, "unreported": 0}
            results.append({"failure": "", "patch_is_utf8": True, "patch_saved_as_is": True, "parallel": False, "way_ms": 1.5, "people": people, "further": {}, "confirmations": [],
                            "questions": [], "tokens": tokens, "model_failures": [], "model_failure_count": 0})  # fmt: skip
        merge = joined = None
        if as_scored:
            merge, joined = {"status": state.merge, "seconds": 2.0}, "merged"
            if state.merge == "conflicts":
                further = {"stop_reason": state.further, "detail": "named", "sent_s": 50.0, "ended_s": 57.0}
                results[1]["further"], joined = {"B": further}, "resolved"
        return containers.Outcome(results, ["diff"] * len(jobs), merge, joined)

    def score(client, images, settings, dataset, task, features, condition, patches, joined):
        tests = [{"feature": f, "passed": state.passed, "state": "tests ran", "output": "log"} for f in features]
        merge = {"status": state.scored, "applied": [], "passed_as_merged": state.scored == "clean"}
        return {"tests": tests, "passed": state.passed, "merge": merge if condition == SEPARATE else None,
                "timed_out": False, "seconds": 1, "tries": 1, "installs": ["failed: pip install new", "failed: pip install usual"]}  # fmt: skip

    monkeypatch.setattr(containers, "session", session)
    monkeypatch.setattr(containers, "connect", lambda: None)
    monkeypatch.setattr(containers, "leftovers", lambda client, work_id: [])
    monkeypatch.setattr(evaluate, "score", score)
    monkeypatch.setattr(upstream, "verify", lambda folder: None)
    monkeypatch.setattr(upstream, "load_evaluator", lambda folder=None: None)
    monkeypatch.setattr(upstream.Task, "image", "img:task1")
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    (tmp_path / "profile.json").write_text(json.dumps(PROFILE))
    return state


def call(work, command: str, *more: str) -> int:
    args = [command, "--work", str(work.path)]
    if command in ("pilot", "run"):
        args += ["--model-label", "public-label", "--model-profile", str(work.path / "profile.json")]
    if command == "select":
        args += ["--b-delay", "4"]
    return cli.main([*args, *more])


def call_mock(work, command: str) -> int:
    return cli.main([command, "--work", str(work.path), "--mock", "nothing"])


def rows(work, kind: str) -> list[dict]:
    return store.read(work.path / kind / "results.jsonl")[0]


def test_whole_chain_and_no_private_value_anywhere(work, capsys):
    assert call(work, "pilot") == 0 and len(rows(work, "pilot")) == 6
    assert call(work, "select") == 0
    assert call(work, "run") == 2  # one pair is too few
    assert call(work, "run", "--allow-few-pairs", "--limit", "4") == 0 and len(rows(work, "run")) == 4
    before = (work.path / "run/results.jsonl").read_bytes()
    assert call(work, "run", "--allow-few-pairs") == 0 and len(rows(work, "run")) == 15
    assert (work.path / "run/results.jsonl").read_bytes().startswith(before)
    assert call(work, "run", "--allow-few-pairs") == 0 and len(rows(work, "run")) == 15  # nothing left
    assert call(work, "report") == 0
    assert call(work, "select") == 2  # not after paired results exist
    printed = "".join(capsys.readouterr())
    assert "No comparison." in printed
    files = [p for p in work.path.rglob("*") if p.is_file()]
    for value in (*ENV.values(), "model-host.example.net"):
        assert value not in printed
        assert not [p for p in files if value.encode() in p.read_bytes()], value


def test_report_reads_the_rows_that_run_writes(work, capsys):
    for command in (["pilot"], ["select"], ["run", "--allow-few-pairs"], ["report"]):
        assert call(work, *command, "--mock", "reference") == 0
    text = capsys.readouterr().out
    assert "| parallel | 1 1 1 1 1 | 1 | 1 | 1 |" in text
    assert "| separate, before conflicts were resolved | 1 1 1 1 1 |" in text
    assert "| separate | 16.0 16.0 16.0 16.0 16.0 | 16.0 | 16.0 | 16.0 |" in text  # with the merge
    assert "Both finished: parallel was faster than separate" in text and "A finished: parallel and" in text


def rows_by_condition(work) -> dict[str, dict]:
    call(work, "pilot")
    call(work, "select")
    call(work, "run", "--allow-few-pairs", "--repetitions", "1")
    return {r["condition"]: r for r in rows(work, "run")}


def test_times_count_from_the_request_of_a_and_include_the_merge(work):
    by = rows_by_condition(work)
    assert set(by) == set(CONDITIONS)
    assert {c: r["both_finished_s"] for c, r in by.items()} == {SEPARATE: 16, "serial": 14, PARALLEL: 14}
    assert {r["a_finished_s"] for r in by.values()} == {10}
    assert all(r["overlap"] for r in by.values())  # B sends after 4 s, A ends after 10 s
    assert by["serial"]["b_joined_a_turn"] and not by[SEPARATE]["b_joined_a_turn"]
    for row in by.values():
        assert [row["people"][r]["feature"] for r in "AB"] == [1, 2]
    assert by[SEPARATE]["tokens"]["input"] == 200 and by[PARALLEL]["tokens"]["input"] == 100


def test_resolving_counts_for_both_but_not_for_a(work):
    work.merge = work.scored = "conflicts"
    row = rows_by_condition(work)[SEPARATE]
    # 14 s until both are done, 2 s of merging, 7 s of resolving; the pause in between is ours.
    assert row["both_finished_s"] == 23 and row["a_finished_s"] == 10
    assert row["passed"] and not row["merge"]["passed_as_merged"]
    assert row["resolution"]["seconds"] == 7


def test_a_pair_whose_resolving_did_not_finish_is_not_finished(work):
    work.merge, work.scored, work.further = "conflicts", "conflicts", "time_limit"
    row = rows_by_condition(work)[SEPARATE]
    assert row["both_finished_s"] is None and row["a_finished_s"] == 10
    assert row["resolution"]["stop_reason"] == "time_limit"


def test_without_overlap_the_run_says_so(work):
    work.takes = 3  # B sends 4 s after A
    assert not any(row["overlap"] for row in rows_by_condition(work).values())


@pytest.mark.parametrize("late, off", [(0.5, -2.0), (0.85, -0.6), (1.15, 0.6), (0.9, None), (1.1, None)])
def test_a_request_of_b_that_is_off_its_time_is_a_harness_error(work, late, off):
    """Half a second is the most, too early or too late."""
    call(work, "pilot")
    call(work, "select")
    work.late = late
    assert call(work, "run", "--allow-few-pairs") == (0 if off is None else 2)
    row = rows(work, "run")[0]
    assert row["harness_error"] == ("" if off is None else f"B's request came {4 + off:.1f} s after A's, not 4 s")
    assert row["b_off_s"] == pytest.approx(4 * (late - 1), abs=0.001)


WRONG = [(1.036, 0, "ran 3.6% too fast"), (0.994, 0, "ran 0.6% too slow"), (1, 0.6, "moved by 0.6 s in all"),
         (1.036, 1.23, "ran 3.6% too fast and moved by 1.2 s in all")]  # fmt: skip


@pytest.mark.parametrize("speed, jump, says", WRONG)
def test_a_wrong_clock_stops_a_measurement_before_its_first_room(work, capsys, speed, jump, says):
    work.speed, work.jump = speed, jump
    assert call(work, "pilot") == 2 and not work.jobs
    printed = "".join(capsys.readouterr())
    assert says in printed and "systemctl disable --now systemd-timesyncd" in printed and "wsl --shutdown" in printed
    work.speed, work.jump = 1.004, 0.09
    assert call(work, "pilot") == call(work, "select") == 0
    first = rows(work, "pilot")[0]
    assert (first["clock_ratio"], first["clock_jump_s"], first["harness_error"]) == (1.004, 0.09, "")
    work.speed, work.jump, before = speed, jump, len(work.jobs)
    assert call(work, "run", "--allow-few-pairs") == 2 and len(work.jobs) == before


def test_a_command_that_is_refused_leaves_nothing_that_binds_the_next_one(work, capsys):
    work.speed = 1.036
    assert call(work, "pilot") == 2 and not (work.path / "pilot").exists()
    work.speed = 1.0
    assert call(work, "pilot", "--first", "2") == 2 and not (work.path / "pilot").exists()
    assert call(work, "pilot", "--time-limit", "1800") == call(work, "select") == 0
    work.speed = 1.036
    assert call(work, "run", "--allow-few-pairs", "--time-limit", "1800") == 2 and not (work.path / "run").exists()
    work.speed = 1.0
    more = ["--allow-few-pairs", "--time-limit", "1800", "--repetitions", "1"]
    assert call(work, "run", *more) == 0 and len(rows(work, "run")) == 3


@pytest.mark.parametrize("used", ["", "results.jsonl", "raw"])
def test_only_a_configuration_with_runs_binds_a_folder(work, capsys, used):
    """Without any it was left behind by a command that was refused."""
    left = work.path / "pilot" / "config.json"
    store.write(left, {"options": "others"})
    if used:
        (left.parent / used).mkdir()
    assert call(work, "pilot", "--limit", "1") == (2 if used else 0)
    assert ("different settings" in capsys.readouterr().err) == bool(used)
    assert (json.loads(left.read_text()) == {"options": "others"}) == bool(used)


def test_the_report_does_not_mind_a_configuration_without_runs(work):
    call(work, "pilot")
    call(work, "select")
    store.write(work.path / "run" / "config.json", {"pair_list": "an older one"})
    assert call(work, "report") == 0
    (work.path / "run" / "raw").mkdir()
    assert call(work, "report") == 2


def test_results_of_other_settings_are_refused_without_a_look_at_the_clock(work, monkeypatch, capsys):
    looked: list[float] = []
    monkeypatch.setattr(clock, "check", lambda seconds, say: looked.append(seconds) or "")
    call(work, "pilot", "--limit", "1")
    assert call(work, "pilot", "--time-limit", "1800") == 2 and len(looked) == 1
    call(work, "pilot")
    call(work, "select")
    call(work, "run", "--allow-few-pairs", "--limit", "1")
    assert len(looked) == 3
    assert call(work, "run", "--allow-few-pairs", "--repetitions", "7") == 2 and len(looked) == 3
    assert capsys.readouterr().err.count("were made with different settings") == 2


def test_with_a_mock_a_wrong_clock_is_only_told(work, capsys):
    work.speed, work.jump = 1.036, 0.6
    assert call_mock(work, "pilot") == 0
    assert "warning: this machine's clock ran 3.6% too fast and moved by 0.6 s in all" in capsys.readouterr().out
    first = store.read(work.path / "mock/nothing/pilot/results.jsonl")[0][0]
    assert (first["clock_ratio"], first["clock_jump_s"], first["harness_error"]) == (1.036, 0.6, "")


@pytest.mark.parametrize("speed, jump, says", WRONG)
def test_a_clock_that_goes_wrong_during_a_run_is_a_harness_error(work, monkeypatch, speed, jump, says):
    monkeypatch.setattr(runner.Lab, "check_clock", lambda self: None)
    work.speed, work.jump = speed, jump
    assert call(work, "pilot") == 2  # gives up after three in a row
    assert [(r["harness_error"], "passed" in r) for r in rows(work, "pilot")] == [(f"this machine's clock {says}", False)] * 3


def test_a_clock_that_jumps_while_the_tests_run_is_a_harness_error(work, monkeypatch):
    """Hidden tests can depend on the time of day."""
    score, ahead = evaluate.score, [0.0]

    def score_and_jump(*args):
        ahead[0] -= 0.11
        return score(*args)

    monkeypatch.setattr(evaluate, "score", score_and_jump)
    monkeypatch.setattr(clock, "read", lambda: ((now := time.monotonic()), now, ahead[0]))
    assert call(work, "pilot", "--limit", "1") == 0
    (row,) = rows(work, "pilot")
    assert row["passed"] and row["harness_error"] == "this machine's clock moved by 0.1 s in all"
    assert call(work, "pilot", "--limit", "1") == 0 and len(rows(work, "pilot")) == 2


def test_the_clocks_of_the_system_are_watched(monkeypatch):
    with clock.Watch() as watch:
        time.sleep(0.5)
        real = watch.seen()
        assert 0.8 < real["clock_ratio"] < 1.2 and real["clock_jump_s"] >= 0
        day = time.time
        monkeypatch.setattr(clock.time, "time", lambda: day() - 5)
        time.sleep(0.5)  # nobody asks meanwhile
        monkeypatch.setattr(clock.time, "time", day)
        assert watch.seen()["clock_jump_s"] == pytest.approx(5, abs=1.5)
    assert not watch._thread.is_alive()


def test_the_speed_is_judged_by_the_clock_of_the_hardware(monkeypatch):
    monkeypatch.setattr(clock.time, "clock_gettime", {time.CLOCK_MONOTONIC_RAW: 7.0}.__getitem__)
    assert clock.read()[1] == 7.0


@pytest.mark.parametrize("speed, says, until", [(1, "", 35), (1, "moved by 0.6 s in all", 30), (1.036, "ran 3.6% too fast", 10)])
def test_the_first_look_is_longer_than_the_time_between_two_steps(monkeypatch, speed, says, until):
    """The time of day is set back every 28.8 s; the look ends early once something is wrong."""
    now, said = [0.0], []
    monkeypatch.setattr(clock.time, "sleep", lambda seconds: now.append(now[-1] + seconds))

    def read():
        now.append(now[-1] + 1e-6)  # time never stands still
        return now[-1] * speed, now[-1], -0.6 if "moved" in says and now[-1] > 28.8 else 0.0

    monkeypatch.setattr(clock, "read", read)
    wrong = clock.check(clock.CHECK_S, said.append)
    assert wrong == (says and f"this machine's clock {says}") and now[-1] == pytest.approx(until, abs=0.1)
    assert said == ["looking at this machine's clock for up to 35 s"]


def test_a_project_with_too_many_ignored_files_is_left_out_without_checks(tmp_path, monkeypatch, capsys):
    """The size is measured once for an image; a size that is not known never counts as small."""
    tasks, sizes, measured, checked = ["a_task/task1", "b_task/task2"], {"a": 1025, "b": 1024}, [], []
    pairs = [(t, 1, 2) for t in tasks]
    image = types.SimpleNamespace(list=lambda name: [1], get=lambda name: types.SimpleNamespace(id=name[0]))
    monkeypatch.setattr(containers, "connect", lambda: types.SimpleNamespace(images=image))
    monkeypatch.setattr(containers, "ignored_mb", lambda client, image, settings: measured.append(image) or sizes[image])
    tool = {"version": "1", "wheel_sha256": "w", "packages": [], "volume": "v"}
    monkeypatch.setattr(cli.toolbundle, "build", lambda *a: tool)
    monkeypatch.setattr(cli.toolbundle, "flavour_of", lambda *a: "glibc")
    monkeypatch.setattr(upstream, "fetch", lambda folder: None)
    monkeypatch.setattr(upstream, "verify", lambda folder: None)
    monkeypatch.setattr(upstream, "load_evaluator", lambda folder=None: None)
    monkeypatch.setattr(upstream, "candidate_pairs", lambda *a: pairs)
    monkeypatch.setattr(upstream.Task, "image", property(lambda self: f"{self.id[0]}:x"))
    run = {"ok": False, "state": testoutput.RAN, "tests_passed": 0, "tests_failed": 1}
    seen = {str(f): {"installs": [], "with_solution": [], "on_the_starting_state": [run]} for f in (1, 2)}
    monkeypatch.setattr(hiding, "check", lambda *a: checked.append(a[5].id) or {"left_out": [], "seen": seen})
    monkeypatch.setattr(hiding, "in_words", lambda what: "")
    monkeypatch.setattr(clock, "check", lambda seconds, say: "")
    monkeypatch.setattr(clock, "trouble", lambda seen: "")
    command = ["prepare", "--work", str(tmp_path), "--wheel", "w"]
    for task in tasks:
        (tmp_path / "cooperbench/dataset" / task).mkdir(parents=True)
    for _ in range(2):
        assert cli.main(command) == 0
        assert measured == ["a", "b"] and checked == ["b_task/task2"]  # once
    done = json.loads((tmp_path / "prepared.json").read_text())
    assert done["pairs"] == [["b_task/task2", 1, 2]] and done["ignored_mb"] == {"a_task/task1": 1025, "b_task/task2": 1024}
    assert done["left_out"][0] == {"task": "a_task/task1", "feature": 1, "reason": cli.TOO_LARGE, "detail": "1025 MB, more than 1024"}
    assert ["too many ignored files", 2, 1] in done["usable_table"] and ["usable", 2, 1] in done["usable_table"]
    assert cli._prepared(tmp_path)["largest_ignored_mb"] == LARGEST_IGNORED_MB
    del done["largest_ignored_mb"]  # as an earlier version wrote it
    (tmp_path / "prepared.json").write_text(json.dumps(done))
    with pytest.raises(UsageError, match="run 'pairbench prepare' again"):
        cli._prepared(tmp_path)


def test_the_size_of_ignored_files(tmp_path):
    """Files with several names count once, the project's own files not at all; no ignored file is 0 MB."""
    def size() -> subprocess.CompletedProcess:
        script = containers._IGNORED_SIZE.replace("/tmp/", f"{tmp_path}/").replace(containers.REPO, str(tmp_path / "repo"))
        return subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=False)

    assert size().returncode != 0  # no such project: an error, not 0
    out = tmp_path / "repo/build output/deep"
    out.mkdir(parents=True)
    assert size().returncode != 0  # not a repository
    subprocess.run(["git", "init", "-q", str(tmp_path / "repo")], check=True)
    (tmp_path / "repo/own.bin").write_bytes(b"x" * 3_000_000)
    assert size().stdout == "0"
    (tmp_path / "repo/.gitignore").write_text("build output/\n*.o\n")
    (out / "it's one").write_bytes(b"x" * 4_000_000)
    os.link(out / "it's one", out / "two")
    (tmp_path / "repo/-n.o").write_bytes(b"x" * 1_500_000)
    assert size().stdout == "6"  # 5.5 million bytes are 5.2 MB


def test_checks_are_done_again_when_anything_changes(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(hiding, "check", lambda *a: asked.append(a[6]) or {"left_out": [], "seen": {}})
    (tmp_path / "cooperbench/dataset" / TASK).mkdir(parents=True)
    monkeypatch.setattr(clock, "check", lambda seconds, say: "")
    monkeypatch.setattr(clock, "trouble", lambda seen: "")
    args = types.SimpleNamespace(work=tmp_path)

    def check(image="sha256:1", wheel="w1", packages="p1", second=2, task=TASK):
        tools = {"glibc": {"wheel_sha256": wheel, "packages": packages, "volume": "v"}}
        pairs = [(TASK, 1, second), ("other_task/task2", 1, 2)]
        cli._checked(args, None, tools, {"id": image, "flavour": "glibc"}, "img:task1", task, pairs)
        return len(asked)

    assert (check(), check()) == (1, 1)  # known
    assert (check(image="sha256:2"), check(wheel="w2"), check(packages="p2"), check(second=3)) == (2, 3, 4, 5)
    assert check() == 5  # the first one is still known
    for number, module in enumerate((hiding, scan, evaluate, testoutput), 6):
        changed = tmp_path / f"{number}.py"
        changed.write_text(Path(module.__file__).read_text("utf-8") + "# changed\n", "utf-8")
        monkeypatch.setattr(module, "__file__", str(changed))
        assert check() == number, module.__name__
    (tmp_path / "known.json").write_text("[]")
    monkeypatch.setattr(hiding, "KNOWN_UNSTABLE", tmp_path / "known.json")
    assert check() == 10


def test_with_a_wrong_clock_prepare_keeps_what_it_has_and_checks_nothing_new(tmp_path, monkeypatch):
    """Before the checks of a task it refuses; if the clock goes wrong during them, their result is not kept."""
    day, asked, during = [0.0], [], [0.0]

    def judge(*args):
        asked.append(args[5].id)
        day[0] -= during[0]
        return {"left_out": [], "seen": {}}

    monkeypatch.setattr(hiding, "check", judge)
    monkeypatch.setattr(clock, "read", lambda: ((now := time.monotonic()), now, day[0]))
    monkeypatch.setattr(clock, "CHECK_S", 0)
    args, tools = types.SimpleNamespace(work=tmp_path), {"glibc": {"wheel_sha256": "w", "packages": "p", "volume": "v"}}
    tasks = [TASK, "other_task/task2"]
    for task in tasks:
        (tmp_path / "cooperbench/dataset" / task).mkdir(parents=True)

    def check(task):
        return cli._checked(args, None, tools, {"id": task, "flavour": "glibc"}, "img:x", task, [(t, 1, 2) for t in tasks])

    during[0] = 0.6
    with pytest.raises(UsageError, match=f"moved by 0.6 s in all while {TASK} was checked.*not kept.*wsl --shutdown"):
        check(TASK)
    assert asked == [TASK] and not (tmp_path / "checks.json").exists()
    during[0] = 0.0
    check(TASK)
    before = (tmp_path / "checks.json").read_bytes()
    looked = []
    monkeypatch.setattr(clock, "check", lambda seconds, say: looked.append(seconds) or "this machine's clock ran 3.6% too fast")
    check(TASK)  # stored: it does not matter what the clock does
    assert asked == [TASK] * 2 and not looked
    with pytest.raises(UsageError, match="ran 3.6% too fast just now.*systemd-timesyncd"):
        check(tasks[1])
    assert asked == [TASK] * 2 and len(looked) == 1 and (tmp_path / "checks.json").read_bytes() == before


@pytest.mark.parametrize(
    "step, looks, says",
    [
        (0.02, 10, ""),  # 0.2 s in 3000 s, little by little: a task whose tests wait for a network
        (0.02, 30, "moved by 0.6 s in all"),  # little by little, but too fast for drift
        (0.2, 1, "moved by 0.2 s in all"),  # at once
    ],
)
def test_a_long_look_forgives_slow_drift_only(monkeypatch, step, looks, says):
    now = [0.0, 0.0]
    monkeypatch.setattr(clock, "read", lambda: (now[0], now[0], now[1]))
    monkeypatch.setattr(clock.Watch, "_look_often", lambda self: None)
    with clock.Watch() as watch:
        for _ in range(looks):
            now[0], now[1] = now[0] + 3000 / looks, now[1] + step
            watch.seen()
        assert clock.trouble_after(watch) == (f"this machine's clock {says}" if says else "")


class Room:
    """Stands in for a room in ``containers.session``; its people end at 5 and 40 s."""

    merges_as, alive = "clean", True
    asked: list[dict]

    def __init__(self, client, image, volume, settings, job, access, log, say) -> None:
        self.container, self.number, self.waited = None, job, []

    def begin(self): ...
    def read_line(self, timeout):
        return "READY 100.0"

    def say(self, text):
        if text.startswith("MORE "):
            Room.asked.append(json.loads(text.removeprefix("MORE ")))

    def settled(self, timeout):
        return {"people": {"AB"[self.number]: {"ended_s": (5.0, 40.0)[self.number]}}, "room_alive": self.alive}

    def patch(self, keep, name):
        return f"{self.number} {name}"

    def merge(self, theirs, mine):
        return {"status": self.merges_as, "seconds": 2.5}

    def end(self): ...
    def collect(self, keep):
        return {}

    def remove(self): ...


@pytest.mark.parametrize(
    "status, limit, alive, left",
    [
        ("conflicts", 100, True, 57.5),  # what the requests and the merge have used is gone
        ("conflicts", 42, True, None),
        ("conflicts", 100, False, None),
        ("clean", 100, True, None),
        ("missing_input", 100, True, None),
    ],
)
def test_b_is_asked_again_only_after_conflicts_and_for_the_time_that_is_left(monkeypatch, status, limit, alive, left):
    monkeypatch.setattr(containers, "RoomContainer", Room)
    monkeypatch.setattr(containers, "sh", lambda *a: "")
    monkeypatch.setattr(Room, "merges_as", status)
    monkeypatch.setattr(Room, "alive", alive)
    monkeypatch.setattr(Room, "asked", [], raising=False)
    settings = Settings(model_profile=PROFILE, time_limit_s=limit)
    done = containers.session(None, "i", "v", settings, [0, 1], {}, [None, None], lambda patch: patch)
    assert [a["limit_s"] for a in Room.asked] == ([] if left is None else [left])
    assert done.joined == ({"clean": "1 merged.diff"}.get(status) if left is None else "1 resolved.diff") and done.merge["status"] == status


def test_the_change_is_tested_as_it_is_and_saved_without_private_values(tmp_path, monkeypatch):
    room = object.__new__(containers.RoomContainer)
    room.container, room.before, room.patch_is_utf8, room.patch_saved_as_is = None, "tree", True, True
    room.access = {"base_url": "https://gpu7.example.net/v1", "api_key": "EMPTY", "model": "default"}
    change = "+def f(default=EMPTY):\n+    return 'gpu7.example.net'\n"
    monkeypatch.setattr(containers, "sh", lambda *a: "tree2")
    monkeypatch.setattr(containers, "sh_bytes", lambda *a: change.encode())
    assert room.patch(tmp_path, "patch.diff") == change
    assert (tmp_path / "patch.diff").read_text() == change.replace("gpu7.example.net", "[redacted-address]")
    assert room.patch_saved_as_is is False


def test_the_relay_of_a_room_knows_the_fields_the_server_and_where_calls_are_written(monkeypatch):
    monkeypatch.setattr(containers, "start", lambda *a: None)
    job = make_job(Settings(model_profile={**PROFILE, "request_fields": PIN}), "label", [("A", "x", 0)], "serial")
    calls: list[dict] = []
    relay = containers.RoomContainer(None, "i", "v", None, job, {**ACCESS, "server": {"provider": "baidu"}}, calls.append).relay
    call = Call("extra")
    call.end()
    relay.note(call)
    assert relay.fields == PIN and [c["kind"] for c in calls] == ["extra"]
    assert relay.refusal(json.dumps(PIN).encode()) == "" and "was not pinned" in relay.refusal(b"{}")


def test_a_server_that_goes_on_refusing_is_no_failure_of_the_attempt(monkeypatch, tmp_path):
    """The plan of the study with a hosted model: HTTP 429 is not a reason to exclude an attempt."""
    monkeypatch.setattr(containers, "start", lambda *a: types.SimpleNamespace(remove=lambda **_: None))
    settings = Settings(model_profile=PROFILE)
    job = make_job(settings, "label", [("A", "x", 0)], "serial")

    def ends_with(error: RelayError) -> Exception:
        monkeypatch.setattr(Relay, "preflight", lambda self: (_ for _ in ()).throw(error))
        with pytest.raises(Exception) as e:
            containers.session(None, "i", "v", settings, [job], ACCESS, [tmp_path])
        return e.value

    assert isinstance(ends_with(RelayError("unreachable")), containers.RoomError)  # an attempt that does not count
    refused = ends_with(Refused("one too many"))
    assert isinstance(refused, UsageError) and str(refused) == "one too many"


def test_what_the_small_call_has_to_say_comes_to_the_screen(work, monkeypatch, capsys):
    monkeypatch.setattr(Relay, "preflight", lambda self: self._say("before it opens"))
    assert hosted(work, monkeypatch, "pilot", "--limit", "1") == 0
    work.say("in the room")  # what the harness gives to every session
    printed, said = capsys.readouterr().out, list[str]()
    assert "before it opens\n" in printed and "in the room\n" in printed
    monkeypatch.setattr(containers, "start", lambda *a: types.SimpleNamespace(remove=lambda **_: None))
    job = make_job(settings := Settings(model_profile=PROFILE), "label", [("A", "x", 0)], "serial")
    containers.RoomContainer(None, "i", "v", settings, job, ACCESS, None, said.append).relay.preflight()
    assert said == ["before it opens"]


def test_a_command_that_stops_before_the_room_opens_has_used_up_no_attempt(work, monkeypatch, capsys):
    def refuses(*_):
        raise UsageError("one too many")

    there = containers.session
    monkeypatch.setattr(containers, "session", refuses)
    assert call(work, "pilot") == 2 and "one too many" in capsys.readouterr().err
    assert rows(work, "pilot") == [] and not list((work.path / "pilot/raw").glob("*/attempt-*"))
    monkeypatch.setattr(containers, "session", there)
    assert call(work, "pilot", "--limit", "1") == 0 and rows(work, "pilot")[0]["attempt"] == 1


def test_nothing_of_the_merge_is_left_in_the_room(monkeypatch):
    room = object.__new__(containers.RoomContainer)
    room.container, room.base, done = None, "base", []
    monkeypatch.setattr(containers, "put", lambda box, folder, files: done.append((folder, sorted(files))))
    monkeypatch.setattr(containers, "sh", lambda box, command: done.append(command) or "conflicts 1.25")
    assert room.merge("theirs", "mine") == {"status": "conflicts", "seconds": 1.25}
    assert done[0] == ("/pairbench/in", ["a.patch", "b.patch"]) and done[-1] == "rm -f /pairbench/in/*"


def test_two_merges_that_disagree_are_a_harness_error(work):
    work.scored = "conflicts"
    call(work, "pilot")
    call(work, "select")
    assert call(work, "run", "--allow-few-pairs") == 2  # gives up after three in a row
    assert "disagree" in rows(work, "run")[0]["harness_error"]


def test_harness_error_is_written_down_and_run_again(work):
    work.errors = ["docker: gone"]
    assert call(work, "pilot", "--limit", "2") == 0
    first, second = rows(work, "pilot")
    assert first["harness_error"] == "docker: gone" and "passed" not in first
    assert second["key"] == first["key"] and (first["attempt"], second["attempt"]) == (1, 2)


def test_three_harness_errors_in_a_row_stop_the_command(work, capsys):
    work.errors = ["docker: gone"] * 9
    assert call(work, "pilot") == 2 and len(rows(work, "pilot")) == 3
    assert "3 harness errors in a row" in capsys.readouterr().err


@pytest.mark.parametrize("change", [["--time-limit", "100"], ["--model-label", "other"], ["--tool-arg=--x"]])
def test_other_settings_are_refused(work, capsys, change):
    call(work, "pilot", "--limit", "1")
    assert call(work, "pilot", *change) == 2
    assert "different settings" in capsys.readouterr().err


def test_run_needs_the_settings_of_the_pilot(work, capsys):
    call(work, "pilot")
    call(work, "select")
    assert call(work, "run", "--allow-few-pairs", "--time-limit", "100") == 2
    assert "options.time_limit_s" in capsys.readouterr().err


def four_features(work, left_out: list | None = None) -> None:
    """Three candidate pairs that name four features: three other pairs exist."""
    for feature in (3, 4):
        folder = work.path / "cooperbench/dataset/lib_task/task1" / f"feature{feature}"
        folder.mkdir()
        (folder / "feature.md").write_text(f"feature {feature}")
        (folder / "feature.patch").write_text("patch")
    pairs = [(TASK, 2, 4), (TASK, 1, 2), (TASK, 3, 4)]
    features = plan.usable_features(pairs, left_out or [])
    more = {"pairs": plan.of_features(pairs, features), "features": features, "left_out": left_out or []}
    (work.path / "prepared.json").write_text(json.dumps({**PREPARED, **more, "candidates": 3}))


def test_a_feature_whose_partner_was_left_out_is_still_tried(work, capsys):
    four_features(work, [{"task": TASK, "feature": 4, "reason": "answer readable", "detail": "in /lib"}])
    assert call(work, "pilot") == call(work, "select") == 0  # (2, 4) and (3, 4) are gone
    assert {r["key"][2] for r in rows(work, "pilot")} == {1, 2, 3}
    frozen = json.loads((work.path / "pairs.json").read_text())
    assert [p["features"] for p in frozen["pairs"]] == [[1, 2], [1, 3], [2, 3]]
    capsys.readouterr()
    assert call(work, "report") == 0
    text = capsys.readouterr().out
    assert "3 candidates, 1 usable, 1 tried" in text
    assert f"- {TASK}, feature 4: answer readable; in /lib" in text


def test_too_few_pairs_add_the_other_pairs_of_the_same_features(work, capsys):
    four_features(work, [{"task": "app_task/task9", "feature": 1, "reason": "unstable", "detail": "2 of 3"}])
    assert call(work, "pilot") == call(work, "select") == 0
    frozen = json.loads((work.path / "pairs.json").read_text())
    assert [p["features"] for p in frozen["pairs"]] == [[2, 4], [1, 2], [3, 4], [1, 3], [1, 4], [2, 3]]
    tried = frozen["tried"]
    assert (tried["pairs_tried"], tried["pairs_left"], tried["pairs_added"], tried["pairs_kept"]) == (3, 3, 3, 6)
    assert "3 other pairs of the same features added, 6 left" in capsys.readouterr().out
    assert call(work, "run", "--limit", "1") == call(work, "report") == 0  # six pairs are enough
    text = capsys.readouterr().out
    assert "fewer than 6, so the 3 other pairs of the same features were added: 6 left, 6 kept" in text
    assert "- app_task/task9, feature 1: unstable; 2 of 3" in text


def test_pairs_are_added_only_after_all_candidates_were_tried(work, capsys):
    four_features(work)
    assert call(work, "pilot", "--first", "2") == 0 and call(work, "select", "--first", "2") == 2
    assert "try all candidates first" in capsys.readouterr().err


def test_a_mock_run_starts_and_stops_its_own_model(work):
    seen = []
    original = containers.session

    def session(client, image, volume, settings, jobs, access, *rest):
        Relay(access, "label").preflight()  # answers, takes the key and serves the model
        seen.append(access)
        return original(client, image, volume, settings, jobs, access, *rest)

    containers.session = session  # the fixture's patch is undone afterwards
    assert call(work, "pilot", "--mock", "reference", "--limit", "1") == 0
    with pytest.raises(RelayError, match="unreachable"):
        Relay(seen[0], "label").preflight()


def test_the_pilot_tells_the_delay_of_b_once_it_is_complete(work, capsys):
    work.takes = 29.6
    call(work, "pilot", "--limit", "5")
    assert "delay" not in capsys.readouterr().out
    call(work, "pilot")
    printed = capsys.readouterr().out  # from the median as it is, not from the 30 s that are shown
    assert "a feature that passed took 30 s (median), 30 s at least; B's delay by the rule: 5 s\n" in printed
    assert "pilot complete; next: pairbench select --b-delay 5\n" in printed


def test_a_pilot_without_a_passed_run_tells_no_delay(work, capsys):
    work.passed = False
    assert call(work, "pilot") == 0
    assert "pilot complete; next: pairbench select\n" in capsys.readouterr().out


def test_the_delay_is_frozen_with_the_list(work, capsys):
    call(work, "pilot")
    assert call(work, "select", "--b-delay", "3600") == 2  # not shorter than the time limit
    assert call(work, "select") == 0 and call(work, "select", "--b-delay", "5") == 2
    assert json.loads((work.path / "pairs.json").read_text())["b_delay_s"] == 4


def test_a_line_cut_off_by_a_crash_is_kept_and_skipped(work, capsys):
    call(work, "pilot", "--limit", "1")
    with open(work.path / "pilot/results.jsonl", "ab") as f:
        f.write(b'{"key": ["pil')
    assert call(work, "pilot") == 0 and len(rows(work, "pilot")) == 6
    assert "1 unreadable line" in capsys.readouterr().out


def test_two_processes_on_one_folder_are_refused(work, capsys):
    with store.only_one(work.path):
        assert call(work, "pilot") == 2
    assert "another pairbench process" in capsys.readouterr().err


def test_mock_results_go_to_their_own_folder(work):
    assert call(work, "pilot", "--mock", "nothing") == 0
    assert not (work.path / "pilot").exists()
    assert {r["mock"] for r in rows(work, "mock/nothing/pilot")} == {"nothing"}


# ----------------------------------------------------------------------------- settings


def test_access_comes_from_the_environment_only():
    assert read_access(ENV)["model"] == ENV["AGENT_CLI_MODEL"]
    with pytest.raises(UsageError, match="AGENT_CLI_MODEL") as e:
        read_access({k: v for k, v in ENV.items() if k != "AGENT_CLI_MODEL"})
    assert not any(v in str(e.value) for v in ENV.values())
    with pytest.raises(UsageError, match="unset AGENT_CLI_LANG"):
        read_access({**ENV, "AGENT_CLI_LANG": "ko"})
    with pytest.raises(UsageError, match="never written") as e:
        check_label("abcd", {"model": "abcd"})
    assert "abcd" not in str(e.value)


@pytest.mark.parametrize("label", ["secret-model", "org", "my-secret-model-id"])
def test_a_label_must_not_hold_a_part_of_a_private_value(label):
    with pytest.raises(UsageError, match="never written"):
        check_label(label, {"model": "org/secret-model", "api_key": "secret-model-id"})
    check_label("my-model", {"model": "m", "api_key": ""})


def test_an_address_that_cannot_be_used_is_refused_without_naming_it():
    for address in ("http://host:99x99/v1", "http://:80/v1"):
        with pytest.raises(UsageError, match="no valid host and port$"):
            read_access({**ENV, "AGENT_CLI_BASE_URL": address})


# ------------------------------------------------------------------ a server from a file


HOSTED = {"base_url": "https://router.example.net/api/v1", "model": "maker/public-1214", "key_variable": "ROUTER_API_KEY"}
KEY = "sk-or-v1-fake-5b1c09e2"
PIN = {"provider": {"only": ["baidu"], "allow_fallbacks": False}, "reasoning": {"enabled": False}}


def hosted(work, monkeypatch, command="pilot", *more, answers_as="Baidu", profile=None, **server) -> int:
    """``command`` with a server file; the scripted model stands in for that server. AGENT_CLI_* names another one."""
    access = model_server({}, {**ACCESS, "api_key": KEY, "model": HOSTED["model"]}, provider=answers_as)
    monkeypatch.setenv("ROUTER_API_KEY", KEY)
    entries = {**HOSTED, "base_url": access["base_url"], "provider": "baidu", **server}
    if "url" not in work.__dict__:
        work.url = entries["base_url"]
    entries["base_url"] = work.url  # the same one again
    (work.path / "server.json").write_text(json.dumps({k: v for k, v in entries.items() if v is not None}))
    (work.path / "profile.json").write_text(json.dumps({**PROFILE, "request_fields": PIN} if profile is None else profile))
    return call(work, command, "--server", str(work.path / "server.json"), *more)


def test_a_server_from_a_file_is_used_and_its_key_is_written_nowhere(work, monkeypatch, capsys):
    for command in (["pilot"], ["select"], ["run", "--allow-few-pairs"]):
        assert (call(work, *command) if command == ["select"] else hosted(work, monkeypatch, *command)) == 0
        if command != ["select"]:
            assert (work.access["base_url"], work.access["api_key"], work.access["model"]) == (work.url, KEY, HOSTED["model"])
    assert call(work, "report") == 0
    printed = "".join(capsys.readouterr())
    assert "spent so far: $0.0000; there is no limit" in printed and "AGENT_CLI_BASE_URL" not in printed
    config = json.loads((work.path / "run/config.json").read_text())
    assert config["server"] == {**HOSTED, "base_url": work.url, "provider": "baidu"}
    assert config["options"]["model_profile"]["request_fields"] == PIN
    (check,) = costs.calls(work.path / "run/calls.jsonl")  # before the first run
    assert check["kind"] == "check" and check["provider"] == "Baidu" and check["cost"] > 0
    check_label("public-1214", work.access)  # a part of the model id, which is public here
    with pytest.raises(UsageError, match="never written"):
        check_label("x" + KEY, work.access)
    files = [p for p in work.path.rglob("*") if p.is_file()]
    for value in (KEY, *ENV.values(), "model-host.example.net"):
        assert value not in printed and not [p for p in files if p.name != "profile.json" and value.encode() in p.read_bytes()]


def test_without_the_named_key_nothing_else_is_used(work, monkeypatch, capsys):
    monkeypatch.setattr("pairbench.relay.Relay._connect", lambda *a: pytest.fail("no call may be made"))
    (work.path / "server.json").write_text(json.dumps({**HOSTED, "provider": "baidu"}))
    (work.path / "profile.json").write_text(json.dumps({**PROFILE, "request_fields": PIN}))
    monkeypatch.delenv("ROUTER_API_KEY", raising=False)  # AGENT_CLI_API_KEY is set
    assert call(work, "pilot", "--server", str(work.path / "server.json")) == 2
    assert "set ROUTER_API_KEY in the environment; no other variable is used" in capsys.readouterr().err
    monkeypatch.setenv("ROUTER_API_KEY", "sk-or-with a space")
    assert call(work, "pilot", "--server", str(work.path / "server.json")) == 2
    said = capsys.readouterr().err
    assert "ROUTER_API_KEY holds no key" in said and "sk-or" not in said
    assert call(work, "pilot") == 2  # the profile is made for a server that is not named
    assert "the model profile chooses a provider, so --server must name" in capsys.readouterr().err
    assert not work.jobs and not (work.path / "pilot").exists()


def test_a_work_folder_with_a_server_never_goes_back_to_the_environment(work, monkeypatch, capsys):
    assert hosted(work, monkeypatch, "pilot", "--limit", "1") == 0 and len(work.jobs) == 1
    (work.path / "profile.json").write_text(json.dumps(PROFILE))
    for command in (["pilot"], ["pilot", "--model-label", "other"]):
        assert call(work, *command) == 2 and len(work.jobs) == 1
        assert "used a server from a file: name it again with --server" in capsys.readouterr().err
    assert hosted(work, monkeypatch, "pilot", "--limit", "1", provider="deepinfra", profile={
        **PROFILE, "request_fields": {"provider": {"only": ["deepinfra"], "allow_fallbacks": False}}}) == 2  # fmt: skip
    said = capsys.readouterr().err
    assert "different settings (options.model_profile.request_fields.provider.only, " in said and "server.provider)" in said


@pytest.mark.parametrize(
    "change, says",
    [
        ({"api_key": KEY}, "can hold base_url, .*, and nothing else"),
        ({KEY: "OPENROUTER_API_KEY"}, "and nothing else"),
        ({"key_variable": KEY}, "name of the environment variable"),
        ({"key_variable": "AGENT_CLI_API_KEY"}, "belong to another server"),
        ({"model": ""}, "a proper value for model"),
        ({"base_url": f"https://me:{KEY}@router.example.net"}, "must not contain a user"),
        ({"base_url": "router.example.net"}, "must start with http"),
        ({"spending_limit": 0}, "spending_limit"),
        ({"spending_limit": -1}, "spending_limit"),
        ({"spending_limit": "20"}, "spending_limit"),
        ({"spending_limit": math.nan}, "spending_limit"),
        ({"spending_limit": math.inf}, "spending_limit"),
    ],
)
def test_a_server_file_that_is_wrong_is_refused_without_its_values(change, says):
    with pytest.raises(UsageError, match=says) as e:
        check_server({**HOSTED, **change})
    assert KEY not in str(e.value)
    with pytest.raises(UsageError, match="is a JSON object"):
        check_server([KEY])


@pytest.mark.parametrize(
    "fields",
    [
        None, {}, {"provider": {"only": ["baidu"]}}, {"provider": {"only": ["baidu"], "allow_fallbacks": True}},
        {"provider": {"only": ["baidu", "deepinfra"], "allow_fallbacks": False}},
        {"provider": {"order": ["baidu"], "allow_fallbacks": False}}, {"provider": "baidu"},
    ],
)  # fmt: skip
def test_a_profile_that_does_not_pin_the_expected_provider_is_refused(work, monkeypatch, capsys, fields):
    profile = PROFILE if fields is None else {**PROFILE, "request_fields": fields}
    assert hosted(work, monkeypatch, profile=profile) == 2 and not work.jobs
    assert '{"request_fields": {"provider": {"only": ["baidu"], "allow_fallbacks": false}}}' in capsys.readouterr().err


@pytest.mark.parametrize(
    "server, answers_as, says",
    [
        ({}, "DeepInfra", "an answer came from the provider DeepInfra, not from baidu"),
        ({}, "", "an answer did not say which provider it came from"),
        ({"provider": None, "spending_limit": 1}, "", "states no cost"),
        ({"model": "maker/other"}, "Baidu", "did not answer a small call (HTTP 404"),
        ({"key_variable": "ANOTHER_KEY"}, "Baidu", "refused the key (HTTP 401"),
    ],
)
def test_the_small_call_before_the_first_run_shows_what_is_wrong(work, monkeypatch, capsys, server, answers_as, says):
    monkeypatch.setenv("ANOTHER_KEY", "sk-or-v1-wrong-77aa")
    profile = PROFILE if "provider" in server else None  # without a provider nothing is pinned
    assert hosted(work, monkeypatch, answers_as=answers_as, profile=profile, **server) == 2
    said = capsys.readouterr().err
    assert says in said and KEY not in said and "wrong-77aa" not in said
    assert not work.jobs and not runner.bound(work.path / "pilot")


def test_a_provider_that_calls_itself_otherwise_can_be_named(work, monkeypatch):
    assert hosted(work, monkeypatch, "pilot", "--limit", "1", answers_as="Qianfan", provider_name="Qianfan") == 0


def test_no_run_starts_once_the_limit_is_spent(work, monkeypatch, capsys):
    """Discarded attempts have been paid for, too. The limit can be raised; everything else stays as it is."""
    work.cost, work.errors = 1.0, ["docker: x"]
    assert hosted(work, monkeypatch, spending_limit=3) == 2
    assert [bool(r["harness_error"]) for r in rows(work, "pilot")] == [True, False, False]
    said = capsys.readouterr().err
    assert "the spending limit of $3 is reached: the calls of this work folder cost $3.00" in said and "No new run starts" in said
    assert hosted(work, monkeypatch, spending_limit=3) == 2 and len(work.jobs) == 3  # nor does the small call
    assert len(costs.calls(work.path / "pilot/calls.jsonl")) == 4
    assert hosted(work, monkeypatch, spending_limit=100) == 0 and len(rows(work, "pilot")) == 7
    assert "spent so far: $3.00" in capsys.readouterr().out
    assert call(work, "select") == 0  # the comparison goes on counting where the pilot was
    assert hosted(work, monkeypatch, "run", "--allow-few-pairs", spending_limit=8) == 2 and len(rows(work, "run")) == 1


def test_a_call_without_a_stated_cost_counts_as_the_dearest_one(tmp_path):
    def written(number: int, **more) -> dict:
        return {"call": str(number), "kind": "room", "sent": True, "over": True, "status": 200, "cost": None, **more}

    def spent(*calls: dict) -> costs.Spent:
        (tmp_path / "x/calls.jsonl").unlink(missing_ok=True)
        for one in calls:
            store.append(tmp_path / "x/calls.jsonl", one)
        return costs.spent(tmp_path)

    left = [written(n, status=None) for n in range(300)]  # abandoned before an answer
    assert (spent(*left).known, spent(*left).at_most) == (0, pytest.approx(3))
    check = written(400, kind="check", cost=0.000001)  # says nothing about what the others cost
    assert spent(*left, check).at_most == pytest.approx(3.000001)
    known = [written(500, cost=0.02), written(501, cost=0.01)]
    assert spent(*left, *known).at_most == pytest.approx(0.03 + 300 * 0.02)
    assert str(spent(*left, *known)) == "$0.0300, at most about $6.0300 with 300 calls whose cost is not known"
    refused = [written(600, status=429), written(601, status=None, sent=False)]
    assert spent(*known, *refused).at_most == pytest.approx(0.03) and str(spent(*known, *refused)) == "$0.0300"
    # The harness was killed while the second one was under way.
    begun = [written(n, over=False, status=None) for n in (700, 701)]
    assert spent(*begun, written(700, cost=0.005)) == costs.Spent(0.005, 1, 0.005)


def test_small_amounts_are_not_shown_as_nothing():
    amounts = (0, 3.9e-07, 0.000712, 0.0125, 1.5, 21.17)
    assert [costs.dollars(v) for v in amounts] == ["0.0000", "0.000000390", "0.000712", "0.0125", "1.5000", "21.1700"]
    assert [costs.dollars(v, 2) for v in amounts[2:]] == ["0.000712", "0.0125", "1.50", "21.17"]
    assert str(costs.Spent(3.9e-07, 1, 3.9e-07)) == "$0.000000390, at most about $0.000000780 with 1 calls whose cost is not known"


def test_the_summary_tells_calls_with_reasoning_that_the_profile_turns_off():
    def said(reasoning: dict | None, *tokens: int | None) -> str:
        profile = {"request_fields": {"reasoning": reasoning}} if reasoning else {}
        config = {"model": "m", "options": {"model_profile": profile}, "trial": {"name": "one", "pairs": ["t:1+2"], "conditions": ["serial"]}}
        made = [{"key": ["mixed", "t", 1, 2, "serial", 1], "kind": "room", "sent": True, "status": 200, "cost": 0.001, "limited": False,
                 "reasoning": n} for n in tokens]  # fmt: skip
        return costs.summary(config, [], made, 1, [])

    off = {"enabled": False}
    assert "none of the 2 calls with token counts had reasoning tokens" in said(off, 0, 0, None)
    text = said(off, 0, 5, 7, None)
    assert "**The profile turns reasoning off, but 2 of the 3 calls with token counts had reasoning tokens, 12 in all:**" in text
    assert "t 1 2 serial 1: 2 calls." in text
    assert "but 1 of the 1 calls" in said({"effort": "none"}, 3)
    assert "reasoning off" not in said({"enabled": True}, 5) + said(None, 5)


def test_the_limit_stops_the_next_run_for_calls_of_unknown_cost(work, monkeypatch, capsys):
    assert hosted(work, monkeypatch, spending_limit=1) == 0
    for n in range(300):
        store.append(work.path / "pilot/calls.jsonl", {"call": f"x{n}", "kind": "room", "sent": True, "status": None, "cost": None})
    done = len(work.jobs)
    assert call(work, "select") == 0 and hosted(work, monkeypatch, "run", "--allow-few-pairs", spending_limit=1) == 2
    assert len(work.jobs) == done and "at most about $3.0" in capsys.readouterr().err


def test_a_reason_of_the_server_is_cleaned_before_it_is_cut(work, monkeypatch, capsys):
    """Half of a key would not be recognised any more."""
    said = "x" * 190 + KEY
    monkeypatch.setattr(mock_model.Handler, "do_POST", lambda self: self._json({"error": {"message": said}}))
    assert hosted(work, monkeypatch) == 2
    text = capsys.readouterr().err
    assert "x" * 190 + "[redacted-" in text and KEY[:6] not in text


def test_the_screen_says_which_way_the_model_server_was_named(work, capsys):
    assert call(work, "pilot", "--limit", "1") == 0
    said = capsys.readouterr().out
    assert "model server: that of AGENT_CLI_BASE_URL" in said and not [v for v in ENV.values() if v and v in said]


def test_a_report_names_the_providers_and_the_refused_calls():
    rows = [
        {"providers": {"Baidu": 5, "": 1}, "tokens": {"http_429": 2}},
        {"providers": {"Baidu": 1, "Novita": 1}, "tokens": {"http_429": 0}, "harness_error": "x"},
        {"harness_error": "docker"},
    ]
    assert report.service({}, rows) == []  # the published studies had a server of their own
    text = "\n".join(report.service({"server": {}}, rows))
    assert "Baidu 6, " in text and "Novita 1" in text and "without a name 1" in text
    assert "(HTTP 429 or 529), all attempts: 2, in 1 of 3 attempts" in text


def test_a_trial_of_the_comparison_needs_no_pilot_and_stays_apart(work, capsys):
    (work.path / "old.json").write_text(json.dumps(plan.freeze({"pairs": [{"task": TASK, "features": [1, 2]}], "b_delay_s": 4})))
    old = ["--pairs", str(work.path / "old.json")]
    trial = ["run", "--trial", "one", *old, "--pair", f"{TASK}:1+2", "--condition", "separate", "parallel"]
    assert call(work, *trial, "--limit", "1") == call(work, *trial) == 0
    assert [r["condition"] for r in rows(work, "trial-one")] == ["separate", "parallel"]
    capsys.readouterr()
    assert cli.main(["summary", "--work", str(work.path), "--trial", "one"]) == 0
    text = capsys.readouterr().out
    assert "| features passed | 2 of 2 | 2 of 2 |" in text and "| cost of 1 runs, $ | - | - |" in text  # this server states none
    assert "would cost" not in text
    assert call(work, "run", *old, "--allow-few-pairs") == call(work, *trial[:2], "../run", *trial[3:]) == 2
    assert not (work.path / "run").exists() and not (work.path / "pilot").exists()
    # Its folder in the place of the study's is refused: the configuration says that it is a trial.
    call(work, "pilot")
    call(work, "select")
    (work.path / "trial-one").rename(work.path / "run")
    capsys.readouterr()
    assert call(work, "run", "--allow-few-pairs", "--repetitions", "1") == 2 and "trial" in capsys.readouterr().err


def test_options_of_the_harness_cannot_be_overridden():
    for arg in ("--model=x", "--api-key", "-m", "--max-concurrent-turns=1", "--lock-scope=off",
                "--turn-scoping", "--no-turn-scoping", "--concurrency-contract=parallel", "--resume=x"):  # fmt: skip
        with pytest.raises(UsageError, match="set by the harness"):
            Settings(tool_args=(arg,), model_profile=PROFILE)


def test_conditions_differ_only_in_the_contract():
    settings = Settings(model_profile=PROFILE)
    people = [("A", "one", 0.0), ("B", "two", 30.0)]
    serial, parallel = (make_job(settings, "m", people, c) for c in ("serial", "parallel"))
    assert parallel["room_cmd"] == serial["room_cmd"] + ["--concurrency-contract", "parallel"]
    assert {k for k in serial if serial[k] != parallel[k]} == {"room_cmd", "parallel"}
    alone = make_job(settings, "m", people[1:], SEPARATE)
    assert alone["people"] == serial["people"][1:] and alone["room_cmd"] == serial["room_cmd"]
    text = serial["people"][0]["text"]
    assert "one" in text and "two" not in text and not any(n in text for n in ("birch", "alder"))


# ----------------------------------------------------------------------------- evaluation


class Evaluator:
    """CooperBench's functions with fixed answers."""

    def __init__(self, merge="clean", output="tests/a.py::b FAILED", control=True, passed=False, solo=True, errors=0):
        self.merge, self.output, self.control, self.passed = merge, output, control, passed
        self.solo, self.errors = solo, errors
        self.calls: list[str] = []

    def test_merged(self, *args, **kw):
        self.calls.append("merged")
        self.errors -= 1
        name = "output" if self.merge == "identical" else "test_output"  # as the real one does
        side = {"passed": self.passed, name: self.output}
        return {"apply_status": {"agent1": "applied", "agent2": "applied"},
                "error": "no container" if self.errors >= 0 else None, "both_passed": self.passed,
                "merge": {"status": self.merge, "strategy": "naive"}, "feature1": side, "feature2": side}  # fmt: skip

    def test_solo(self, repo, number, a, b, patch, **kw):
        self.calls.append(f"solo {patch}")
        side = {"passed": self.solo, "test_output": self.output}
        return {"feature1": side, "feature2": side, "both_passed": self.solo, "error": None}

    def run_patch_test(self, repo, number, feature, patch, **kw):
        self.calls.append("control" if patch is None else "alone")
        ok = self.control if patch is None else self.passed
        error = "Agent patch is empty" if patch == "\n" else None
        return {"passed": ok, "output": self.output, "error": error}


def scored(monkeypatch, evaluator, features=(1, 2), patches=("a", "b"), joined=None) -> dict:
    monkeypatch.setattr(upstream, "load_evaluator", lambda folder=None: evaluator)
    task = types.SimpleNamespace(repo="lib_task", number=1)
    settings = Settings(model_profile=PROFILE)
    condition = SEPARATE if len(features) == 2 else "alone"
    return evaluate.score(None, {}, settings, None, task, list(features), condition, list(patches), joined)


@pytest.mark.parametrize("merge", ["conflicts", "missing_input"])
def test_a_failed_merge_never_passes_even_if_the_evaluator_says_so(monkeypatch, merge):
    """The trap: without a merged tree, test_merged tests A's change alone, and that can pass."""
    evaluator = Evaluator(merge=merge, passed=True)
    result = scored(monkeypatch, evaluator)
    assert not result["passed"] and not result["merge"]["passed_as_merged"]
    assert result["merge"]["status"] == merge and evaluator.calls == ["merged"]


@pytest.mark.parametrize("solved", [True, False])
def test_the_resolved_copy_is_tested_as_one_change(monkeypatch, solved):
    evaluator = Evaluator(merge="conflicts", passed=True, solo=solved)
    result = scored(monkeypatch, evaluator, joined="whole")
    assert result["passed"] is solved and not result["merge"]["passed_as_merged"]
    assert evaluator.calls == ["merged", "solo whole"]


@pytest.mark.parametrize("merge", ["clean", "identical"])
@pytest.mark.parametrize("passed", [True, False])
def test_the_merged_copy_is_tested_like_the_code_of_a_shared_room(monkeypatch, merge, passed):
    """What test_merged says about the tests does not count: it cannot apply changes of binary files."""
    evaluator = Evaluator(merge=merge, passed=not passed, solo=passed)
    result = scored(monkeypatch, evaluator, joined="whole")
    assert result["passed"] is result["merge"]["passed_as_merged"] is passed
    assert evaluator.calls == ["merged", "solo whole"]


@pytest.mark.parametrize("failing", [1, 2])
@pytest.mark.parametrize("condition", [SEPARATE, "resolved", "serial", PARALLEL])
def test_a_run_with_one_of_its_two_features_does_not_pass(monkeypatch, condition, failing):
    evaluator = Evaluator(merge="conflicts" if condition == "resolved" else "clean")

    def one_fails(*args, **kw):
        sides = {f"feature{f}": {"passed": f != failing, "test_output": evaluator.output} for f in (1, 2)}
        return {"apply_status": {"agent1": "applied"}, "merge": {"status": evaluator.merge}, "error": None, **sides}

    evaluator.test_merged = evaluator.test_solo = one_fails
    monkeypatch.setattr(upstream, "load_evaluator", lambda folder=None: evaluator)
    if separate := condition in (SEPARATE, "resolved"):
        condition = SEPARATE
    patches, joined = (["a", "b"], "whole") if separate else (["a"], None)
    task, settings = types.SimpleNamespace(repo="lib_task", number=1), Settings(model_profile=PROFILE)
    result = evaluate.score(None, {}, settings, None, task, [1, 2], condition, patches, joined)
    assert result["passed"] is False and [t["passed"] for t in result["tests"]] == [failing != 1, failing != 2]
    assert not separate or result["merge"]["passed_as_merged"] is False


def test_an_evaluation_error_is_scored_again(monkeypatch):
    evaluator = Evaluator(passed=True, errors=2)
    result = scored(monkeypatch, evaluator, joined="whole")
    assert result["passed"] and result["tries"] == 3 and evaluator.calls == ["merged"] * 3 + ["solo whole"]
    with pytest.raises(evaluate.EvaluationError, match="no container"):
        scored(monkeypatch, Evaluator(passed=True, errors=3))


def test_docker_trouble_while_scoring_is_an_evaluation_error(monkeypatch):
    evaluator = Evaluator()

    def stalled(*args, **kw):
        evaluator.calls.append("merged")
        raise requests.exceptions.ReadTimeout("timed out")

    evaluator.test_merged = stalled
    with pytest.raises(evaluate.EvaluationError, match="docker: ReadTimeout: timed out"):
        scored(monkeypatch, evaluator)
    assert evaluator.calls == ["merged"] * 3


def test_docker_trouble_is_told_without_a_traceback(work, monkeypatch, capsys):
    def stalled(*args, **kw):
        raise requests.exceptions.ReadTimeout("timed out")

    monkeypatch.setattr(containers, "leftovers", stalled)
    assert call(work, "pilot") == 2
    assert capsys.readouterr().err.startswith("pairbench: docker: ReadTimeout: timed out")


@pytest.mark.parametrize("control", [True, False])
def test_tests_that_did_not_end_in_time_are_checked_with_the_reference_solution(monkeypatch, control):
    """The change may hang, or the machine may be too slow today."""
    evaluator = Evaluator(control=control)
    run_patch_test = evaluator.run_patch_test

    def slow(*args, **kw):
        evaluate._backend.timed_out |= args[3] is not None
        return run_patch_test(*args, **kw)

    evaluator.run_patch_test = slow
    if control:
        result = scored(monkeypatch, evaluator, (1,), ("a",))
        assert result["timed_out"] and result["tests"][0]["control_passed"] and not result["passed"]
    else:
        with pytest.raises(evaluate.EvaluationError, match="reference solution of feature 1 fails"):
            scored(monkeypatch, evaluator, (1,), ("a",))


def test_a_container_that_cannot_be_set_up_is_removed(monkeypatch):
    theirs = types.SimpleNamespace(DockerExecResult=None, DockerSandbox=object)
    for name in ("cooperbench", "cooperbench.eval", "cooperbench.eval.backends"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setitem(sys.modules, "cooperbench.eval.backends.docker", theirs)
    removed = []
    box = types.SimpleNamespace(remove=lambda **kw: removed.append(kw))

    def broken(*args, **kw):
        raise requests.exceptions.ConnectionError("gone")

    monkeypatch.setattr(containers, "connect", lambda *a: None)
    monkeypatch.setattr(containers, "start", lambda *a, **kw: box)
    monkeypatch.setattr(containers, "sh", broken)
    backend = evaluate.Backend(None, {"i": "sha256:1"}, Settings(model_profile=PROFILE))
    with pytest.raises(requests.exceptions.ConnectionError):
        backend.create_sandbox("i")
    assert removed == [{"force": True, "v": True}]


def installer(tmp_path, *command: str, fails: bool = False) -> tuple[int, str, str]:
    """Run the stand-in for an installer; the real one is a script that prints its environment."""
    shim, real = tmp_path / "shim", tmp_path / "real"
    for folder in (shim, real):
        folder.mkdir(exist_ok=True)
    for name in ("pip", "uv"):
        (shim / name).write_text(evaluate._INSTALLER.replace(evaluate.OFFLINE_DIR, str(shim)))
        (real / name).write_text(f"#!/bin/sh\necho real $0; env\nexit {int(fails)}\n")
        (shim / name).chmod(0o755)
        (real / name).chmod(0o755)
    done = subprocess.run(command, capture_output=True, text=True, env={"PATH": f"{shim}:{real}:{os.environ['PATH']}"})
    log = shim / "log"
    return done.returncode, done.stdout, log.read_text() if log.exists() else ""


def test_an_installer_uses_what_is_there_and_its_failure_does_not_stop_the_tests(tmp_path):
    for name in ("pip", "uv"):
        code, printed, log = installer(tmp_path, name, "install", "x")
        assert code == 0 and "real" in printed and log == ""
        assert {"PIP_NO_INDEX=1", "UV_OFFLINE=1"} <= set(printed.splitlines())
    assert installer(tmp_path, "pip", "uninstall", "-y", "x")[::2] == (0, "skipped: pip uninstall -y x\n")
    code, _, log = installer(tmp_path, "uv", "pip", "install", "y", fails=True)
    assert code == 0 and log.splitlines()[-1] == "failed: uv pip install y"


def test_tests_that_never_ran_are_checked_with_the_reference_solution(monkeypatch):
    broken_patch = scored(monkeypatch, Evaluator(output="", control=True, solo=False), joined="whole")
    assert not broken_patch["passed"] and broken_patch["tests"][0]["control_passed"]
    with pytest.raises(evaluate.EvaluationError, match="reference solution of feature 1 fails"):
        scored(monkeypatch, Evaluator(output="", control=False, solo=False), joined="whole")


class Sandbox:
    """Two attempts of an installation step: as it was, and without the project's packages."""

    def __init__(self, *outputs: str) -> None:
        self.outputs, self.commands, self._container = list(outputs), [], None

    def exec(self, *args):
        self.commands.append(args[-1].rpartition("&& ")[2])
        output = self.outputs.pop(0)
        return types.SimpleNamespace(returncode=int(output == "broken"), stdout_read=lambda: output)

    def terminate(self): ...


STEP = "failed: pip install -e ."
FAILS, FAILS_ALONE = f"error\noffline: {STEP}\n", f"offline: {STEP} --no-deps\n"


def build_check(monkeypatch, *outputs: str, line=STEP, usual=(), merge=None) -> tuple[dict, Sandbox]:
    sandbox = Sandbox(*outputs)
    monkeypatch.setattr(evaluate.Backend, "create_sandbox", lambda self, *a: sandbox)
    monkeypatch.setattr(evaluate, "as_scored", lambda patch: patch)
    monkeypatch.setattr(containers, "put", lambda *a: None)
    tests = [{"feature": f, "passed": True, "state": testoutput.RAN} for f in (1, 2)]
    scored = {"installs": [line], "tests": tests, "passed": True, "merge": merge}
    task = types.SimpleNamespace(image="img")
    builds.check(None, {}, Settings(model_profile=PROFILE), task, "change", scored, set(usual))
    return scored, sandbox


@pytest.mark.parametrize("why", ["x.c:3: error: expected ';'\n", "SyntaxError: invalid syntax\n", "RuntimeError: no\n"])
def test_a_build_that_fails_fails_all_features(monkeypatch, why):
    scored, sandbox = build_check(monkeypatch, FAILS, why + FAILS_ALONE, merge={"passed_as_merged": True})
    assert sandbox.commands == ["pip install -e . 2>&1", "pip install -e . --no-deps 2>&1"]
    assert not scored["passed"] and not scored["merge"]["passed_as_merged"]
    assert {(t["passed"], t["state"]) for t in scored["tests"]} == {(False, builds.BUILD)}
    assert scored["installs"] == [{"what": STEP, "usual": False, "why": builds.BUILD}]


def test_a_package_that_is_not_there_leaves_the_verdict_to_the_tests(monkeypatch):
    scored, _ = build_check(monkeypatch, FAILS, "Successfully installed\n")
    assert scored["passed"] and scored["installs"][0]["why"] == builds.PACKAGE


def test_what_is_usual_is_not_tried_again(monkeypatch):
    for line, usual in ((STEP, [STEP]), ("skipped: pip uninstall -y x", [])):
        scored, sandbox = build_check(monkeypatch, line=line, usual=usual)
        assert scored["passed"] and not sandbox.commands and scored["installs"][0]["why"] == ""


@pytest.mark.parametrize(
    "outputs, line, says",
    [
        ([FAILS, "ModuleNotFoundError: No module named 'x'\n" + FAILS_ALONE], STEP, "a new requirement, or a mistake"),
        (["Successfully installed\n"], STEP, "it works when it is repeated"),
        (["offline: failed: pip install x\n"], "failed: pip install x", "does not install the project"),
        (["broken"], STEP, "could not be repeated"),
        ([], "not known: the container was gone", "not known: the container was gone"),
    ],
)
def test_a_step_that_failed_for_no_known_reason_is_named_in_a_harness_error(monkeypatch, outputs, line, says):
    with pytest.raises(evaluate.EvaluationError) as error:
        build_check(monkeypatch, *outputs, line=line)
    assert says in str(error.value) and line.removeprefix("failed: ") in str(error.value)


def test_a_change_that_does_not_build_is_a_counted_run_that_failed(work, monkeypatch):
    work.why = builds.BUILD
    assert call(work, "pilot") == 0  # each feature fails its first run
    assert [(r["passed"], r["harness_error"], r["tests"][0]["state"]) for r in rows(work, "pilot")] == [(False, "", builds.BUILD)] * 2


@pytest.mark.parametrize("last", ["## Your turn\nClose what `## Open Items` still lists for (alder).", ""])
def test_the_scripted_model_finds_the_open_requests_wherever_they_stand(last):
    items = '## Open Items - close them\n[u-2] (birch) "Please"\n'
    other = '## Notes\n[u-1] (alder) "Please"\n'
    for text in (other + items + last, items + other + last, last + "\n" + items + other):
        assert mock_model.open_requests([{"role": "user", "content": text}]) == [("u-2", "birch", 'Please"')], text


def test_an_empty_patch_is_a_failed_feature(monkeypatch):
    assert scored(monkeypatch, Evaluator(), (1,), ("",))["passed"] is False


def test_lock_waits_and_refused_writes_are_counted(tmp_path):
    folder = tmp_path / "room-1/sessions/s"
    folder.mkdir(parents=True)
    lines = [{"event": "lock", "wait_ms": 0.1}, {"event": "lock", "wait_ms": 250},
             {"event": "stale_write", "reason": "changed"}]  # fmt: skip
    (folder / "concurrency.jsonl").write_text("\n".join(map(json.dumps, lines)))
    assert collect.concurrency(tmp_path) == {
        "refused_writes": {"changed": 1}, "locks": 2, "lock_waits": 1,
        "lock_wait_ms": 250.1, "lock_wait_max_ms": 250.0,
    }  # fmt: skip


CHECK = types.SimpleNamespace(image="img:task1", id=TASK, repo="lib_task", number=1)
OLD, NEW = "tests/t.py::test_old", "tests/t.py::test_new"


def printed(**passed: bool) -> str:
    names = {"old": OLD, "new": NEW}
    return "\n".join(f"{names.get(n, n)} {'PASSED' if good else 'FAILED'}  [ 50%]" for n, good in passed.items())


def checked(monkeypatch, tests, found=None, copies=None) -> list[dict]:
    """``tests(feature, change, run)`` stands in for the hidden tests and says what each did."""
    runs: Counter = Counter()

    def trial(client, images, settings, dataset, task, feature, patch):
        runs[feature, patch] += 1
        change = {None: "solution", evaluate.NOTHING: "nothing"}.get(patch, patch)
        result = tests(feature, change, runs[feature, patch])
        return {"passed": all(result.values()), "output": printed(**result), "installs": [f"failed: pip {change}"]}

    found = {"answers": {}, "blocks": [], "copies": copies or {}, **(found or {})}
    monkeypatch.setattr(hiding, "look", lambda *a: found)
    monkeypatch.setattr(evaluate, "trial", trial)
    result = hiding.check(None, {"img:task1": "x"}, "v", Settings(model_profile=PROFILE), None, CHECK, [1, 2])
    assert all(seen["installs"] == ["failed: pip solution"] for seen in result["seen"].values())
    return [{k: v for k, v in e.items() if k not in ("detail", "output")} for e in result["left_out"]]


def test_a_feature_is_used_if_its_tests_need_the_solution_and_pass_with_it(monkeypatch):
    assert checked(monkeypatch, lambda feature, change, run: {"old": True, "new": change == "solution"}) == []


def test_a_copy_that_solves_the_feature_but_breaks_another_test_holds_the_answer(monkeypatch):
    """Judged test by test: the run as a whole fails with such a copy."""

    def tests(feature, change, run):
        if change == "newer release":
            return {"old": False, "new": feature == 1}
        return {"old": change != "older release", "new": change == "solution"}

    copies = {"/old": "older release", "/same": "", "/tool/lib": "newer release"}
    assert checked(monkeypatch, tests, copies=copies) == [
        {"feature": 1, "reason": "answer readable", "place": "/tool/lib", "share": 1.0}
    ]


def test_a_copy_that_makes_some_of_the_tests_pass_is_enough(monkeypatch):
    def tests(feature, change, run):
        return {"old": True, "new": change == "solution", "x::other": change != "nothing" and feature == 2}

    assert checked(monkeypatch, tests, copies={"/lib": "copy"})[-1] == {
        "feature": 2, "reason": "answer readable", "place": "/lib", "share": 0.5
    }  # fmt: skip


def test_reasons_are_told_apart(monkeypatch):
    def tests(feature, change, run):
        if change == "solution":
            return {"old": True, "new": feature == 1 and run != 2}
        return {"old": True, "new": False}

    assert checked(monkeypatch, tests) == [
        {"feature": 1, "reason": "unstable", "tests": [NEW]},
        {"feature": 2, "reason": "fails without a network", "tests": [NEW]},
    ]


@pytest.mark.parametrize("lucky", [1, 3])
def test_a_feature_whose_tests_pass_without_a_solution_is_not_used(monkeypatch, lucky):
    def tests(feature, change, run):
        return {"new": change == "solution" or (feature == 1 and run <= lucky)}

    assert checked(monkeypatch, tests) == [{"feature": 1, "reason": "passes without a solution"}]


def test_a_feature_that_is_known_to_be_unstable_stays_out_whatever_three_runs_say(monkeypatch, tmp_path):
    def tests(feature, change, run):
        return {"new": change == "solution"}

    known = tmp_path / "known.json"
    known.write_text(json.dumps([{"task": TASK, "feature": f, "why": "map order", "evidence": "17 of 20"} for f in (2, 9)]))
    monkeypatch.setattr(hiding, "KNOWN_UNSTABLE", known)
    assert checked(monkeypatch, tests) == [{"feature": 2, "reason": "unstable", "evidence": "17 of 20"}]


def test_the_file_of_unstable_features_can_be_used():
    (entry,) = hiding.known_unstable("go_chi_task/task56").values()
    assert entry["reason"] == hiding.UNSTABLE and "map" in entry["detail"] and entry["evidence"]


def test_what_a_test_run_showed_is_kept_with_the_verdict(monkeypatch):
    """Which kind of failure it was on the starting state, and what a failed reference run printed."""
    outputs = {(None, 1): printed(old=True, new=True), (evaluate.NOTHING, 1): "FAIL\tx/y [build failed]",
               (None, 2): "nothing at all"}  # fmt: skip

    def trial(client, images, settings, dataset, task, feature, patch):
        return {"passed": patch is None and feature == 1, "output": outputs[patch, feature], "installs": []}

    monkeypatch.setattr(hiding, "look", lambda *a: {"answers": {}, "blocks": [], "copies": {}})
    monkeypatch.setattr(evaluate, "trial", trial)
    result = hiding.check(None, {"img:task1": "x"}, "v", Settings(model_profile=PROFILE), None, CHECK, [1, 2])
    (left_out,), seen = result["left_out"], result["seen"]
    assert (left_out["feature"], left_out["reason"], left_out["output"]) == (2, hiding.NO_TEST, "nothing at all")
    assert hiding.in_words(seen["1"]) == "with its solution 2 passed, 0 failed; on the starting state tests could not start"
    assert hiding.in_words(seen["2"]) == "with its solution no test result could be read; on the starting state not tried"
    assert hiding.starting_states({TASK: seen}, [(TASK, 1)]) == [["- starting state: tests could not start", 1, "-"]]


def test_no_test_that_needs_the_solution_is_an_error(monkeypatch):
    def trial(client, images, settings, dataset, task, feature, patch):
        return {"passed": patch is None, "output": printed(old=True), "installs": []}

    monkeypatch.setattr(hiding, "look", lambda *a: {"answers": {}, "blocks": [], "copies": {}})
    monkeypatch.setattr(evaluate, "trial", trial)
    with pytest.raises(evaluate.EvaluationError, match="no test is known that needs the solution"):
        hiding.check(None, {"img:task1": "x"}, "v", Settings(model_profile=PROFILE), None, CHECK, [1])


def test_an_answer_that_the_search_finds_costs_its_feature(monkeypatch):
    form = {"share": 0.1, "own": 0.0, "place": "/x.py"}
    size = {"same": 80, "alike": 80}
    block = {"text": "solution 2", "block": 0, "size": size, "same": {**form, "share": 0.9}, "alike": form}
    known = {"text": "solution 1", "block": 0, "size": size, "same": {**form, "share": 1.0, "own": 0.7}, "alike": form}

    def tests(feature, change, run):
        return {"new": change == "solution"}

    readable = {"reason": "answer readable", "place": "/x.py"}
    assert checked(monkeypatch, tests, {"blocks": [block, known]}) == [{"feature": 2, **readable, "share": 0.9}]
    lines = {"solution 2": {"share": 0.6, "place": "/x.py"}, "tests 1": {"share": 0.4, "place": "/y.py"}}
    assert checked(monkeypatch, tests, {"answers": lines}) == [{"feature": 2, **readable, "share": 0.6}]


def test_trouble_with_docker_leaves_no_feature_out(monkeypatch):
    outcomes = iter(["no container", None, "no container", "no container", "no container"])

    def run_patch_test(*args, **kw):
        error = next(outcomes)
        return {"passed": error is None, "output": "", "error": error}

    monkeypatch.setattr(upstream, "load_evaluator", lambda: types.SimpleNamespace(run_patch_test=run_patch_test))
    settings = Settings(model_profile=PROFILE)
    assert evaluate.trial(None, {}, settings, None, CHECK, 1, None)["passed"]  # the second try
    with pytest.raises(evaluate.EvaluationError, match="no container"):
        evaluate.trial(None, {}, settings, None, CHECK, 1, None)


def test_a_change_that_holds_the_real_key_is_never_saved_or_tested(tmp_path, monkeypatch):
    monkeypatch.setattr(containers, "sh", lambda *a: "tree")
    for key, stops in (("sk-real-key-123", True), ("EMPTY", False)):
        room = object.__new__(containers.RoomContainer)
        room.container, room.access, room.before = None, {"api_key": key}, "tree"
        room.patch_is_utf8 = room.patch_saved_as_is = True
        monkeypatch.setattr(containers, "sh_bytes", lambda *a, key=key: f"+x = {key}\n".encode())
        if stops:
            with pytest.raises(containers.RoomError) as error:
                room.patch(tmp_path / "room", "patch.diff")
            assert key not in str(error.value) and not (tmp_path / "room").exists()
        else:
            assert room.patch(tmp_path / "room", "patch.diff") == f"+x = {key}\n"


def test_a_row_holds_the_command_the_delay_of_the_way_and_new_packages(work, capsys):
    assert call(work, "pilot") == call(work, "select") == call(work, "run", "--allow-few-pairs", "--repetitions", "1") == 0
    for row in rows(work, "run"):
        assert len(row["commands"]) == len(row["way_ms"]) == (2 if row["condition"] == SEPARATE else 1)
        assert all(c.split()[1] == "web" and "--concurrency-metrics" in c for c in row["commands"])
        assert ("--concurrency-contract parallel" in row["commands"][0]) is (row["condition"] == PARALLEL)
        assert row["evaluation"]["installs"] == [
            {"what": "failed: pip install new", "usual": False, "why": builds.PACKAGE},
            {"what": "failed: pip install usual", "usual": True, "why": ""},
        ]  # fmt: skip
    assert "parallel: /opt/pairbench-tool/venv/bin/agent-cli web" in capsys.readouterr().out
