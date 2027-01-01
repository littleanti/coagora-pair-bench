"""``pairbench mixed``: the whole path with a stand-in for the tool, the bookkeeping, and the statistics."""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from local import ACCESS, FAKE_ROOM, PROFILE, drive, job_for, model_server
from test_runner import PREPARED, TASK

from pairbench import (
    audit, cli, clock, collect, containers, costs, evaluate, mixed, mixed_report, plan, questions, runner, stats, store, studies, upstream,
)  # fmt: skip
from pairbench.inroom.driver import Changes, HarnessError, Watcher
from pairbench.relay import Call
from pairbench.settings import Settings, UsageError

FAKE_TOOL = Path(__file__).with_name("fake_tool.py")
REAL_TOOL = os.environ.get("PAIRBENCH_TOOL")
WHERE = "src/other.py"


def sh(command: str, folder: Path) -> str:
    return subprocess.run(["sh", "-c", command], cwd=folder, check=True, capture_output=True, text=True).stdout


def patch_for(name: str) -> str:
    return (
        f"diff --git a/src/{name}.py b/src/{name}.py\n--- a/src/{name}.py\n+++ b/src/{name}.py\n"
        f"@@ -1 +1,2 @@\n def {name}_function(): pass\n+feature = '{name}'\n"
    )


@pytest.fixture
def work(tmp_path, monkeypatch):
    """A prepared work folder; the rooms run on this machine with ``fake_tool.py``."""
    task = tmp_path / "work/cooperbench/dataset/lib_task/task1"
    for feature, name in ((1, "one"), (2, "two")):
        (task / f"feature{feature}").mkdir(parents=True)
        (task / f"feature{feature}/feature.md").write_text(f"feature {name}")
        (task / f"feature{feature}/feature.patch").write_text(patch_for(name))
    (task / "combined.patch").write_text("")
    (tmp_path / "work/prepared.json").write_text(json.dumps(PREPARED))
    frozen = plan.freeze({"pairs": [{"task": TASK, "features": [1, 2]}], "b_delay_s": 40})
    (tmp_path / "work/pairs.json").write_text(json.dumps(frozen))
    start = tmp_path / "start"
    (start / "src").mkdir(parents=True)
    for name in ("one", "two"):
        (start / f"src/{name}.py").write_text(f"def {name}_function(): pass\n")
    (start / WHERE).write_text("class Elsewhere: pass\n")
    sh("git init -q && git add -A && git -c user.name=x -c user.email=x@x commit -qm start", start)
    state = SimpleNamespace(path=tmp_path / "work", rooms=0, jobs=[], env={}, scored=[], tool=[sys.executable, str(FAKE_TOOL)])

    def session(client, image, volume, settings, jobs, access, keep, as_scored, log, say):
        (job,), (folder,) = jobs, keep
        state.jobs.append(json.loads(json.dumps(job)))
        state.rooms += 1
        here = tmp_path / f"room-{state.rooms}"
        here.mkdir()
        sh(f"git clone -q {start} repo", here)
        job["room_cmd"] = [*state.tool, *job["room_cmd"][1:]]
        job.update(cwd=str(here / "repo"), out=str(folder), rest_s=5)
        job["env"] |= {"HOME": str(here / "home"), "AGENT_CLI_SESSIONS_DIR": str(folder / "sessions"), **state.env}
        job["hold_s"] = {"always": 0.3, "jobs": 2, "unanswered": 3}
        kept = {"patch_is_utf8": True, "patch_saved_as_is": True}
        result = {**drive(here, job, access, go_after=0.7 if state.tool[0] == sys.executable else 8, log=log), **kept}
        return containers.Outcome([result], [sh("git add -A ':!.agent-cli' && git diff --cached", here / "repo")])

    def score(client, images, settings, dataset, task, features, condition, patches, joined):
        state.scored.append(condition)
        names = {1: "one", 2: "two", 3: "three"}
        tests = [{"feature": f, "passed": f"feature = '{names[f]}'" in patches[0], "state": "tests ran", "output": ""}
                 for f in features]  # fmt: skip
        return {"tests": tests, "passed": all(t["passed"] for t in tests), "merge": None, "timed_out": False,
                "seconds": 1, "tries": 1, "installs": []}  # fmt: skip

    def read_state(client, options):
        return lambda image: questions.starting_state(lambda command: sh(command, start).encode(), str(start))

    monkeypatch.setattr(containers, "session", session)
    monkeypatch.setattr(containers, "connect", lambda: None)
    monkeypatch.setattr(containers, "leftovers", lambda client, work_id: [])
    monkeypatch.setattr(mixed, "read_state", read_state)
    monkeypatch.setattr(evaluate, "score", score)
    monkeypatch.setattr(upstream, "verify", lambda folder: None)
    monkeypatch.setattr(upstream, "load_evaluator", lambda folder=None: None)
    monkeypatch.setattr(upstream.Task, "image", "img:task1")
    monkeypatch.setattr(clock, "MOCK_CHECK_S", 0)
    monkeypatch.setattr(runner, "GIVE_UP_AFTER", 1)
    monkeypatch.setattr(mixed, "BEFORE_B_S", -3)  # B comes after 1 s here
    return state


def call(work, *command: str) -> int:
    return cli.main(["mixed", *command, "--work", str(work.path), "--mock", "reference"])


#: The scripted model works for 3 s on a feature. D asks when both are there in every condition.
QUICK = ("run", "--allow-few-pairs", "--repetitions", "1", "--b-delay", "1", "--c-delay", "1.6", "--d-delay", "8")


def make(work) -> None:
    source = work.path / "pairs.json"
    assert call(work, "questions", "--pairs", str(source)) == 0


def rows(work) -> list[dict]:
    return store.read(work.path / "mock/reference/mixed/results.jsonl")[0]


