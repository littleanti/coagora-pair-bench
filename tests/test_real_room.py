"""The driver against the real tool, without Docker. Opt-in: PAIRBENCH_TOOL=<path to agent-cli>."""

from __future__ import annotations

import io
import json
import os
import subprocess
import time

import pytest
from local import ACCESS, PARALLEL, SERIAL, drive, job_for, model_server

from pairbench import collect, mock_model, store
from pairbench.relay import owner_of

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


@pytest.mark.parametrize("option, said", [("on", True), ("plain", "plain")])
def test_an_answer_in_the_middle_of_a_turn_is_shown_at_once(tmp_path, option, said):
    """``serial-plain`` differs from ``serial`` in its words only. The room has to say which one it is."""
    job = job_for(tmp_path, None, SERIAL, tool=TOOL)
    job["room_cmd"] = [*job["room_cmd"], "--early-answers", option]
    job["record"] = True  # of a repository only
    for command in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty", "-m", "start"]):
        subprocess.run(["git", "-C", job["cwd"], *command], check=True)
    result = drive(tmp_path, job, model_server({"alder": steps("alder"), "birch": steps("birch")}))
    found = collect.early_answers(tmp_path / "out")
    assert found == said and type(found) is type(said)
    made = result["record"]["steps"]
    (answer,) = (s for s in made if s.get("answers") == ["alder"])
    after = [s for s in made if "done" in s and s["at_s"] > answer["at_s"]]
    assert answer["final"] and len(after) >= 3 and {s["turn"] for s in after} == {answer["turn"]}  # birch's work, in the same turn
    a, b = result["people"]["A"], result["people"]["B"]
    assert a["turn"] == b["turn"] and a["stop_reason"] == b["stop_reason"] == "finished"


@pytest.mark.parametrize("option, said, words", [
    ("on", True, "Send it now, before any other call: `complete` with only its id"),
    ("plain", "plain", "to answer one of these: `complete` with only its id"),
    ("off", False, "`complete`, listing in `answers` the ids it covers"),
])  # fmt: skip
def test_early_answers_and_the_open_list_with_the_services_own_function_calls(tmp_path, option, said, words, monkeypatch):
    """Part B of the follow-up study uses ``native_fc``: function schemas in the request, and answers as ``tool_calls``."""
    asked: list[dict] = []
    answer = mock_model.Handler.do_POST

    def do_post(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        asked.append(json.loads(body))
        whole, self.rfile = self.rfile, io.BytesIO(body)
        answer(self)
        self.rfile = whole

    monkeypatch.setattr(mock_model.Handler, "do_POST", do_post)
    job = job_for(tmp_path, None, SERIAL, tool=TOOL, profile={"dialect": "native_fc"})
    job["room_cmd"] = [*job["room_cmd"], "--early-answers", option]
    job["record"] = True
    subprocess.run(["git", "init", "-q", job["cwd"]], check=True)
    who = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "-C", job["cwd"], *who, "commit", "-q", "--allow-empty", "-m", "start"], check=True)
    result = drive(tmp_path, job, model_server({"alder": steps("alder"), "birch": steps("birch")}))
    a, b = result["people"]["A"], result["people"]["B"]
    assert a["turn"] == b["turn"] and a["stop_reason"] == b["stop_reason"] == "finished"
    for name in ("alder", "birch"):  # every step ran exactly once, in order
        assert (tmp_path / "repo" / f"{name}.txt").read_text().split() == [f"{name}-{i}" for i in range(3)]
    assert collect.early_answers(tmp_path / "out") == said
    assert not list((tmp_path / "out").glob("**/failures.jsonl"))  # the tool could use every answer

    assert all({t["function"]["name"] for t in body["tools"]} >= {"shell", "complete"} for body in asked)
    lists = [mock_model.open_items(body["messages"][-1:]) for body in asked]  # in the newest message of each request
    both = [x for x in lists if "(alder)" in x and "(birch)" in x]
    assert all("(alder)" in x or "(birch)" in x for x in lists) and both and all(words in x for x in both)
    made = result["record"]["steps"]
    (early,) = (s for s in made if s.get("answers") == ["alder"])
    assert early["final"] and any("done" in t and t["at_s"] > early["at_s"] for t in made)  # the run goes on with birch's work
    # with ``off`` it goes on, too, but the answer counts as an attempt to finish the run
    told = "\n".join(mock_model.text_of(m) for m in asked[-1]["messages"])
    assert ("is delivered and closed" in told) == bool(said)


