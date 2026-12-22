"""The driver against the real tool, without Docker. Opt-in: PAIRBENCH_TOOL=<path to agent-cli>."""

from __future__ import annotations

import os
import subprocess
import time

import pytest
from local import ACCESS, PARALLEL, SERIAL, drive, job_for, model_server

from pairbench import collect, store

TOOL = os.environ.get("PAIRBENCH_TOOL")
pytestmark = pytest.mark.skipif(not TOOL, reason="set PAIRBENCH_TOOL to an agent-cli executable")


def shell(command: str) -> dict:
    return {"op": {"action": "shell", "command": command}}


#: Asks for a confirmation wherever the test folder is (a plain ``rm`` in a temp folder does not).
DELETES = shell("touch a; echo a | xargs rm")


def steps(name: str, count: int = 3) -> list[dict]:
    return [shell(f"echo {name}-{i} >> {name}.txt; sleep 0.3") for i in range(count)]


@pytest.mark.parametrize("condition", [SERIAL, PARALLEL])
def test_two_people_each_get_their_own_steps(tmp_path, condition):
    access = model_server({"alder": steps("alder"), "birch": steps("birch")})
    result = drive(tmp_path, job_for(tmp_path, None, condition, tool=TOOL), access)
    assert {r: p["stop_reason"] for r, p in result["people"].items()} == {"A": "finished", "B": "finished"}, result
    assert result["people"]["A"]["detail"] == result["people"]["B"]["detail"] == "claimed"
    for name in ("alder", "birch"):  # every step ran exactly once, in order
        assert (tmp_path / "repo" / f"{name}.txt").read_text().split() == [f"{name}-{i}" for i in range(3)]


def test_no_private_value_in_any_output_even_when_the_agent_prints_its_environment(tmp_path):
    people = {"alder": [shell("env; cat $HOME/.agent-cli/*.json; cat /proc/$PPID/environ | tr '\\0' '\\n'")]}
    access = model_server(people)
    result = drive(tmp_path, job_for(tmp_path, None, people=1, tool=TOOL), access)
    assert result["people"]["A"]["stop_reason"] == "finished", result
    port = access["base_url"].split(":")[2].split("/")[0]
    for value in (ACCESS["api_key"], ACCESS["model"], f"127.0.0.1:{port}"):
        found = subprocess.run(["grep", "-rlaF", value, str(tmp_path)], capture_output=True, text=True)
        assert found.stdout == "", value


def test_confirmation_is_answered(tmp_path):
    access = model_server({"alder": [DELETES]})
    result = drive(tmp_path, job_for(tmp_path, None, people=1, tool=TOOL), access)
    assert result["people"]["A"]["stop_reason"] == "finished", result
    assert [c["answer"] for c in result["confirmations"]] == ["approve"]
    assert result["confirmations"][0]["accepted"] and not (tmp_path / "repo" / "a").exists()


def test_unanswered_confirmation_ends_at_the_time_limit(tmp_path):
    access = model_server({"alder": [DELETES]})
    job = job_for(tmp_path, None, people=1, tool=TOOL, time_limit_s=4)
    job["answers"]["confirms"] = None
    person = drive(tmp_path, job, access)["people"]["A"]
    assert person["stop_reason"] == "time_limit" and "c-" in person["detail"], person


def test_work_stops_at_the_time_limit(tmp_path):
    access = model_server({"alder": [shell("for i in $(seq 100); do echo $i >> a.txt; sleep 0.2; done")]})
    started = time.monotonic()
    person = drive(tmp_path, job_for(tmp_path, None, people=1, tool=TOOL, time_limit_s=4), access)["people"]["A"]
    assert person["stop_reason"] == "time_limit" and time.monotonic() - started < 15
    assert 5 < len((tmp_path / "repo" / "a.txt").read_text().split()) < 40


def test_question_is_answered(tmp_path):
    ask = {"op": {"action": "ask", "question": "Which name?"}}
    access = model_server({"alder": [ask, shell("sleep 1")]})
    result = drive(tmp_path, job_for(tmp_path, None, people=1, tool=TOOL), access)
    assert result["people"]["A"]["stop_reason"] == "finished", result
    assert result["questions"][0]["accepted"], result


def test_step_limit(tmp_path):
    access = model_server({"alder": steps("alder", 6)})
    job = job_for(tmp_path, None, people=1, tool=TOOL)
    job["room_cmd"] += ["--max-turns", "2"]
    person = drive(tmp_path, job, access)["people"]["A"]
    assert person["stop_reason"] == "step_limit", person


def test_tokens_and_the_tools_own_records(tmp_path):
    access = model_server({"alder": steps("alder"), "birch": steps("birch")})
    result = drive(tmp_path, job_for(tmp_path, None, PARALLEL, tool=TOOL), access)
    turns = [r for p in tmp_path.glob("out/sessions/**/turns.jsonl") for r in store.read(p)[0]]
    assert result["tokens"]["calls"] == len(turns) == 8 and result["tokens"]["unreported"] == 0
    assert result["tokens"]["input"] == sum(t["input_tokens"] for t in turns) > 0
    assert result["tokens"]["output"] == sum(t["output_tokens"] for t in turns) > 0
    seen = collect.concurrency(tmp_path / "out")
    assert seen["locks"] >= 6 and seen["refused_writes"] == {}


def test_blind_overwrite_of_the_other_persons_file_is_counted(tmp_path):
    write = {"op": {"action": "write_file", "path": "shared.txt", "content": "birch"}}
    access = model_server({"alder": [shell("echo alder > shared.txt")], "birch": [write]})
    drive(tmp_path, job_for(tmp_path, None, PARALLEL, tool=TOOL, delay=2), access)
    assert sum(collect.concurrency(tmp_path / "out")["refused_writes"].values()) == 1