@pytest.mark.parametrize(
    "tool",
    ["stand-in", pytest.param("real", marks=pytest.mark.skipif(not REAL_TOOL, reason="set PAIRBENCH_TOOL"))],
)
def test_the_whole_path_in_all_conditions(work, capsys, tool):
    """With the real tool (opt-in) it needs a build that has ``join``."""
    if tool == "real":
        work.tool = [REAL_TOOL]
    make(work)
    frozen = json.loads((work.path / "mock/reference/mixed/questions.json").read_text())
    assert frozen["pairs"] == [
        {"task": TASK, "features": [1, 2], "question": {"kind": "class", "name": "Elsewhere", "path": WHERE, "of": 1}}
    ]
    assert call(work, *QUICK[:1], *QUICK[2:]) == 2  # one pair is too few
    assert call(work, *QUICK, "--limit", "1") == 0 and call(work, "audit") == 2
    assert "4 runs are missing; the second reading begins when all are done" in capsys.readouterr().err
    capsys.readouterr()
    assert call(work, *QUICK) == 0 and "all runs done; next: pairbench mixed audit" in capsys.readouterr().out
    by = {r["condition"]: r for r in rows(work)}
    assert list(by) == ["serial-late", "serial", "parallel", "choice", "serial-load"]
    assert work.scored == ["serial", "serial", "parallel", "parallel", "serial"]  # what the evaluation knows
    for row in by.values():
        assert row["harness_error"] == "" and row["passed"], row
        assert {r: p["stop_reason"] for r, p in row["people"].items()} == dict.fromkeys("ABCD", "finished")
        c, d = row["asked"]["C"], row["asked"]["D"]
        assert c["right"] and c["strict"] and d["right"] and d["strict"], row["asked"]
        assert 0 < c["seen_s"] <= c["answered_s"] and c["seen_with_calls_s"] <= c["seen_s"]
        assert c["during_work"] and 0 <= c["read_s"] <= c["first_token_s"] <= c["answered_s"] + 0.1
        assert tool == "real" or row["early_speed"] == pytest.approx(100, rel=0.01)
        assert set(row["off_s"]) == {"B", "C", "D"}
    late, serial, parallel, choice, loaded = by.values()
    assert [r["early_answers"] for r in by.values()] == [False, True, True, True, True]
    assert loaded["b_joined_a_turn"] and loaded["join"] is None
    assert [("load" in r) for r in by.values()] == [False, False, False, False, True]
    assert loaded["load"]["calls"] > 3 and loaded["load"]["failed"] == 0 and loaded["load"]["output"] > 0
    assert loaded["tokens"]["calls"] == serial["tokens"]["calls"] == 8  # the room's own
    if tool != "real":
        assert parallel["call_overlap"] > 0.2 and serial["speed"] == pytest.approx(100, rel=0.01)
    assert serial["join"] is parallel["join"] is None
    assert serial["b_joined_a_turn"] and choice["b_joined_a_turn"] and not parallel["b_joined_a_turn"]
    assert choice["join"] == {
        "by": "B", "turn": choice["people"]["A"]["turn"], "status": 200, "accepted": True, "detail": "",
        "read_by_that_turn": True,
    }  # fmt: skip
    # C waits for the work of A and B, or for the running step of A's, or not at all in a turn of its own.
    waits = [r["asked"]["C"]["answered_s"] for r in (late, serial, loaded, parallel, choice)]
    assert waits[0] > 3.5 > max(waits[1:3]) and min(waits[1:3]) > max(waits[3:]) + 0.3, waits
    for row in (late, serial):
        assert row["b_joined_a_turn"] and not row["asked"]["C"]["own_turn"] and row["asked"]["C"]["edits"] is None
        assert not row["asked"]["C"]["shared_answer"]
    assert choice["asked"]["C"]["own_turn"] and choice["asked"]["C"]["edits"] == 0
    if tool != "real":  # whose shell commands wait for each other in every condition
        # One after the other in A's turn, side by side in two turns.
        assert choice["both_finished_s"] > parallel["both_finished_s"] + 1

    # The jobs differ in one thing each.
    late_job, first, second, third, fourth = work.jobs
    assert not any("refused_counts" in job for job in work.jobs)  # refused calls are no result in this study
    assert late_job.pop("room_cmd") == [*first["room_cmd"], "--early-answers", "off"]
    assert late_job == {k: v for k, v in first.items() if k != "room_cmd"}
    assert fourth.pop("load") == f"{TASK} 1+2" and fourth == first
    assert third["people"][1].pop("join") == "A" and third == second and second["people"] == first["people"]
    assert second["room_cmd"] == [*first["room_cmd"], "--concurrency-contract", "parallel"]
    assert [(p["role"], p["name"], p["delay_s"]) for p in first["people"]] == [
        ("A", "alder", 0.0), ("B", "birch", 1.0), ("C", "cedar", 1.6), ("D", "dogwood", 8.0),
    ]  # fmt: skip

    raw = work.path / "mock/reference/mixed/raw/mixed_lib_task-task1_1_2_choice_1/attempt-1"
    kept = json.loads((raw / "answers.json").read_text())
    assert kept["C"]["answer"] == WHERE and kept["D"]["changed_when_answered"] == ["src/one.py", "src/two.py"]
    capsys.readouterr()
    assert call(work, "report") == 0
    text = capsys.readouterr().out
    assert "SCRIPTED MOCK MODEL" in text and "5 of 5 runs done" in text and (tool == "real" or "1 of 1 blocks, from 1 pairs" in text)
    # One pair is never enough for a difference.
    assert re.search(r"1\. .*, code question: `serial` took 0\.\d\d times as long as `serial-late` .*: no difference shown\.", text)
    assert re.search(r"3\. .*, code question: `choice` took 0\.\d\d times as long as `serial` .*: no difference shown; no direction", text)
    said = re.search(r"5\. .*, both features: `choice` took \d\.\d\d times as long as `parallel` .*", text)
    assert said and (tool == "real" or "**the other way**" in said[0])
    assert "| both features pass their tests | 1 of 1 | 1 of 1 | 1 of 1 | 1 of 1 |" in text
    assert "| B's request into A's turn was accepted | 0 of 1 | 0 of 1 | 1 of 1 | 0 of 1 |" in text
    assert re.search(r"\| sent until the model read it \| 2 \| \d+\.\d \|", text)
    assert "of the gap remains under equal load" in text or "there is no gap to split" in text
    assert "**The audit is missing,**" in text and "answer right" not in text
    assert call(work, "audit") == 0 and "8 answers to read" in capsys.readouterr().out
    assert call(work, "audit") == 2  # never written over, for somebody may have filled it in
    sheet = work.path / "mock/reference/mixed/audit.json"
    assert call(work, "report", "--audit", str(sheet)) == 2
    assert "8 answers have no verdict 'right' or 'wrong'" in capsys.readouterr().err
    sheet.write_text(sheet.read_text().replace('"verdict": ""', '"verdict": "right"'))
    assert call(work, "report", "--audit", str(sheet)) == 0
    assert "| choice | 2 | 2 | 2 | 0 | 0 |" in capsys.readouterr().out
    assert call(work, *QUICK) == 0 and len(rows(work)) == 5  # nothing left
    assert call(work, *QUICK, "--no-serial-load") == 2  # part of the configuration, as are the delays
    assert call(work, *QUICK, "--c-delay", "2") == 2
    assert call(work, *QUICK, "--tool-arg=--early-answers=off") == 2
    assert "is what serial-late differs in" in capsys.readouterr().err
    assert call(work, "questions") == 2  # not after runs exist


def hosted(work, **server) -> list[str]:
    """The options for a server that is named in a file, whose place the scripted model takes."""
    named = {"base_url": "https://router.example.net/api/v1", "model": "maker/public-1214", "key_variable": "ROUTER_API_KEY",
             "provider": "baidu", **server}  # fmt: skip
    pin = {"request_fields": {"provider": {"only": ["baidu"], "allow_fallbacks": False}}}
    (work.path / "server.json").write_text(json.dumps(named))
    (work.path / "profile.json").write_text(json.dumps({**PROFILE, **pin}))
    return ["--server", str(work.path / "server.json"), "--model-profile", str(work.path / "profile.json")]


TRIAL = ("run", "--b-delay", "1", "--c-delay", "1.6", "--d-delay", "8", "--trial", "first", "--pair", f"{TASK}:1+2")


@pytest.mark.parametrize(
    "tool",
    ["stand-in", pytest.param("real", marks=pytest.mark.skipif(not REAL_TOOL, reason="set PAIRBENCH_TOOL"))],
)
def test_a_trial_with_a_pinned_provider_and_what_it_cost(work, capsys, tool):
    """With the real tool (opt-in) it needs a build that has ``request_fields``."""
    if tool == "real":
        work.tool = [REAL_TOOL]
    make(work)
    assert call(work, *TRIAL, *hosted(work), "--condition", "serial", "serial-load") == 0
    assert "pairbench summary --trial first --runs" in capsys.readouterr().out
    folder = work.path / "mock/reference/trial-first"
    assert not (work.path / "mock/reference/mixed/results.jsonl").exists()  # the study has not begun
    serial, loaded = found = store.read(folder / "results.jsonl")[0]
    assert [r["condition"] for r in found] == ["serial", "serial-load"] and not any(r["harness_error"] for r in found), found
    calls = costs.calls(folder / "calls.jsonl")
    for row in found:
        mine = [c for c in calls if c["key"] == row["key"] and c["kind"] == "room"]
        assert row["passed"] and row["tokens"]["calls"] == len(mine) == 8
        assert row["providers"] == {"Baidu": sum(c["key"] == row["key"] and c["status"] == 200 for c in calls)}
        assert row["tokens"]["cost"] == pytest.approx(sum(c["cost"] for c in mine), abs=1e-11) and row["tokens"]["cost"] > 0
        assert row["tokens"]["cached"] == sum(c["cached"] for c in mine)
        assert {c["owner"] for c in mine} == {""} and {c["attempt"] for c in mine} == {1}  # one turn at a time
        assert all(c["first_token_s"] is not None for c in mine) or tool != "real"  # the stand-in does not stream
    extra = [c for c in calls if c["kind"] == "extra"]
    assert len(extra) == loaded["load"]["calls"] and loaded["load"]["cost"] == pytest.approx(sum(c["cost"] or 0 for c in extra), abs=1e-11)

    summary = ["summary", "--work", str(work.path), "--mock", "reference", "--trial", "first"]
    assert cli.main([*summary, "--runs", "46"]) == 0
    text = capsys.readouterr().out
    each = [sum(c["cost"] or 0 for c in calls if c["key"] == r["key"]) for r in found]
    assert "|  | serial | serial-load |" in text and "| runs that count | 1 | 1 |" in text
    assert "| features passed | 2 of 2 | 2 of 2 |" in text and "| calls, per run | 8 | 8 |" in text
    assert 0 < each[0] < 0.005  # at the real prices a run costs less than a cent
    assert f"| cost of all calls, $ | {costs.dollars(each[0])} | {costs.dollars(each[1])} |" in text
    assert f"| cost of 46 runs, $ | {costs.dollars(46 * each[0], 2)} | {costs.dollars(46 * each[1], 2)} |" in text
    assert "reasoning off" not in text  # the profile says nothing about it
    assert re.search(r"\| cache share of the input \| (49\.\d|50\.0)% \|", text) and "| HTTP 429 or 529, all calls | 0 | 0 |" in text
    assert cli.main([*summary[:-1], "second"]) == 2

    # The folder of a trial belongs to its pairs, conditions and server.
    assert call(work, *TRIAL, *hosted(work), "--condition", "serial") == 2
    assert call(work, *TRIAL, "--condition", "serial", "serial-load") == 2
    assert "name it again with --server" in capsys.readouterr().err
    assert call(work, *TRIAL, *hosted(work), "--condition", "queue") == 2  # that of another study
    assert "the conditions of this study are serial-late, serial, parallel, choice, serial-load" in capsys.readouterr().err
    assert call(work, *TRIAL[:-2], *hosted(work)) == call(work, *TRIAL[:-1], "other:1+2", *hosted(work)) == 2
    assert capsys.readouterr().err.count(f"each one of: {TASK}:1+2") == 2
    assert call(work, "run", "--pair", f"{TASK}:1+2", *hosted(work)) == 2  # without --trial it would be the study


def test_a_run_answered_by_another_provider_does_not_count(work, monkeypatch, capsys):
    make(work)
    serve = runner.mock_model.serve
    monkeypatch.setattr(runner.mock_model, "serve", lambda script, port: serve({**script, "provider": "Novita"}, port))
    assert call(work, *TRIAL, *hosted(work), "--condition", "serial") == 2  # gives up, here after one
    (row,) = store.read(work.path / "mock/reference/trial-first/results.jsonl")[0]
    assert "an answer came from the provider Novita, not from baidu" in row["harness_error"] and "passed" not in row
    assert row["tokens"]["calls"] <= 2 and row["providers"].keys() == {"Novita"}  # no further call was made
    text = capsys.readouterr()
    assert "HARNESS ERROR (not counted)" in text.out and "harness errors in a row" in text.err


