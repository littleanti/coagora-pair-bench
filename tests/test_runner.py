"""Bookkeeping around a run, with rooms and evaluation replaced by stand-ins."""

from __future__ import annotations

import json
import types
from collections import Counter

import pytest
import requests

from pairbench import cli, collect, containers, evaluate, hiding, plan, store, upstream
from pairbench.relay import Relay, RelayError
from pairbench.settings import (
    CONDITIONS,
    PARALLEL,
    SEPARATE,
    Settings,
    UsageError,
    check_label,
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
    "installs": {TASK: {"1": ["failed: pip install usual"]}},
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
    state = types.SimpleNamespace(path=tmp_path, errors=[], jobs=[], passed=True, merge="clean", scored="clean", late=1)

    def session(client, image, volume, settings, jobs, access, keep, as_scored):
        state.jobs.append(jobs)
        if state.errors:
            raise containers.RoomError(state.errors.pop(0))
        results = []
        for job in jobs:
            people = {
                p["role"]: {"stop_reason": "finished", "detail": "named", "sent_s": p["delay_s"] * state.late, "turn": "turn-1",
                            "ended_s": p["delay_s"] + 10, "named_s": 1, "stream_drops": 0}
                for p in job["people"]
            }  # fmt: skip
            tokens = {"calls": 2, "input": 100, "cached": 0, "output": 5, "unreported": 0}
            results.append({"failure": "", "patch_is_utf8": True, "patch_saved_as_is": True, "parallel": False, "way_ms": 1.5, "people": people, "further": {}, "confirmations": [],
                            "questions": [], "tokens": tokens, "model_failures": []})  # fmt: skip
        merge = resolved = None
        if as_scored:
            merge = {"status": state.merge, "seconds": 2.0}
            if state.merge == "conflicts":
                further = {"stop_reason": "finished", "detail": "named", "sent_s": 50.0, "ended_s": 57.0}
                results[1]["further"], resolved = {"B": further}, "resolved"
        return containers.Outcome(results, ["diff"] * len(jobs), merge, resolved)

    def score(client, images, settings, dataset, task, features, condition, patches, resolved):
        tests = [{"feature": f, "passed": state.passed, "ran": True, "output": "log"} for f in features]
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


def test_a_request_of_b_that_is_off_its_time_is_a_harness_error(work):
    call(work, "pilot")
    call(work, "select")
    work.late = 0.5  # 2 s instead of 4 s
    assert call(work, "run", "--allow-few-pairs") == 2
    assert rows(work, "run")[0]["harness_error"] == "B's request came 2.0 s after A's, not 4 s"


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

    def __init__(self, merge="clean", output="ok", control=True, passed=False, solo=True, errors=0):
        self.merge, self.output, self.control, self.passed = merge, output, control, passed
        self.solo, self.errors = solo, errors
        self.calls: list[str] = []

    def _parse_results(self, output):
        return {"passed": int("ok" in output), "failed": 0}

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


def scored(monkeypatch, evaluator, features=(1, 2), patches=("a", "b"), resolved=None) -> dict:
    monkeypatch.setattr(upstream, "load_evaluator", lambda folder=None: evaluator)
    task = types.SimpleNamespace(repo="lib_task", number=1)
    settings = Settings(model_profile=PROFILE)
    condition = SEPARATE if len(features) == 2 else "alone"
    return evaluate.score(None, {}, settings, None, task, list(features), condition, list(patches), resolved)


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
    result = scored(monkeypatch, evaluator, resolved="whole")
    assert result["passed"] is solved and not result["merge"]["passed_as_merged"]
    assert evaluator.calls == ["merged", "solo whole"]


@pytest.mark.parametrize("merge", ["clean", "identical"])
@pytest.mark.parametrize("passed", [True, False])
def test_merged_changes_count_as_the_evaluator_says(monkeypatch, merge, passed):
    result = scored(monkeypatch, Evaluator(merge=merge, passed=passed))
    assert result["passed"] is result["merge"]["passed_as_merged"] is passed


def test_an_evaluation_error_is_scored_again(monkeypatch):
    evaluator = Evaluator(passed=True, errors=2)
    result = scored(monkeypatch, evaluator)
    assert result["passed"] and result["tries"] == 3 and evaluator.calls == ["merged"] * 3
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


def test_tests_that_never_ran_are_checked_with_the_reference_solution(monkeypatch):
    broken_patch = scored(monkeypatch, Evaluator(output="", control=True))
    assert not broken_patch["passed"] and broken_patch["tests"][0]["control_passed"]
    with pytest.raises(evaluate.EvaluationError, match="reference solution of feature 1 fails"):
        scored(monkeypatch, Evaluator(output="", control=False))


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
    assert all(lines == ["failed: pip solution"] for lines in result["installs"].values())
    return [{k: v for k, v in e.items() if k != "detail"} for e in result["left_out"]]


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


@pytest.mark.parametrize(
    "output, expected",
    [
        ("tests/a.py::t[a b] PASSED  [ 1%]\ntests/a.py::u FAILED\nFAILED tests/a.py::u - x", {"tests/a.py::t[a b]": True, "tests/a.py::u": False}),
        ("[gw0] [ 50%] PASSED tests/a.py::t \n[gw1] [100%] ERROR tests/a.py::u ", {"tests/a.py::t": True, "tests/a.py::u": False}),
        ("--- FAIL: TestX (0.00s)\n    --- PASS: TestX/a (0.00s)\nok  \tpkg", {"TestX": False, "TestX/a": True}),
        ("test eval::x ... ok\ntest y ... FAILED\ntest result: FAILED. 1 passed", {"eval::x": True, "y": False}),
        ("  ✓ adds (5 ms)\n  ✕ takes away", {"adds": True, "takes away": False}),
        ("nothing ran", {}),
    ],
)  # fmt: skip
def test_the_result_of_each_test_is_read_from_the_output(output, expected):
    assert hiding.outcomes(output) == expected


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
            {"what": "failed: pip install new", "usual": False}, {"what": "failed: pip install usual", "usual": True}
        ]  # fmt: skip
    assert "parallel: /opt/pairbench-tool/venv/bin/agent-cli web" in capsys.readouterr().out