@pytest.mark.parametrize("condition", [SERIAL, PARALLEL])
def test_answers_are_streamed_to_two_turns_at_once_only_in_parallel(tmp_path, condition, monkeypatch):
    """What the experiment is about: neither the tool nor the way out makes one person's call wait."""
    calls: list[tuple[str, float, float]] = []
    stream = mock_model.Handler._stream

    class Slowly:
        def __init__(self, out) -> None:
            self.write, self.flush = lambda data: (time.sleep(0.15), out.write(data)), out.flush

    def slow_stream(self, *answer):
        begun, self.wfile = time.monotonic(), Slowly(self.wfile)
        stream(self, *answer)
        calls.append((answer[0].split("/")[0].split()[-1], begun, time.monotonic()))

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


def server_trouble(monkeypatch, when) -> list[str]:
    """``when(owner, number of this owner's call, body)`` gives ``"429"``, ``"drop"`` or ``""`` (answer)."""
    answer, calls = mock_model.Handler.do_POST, []

    def do_post(self) -> None:
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        owner = owner_of(raw)
        calls.append(owner)
        trouble = when(owner, calls.count(owner), raw)
        if trouble == "429":
            self.send_response(429)
            self.send_header("Retry-After", "1")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif not trouble:
            self.rfile = io.BytesIO(raw)
            answer(self)
        self.close_connection = True

    monkeypatch.setattr(mock_model.Handler, "do_POST", do_post)
    return calls


@pytest.mark.parametrize("trouble", ["429", "drop"])
@pytest.mark.parametrize("case", ["one person", SERIAL, PARALLEL])
def test_a_server_that_fails_until_the_time_limit_says_nothing_about_the_request(tmp_path, case, trouble, monkeypatch):
    """The tool repeats the call for minutes and says nothing. Only the request that this hits is concerned."""
    names, hit = ["alder", "birch"][: 1 if case == "one person" else 2], "birch" if case == PARALLEL else ""
    calls = server_trouble(monkeypatch, lambda owner, n, raw: trouble if owner == hit and n > 1 else "")
    slow = [shell(f"sleep 0.5; echo {n} >> alder.txt") for n in range(40)]
    access = model_server({"alder": slow if case == PARALLEL else steps("alder"), "birch": steps("birch")})
    condition = PARALLEL if case == PARALLEL else SERIAL
    job = job_for(tmp_path, None, condition, people=len(names), tool=TOOL, time_limit_s=7)
    result = drive(tmp_path, job, access)
    ends = {role: (p["stop_reason"], p["detail"]) for role, p in result["people"].items()}
    what = "HTTP 429" if trouble == "429" else "connection failed (RemoteDisconnected)"
    lost = ("harness_error", f"model server: {what}, still at the time limit")
    expected = {"A": ("time_limit", ""), "B": lost} if case == PARALLEL else dict.fromkeys(ends, lost)
    assert ends == expected and len(ends) == len(names) and calls.count(hit) > 3
    assert result["model_failure_count"] >= 3


def test_with_a_hosted_model_a_refused_request_is_a_result(tmp_path, monkeypatch):
    """The tool gives up after eight refusals in a row; the other person's turn goes on."""
    calls = server_trouble(monkeypatch, lambda owner, n, raw: "429" if owner == "birch" and n > 1 else "")
    access = model_server({"alder": steps("alder"), "birch": steps("birch")})
    job = {**job_for(tmp_path, None, PARALLEL, tool=TOOL, time_limit_s=60), "refused_counts": True}
    result = drive(tmp_path, job, access)
    assert {r: p["stop_reason"] for r, p in result["people"].items()} == {"A": "finished", "B": "rate_limit"}, result
    assert calls.count("birch") == 1 + 8 and result["tokens"]["http_429"] == 8 and result["tokens"]["waited_s"] >= 7