def test_a_tool_that_does_not_send_the_pin_makes_no_call_at_all(work):
    make(work)
    work.env = {"FAKE_UNPINNED": "1"}
    assert call(work, *TRIAL, *hosted(work), "--condition", "parallel") == 2
    (row,) = store.read(work.path / "mock/reference/trial-first/results.jsonl")[0]
    assert "a request of the room was not pinned to the provider baidu" in row["harness_error"]
    assert row["strays"] == ["a request of the room was not pinned to the provider baidu"]
    assert row["tokens"]["calls"] == 0 and not (work.path / "mock/reference/trial-first/calls.jsonl").exists()


def test_the_calls_of_all_folders_count_for_the_limit(work, capsys):
    make(work)
    assert call(work, *TRIAL, *hosted(work, spending_limit=1), "--condition", "serial") == 0
    assert "the limit is $1" in capsys.readouterr().out
    done = len(rows(work))
    assert call(work, *QUICK, *hosted(work, spending_limit=1e-6)) == 2 and len(rows(work)) == done == 0
    assert "No new run starts" in capsys.readouterr().err


def alone(work, condition="choice", mock="reference", limit=60.0, **env) -> dict:
    make(work)
    work.env = env
    frozen = json.loads((work.path / "mock/reference/mixed/questions.json").read_text())
    options = Settings(model_profile=PROFILE, time_limit_s=limit)
    delays = {"B": work.b, "C": work.b + 0.5, "D": work.b + 1}
    config = runner.make_config(PREPARED, options, "mock", mock, **mixed.fixed(frozen, delays, 1, True))
    lab = mixed.MixedLab(None, work.path / "cooperbench/dataset", PREPARED, options, "mock", runner.MOCK_ACCESS,
                         work.path / "alone", config, mock, frozen=frozen)  # fmt: skip
    return lab.attempt(("mixed", TASK, 1, 2, condition, 1), TASK, [1, 2], condition)


def test_a_request_into_a_turn_that_is_over_becomes_an_ordinary_one(work):
    work.b = 6.0  # A is done after 3 s
    row = alone(work)
    assert row["harness_error"] == "" and row["passed"], row
    assert row["join"] | {"turn": ""} == {
        "by": "B", "turn": "", "status": 409, "accepted": False, "detail": "no such open turn", "read_by_that_turn": False,
    }  # fmt: skip
    assert row["people"]["B"]["turn"] not in (None, row["people"]["A"]["turn"]) and not row["overlap"]
    assert row["b_off_s"] < 0.5


def test_a_turn_that_ends_before_it_has_read_the_request_leaves_it_to_its_sender(work):
    work.b = 1.0
    row = alone(work, FAKE_SHORT="1")
    assert row["harness_error"] == "" and row["passed"], row
    assert row["join"]["accepted"] and not row["join"]["read_by_that_turn"] and not row["b_joined_a_turn"]


def test_a_tool_that_does_not_know_join_is_a_harness_error(work):
    """It takes the message and says nothing; without this check ``choice`` would be ``parallel``."""
    work.b = 1.0
    row = alone(work, FAKE_OLD="1")
    assert row["harness_error"] == "the room took no notice of 'join': this build of the tool does not have it"
    assert "passed" not in row


def test_a_room_with_early_answers_is_not_serial_late(work):
    work.b = 1.0
    row = alone(work, "serial-late", FAKE_EARLY="1")
    assert row["harness_error"] == "the room works with early answers on" and "passed" not in row


def test_a_room_that_does_not_say_whether_early_answers_are_on_does_not_count(work, monkeypatch):
    work.b = 1.0
    monkeypatch.setattr(collect, "early_answers", lambda folder: None)
    row = alone(work, "serial")
    assert row["harness_error"] == "the room does not say whether early answers are on" and "passed" not in row


@pytest.mark.parametrize("mock, reason", [("hang", "time_limit"), ("crash", "tool_error")])
def test_work_that_never_ends_and_a_room_that_falls_over_are_results(work, mock, reason):
    work.b = 1.0
    row = alone(work, mock=mock, limit=5.0)
    assert row["harness_error"] == "" and not row["passed"], row
    assert row["people"]["A"]["stop_reason"] == row["people"]["B"]["stop_reason"] == reason
    assert row["a_finished_s"] is row["both_finished_s"] is None
    config = {**CONFIG, "options": {"time_limit_s": 5.0}, "delays_s": {"A": 0.0, "B": 1.0, "C": 1.5, "D": 2.0}}
    longest = {m: f(row, config) for m, f in mixed_report.MEASURES.items()}
    assert longest[mixed_report.BOTH] == longest["A's answer (feature 1), s"] == 5.0
    if mock == "crash":  # before C and D could ask
        assert (longest[mixed_report.C_ANSWER], longest[mixed_report.D_ANSWER]) == (3.5, 3.0)
        assert row["asked"]["C"] == {
            "answered_s": None, "right": False, "strict": False, "shared_answer": False, "read_s": None,
            "first_token_s": None, "during_work": False, "own_turn": False, "edits": None, "shell_commands": None,
            "seen_s": None, "seen_with_calls_s": None, "named_late_s": None,
        }  # fmt: skip


def test_in_a_queue_every_message_waits_until_the_one_before_is_over(work):
    work.b = 1.0  # A works until 3 s and B for 3 s more; C asks at 1.5 s and D at 2 s
    row = alone(work, "queue")
    assert row["harness_error"] == "" and row["passed"] and row["early_answers"] and work.scored == ["serial"], row
    people = row["people"]
    assert {p["stop_reason"] for p in people.values()} == {"finished"} and len({p["turn"] for p in people.values()}) == 4
    for before, after in ("AB", "BC", "CD"):
        assert 0 <= people[after]["sent_s"] - people[before]["ended_s"] < 0.5
    assert [people[r]["asked_s"] - people["A"]["sent_s"] for r in "BCD"] == pytest.approx([1.0, 1.5, 2.0], abs=0.3)
    assert set(row["off_s"]) == {*"BCD"} and max(map(abs, row["off_s"].values())) < 0.3
    for role in "CD":
        asked, waited = row["asked"][role], people[role]["sent_s"] - people[role]["asked_s"]
        assert asked["answered_s"] == pytest.approx(people[role]["named_s"] - people[role]["asked_s"], abs=0.05)
        assert 4 < waited < asked["read_s"] + 0.01 and asked["read_s"] <= asked["first_token_s"] <= asked["answered_s"] + 0.1 and asked["own_turn"] and asked["right"]
    assert row["asked"]["C"]["during_work"] and row["asked"]["D"]["during_work"] and row["overlap"] and not row["b_joined_a_turn"]
    assert row["both_finished_s"] == pytest.approx(people["B"]["ended_s"] - people["A"]["sent_s"], abs=0.01)
    (path,) = (work.path / "alone").glob("raw/*/attempt-1/answers.json")
    assert json.loads(path.read_text())["D"]["changed_when_sent"] == ["src/one.py", "src/two.py"]  # and nothing when D asked
    # It differs from `serial` in one thing.
    options = Settings(model_profile=PROFILE)
    queue, serial = (mixed.make_job(options, "m", [("A", "x", 0)], [("C", "y", 1)], c) for c in ("queue", "serial"))
    assert queue.pop("queue") is True and queue == serial


@pytest.mark.parametrize("mock, reason, detail", [("hang", "time_limit", "still in the queue"), ("crash", "tool_error", "the room process ended")])
def test_a_message_that_never_leaves_the_queue_is_a_result(work, mock, reason, detail):
    work.b = 0.0
    row = alone(work, "queue", mock=mock, limit=5.0)
    assert row["harness_error"] == "" and not row["passed"], row
    assert {p["stop_reason"] for p in row["people"].values()} == {reason}
    b = row["people"]["B"]
    assert b["asked_s"] is not None and b["sent_s"] is None and b["turn"] is None and b["detail"].startswith(detail) and row["overlap"]
    if mock == "hang":
        assert row["asked"]["C"] == {
            "answered_s": None, "right": False, "strict": False, "shared_answer": False, "read_s": None, "first_token_s": None,
            "during_work": True, "own_turn": False, "edits": None, "shell_commands": None, "seen_s": None, "seen_with_calls_s": None,
            "named_late_s": None,
        }  # fmt: skip
        config = {**CONFIG, "options": {"time_limit_s": 5.0}, "delays_s": {"A": 0.0, "B": 0.0, "C": 0.5, "D": 1.0}}
        assert [mixed_report.MEASURES[m](row, config) for m in (mixed_report.C_ANSWER, mixed_report.D_ANSWER, mixed_report.BOTH)] == [4.5, 4.0, 5.0]


def test_the_load_lasts_from_the_second_request_until_both_features_are_finished(work):
    work.b = 7.5  # so D asks at 8.5 s; A works until 3 s and B until 10.5 s
    row = alone(work, "serial-load")
    assert row["harness_error"] == "" and row["passed"], row
    (path,) = (work.path / "alone").glob("raw/*/attempt-1/load.json")
    calls = json.loads(path.read_text())
    assert calls[-1]["ended"] - calls[0]["begun"] == pytest.approx(row["both_finished_s"] - 7.5, abs=1)
    assert len(calls) == row["load"]["calls"] and row["load"]["asked"]["input"] > 2000


def test_a_room_that_falls_over_before_the_second_request_needs_no_load(work):
    work.b = 3.0
    row = alone(work, "serial-load", mock="crash")
    assert row["harness_error"] == "" and not row["passed"] and row["load"]["calls"] == 0, row
    assert row["people"]["A"]["stop_reason"] == "tool_error" and row["people"]["B"]["sent_s"] is None


