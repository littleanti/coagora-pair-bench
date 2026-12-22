"""The driver against the real tool, without Docker. Opt-in: PAIRBENCH_TOOL=<path to agent-cli>."""

from __future__ import annotations

import os
import subprocess
import time

import pytest
from local import ACCESS, PARALLEL, SERIAL, drive, job_for, model_server

from pairbench import collect, mock_model, store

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
    a, b = result["people"]["A"], result["people"]["B"]
    assert a["detail"] == b["detail"] == "named" and b["sent_s"] < a["ended_s"]
    if condition == SERIAL:  # birch's message joined the running turn
        assert a["turn"] == b["turn"] and a["ended_s"] == b["ended_s"]
    else:
        assert a["turn"] != b["turn"] and a["ended_s"] != b["ended_s"]
    for name in ("alder", "birch"):  # every step ran exactly once, in order
        assert (tmp_path / "repo" / f"{name}.txt").read_text().split() == [f"{name}-{i}" for i in range(3)]


@pytest.mark.parametrize("condition", [SERIAL, PARALLEL])
def test_answers_are_streamed_to_two_turns_at_once_only_in_parallel(tmp_path, condition, monkeypatch):
    """What the experiment is about: neither the tool nor the way out makes one person's call wait."""
    calls: list[tuple[str, float, float]] = []
    stream = mock_model.Handler._stream

    class Slowly:
        def __init__(self, out) -> None:
            self.write, self.flush = lambda data: (time.sleep(0.15), out.write(data)), out.flush

    def slow_stream(self, text, usage):
        begun, self.wfile = time.monotonic(), Slowly(self.wfile)
        stream(self, text, usage)
        calls.append((text.split("/")[0].split()[-1], begun, time.monotonic()))

    monkeypatch.setattr(mock_model.Handler, "_stream", slow_stream)
    access = model_server({"alder": steps("alder"), "birch": steps("birch")})
    result = drive(tmp_path, job_for(tmp_path, None, condition, tool=TOOL), access)
    assert {p["stop_reason"] for p in result["people"].values()} == {"finished"} and result["way_ms"] < 100
    together = [min(a[2], b[2]) - max(a[1], b[1]) for a in calls for b in calls if (a[0], b[0]) == ("alder", "birch")]
    assert len(together) >= 9 and (max(together) > 0.3) is (condition == PARALLEL), calls


def test_no_private_value_reaches_the_room(tmp_path):
    """The agent prints its environment and settings; nothing is removed from this output."""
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


def test_late_request_opens_its_own_turn(tmp_path):
    access = model_server({"alder": steps("alder", 1), "birch": steps("birch", 1)})
    people = drive(tmp_path, job_for(tmp_path, None, SERIAL, tool=TOOL, delay=4), access)["people"]
    assert people["B"]["turn"] != people["A"]["turn"] and people["A"]["ended_s"] < people["B"]["sent_s"]


def test_further_request(tmp_path):
    further = {"head": "Please resolve", "steps": [shell("echo done > resolved.txt")]}
    access = model_server({"alder": steps("alder", 1)}, further=further)
    job = job_for(tmp_path, None, people=1, tool=TOOL)
    result = drive(tmp_path, job, access, more={"text": "Please resolve the conflicts.", "limit_s": 20})
    first, second = result["people"]["A"], result["further"]["A"]
    assert first["stop_reason"] == second["stop_reason"] == "finished", result
    assert first["ended_s"] < second["sent_s"] < second["ended_s"]
    assert (tmp_path / "repo" / "resolved.txt").exists()


def test_request_goes_on_after_waiting_for_background_work(tmp_path):
    begin = {"op": {"action": "shell", "command": "sleep 3; echo x > job.txt", "background": True}}
    people = {"alder": [begin, {"op": {"action": "wait", "reason": "the job"}}, shell("cat job.txt > after.txt")]}
    result = drive(tmp_path, job_for(tmp_path, None, people=1, tool=TOOL), model_server(people))
    person = result["people"]["A"]
    assert person["stop_reason"] == "finished" and person["ended_s"] > person["sent_s"] + 3, result
    assert (tmp_path / "repo" / "after.txt").read_text() == "x\n"


def test_code_index_stays_inside_the_copy(tmp_path):
    """A settings folder above the copy must not make the tool index everything around it."""
    (tmp_path / ".agent-cli").mkdir()
    drive(tmp_path, job_for(tmp_path, None, people=1, tool=TOOL), model_server({}))
    python = os.path.join(os.path.dirname(TOOL), "python")
    code = "from agent_cli.tools.code_index import _resolve_index_root as r; print(r())"
    done = subprocess.run([python, "-c", code], cwd=tmp_path / "repo", capture_output=True, text=True)
    assert done.stdout.strip() == str(tmp_path / "repo")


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


@pytest.mark.parametrize("condition", [SERIAL, PARALLEL])
def test_a_room_in_the_wrong_mode_is_a_harness_error(tmp_path, condition):
    job = job_for(tmp_path, None, condition, tool=TOOL)
    at = [i for i, arg in enumerate(job["room_cmd"]) if arg == "--concurrency-contract"]
    if condition == PARALLEL:
        del job["room_cmd"][at[0] : at[0] + 2]
    else:
        job["room_cmd"] += ["--concurrency-contract", "parallel"]
    result = drive(tmp_path, job, model_server({"alder": [], "birch": []}))
    assert result["failure"].startswith("the room works ") and not result["people"], result


@pytest.mark.parametrize("condition", [SERIAL, PARALLEL])
def test_a_room_reports_its_own_mode(tmp_path, condition):
    result = drive(tmp_path, job_for(tmp_path, None, condition, tool=TOOL), model_server({"alder": [], "birch": []}))
    assert result["parallel"] is (condition == PARALLEL) and result["failure"] == ""
