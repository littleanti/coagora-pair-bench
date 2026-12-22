"""Bookkeeping around a run, with rooms and evaluation replaced by stand-ins."""

from __future__ import annotations

import json
import types

import pytest

from pairbench import cli, collect, containers, evaluate, runner, store, upstream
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
    "features": {TASK: [1, 2]},
}


@pytest.fixture
def work(tmp_path, monkeypatch):
    """A prepared work folder; ``state`` decides how the next runs go."""
    for feature in (1, 2):
        folder = tmp_path / "cooperbench/dataset/lib_task/task1" / f"feature{feature}"
        folder.mkdir(parents=True)
        (folder / "feature.md").write_text(f"feature {feature}")
        (folder / "feature.patch").write_text("patch")
    (tmp_path / "prepared.json").write_text(json.dumps(PREPARED))
    state = types.SimpleNamespace(path=tmp_path, errors=[], jobs=[], passed=True)

    def session(client, image, volume, settings, jobs, access, keep, mocks):
        state.jobs.append(jobs)
        if state.errors:
            raise containers.RoomError(state.errors.pop(0))
        done = []
        for job in jobs:
            people = {
                p["role"]: {"stop_reason": "finished", "detail": "claimed", "sent_s": p["delay_s"],
                            "answered_s": p["delay_s"] + 10, "stream_drops": 0}
                for p in job["people"]
            }  # fmt: skip
            tokens = {"calls": 2, "input": 100, "cached": 0, "output": 5, "unreported": 0}
            done.append(({"failure": "", "patch_is_utf8": True, "people": people, "confirmations": [], "questions": [],
                          "tokens": tokens, "model_failures": []}, "diff"))  # fmt: skip
        return done

    def score(client, images, settings, dataset, task, features, condition, patches):
        tests = [{"feature": f, "passed": state.passed, "ran": True, "output": "log"} for f in features]
        combine = {"status": "clean", "seconds": 1.0} if condition == SEPARATE else None
        return {"tests": tests, "both_passed": state.passed, "combine": combine, "timed_out": False, "seconds": 1}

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
    assert text.count("are not distinguishable") == 3
    assert "| separate | 5 | 40.0 | 10.0 | 10.0 | 1.0 | 200 | 10 |" in text


def test_rows_hold_what_the_report_needs(work):
    call(work, "pilot")
    call(work, "select")
    call(work, "run", "--allow-few-pairs", "--b-delay", "30")
    by = {r["condition"]: r for r in rows(work, "run")}
    assert set(by) == set(CONDITIONS)
    for row in by.values():
        assert row["both_finished_s"] == 40 and row["people"]["B"]["seconds"] == 10
        assert [row["people"][r]["feature"] for r in "AB"] == [1, 2]
    assert by[SEPARATE]["tokens"]["input"] == 200 and by[PARALLEL]["tokens"]["input"] == 100
    assert [len(jobs) for jobs in work.jobs[-3:]].count(2) == 1  # only separate opens two rooms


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


def test_run_needs_the_settings_of_the_pilot_except_the_delay(work, capsys):
    call(work, "pilot")
    call(work, "select")
    assert call(work, "run", "--allow-few-pairs", "--time-limit", "100") == 2
    assert "options.time_limit_s" in capsys.readouterr().err
    assert call(work, "run", "--allow-few-pairs", "--b-delay", "5", "--limit", "1") == 0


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


def test_local_address_is_translated_for_containers():
    moved = runner.in_container({"base_url": "http://127.0.0.1:8000/v1", "api_key": "k"})
    assert moved == {"base_url": "http://host.docker.internal:8000/v1", "api_key": "k"}
    assert runner.in_container(moved) == moved


def test_options_of_the_harness_cannot_be_overridden():
    for arg in ("--model=x", "--api-key", "-m"):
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

    def __init__(self, merge="clean", output="ok", control=True, passed=False):
        self.merge, self.output, self.control, self.passed = merge, output, control, passed
        self.controls = 0

    def _parse_results(self, output):
        return {"passed": int("ok" in output), "failed": 0}

    def test_merged(self, *args, **kw):
        side = {"passed": self.passed, "test_output": self.output}
        return {"apply_status": {"agent1": "applied", "agent2": "applied"}, "error": None,
                "merge": {"status": self.merge, "strategy": "naive"}, "feature1": side, "feature2": side}  # fmt: skip

    def run_patch_test(self, repo, number, feature, patch, **kw):
        self.controls += patch is None
        ok = self.control if patch is None else self.passed
        error = "Agent patch is empty" if patch == "\n" else None
        return {"passed": ok, "output": self.output, "error": error}


def scored(monkeypatch, evaluator, features=(1, 2), patches=("a", "b")) -> dict:
    monkeypatch.setattr(upstream, "load_evaluator", lambda folder=None: evaluator)
    task = types.SimpleNamespace(repo="lib_task", number=1)
    settings = Settings(model_profile=PROFILE)
    condition = SEPARATE if len(features) == 2 else "alone"
    return evaluate.score(None, {}, settings, None, task, list(features), condition, list(patches))


def test_colliding_patches_are_a_failed_pair_not_a_harness_error(monkeypatch):
    evaluator = Evaluator(merge="conflicts", output="")
    result = scored(monkeypatch, evaluator)
    assert not result["both_passed"] and result["combine"]["status"] == "conflicts"
    assert evaluator.controls == 0


def test_tests_that_never_ran_are_checked_with_the_reference_solution(monkeypatch):
    broken_patch = scored(monkeypatch, Evaluator(output="", control=True))
    assert not broken_patch["both_passed"] and broken_patch["tests"][0]["control_passed"]
    with pytest.raises(evaluate.EvaluationError, match="reference solution of feature 1 fails"):
        scored(monkeypatch, Evaluator(output="", control=False))


def test_an_empty_patch_is_a_failed_feature(monkeypatch):
    assert scored(monkeypatch, Evaluator(), (1,), ("",))["both_passed"] is False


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