def test_a_load_that_mostly_fails_is_a_harness_error(work, monkeypatch):
    work.b = 1.0

    def fails(self, text, output) -> tuple[Call, bool]:
        call = Call("extra")
        call.end("HTTP 503")
        return call, False

    monkeypatch.setattr("pairbench.load.Load._call", fails)
    row = alone(work, "serial-load")
    assert re.fullmatch(r"(\d+) of \1 extra calls failed \(HTTP 503\)", row["harness_error"]) and "passed" not in row


@pytest.mark.parametrize("failed, of, wrong", [(1, 10, False), (2, 10, True), (0, 1, False), (0, 0, True)])
def test_a_tenth_of_the_extra_calls_may_fail(failed, of, wrong):
    size = {"input": 5, "output": 5}
    calls = [{"tokens": size, "failure": "x" if n < failed else "", "cut": n == of - 1, "asked": size} for n in range(of)]
    kept, said = mixed.describe_load(calls, True)
    assert bool(said) == wrong and (kept["calls"], kept["failed"]) == (of, failed)
    assert kept["asked"]["input"] == 5 * max(of - failed - 1, 0)


@pytest.mark.parametrize("wrote, said", [(80, ""), (79, "the extra calls wrote 79 of 100 tokens")])
def test_extra_calls_that_write_too_little_are_no_load(wrote, said):
    def one(output, failure="", cut=False):
        return {"tokens": {"output": output}, "failure": failure, "cut": cut, "asked": {"input": 5, "output": 50}}

    # Neither the call that was cut off nor the one that failed says how much the model writes.
    calls = [one(50), one(wrote - 50), one(0, failure="x"), *[one(0, cut=True)] * 9]
    assert mixed.describe_load(calls, True)[1] == said
    assert mixed.describe_load(calls, True, real=False)[1] == ""


def test_questions_need_a_list_and_name_the_pairs_they_cannot_serve(work, monkeypatch, capsys):
    assert call(work, "questions") == 2  # no list in the folder of the mock
    monkeypatch.setattr(mixed, "read_state", lambda client, options: lambda image: (["src/lib.rs"], {}))
    make(work)
    assert "NO QUESTION, no Python or Go files" in capsys.readouterr().out
    assert call(work, *QUICK) == 2 and not work.jobs  # the list is empty


# --------------------------------------------------------------------- what a run says


PEOPLE = {
    "A": {"sent_s": 0.1, "ended_s": 200.0, "named_s": 199.0, "turn": "t-2", "stop_reason": "finished", "detail": "named"},
    "B": {"sent_s": 40.1, "ended_s": 300.0, "named_s": 299.0, "turn": "t-2", "stop_reason": "finished", "detail": "named"},
    "C": {"sent_s": 80.1, "ended_s": 95.0, "named_s": 90.0, "turn": "t-5", "stop_reason": "finished", "detail": "named"},
    "D": {"sent_s": 120.1, "ended_s": 130.0, "named_s": None, "turn": "t-6", "stop_reason": "finished", "detail": "turn_end"},
}
TIMES = {"A": 0.0, **mixed.DELAYS}


def people(**changes) -> dict:
    return {role: {**p, **changes.get(role, {})} for role, p in PEOPLE.items()}


def test_times_count_from_the_request_of_a_and_leave_the_questions_out():
    row: dict = {}
    assert mixed.describe_times(row, people(D={"ended_s": 900.0}), TIMES) == []
    assert (row["a_finished_s"], row["both_finished_s"], row["b_off_s"]) == (199.9, 299.9, 0.0)
    assert row["overlap"] and row["b_joined_a_turn"]
    mixed.describe_times(row, people(B={"stop_reason": "time_limit"}), TIMES)
    assert (row["a_finished_s"], row["both_finished_s"]) == (199.9, None)


@pytest.mark.parametrize("role", ["B", "C", "D"])
def test_everybody_has_to_be_on_time(role):
    late = people(**{role: {"sent_s": TIMES[role] + 0.7}})
    (trouble,) = mixed.describe_times({}, late, TIMES)
    assert trouble == f"{role}'s request came {TIMES[role] + 0.6:.1f} s after A's, not {TIMES[role]:g} s"


def test_a_room_that_ends_before_somebody_sent_is_a_result():
    row: dict = {}
    gone = {"sent_s": None, "stop_reason": "tool_error", "turn": None}
    assert mixed.describe_times(row, people(A={"stop_reason": "tool_error"}, C=gone, D=gone), TIMES) == []
    assert row["off_s"] == {"B": 0.0} and row["a_finished_s"] is None


@pytest.mark.parametrize(
    "reason, detail, cut",
    [
        ("tool_error", "LLM call failed (iter=13): 409 Client Error: Conflict for url: x", True),
        ("tool_error", "LLM call failed (iter=12): ConnectionError: closed by the server", True),
        ("tool_error", "LLM call failed (iter=1): 400 Client Error: too long", False),
        ("tool_error", "No progress: the last 10 responses produced nothing new (last: server error). Stopping.", True),
        ("tool_error", "No progress: the last 10 responses produced nothing new (last: wait refused). Stopping.", False),
        ("tool_error", "the turn ended without an answer", False),
        ("finished", "LLM call failed", False),
    ],
)
def test_a_request_that_the_model_server_cut_off_is_no_result(reason, detail, cut):
    assert mixed.was_cut_off({"stop_reason": reason, "detail": detail}) == cut


def test_the_times_of_a_message_from_the_queue_count_from_the_moment_somebody_asked():
    """C asks at 80.1 s, and the room has the question at 85.1 s."""
    late = {"C": {"asked_s": 80.1, "sent_s": 85.1}}
    row: dict = {}
    assert mixed.describe_times(row, people(**late), TIMES) == [] and row["off_s"]["C"] == 0.0
    (trouble,) = mixed.describe_times({}, people(C={"asked_s": 80.8, "sent_s": 85.1}), TIMES)
    assert trouble == "C's request came 80.7 s after A's, not 80 s"
    asked = judged(**late)["C"]
    assert (asked["answered_s"], asked["read_s"], asked["first_token_s"]) == (9.9, 5.9, 7.0)
    assert (asked["seen_s"], asked["seen_with_calls_s"]) == (5.9, 2.9)  # everybody sees what is said while the question waits
    # A and B were done between the two.
    done = {r: {"ended_s": 82.0} for r in "AB"}
    assert judged(**late, **done)["C"]["during_work"] and not judged(C={"sent_s": 85.1}, **done)["C"]["during_work"]


def step(at: float, turn: str = "t-2", **what) -> dict:
    return {"at_s": at, "turn": turn, **what}


QUESTION = {"kind": "class", "name": "Elsewhere", "path": WHERE, "of": 1}
STEPS = [
    step(5, words="Looking at src/other.py first."),  # before the question was sent
    step(81, "t-5", read="cedar"),
    step(83, "t-5", words="", call="shell", input="grep -rn Elsewhere src/other.py"),
    step(84, "t-5", done="shell", ok=True),
    step(86, words="By the way, it is in `other.py`."),  # A's turn, for everybody to see
    step(90, "t-5", words="Found.", final="`src/other.py`", answers=["cedar"]),
    step(121, "t-6", read="dogwood"),
    step(122, "t-6", words="", call="edit_file", input="{}"),
    step(123, "t-6", done="edit_file", ok=True),
    step(130, "t-6", words="", final="I do not know", answers=[]),
]
NAMES = {"A": "alder", "B": "birch", **mixed.NAMES}


def judged(steps=STEPS, looks=None, **changes) -> dict:
    kept = {"steps": steps, "looks": looks or {}}
    files = ["src/one.py", "src/two.py", WHERE]
    phases = {"C": {"read_s": 0.9, "first_token_s": 2.0}}
    return mixed.judge(people(**changes), kept, phases, NAMES, QUESTION, files)[0]


def test_what_became_of_a_question():
    asked = judged()
    assert asked["C"] == {
        "answered_s": 9.9, "right": True, "strict": True, "shared_answer": False, "read_s": 0.9, "first_token_s": 2.0,
        "during_work": True, "own_turn": True, "edits": 0, "shell_commands": 1, "seen_s": 5.9, "seen_with_calls_s": 2.9, "named_late_s": None,
    }  # fmt: skip
    # An answer that does not name the request is none; the turn of the question changed a file.
    assert asked["D"]["answered_s"] is None and not asked["D"]["right"] and asked["D"]["edits"] == 1


@pytest.mark.parametrize("done, ok, count", [
    ("edit_file×3", True, 1), ("write_file", True, 1), ("shell+edit_file×2", True, 1), ("read_file×2+shell", True, 0), ("edit_file×2", False, 0),
])  # fmt: skip
def test_a_step_with_several_edits_is_counted_too(tmp_path, done, ok, count):
    steps = [{**s, "done": done, "ok": ok} if s.get("done") == "edit_file" else s for s in STEPS]
    assert judged(steps)["D"]["edits"] == count
    # The report counts the runs of the study again that were made before this was so.
    key = ["deepseek", "a_task/task1", 1, 2, "parallel", 1]
    raw = mixed.runner.raw_folder(tmp_path, key) / "attempt-2" / "room-1"
    raw.mkdir(parents=True)
    (raw / "driver.json").write_text(json.dumps({"record": {"steps": steps}}))
    row = {"key": key, "attempt": 2, "people": people(), "asked": {"C": {"edits": None, "right": True}, "D": {"edits": 0}}}
    (again,) = mixed.recount_edits([row], tmp_path)
    assert again["asked"] == {"C": {"edits": None, "right": True}, "D": {"edits": count}} and again["recounted"] == ["D"] * count
    lost = {**row, "attempt": 3}
    assert mixed.recount_edits([dict(lost)], tmp_path) == [lost]  # nothing to count from