def test_a_server_that_fails_and_then_answers_leaves_a_result(tmp_path, monkeypatch):
    server_trouble(monkeypatch, lambda owner, n, raw: "429" if n in (2, 3) else "")
    access = model_server({"alder": [*steps("alder", 2), shell("sleep 30")]})
    result = drive(tmp_path, job_for(tmp_path, None, people=1, tool=TOOL, time_limit_s=8), access)
    assert result["people"]["A"]["stop_reason"] == "time_limit" and result["model_failure_count"] == 2


def test_a_server_that_fails_during_the_further_request(tmp_path, monkeypatch):
    server_trouble(monkeypatch, lambda owner, n, raw: "429" if b"Please resolve" in raw else "")
    further = {"head": "Please resolve", "steps": [shell("true")]}
    access = model_server({"alder": steps("alder", 1)}, further=further)
    more = {"text": "Please resolve the conflicts.", "limit_s": 4}
    result = drive(tmp_path, job_for(tmp_path, None, people=1, tool=TOOL), access, more=more)
    assert result["people"]["A"]["stop_reason"] == "finished"
    assert result["further"]["A"]["stop_reason"] == "harness_error", result


def test_question_is_answered(tmp_path):
    ask = {"op": {"action": "ask", "question": "Which name?"}}
    access = model_server({"alder": [ask, shell("sleep 1")]})
    result = drive(tmp_path, job_for(tmp_path, None, people=1, tool=TOOL), access)
    assert result["people"]["A"]["stop_reason"] == "finished", result
    assert result["questions"][0]["accepted"], result


def test_late_request_opens_its_own_turn(tmp_path):
    access = model_server({"alder": steps("alder", 1), "birch": steps("birch", 1)})
    for delay in (4, 8, 16, 32, 64):  # until A is done before B sends, however slow the machine is
        folder = tmp_path / str(delay)
        folder.mkdir()
        people = drive(folder, job_for(folder, None, SERIAL, tool=TOOL, delay=delay), access)["people"]
        assert people["B"]["sent_s"] >= delay
        if people["A"]["ended_s"] < people["B"]["sent_s"]:
            break
    assert people["A"]["ended_s"] < people["B"]["sent_s"] and people["B"]["turn"] != people["A"]["turn"]


def test_in_a_queue_the_room_gets_the_next_request_when_the_one_before_is_over(tmp_path):
    access = model_server({"alder": steps("alder"), "birch": steps("birch")})
    job = {**job_for(tmp_path, None, SERIAL, tool=TOOL), "queue": True}
    people = drive(tmp_path, job, access)["people"]
    a, b = people["A"], people["B"]
    assert a["stop_reason"] == b["stop_reason"] == "finished" and a["turn"] != b["turn"], people
    assert b["asked_s"] + 0.3 < a["ended_s"] <= b["sent_s"] < a["ended_s"] + 0.5
    for name in ("alder", "birch"):
        assert (tmp_path / "repo" / f"{name}.txt").read_text().split() == [f"{name}-{i}" for i in range(3)]


def test_a_queue_does_not_go_on_while_the_one_before_waits_for_background_work(tmp_path):
    """The agent says nothing in these seconds, but its turn is not over."""
    begin = {"op": {"action": "shell", "command": "sleep 4; echo x > job.txt", "background": True}}
    people = {"alder": [begin, {"op": {"action": "wait", "reason": "the job"}}, shell("cat job.txt > after.txt")], "birch": steps("birch", 1)}
    result = drive(tmp_path, {**job_for(tmp_path, None, SERIAL, tool=TOOL), "queue": True}, model_server(people))
    a, b = result["people"]["A"], result["people"]["B"]
    assert a["stop_reason"] == b["stop_reason"] == "finished", result
    assert a["sent_s"] + 4 < a["ended_s"] <= b["sent_s"] and (tmp_path / "repo" / "after.txt").read_text() == "x\n"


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