def test_the_report_says_that_it_counted_edits_again():
    rows = many()
    text = mixed_report.build(CONFIG, PAIRS, [], rows, {})
    assert "counted again" not in text
    rows[0]["recounted"] = ["C"]
    assert f"In 1 of {len(rows)} runs this number differs" in mixed_report.build(CONFIG, PAIRS, [], rows, {})


@pytest.mark.parametrize("at, seen", [(80.0, 5.9), (80.4, 0.3)])
def test_the_file_counts_as_seen_from_the_moment_the_question_was_sent(at, seen):
    """It was sent at 80.1 s and read at 81 s. That is in favour of ``serial``, where reading can take a minute."""
    assert judged([step(at, words="I am in src/other.py now."), *STEPS])["C"]["seen_s"] == seen


def test_one_answer_for_several_people():
    """Common in ``serial``. The files of the others' work make it wrong by the strict rule only, which decides nothing."""
    text = "Both features are in src/one.py and src/two.py. Elsewhere is defined in src/other.py."
    steps = [step(81, read="cedar"), step(121, read="dogwood"),
             step(290, words="", final=text, answers=["alder", "birch", "cedar", "dogwood"])]  # fmt: skip
    changed = {"sent": {"files": ["src/one.py"]}, "answered": {"files": ["src/one.py", "src/two.py"]}}
    asked = judged(steps, {"C": changed, "D": changed}, C={"turn": "t-2"}, D={"turn": "t-2"})
    for role in "CD":
        assert (asked[role]["right"], asked[role]["strict"], asked[role]["shared_answer"]) == (True, False, True)
        assert not asked[role]["own_turn"] and asked[role]["edits"] is None


def test_an_answer_that_named_nobody_at_first_is_timed_at_its_repeat_and_told():
    text = "`src/other.py`"
    named = step(90, "t-5", words="", final=text, answers=["cedar"])
    first = step(87.2, "t-5", words="", final=text, answers=[])
    asked = judged([first, step(88, "t-5", words="", final=text, answers=[]), named])["C"]
    assert (asked["answered_s"], asked["named_late_s"]) == (9.9, 2.8)
    for other in ({"turn": "t-2"}, {"final": "Done."}, {"answers": ["alder"]}):
        assert judged([{**first, **other}, named])["C"]["named_late_s"] is None
    assert judged([named, {**first, "at_s": 91}])["C"]["named_late_s"] is None
    assert judged([first])["C"]["named_late_s"] is judged([first])["C"]["answered_s"] is None  # never an answer


def test_the_first_answer_counts():
    again = [*STEPS, step(200, final="src/one.py, or src/other.py", words="", answers=["cedar"])]
    assert judged(again)["C"]["answered_s"] == 9.9 and judged(again)["C"]["right"]


@pytest.mark.parametrize(
    "moved, step, seconds, counts",
    [
        (0.13, 0.002, 1400, True),  # this machine: 2 ms every 30 s
        (0.13, 0.002, 1200, False),
        (0.3, 0.3, 3300, False),  # slow enough on average, but at once
        (0.3, 0.1, 3300, True),  # as far at once as any run may
        (1.7, 1.7, 3600, False),
    ],
)
def test_slow_drift_of_the_clock_counts_and_a_jump_does_not(moved, step, seconds, counts):
    lab = object.__new__(mixed.MixedLab)
    watch = SimpleNamespace(seconds=lambda: seconds, largest_step=lambda: step)
    row = {"clock_ratio": 1.0001, "clock_jump_s": moved}
    said = lab._clock_trouble(row, watch)
    assert (said == "", row["clock_drifted"], row["clock_step_s"]) == (counts, counts, step)
    fast = {"clock_ratio": 1.006, "clock_jump_s": moved}
    assert "too fast" in lab._clock_trouble(fast, SimpleNamespace(seconds=lambda: 100000, largest_step=lambda: 0.0))


def test_the_watch_tells_drift_from_a_jump(monkeypatch):
    ahead = [0.0]
    monkeypatch.setattr(clock, "read", lambda: ((now := time.monotonic()), now, ahead[0]))
    with clock.Watch() as watch:
        for ahead[0] in (0.05, 0.1, 0.15):
            watch.seen()
        assert watch.seen()["clock_jump_s"] == 0.15 and watch.largest_step() == pytest.approx(0.05)
        ahead[0] = -0.15
        watch.seen()
        assert watch.largest_step() == pytest.approx(0.3)


def test_the_screen_tells_no_time_and_no_outcome_before_the_end():
    lab = object.__new__(mixed.MixedLab)
    lab.mock, lab.config = "", {}
    row = {**run_row(PAIRS[0], "choice", 1), "wall_s": 432.0}
    assert lab._line(row) == "mixed a_task/task1 1 2 choice 1: counts"
    assert "HARNESS ERROR (not counted): out of memory" in lab._line({**row, "harness_error": "out of memory"})
    lab.config = {"trial": {}}  # that one is made to be looked at
    more = {"people": {"A": {"stop_reason": "finished"}}, "tests": [], "merge": None, "resolution": None}
    assert lab._line({**row, **more}) == "mixed a_task/task1 1 2 choice 1: PASS (; A finished; 432 s)"


# --------------------------------------------------------------------------- in the room


def test_the_changed_files_are_those_since_the_start(tmp_path):
    git = "git -c user.name=x -c user.email=x@x"
    (tmp_path / ".gitignore").write_text("ignored\n")
    for name in ("kept.py", "gone.py", "moved.py", "dirty.py", "committed.py"):
        (tmp_path / name).write_text(f"{name}\n" * 5)
    sh(f"git init -q && {git} add -A && {git} commit -qm start", tmp_path)
    (tmp_path / "dirty.py").write_text("left by the image")
    (tmp_path / "left.txt").write_text("left by the image")
    changes = Changes(str(tmp_path))
    assert changes.now() == []
    (tmp_path / "gone.py").unlink()
    (tmp_path / "ignored").write_text("")
    (tmp_path / ".agent-cli").mkdir()
    (tmp_path / ".agent-cli/index").write_text("")
    (tmp_path / "ä b.py").write_text("")
    (tmp_path / "left.txt").write_text("changed")
    (tmp_path / "committed.py").write_text("x")
    sh(f"git mv moved.py new_place.py && {git} commit -qam 'the agent commits'", tmp_path)
    (tmp_path / "staged.py").write_text("")
    sh("git add staged.py", tmp_path)
    assert changes.now() == sorted(
        ["gone.py", "ä b.py", "left.txt", "committed.py", "moved.py", "new_place.py", "staged.py"]
    )
    with pytest.raises(HarnessError, match="git rev-parse failed"):
        Changes(str(tmp_path / "nothing"))


def test_a_message_that_was_sent_into_a_turn_belongs_to_that_turn():
    watcher = Watcher(["alder", "birch"], True)

    def feed(t: float, event: str, **data) -> None:
        watcher.feed(event, json.dumps({"t": t, **data}), t)

    feed(1, "scope_start", kind="turn", task_id="t-2", agent="main · t-2 · alder")
    feed(2, "user_message", author="alder", turn_id="t-2")
    feed(3, "user_message", author="birch", turn_id="t-2")
    assert watcher.taken == {"alder": "t-2", "birch": "t-2"} and watcher.turn_with("alder") == "t-2"
    feed(4, "assistant_turn", final="x", requests=[{"author": "alder"}], turn_id="t-2")
    # The calls of the turn carry the name of its owner; B's request is hit all the same.
    watcher.cut("time_limit", 9.0, "", {"alder": "HTTP 503"})
    assert [watcher.verdicts[n]["stop_reason"] for n in ("alder", "birch")] == ["finished", "harness_error"]


def test_nothing_is_added_to_the_result_of_other_jobs(tmp_path):
    job = job_for(tmp_path, [sys.executable, str(FAKE_ROOM), "answer", "{port}"], people=1)
    assert "record" not in drive(tmp_path, job, model_server({}, ACCESS))


def test_the_phases_of_a_request_and_the_early_speed(tmp_path):
    folder = tmp_path / "room-1/sessions/1"
    folder.mkdir(parents=True)
    base = {"event": "turn", "request": "u-3", "conn": "c9"}
    lines = [
        {"event": "lock", "wait_ms": 1},
        {**base, "phase": "dispatch", "mono_ms": 5100.0, "turn": "t-1", "joined": True},  # written before the next line
        {**base, "phase": "enqueue", "mono_ms": 5000.0},
        {**base, "phase": "first_token", "mono_ms": 7000.0},
        {**base, "phase": "complete", "mono_ms": 9000.0},
        {**base, "phase": "enqueue", "mono_ms": 1.0, "request": "u-4", "conn": "unknown"},
    ]
    (folder / "concurrency.jsonl").write_text("\n".join(map(json.dumps, lines)))
    assert collect.requests(tmp_path, {"c9": "C"}) == {
        "C": {"request": "u-3", "turn": "t-1", "joined": True, "read_s": 0.1, "first_token_s": 2.0, "complete_s": 4.0, "ended": None}
    }

    def model_call(second: int, llm_ms: int, output: int, tool_ms: int = 0) -> dict:
        stamp = f"2026-12-29T00:00:{second:02}+00:00"
        times = {"llm_ms": llm_ms, "ttft_ms": llm_ms - 2000, "tool_ms": tool_ms}
        return {"timestamp": stamp, **times, "output_tokens": output}

    # The line of a call is written after its tools: the second call ends after 18 s, 22 s before its line.
    calls = [model_call(10, 10000, 100), model_call(40, 5000, 60, 22000), model_call(30, 5000, 10), model_call(50, 5000, 900)]
    (folder / "turns.jsonl").write_text("\n".join(map(json.dumps, calls)))
    found = collect.model_calls(tmp_path)
    assert found[1]["ended"] - found[0]["begun"] == 18 and found[1]["ended"] - found[1]["begun"] == 5
    assert collect.early_speed(found, 38) == 40.0  # 160 tokens in 4 s; one call is too short, one too late
    assert collect.speed(found) == 50.0  # of 50, 30 and 450
    assert collect.model_calls(tmp_path / "nothing") == []
    assert collect.early_speed([], 38) is collect.speed([]) is collect.overlap([], []) is None


def test_the_speed_of_a_model_that_reasons_is_taken_from_the_relay():
    """12,090 tokens in 53.2 s, all but 2.8 s of them thoughts: to the tool that would be 4,300 tokens/s."""
    def call(begun: float, **more) -> dict:
        return {"key": ["deepseek", "t", 1, 2, "queue", 1], "attempt": 2, "kind": "room", "over": True, "begun": begun, "first_token_s": 1.0,
                "seconds": 3.0, "output": 400, **more}  # fmt: skip

    late = call(1010.0, seconds=54.2, output=12090)
    others = [call(990.0, attempt=1), call(990.0, key=["deepseek", "t", 1, 2, "serial", 1]), call(990.0, kind="check"), {"kind": "block", "begun": 990.0}]
    gone = [call(1001.0, over=False, seconds=None), call(1001.0, first_token_s=None), call(1001.0, output=None)]
    found = collect.relayed([*others, call(1000.0), call(1004.0, output=500), late, *gone], call(0)["key"], 2)
    assert [(c["begun"], c["ended"]) for c in found] == [(1000.0, 1003.0), (1004.0, 1007.0), (1010.0, 1064.2)]
    assert collect.early_speed(found, 38) == 225.0 and collect.speed(found) == 227.256


def test_the_share_of_the_call_time_that_overlaps():
    def open_calls(*times: tuple[float, float]) -> list[dict]:
        return [{"begun": a, "ended": b} for a, b in times]

    assert collect.overlap(open_calls((0, 10), (10, 20)), []) == 0
    assert collect.overlap(open_calls((0, 10), (5, 15)), []) == 0.5
    assert collect.overlap(open_calls((0, 10), (20, 30)), open_calls((2, 4), (3, 6), (28, 40))) == 0.3  # 4 + 2 of 20


# --------------------------------------------------------------------------- statistics


@pytest.mark.parametrize(
    "differences, p",
    [
        ([1, 2, 3, 4, 5], 0.0625),
        ([-1, -2, -3, -4, -5, -6], 0.03125),
        ([1.5, -0.5, 2.5, 3.5, -1.0, 4.0, 5.0], 0.078125),  # W = 3 of 28: 5 of 128 ways, twice
        ([1, -1], 1.0),
        ([0, 0, 1, 2, 3], 0.25),  # zeros are left out
        ([1, 1, 1, -1], 0.625),  # ties: signs only, 5 of 16 ways, twice
        ([], 1.0),
    ],
)
def test_the_signed_rank_test_is_exact(differences, p):
    assert stats.signed_rank(differences) == pytest.approx(p)
    assert stats.signed_rank([-d for d in differences]) == pytest.approx(p)


def test_holm():
    assert stats.holm([0.01, 0.04, 0.03]) == pytest.approx([0.03, 0.06, 0.06])
    assert stats.holm([0.5, 0.9]) == [1.0, 1.0]


def test_the_bootstrap_interval_is_the_same_every_time():
    logs = [math.log(x) for x in (0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.1)]
    low, high = stats.interval(logs)
    assert (low, high) == stats.interval(logs) and low < math.log(0.8) < high
    assert stats.interval([0.3] * 5) == (0.3, 0.3)


CONFIG = {
    "options": {"time_limit_s": 3600.0, "step_limit": 0}, "delays_s": TIMES, "repetitions": 2, "mock": "", "model": "m",
    "tool": {"version": "1", "wheel_sha256": "ab" * 32}, "cooperbench": "c" * 40, "pair_list": "p" * 64, "questions": "q" * 64,
    "serial_load": None,
}  # fmt: skip
PAIRS = [("a_task/task1", 1, n) for n in range(2, 10)]


def run_row(pair, condition, repetition, **times) -> dict:
    question = {"right": True, "strict": True, "shared_answer": False, "during_work": True, "own_turn": True, "edits": 0,
                "shell_commands": 0, "first_token_s": 1.0, "seen_s": 2.0, "seen_with_calls_s": 2.0}  # fmt: skip
    return {
        "key": ["mixed", *pair, condition, repetition], "harness_error": "", "harness": "h", "condition": condition,
        "asked": {q: {**question, "answered_s": times.get(q, 10.0), "read_s": times.get("read", 0.5)} for q in "CD"}, "passed": True, "a_finished_s": 100.0,
        "both_finished_s": times.get("both", 200.0), "tokens": {"calls": 9, "input": 1000, "output": 100},
        "early_speed": times.get("speed", 50.0), "overlap": True, "b_joined_a_turn": False, "join": None, "b_off_s": 0.0,
        "people": {"A": {"sent_s": 0.0, "named_s": 90.0}}, "off_s": {"B": 0.0}, "call_overlap": times.get("overlap", 0.0), "speed": 60.0,
        "clock_ratio": 1.0, "clock_jump_s": 0.0, "clock_drifted": False,
    }  # fmt: skip


def many(**by_condition) -> list[dict]:
    """Every run of ``CONFIG``; ``by_condition``: ``condition -> (pair number, repetition) -> times``."""
    return [
        run_row((t, a, b), c, n, **by_condition.get(c, lambda index, n: {})(PAIRS.index((t, a, b)), n))
        for t, a, b, c, n in studies.MIXED.schedule(PAIRS, 2, False)
    ]


def as_graded(rows: list[dict]) -> dict:
    """The verdicts of a reader who agrees with the code."""
    given = audit.to_read(plan.usable(rows))
    return {(key, q): next(r for r in rows if tuple(r["key"]) == key)["asked"][q]["right"] for key, q in given}


def test_the_report_says_plainly_which_way_it_went():
    rows = many(
        **{"serial-late": lambda i, n: {"C": 400.0 + i, "D": 4.0}},
        serial=lambda i, n: {"C": 100.0 + i, "D": 5.0 - i / 10}, choice=lambda i, n: {"both": 300.0 + i},
    )  # fmt: skip
    text = mixed_report.build(CONFIG, PAIRS, [], rows, {})
    said = [line for line in text.splitlines() if re.match(r"- \d\. ", line)][:5]
    assert said == [
        "- 1. answering early, code question: `serial` took 0.26 times as long as `serial-late` (median over pairs): "
        "sooner, as expected.",
        "- 2. answering early, progress question: `serial` took 1.16 times as long as `serial-late` (median over pairs): "
        "later, **the other way**.",
        "- 3. an own turn, code question: `choice` took 0.10 times as long as `serial` (median over pairs): "
        "sooner; no direction was predicted.",
        "- 4. an own turn, progress question: `choice` took 2.15 times as long as `serial` (median over pairs): "
        "later; no direction was predicted.",
        "- 5. related work in one turn, both features: `choice` took 1.52 times as long as `parallel` (median over pairs): "
        "later, **the other way**.",
    ]
    assert text.count("| 0.0078 | 0.0391 |") >= 5  # 2 / 2^8, five comparisons


def test_sooner_needs_the_corrected_p_value_and_not_only_the_median():
    """Without the correction, p = 0.0156: the pair that went the other way did so by the least."""
    rows = many(**{"serial-late": lambda i, n: {"C": 9.9 if i == 0 else 20.0 + i, "D": 9.9 if i < 7 else 40.0}})
    text = mixed_report.build(CONFIG, PAIRS, [], rows, {})
    assert "| 7 / 1 / 8 | 0.0156 | 0.0781 |" in text
    assert "`serial` took 0.43 times as long as `serial-late` (median over pairs): no difference shown." in text
    assert "`serial` took 1.01 times as long as `serial-late` (median over pairs): no difference shown, though the median points **the other way**." in text


def test_a_pair_is_compared_in_the_repetitions_that_both_conditions_have():
    """``serial-late`` is in the first one only, so the second one of ``serial`` has no say there."""
    rows = many(**{"serial-late": lambda i, n: {"C": 100.0}}, serial=lambda i, n: {"C": 50.0 if n == 1 else 1000.0})
    runs = {((k[1], k[2], k[3]), k[4], k[5]): r for r in rows for k in [r["key"]]}
    found = mixed_report.ratios(runs, CONFIG, mixed_report.C_ANSWER, "serial", "serial-late")
    assert list(found.values()) == pytest.approx([math.log(0.5)] * len(PAIRS))
    found = mixed_report.ratios(runs, CONFIG, mixed_report.C_ANSWER, "choice", "serial")
    assert list(found.values()) == pytest.approx([math.log(10) - (math.log(50) + math.log(1000)) / 2] * len(PAIRS))


def test_what_never_came_is_the_longest():
    rows = many(choice=lambda i, n: {"C": None if i == 0 and n == 1 else 10.0, "D": None})
    runs = {((k[1], k[2], k[3]), k[4], k[5]): r for r in rows for k in [r["key"]]}
    logs = mixed_report.ratios(runs, CONFIG, mixed_report.C_ANSWER, "choice", "serial")  # which took 10 s
    assert list(logs.values()) == pytest.approx([math.log(352) / 2] + [0.0] * 7)
    late = mixed_report.ratios(runs, CONFIG, mixed_report.D_ANSWER, "choice", "serial")
    assert list(late.values()) == pytest.approx([math.log(348)] * len(PAIRS))


def test_only_whole_blocks_with_an_even_speed_are_in_the_second_table():
    rows = many(
        parallel=lambda i, n: {"speed": 80.0 if i < 3 and n == 1 else None if i == 3 else 60.0},
        **{"serial-late": lambda i, n: {"speed": 80.0 if i == 7 else 60.0}},
    )
    runs = {((k[1], k[2], k[3]), k[4], k[5]): r for r in rows for k in [r["key"]]}
    even, middle = mixed_report.even_blocks(runs)
    assert middle == 50.0 and len(even) == 3 * (16 - 3 - 2) and not any(k[1] == "serial-late" for k in even)
    beside, same = mixed_report.even_blocks(runs, ("serial", "serial-late"))
    assert same == 50.0 and len(beside) == 2 * 7 and all(k[2] == 1 for k in beside)
    text = mixed_report.build(CONFIG, PAIRS, [], rows, {})
    assert "11 of 16 blocks, from 7 pairs" in text and "7 of 8 blocks of the first repetition" in text
    table = text[text.index("## The same, only") :]
    assert re.findall(r"^\| (\d)\..* \| 0 / 0 / (\d) \|", table, re.M)[:5] == [("1", "7"), ("2", "7"), ("3", "7"), ("4", "7"), ("5", "7")]


def test_no_comparison_while_runs_are_missing():
    text = mixed_report.build(CONFIG, PAIRS, [{"task": "x", "features": [1, 2], "reason": "no name is left"}], many()[:-1], {})
    assert "**No comparison yet:** 1 runs are missing." in text and "Holm" not in text
    assert "| a_task/task1 | 1 + 2 | 2 | 2 | 2 | 1 |" in text and "| a_task/task1 | 1 + 9 | 2 | 1 | 2 | 1 |" in text
    assert "without a code question and not run: x [1, 2], no name is left" in text
    five = [r for r in many() if tuple(r["key"][1:4]) in PAIRS[:5]]
    few = mixed_report.build(CONFIG, PAIRS[:5], [], five, {})
    assert "**No comparison.** There are only 5 pairs, and 6 are needed." in few and "Holm" not in few


def test_nothing_leaks_while_runs_are_missing():
    """The report is the same whatever the times and the outcomes are."""
    config = {**CONFIG, "serial_load": "s" * 64}

    def told(**times) -> str:
        rows = [r for r in with_load(200, 300, 500) if r["key"][1:] != ["a_task/task1", 1, 9, "serial", 2]]
        for row in rows:
            if row["condition"] != "serial-load":
                for q in "CD":
                    row["asked"][q] |= {"answered_s": times["c"], "seen_s": times["c"], "read_s": times["c"], "right": times["good"]}
                row |= {"both_finished_s": times["both"], "a_finished_s": times["both"], "passed": times["good"]}
                row |= {"clock_jump_s": times["both"] or 3600.0, "clock_drifted": times["good"]}  # longer runs drift further
        return mixed_report.build(config, PAIRS, [], rows, {})

    text = told(c=10.0, both=200.0, good=True)
    assert text == told(c=None, both=None, good=False)
    assert "| serial-load | 8 | 85% | 60.0 | 30 | 90,000 | 9,000 | 8 of 240 |" in text and "Holm" not in text


def test_what_else_counts_against_each_idea_has_numbers():
    seen = {"seen_s": 300.0}

    def found(serial: dict | None = None, choice: dict | None = None, late: dict | None = None) -> list[tuple[str, str]]:
        given = {"serial": {"asked": seen, **(serial or {})}, "choice": choice or {}, "serial-late": {"asked": seen, **(late or {})}}
        rows = many(**{c: lambda i, n, g=g: g for c, g in given.items()})
        for row in rows:
            mine = given.get(row["condition"], {})
            row["passed"] = mine.get("passed", True)
            for q in "CD":
                row["asked"][q] |= mine.get("asked", {})
        text = mixed_report.build(CONFIG, PAIRS, [], rows, {}, as_graded(rows))
        part = text[text.index("### What else would count") : text.index("## The same, only")]
        cells = [line.strip("| ").split(" | ") for line in part.splitlines() if line.endswith("| yes |")]
        return [(idea, found) for idea, _, found, _ in cells]

    assert found() == []
    assert found(serial={"asked": {"seen_s": 19.9}}) == [("an own turn", "+9.9 s, median over pairs")]
    assert found(late={"asked": {"seen_s": 19.9}}) == [("answering early", "+9.9 s, median over pairs")]
    assert found(choice={"both": 219.0}) == []
    assert found(choice={"both": 221.0}) == [("an own turn", "1.10 [1.10, 1.10]")]
    assert found(late={"both": 180.0}) == [("answering early", "1.11 [1.11, 1.11]")]
    none = "0 against 16, of 16 each; -100 points [-100, -100]"
    assert found(choice={"passed": False}) == [("an own turn", none), ("related work in one turn", none)]
    assert found(serial={"passed": False}) == [("answering early", "0 against 8, of 8 each; -100 points [-100, -100]")]
    wrong = found(choice={"asked": {"right": False, "edits": 1}})
    assert wrong == [("an own turn", none)] * 2 + [("an own turn", "16 of 16 runs")]
    assert found(choice={"asked": {"strict": False}}) == []  # decides nothing


def test_a_few_right_answers_less_count_only_if_the_whole_interval_is_on_the_worse_side():
    def found(wrong_in: int) -> str:
        rows = many()
        for row in rows:
            if row["condition"] == "choice" and PAIRS.index(tuple(row["key"][1:4])) < wrong_in:
                row["asked"]["C"]["right"] = row["key"][5] == 2  # wrong in the first repetition
        text = mixed_report.build(CONFIG, PAIRS, [], rows, {}, as_graded(rows))
        return next(x for x in text.splitlines() if x.startswith("| an own turn | fewer right answers to the code question"))

    assert found(2).endswith("| 14 against 16, of 16 each; -12 points [-31, +0] | no |")
    assert found(5).endswith("| 11 against 16, of 16 each; -31 points [-44, -12] | yes |")


def test_the_rare_long_waits_are_described():
    """32 questions in 16 runs, so the 90th percentile is the 29th; ``serial-late`` has 16, and the 15th."""

    def serial(i: int, n: int) -> dict:
        if n == 1 and i == 0:
            return {"C": 700.0, "D": 100.0, "read": 90.0}
        return {"C": None, "D": None, "read": None} if n == 1 and i == 1 else {"C": 10.0 + i, "D": 5.0, "read": 2.0}

    rows = many(serial=serial, **{"serial-late": lambda i, n: {"C": 60.0 + i, "D": 121.0 if i == 7 else 60.0}})
    text = mixed_report.build(CONFIG, PAIRS, [], rows, {})
    part = text[text.index("### Long waits for an answer") :].split("| runs in which")[0]
    assert "| C and D together | questions | 90th percentile, s | longest, s | over 60 s | over 120 s |" in part
    assert "| serial-late | 16 | 67.0 | 121.0 | 50% | 6% |" in part
    # What never came counts as the longest: 3600 s less 80 s for C and less 120 s for D.
    assert "| serial | 32 | 100.0 | 3,520.0 | 12% | 9% |" in part
    assert "| parallel | 32 | 10.0 | 10.0 | 0% | 0% |" in part and "| choice | 32 | 10.0 | 10.0 | 0% | 0% |" in part
    assert "| sent until the model read it | 32 | 2.0 | 90.0 | 3,520.0 |" in part
    assert "| read until answered | 30 | 8.5 | 14.0 | 610.0 |" in part  # two were never read


def test_the_pairs_of_the_probe_are_left_out_of_a_second_table():
    pairs = [*PAIRS[:6], ("go_chi_task/task26", 1, 2), ("pallets_jinja_task/task1621", 1, 6)]
    rows = [
        run_row(p, c, n, C=100.0 if c == "serial" and p in PAIRS else 10.0)
        for *p, c, n in studies.MIXED.schedule(pairs, 2, False) for p in [tuple(p)]
    ]  # fmt: skip
    text = mixed_report.build(CONFIG, pairs, [], rows, {})
    part = text[text.index("## The same, without the pairs of the probes' tasks") :]
    assert "6 of 8 pairs." in part and "6 / 0 / 6" in part and "6 / 0 / 8" in text[: text.index("## The same, without")]
    assert "without the pairs of the probes" not in mixed_report.build(CONFIG, PAIRS, [], many(), {})


def with_load(serial: float, loaded: float, parallel: float) -> list[dict]:
    rows = many(serial=lambda i, n: {"both": serial + i}, parallel=lambda i, n: {"both": parallel + i, "overlap": 0.9})
    extra = {"calls": 30, "failed": 1, "input": 90000, "output": 9000}
    more = [run_row(p, "serial-load", 1, both=loaded + i, overlap=0.85, speed=1.0) for i, p in enumerate(PAIRS)]
    return [*rows, *({**r, "load": extra} for r in more)]


@pytest.mark.parametrize(
    "times, said",
    [
        ((200, 200, 500), "`parallel` took 2.47 times as long as `serial` and 2.47 times as long as `serial-load`: **all of"),
        ((200, 500, 500), "2.47 times as long as `serial` and 1.00 times as long as `serial-load`: **nothing of the gap"),
        ((200, 316, 500), "and 1.58 times as long as `serial-load`: **50% of the gap remains under equal load**"),
        ((500, 700, 200), "`parallel` took 0.40 times as long as `serial` and 0.29 times as long as `serial-load`: there is no gap"),
    ],
)
def test_the_diagnosis_splits_the_gap(times, said):
    config = {**CONFIG, "serial_load": "s" * 64}
    rows = with_load(*times)
    text = mixed_report.build(config, PAIRS, [], rows, {})
    assert said in text, text[text.index("## Diagnosis") :]
    assert "64 of 64 runs done" in text and "| 85% | 60.0 | 30 | 90,000 | 9,000 | 8 of 240 |" in text
    # It has a part in nothing else: not in the comparisons, and not in the speed that the second table goes by.
    plain = mixed_report.build(CONFIG, PAIRS, [], [r for r in rows if r["condition"] != "serial-load"], {})
    begin, end = "## The comparisons", "## Diagnosis"
    assert text[text.index(begin) : text.index(end)] == plain[plain.index(begin) : plain.index("## Described")]
    assert "**Not yet:** 1 runs are missing." in mixed_report.build(config, PAIRS, [], rows[:-1], {})


def answers_of(key: tuple) -> dict:
    """Of a run: every C is wrong for the code, in words of its own."""
    text = f"See `{WHERE}`.\nThat is all, {key[3]} {key[5]} {'one turn' if key[4] == 'serial' else ''}"
    changed = {"changed_when_sent": ["src/one.py"], "changed_when_answered": ["src/one.py", "src/two.py"]}
    return {
        "C": {"question": "Where?", "answer": text, "path": WHERE, "changed_when_answered": ["src/one.py"]},
        "D": {"question": "Which?", "answer": f"src/one.py {key[3]} {key[5]}", **changed},
    }


def test_the_second_reading_is_blind_complete_and_decides():
    rows = [*many(), run_row(PAIRS[0], "serial-load", 1)]
    for row in rows:
        row["asked"]["C"]["right"] = row["condition"] != "choice"
    rows[0]["asked"]["D"] |= {"answered_s": None, "right": False}  # there is nothing to read
    done = plan.usable(rows)
    given = audit.to_read(done)
    assert given == audit.to_read(plan.usable(rows[::-1])) and len(given) == len(set(given)) == 2 * 7 * len(PAIRS) - 1
    assert given != sorted(given) and all(k[4] != "serial-load" for k, _ in given)

    files = {"a_task/task1": ["src/one.py", "lib/other.py", WHERE]}
    made = audit.sheet(given, answers_of, files)
    assert [e["number"] for e in made["answers"]] == list(range(1, len(given) + 1))
    first = next(e for e in made["answers"] if e["question"] == "Where?")
    assert set(first) == {"number", "question", "right_if", "answer", "verdict"} and first["verdict"] == ""
    assert first["right_if"] == f"it names {WHERE}" and first["answer"][0] == f"See `{WHERE}`."  # two files are called other.py
    told = json.dumps([{k: v for k, v in e.items() if k != "answer"} for e in made["answers"]])
    assert not any(word in told for word in ("choice", "serial", "parallel", "a_task"))

    # The reader finds every answer to C right, and one to D wrong that the code had graded right.
    lost = (("mixed", *PAIRS[1], "parallel", 2), "D")
    filled = {"answers": [{**e, "verdict": "wrong" if a == lost else "Right "} for a, e in zip(given, made["answers"], strict=True)]}
    read = audit.verdicts(given, made, filled)
    assert read == {a: a != lost for a in given}

    alone, both = (mixed_report.build(CONFIG, PAIRS, [], rows, {}, r) for r in (None, read))
    assert "**The audit is missing,** so this report says nothing about right answers." in alone
    assert "answer right" not in alone and "right answers to C, D" not in alone and "strict" not in alone
    assert "| an own turn | fewer right answers than in `serial` | the audit is missing | - |" in alone
    assert "| choice | 32 | 16 | 32 | 0 | 16 |" in both and "| parallel | 32 | 32 | 31 | 1 | 0 |" in both
    assert "| serial-late | 15 | 15 | 15 | 0 | 0 |" in both
    assert "| code answer right: it names what it must | 16 of 16 | 16 of 16 | 16 of 16 | 8 of 8 |\n" in both
    assert "| ... for the code | 16 of 16 | 16 of 16 | 0 of 16 | 8 of 8 |" in both
    assert "| progress answer right: it names what it must | 16 of 16 | 15 of 16 | 16 of 16 | 7 of 8 |" in both
    assert "| an own turn | fewer right answers to the code question than in `serial` | 16 against 16, of 16 each;" in both
    times = "## The comparisons named", "### What else"
    assert alone[alone.index(times[0]) : alone.index(times[1])] == both[both.index(times[0]) : both.index(times[1])]


@pytest.mark.parametrize(
    "spoil, said",
    [
        (lambda made: made, "2 answers have no verdict 'right' or 'wrong': number 1, 2$"),
        (lambda made: {"answers": [{k: v for k, v in e.items() if k != "verdict"} for e in made["answers"]]}, "2 answers have no verdict"),
        (lambda made: {"answers": [{**e, "verdict": None} for e in made["answers"]]}, "2 answers have no verdict"),
        (lambda made: {"answers": made["answers"][1:]}, "not the answers that 'pairbench mixed audit' writes"),
        (lambda made: {"answers": [{**e, "answer": ["x"]} for e in made["answers"]]}, "not the answers that 'pairbench mixed audit' writes"),
        (lambda made: {"answers": [*made["answers"], "right"]}, "no file of 'pairbench mixed audit'"),
        (lambda made: {"answers": None}, "no file of 'pairbench mixed audit'"),
        (lambda made: {}, "no file of 'pairbench mixed audit'"),
        (lambda made: made["answers"], "no file of 'pairbench mixed audit'"),
    ],
)
def test_a_wrong_file_of_verdicts_is_refused_with_its_reason(spoil, said):
    given = [(("mixed", *PAIRS[0], "serial", n), "C") for n in (1, 2)]
    made = audit.sheet(given, answers_of, {"a_task/task1": [WHERE]})
    with pytest.raises(UsageError, match=said):
        audit.verdicts(given, made, spoil(made))


@pytest.mark.parametrize(
    "sent, answered, rule",
    [
        (["src/one.py"], ["src/one.py", "src/two.py"], "it names each of these as changed, and does not say that nothing was "
         "changed in the session: src/one.py (one.py)"),
        (["src/one.py"], [], "it names one of these as changed, and does not say that nothing was changed in the session: "
         "src/one.py (one.py)"),
        ([], [], "it says that nothing has been changed in the session so far"),
        ([], ["src/two.py"], "it says that nothing has been changed in the session so far, or names one of these as changed: "
         "src/two.py (two.py)"),
    ],
)  # fmt: skip
def test_the_reader_is_told_the_rule_of_the_grade_in_words(sent, answered, rule):
    given = {"changed_when_sent": sent, "changed_when_answered": answered}
    assert audit.right_if("D", given, ["src/one.py", "lib/other.py", WHERE]) == rule


def test_an_edited_list_of_questions_is_refused(work):
    make(work)
    path = work.path / "mock/reference/mixed/questions.json"
    path.write_text(path.read_text().replace(WHERE, "src/one.py"))
    assert call(work, *QUICK) == 2 and not work.jobs
    with pytest.raises(UsageError, match="hash does not match"):
        plan.check_frozen(json.loads(path.read_text()), True)


def test_the_order_is_that_of_run():
    three = plan.schedule(PAIRS, 2, studies.CONDITIONS)
    assert [r[3] for r in three[:6]] == ["serial", "parallel", "choice", "parallel", "choice", "serial"]
    assert [r[3] for r in three[24:27]] == ["parallel", "choice", "serial"]
    runs = studies.MIXED.schedule(PAIRS, 2, True)
    assert [r[3] for r in runs[:5]] == ["serial-late", "serial", "parallel", "choice", "serial-load"]
    assert [r[3] for r in runs[5:10]] == ["serial", "parallel", "choice", "serial-load", "serial-late"]
    assert [r[4] for r in runs] == [1] * 5 * len(PAIRS) + [2] * 3 * len(PAIRS)
    assert runs[5 * len(PAIRS) :] == three[3 * len(PAIRS) :]
    less = studies.MIXED.schedule(PAIRS, 2, False)
    assert len(less) == 7 * len(PAIRS) and "serial-load" not in {r[3] for r in less}
    assert len(studies.MIXED.schedule([("t", 1, n) for n in range(23)], 2, True)) == 184
    for condition, parallel in (("serial", False), ("serial-late", False), ("serial-load", False), ("queue", False), ("parallel", True), ("choice", True)):
        assert mixed.make_job(Settings(model_profile=PROFILE), "m", [("B", "", 0)], [], condition)["parallel"] is parallel
