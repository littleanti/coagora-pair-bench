"""The two parts of ``study-followup/PLAN.md``: their conditions, and that they are planned and reported as one."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest
from test_hosted import call, go_list, row, section, server, tiny  # noqa: F401  (a fixture)
from test_hosted import CONFIG as HOSTED
from test_mixed import work  # noqa: F401  (a fixture)
from test_runner import PREPARED, TASK

from pairbench import cli, collect, costs, hosted_report, mixed, mixed_report, plan, runner, stats, store, studies
from pairbench.settings import CACHE_MARK, PARALLEL, SERIAL, Settings, UsageError, check_pin, check_server
from pairbench.studies import DEEPSEEK, FOLLOWUP_A, FOLLOWUP_B, LATE, PLAIN

MANY = [(f"t{n % 12}/t1", 1, n) for n in range(2, 32)]


def test_every_condition_is_as_often_in_every_place_and_behind_every_other_one():
    for study, times in ((FOLLOWUP_A, 2), (FOLLOWUP_B, 1)):
        places = Counter((place, c) for order in study.orders for place, c in enumerate(order))
        behind = Counter(pair for order in study.orders for pair in zip(order, order[1:], strict=False))
        some = len(study.conditions)
        assert (len(places), len(behind)) == (some * some, some * (some - 1)) and {*places.values(), *behind.values()} == {times}
    pairs = [(f"t{n}/t1", 1, 2) for n in range(35)]
    a, b = FOLLOWUP_A.schedule(pairs, 2), FOLLOWUP_B.schedule(pairs, 1)
    assert (len(a), len(b)) == (210, 140)
    firsts = Counter(run[3] for run in a[::3])
    assert sorted(firsts.values()) == [23, 23, 24]
    assert all([r[3] for r in a if r[:3] == p and r[4] == 1] != [r[3] for r in a if r[:3] == p and r[4] == 2] for p in pairs)
    assert (FOLLOWUP_A.repetitions, FOLLOWUP_B.repetitions) == (2, 1)


def rows_of(study, pairs=MANY, **by_condition) -> list[dict]:
    """Every run of a study; ``by_condition``: what its runs have besides, by the number of the pair."""
    rows = []
    for t, a, b, c, n in study.schedule(pairs, study.repetitions):
        made = row((t, a, b), c, n, **by_condition.get(c.replace("-", "_"), lambda i: {})(pairs.index((t, a, b))))
        rows.append({**made, "key": [study.name, *made["key"][1:]], "early_answers": {LATE: False, PLAIN: "plain"}.get(c, True)})
    return rows


def config_of(study) -> dict:
    return {**HOSTED, "study": study.name, "repetitions": study.repetitions}


def report_on(study, rows, others, pairs=MANY, ended=None) -> str:
    return mixed_report.build(config_of(study), pairs, [], rows, {}, {}, [], [], None, ended, others=others)


def waits(c: float, d: float):
    return lambda i: {"C": c + i / 100, "D": d + i / 100}


def corrected(text: str) -> dict[str, tuple[str, str]]:
    """``{comparison: (p, p by Holm)}`` of the first table of comparisons."""
    lines = text.partition("## The comparisons named in advance, all blocks")[2].partition("\n#")[0].splitlines()
    return {c[0]: (c[-2], c[-1]) for c in (x.strip("| ").split(" | ") for x in lines if x.startswith(("| A", "| B"))) if c[0][:2] in ("A1", "A2", "B1", "B2")}


def test_the_four_comparisons_of_both_parts_are_corrected_together():
    a = rows_of(FOLLOWUP_A, serial=waits(10, 30), serial_plain=waits(20, 30.5))
    b = rows_of(FOLLOWUP_B, serial=waits(10, 20), serial_late=lambda i: {"C": 11 if i % 3 else 9, "D": 21 if i % 4 else 18})
    part = {s: mixed_report.other_part(config_of(s), MANY, r, None) for s, r in ((FOLLOWUP_A, a), (FOLLOWUP_B, b))}
    assert all(o.over and len(o.p) == 2 for o in part.values())
    together = stats.holm([*part[FOLLOWUP_A].p, *part[FOLLOWUP_B].p])
    assert together[:2] != stats.holm(part[FOLLOWUP_A].p)  # so the other part does count
    of_a, of_b = report_on(FOLLOWUP_A, a, [part[FOLLOWUP_B]]), report_on(FOLLOWUP_B, b, [part[FOLLOWUP_A]])
    assert [p for _, p in corrected(of_a).values()] + [p for _, p in corrected(of_b).values()] == [mixed_report._p(p) for p in together]
    assert "counts the 2 comparisons of followup-luna, too" in of_a and "counts the 2 comparisons of followup-deepseek, too" in of_b
    assert "| `serial-plain` | questions |" in of_a and "- **serial-plain**: as serial" in of_a
    assert "- **parallel**" not in of_a and "- **serial-late**" in of_a and "- **parallel**" in of_b and "- **serial-late**" in of_b
    assert "| the instruction | " in of_a and "| answering early | " in of_a and "| the instruction | " not in of_b
    for text in (of_a, of_b):
        assert "pairs of the earlier studies" not in text and "An own turn for a quick question" not in text and mixed_report.C_SEEN in text


def test_no_part_is_reported_on_before_the_other_one_is_over():
    a, b = (rows_of(s, serial=waits(10, 30)) for s in (FOLLOWUP_A, FOLLOWUP_B))
    open_ = mixed_report.other_part(config_of(FOLLOWUP_B), MANY, b[:-1], None)
    assert not open_.over and open_.p == []
    for ended in (None, {"at": "2099-01-01T00:00:00+00:00", "why": "x"}):
        text = report_on(FOLLOWUP_A, a[: 20 if ended else None], [open_], ended=ended)
        assert "**No comparison yet:** followup-luna, of the same plan, is not over." in text
        assert "Holm" not in text and "described, not tested" not in text.lower() and "A1." not in text


def test_a_part_that_ended_early_counts_in_the_correction_only_if_it_can_be_tested():
    b, end = rows_of(FOLLOWUP_B, serial=waits(10, 20)), {"at": "2099-01-01T00:00:00+00:00", "why": "x"}
    assert len(mixed_report.other_part(config_of(FOLLOWUP_B), MANY, b[: 24 * 4 + 3], end).p) == 2
    few = mixed_report.other_part(config_of(FOLLOWUP_B), MANY, b[: 23 * 4 + 3], end)
    assert few.over and few.p == []
    a = rows_of(FOLLOWUP_A, serial=waits(10, 30), serial_plain=waits(20, 30.5))
    text = report_on(FOLLOWUP_A, a, [few])
    alone = stats.holm(mixed_report.other_part(config_of(FOLLOWUP_A), MANY, a, None).p)
    assert "ended too early for a test, so the correction goes without it" in text
    assert [p for _, p in corrected(text).values()] == [mixed_report._p(p) for p in alone]


def test_no_relevant_difference_is_said_only_if_the_whole_interval_is_near_1():
    rows = rows_of(FOLLOWUP_A, serial=lambda i: {"C": 20 + i % 3, "D": 20 * 3 ** (i % 3 - 1)}, serial_plain=lambda i: {"C": 21, "D": 20 + i % 2})
    part = [mixed_report.Other("followup-luna", True, [])]
    said = [x for x in report_on(FOLLOWUP_A, rows, part).partition("## The same")[0].splitlines() if x.startswith("- A")]
    assert "**no relevant difference**: the whole interval lies between 0.5 and 2" in said[0]
    assert "not shown: the interval does not lie wholly between 0.5 and 2" in said[1] and "relevant" not in said[1]
    # A difference that is shown, D's 0.75 wholly between 0.5 and 2, C's 0.25 not.
    rows = rows_of(FOLLOWUP_A, serial=lambda i: {"C": 5 + i / 100, "D": 15 + i % 2}, serial_plain=lambda i: {"C": 20, "D": 20})
    said = [x for x in report_on(FOLLOWUP_A, rows, part).partition("## The same")[0].splitlines() if x.startswith("- A")]
    assert said[0].endswith("sooner, as expected.") and said[1].endswith("sooner, as expected, but by less than a factor of 2: the whole interval lies between 0.5 and 2.")
    rows = rows_of(FOLLOWUP_B, serial=waits(20, 20), serial_late=waits(20, 20))
    assert "no difference shown" in report_on(FOLLOWUP_B, rows, [mixed_report.Other("followup-deepseek", True, [])])


@pytest.mark.parametrize("condition, right", [(SERIAL, True), (LATE, False), (PLAIN, "plain"), (PARALLEL, True)])
def test_a_room_says_exactly_what_its_condition_means(condition, right):
    wrong = {said: mixed.wrong_early_answers(condition, said) for said in (True, False, "plain", None)}
    assert wrong.pop(right) == ""
    words = {True: "works with early answers on", False: "works with early answers off", "plain": "works with early answers plain", None: "does not say whether early answers are on"}
    assert wrong == {said: f"the room {words[said]}" for said in wrong} and len(wrong) == 3
    assert mixed.wrong_early_answers(condition, 1)  # is not true


def test_runs_in_which_the_tool_said_answer_now_are_counted(tmp_path):
    def history(name: str, *contents: str, tool: str = "wait") -> Path:
        path = tmp_path / name / "room-1/sessions/17/history.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text("".join(json.dumps({"tool": tool, "content": c}) + "\n" for c in contents))
        return tmp_path / name

    refused = "Observation: wait refused — 1 notice arrived while you were thinking; it is right below. Deal with it first."
    one = "Observation: wait refused — somebody wrote while you were thinking; their message is right below. Answer now with `complete`: ..."
    both = one.replace("Answer now", "Answer the user now")
    assert collect.told_to_answer(history("a", refused, one, both)) == 2 and collect.told_to_answer(history("b", refused)) == 0
    assert collect.told_to_answer(history("c", both, tool="read_file")) == 0 and collect.told_to_answer(tmp_path / "none") is None
    runs = {(("t/t1", 1, 2), c, 1): {"n": n} for c, n in ((SERIAL, 2), (LATE, 0), (PLAIN, None))}
    text = "\n".join(hosted_report.told_to_answer(runs, lambda r: r["n"], FOLLOWUP_A))
    assert "| serial | 1 | 1 | 2 |" in text and "| serial-late | 1 | 0 | 0 |" in text and "| serial-plain | 0 | 0 | 0 |" in text
    assert "told the agent to answer now" in report_on(FOLLOWUP_A, rows_of(FOLLOWUP_A), [mixed_report.Other("followup-luna", True, [])])


def test_both_parts_from_the_trials_to_the_reports(tiny, capsys, tmp_path, monkeypatch):  # noqa: F811
    root, a, b = tiny.path / "mock/reference", FOLLOWUP_A.name, FOLLOWUP_B.name
    options = [*server(tiny), "--b-delay", "1"]

    def refused(words: str, *command: str) -> None:
        assert call(tiny, *command) == 2 and words in capsys.readouterr().err

    def go(name: str) -> str:
        assert call(tiny, "summary", "--trial", name, "--server", str(tiny.path / "server.json")) == 0
        return capsys.readouterr().out

    def trial(study: str, name: str) -> None:
        assert call(tiny, "mixed", "questions", "--study", study, "--trial", name, "--pair", f"{TASK}:1+3") == 0
        assert call(tiny, "mixed", "run", "--study", study, "--trial", name, *options) == 0

    trial(a, "a")
    assert "next: pairbench summary --trial a --server FILE" in capsys.readouterr().out
    rows = store.read(root / "trial-a/results.jsonl")[0]
    assert [(r["condition"], r["early_answers"], r["harness_error"]) for r in rows] == [(SERIAL, True, ""), (LATE, False, ""), (PLAIN, "plain", "")]
    assert ["--early-answers plain" in " ".join(j["room_cmd"]) for j in tiny.jobs] == [False, False, True]
    text = go("a")
    found = go_list(text)
    assert not [c for c in found if "delay" in c or c.startswith("solo")] and "Solo runs are missing" not in text
    assert (found["forecast for everything, hours"][1:], found["forecast for everything, $"][2]) == (("at most 60", "yes"), "yes")
    assert "followup-luna has no complete trial with its solo runs yet. What is left of it: its hours are not in the forecast, and of its dollars the $16" in text

    def made(study: str) -> hosted_report.Before:
        name = {a: "a", b: "b"}[study]
        return cli._before(cli.parser().parse_args(["summary", "--trial", name, "--work", str(tiny.path), "--mock", "reference"]), name)

    assert made(a).reserved == 16 and hosted_report.forecast(made(a), 2)[1] == pytest.approx(16 + hosted_report.whole_cost(made(a), 2))
    # Part A can be frozen now. What the main study has frozen is here made from the trial.
    settings = {k: v for k, v in runner.read_config(root / "trial-a").items() if k in ("cooperbench", "mock", "model", "options", "server", "tool")}
    asked = {k: v for k, v in json.loads((root / "trial-a/questions.json").read_text()).items() if k != "sha256"}
    old = plan.freeze({**asked, "delays_s": {"B": 1, "C": 2, "D": 3}, "solo": {"config": settings}, "earlier_pairs": []})
    (tmp_path / "old.json").write_text(json.dumps(old))
    make = ["mixed", "questions", "--study", a, "--after-trial", "a", "--repetitions", "2"]
    with monkeypatch.context() as m:
        m.setitem(studies.STUDIES, a, replace(FOLLOWUP_A, most_hours=1e-9))
        refused("the plan stops here, before the first run: the forecast is 0.0 hours for everything", *make, "--same-as", str(tmp_path / "old.json"))
    refused("name them with --same-as", *make)
    refused("is for --study followup-deepseek and followup-luna", "mixed", "questions", "--study", "deepseek", "--same-as", str(tmp_path / "old.json"))
    refused("and not for their trials", "mixed", "questions", "--study", b, "--trial", "x", "--same-as", str(tmp_path / "old.json"))
    (tmp_path / "other.json").write_text(json.dumps({**old, "pairs": []}))
    refused("its hash does not match", *make, "--same-as", str(tmp_path / "other.json"))
    assert call(tiny, *make, "--same-as", str(tmp_path / "old.json")) == 0
    new = json.loads((root / a / "questions.json").read_text())
    assert {k: new[k] for k in ("pairs", "delays_s", "images", "files")} == {k: old[k] for k in ("pairs", "delays_s", "images", "files")}
    assert (new["same_as"]["questions"], new["repetitions"]) == (old["sha256"], 2) and plan.check_frozen(new, allow_few=True)

    trial(b, "b")
    assert made(a).reserved == 16  # its solo runs are missing
    assert call(tiny, "pilot", "--once", *server(tiny)) == 0
    assert go_list(go("a"))["forecast for everything, $"][2] == "yes"
    alone, both = (hosted_report.forecast(x, 2)[1] for x in (made(a)._replace(rest=[]), made(a)))
    assert made(a).reserved == 0 and made(a).rest[0][1] == 1 and both == pytest.approx(alone + costs.add_up(made(a).rest[0][0].calls).at_most)
    found, (other, left) = go_list(go("b")), made(b).rest[0]
    assert found["solo runs that pass"] == ("3 of 3", "at least 50%", "yes") and (left, len(other.rows)) == (2, 3)  # two repetitions of a pair
    assert found["forecast for the whole of this study, $"][1:] == ("at most 16", "yes")
    solo, of_trial = (costs.add_up(costs.calls(root / f / "calls.jsonl")).known for f in ("pilot", "trial-b"))
    assert hosted_report.whole_cost(made(b), 1) == pytest.approx(solo + 2 * of_trial)  # without part A

    # Part B makes its questions from its own solo runs, when A's are frozen already.
    make = ["mixed", "questions", "--study", b, "--after-trial", "b", "--repetitions", "1"]
    refused("name them with --same-as", *make)
    refused(f"2 pairs are not the same as in --same-as, or have another question or image: {TASK}:1+2, {TASK}:1+3", *make, "--same-as", str(tmp_path / "old.json"))
    assert not (root / b / "questions.json").exists()
    with monkeypatch.context() as m:  # the same pair as in the main study, as it is made here
        m.setattr(cli, "_check_same_questions", lambda made, old: (tmp_path / "same.json").write_text(json.dumps(made)))
        m.setattr(store, "write", lambda *a, **k: None)
        assert call(tiny, *make, "--same-as", str(tmp_path / "old.json")) == 0
    main = json.loads((tmp_path / "same.json").read_text())
    for wrong in ({"images": {TASK: "sha256:other"}}, {"pairs": [{**main["pairs"][0], "question": {**main["pairs"][0]["question"], "name": "x"}}]}):
        (tmp_path / "wrong.json").write_text(json.dumps(plan.freeze({k: v for k, v in {**main, **wrong}.items() if k != "sha256"})))
        refused("1 pairs are not the same", *make, "--same-as", str(tmp_path / "wrong.json"))
    make += ["--same-as", str(tmp_path / "same.json")]
    with monkeypatch.context() as m:
        m.setitem(studies.STUDIES, b, replace(FOLLOWUP_B, most_dollars=1e-9))
        refused("for the whole of followup-luna, and at most $1e-09 are planned. The authors decide anew", *make)
    assert call(tiny, *make) == 0

    run = ["--allow-few-pairs", *server(tiny)]
    refused("the runs of the study with the same questions", "mixed", "run", "--study", a, *run, "--time-limit", "77")
    capsys.readouterr()
    assert call(tiny, "mixed", "run", "--study", a, *run) == 0
    assert runner.read_config(root / a)["delays_s"] == {"A": 0.0, "B": 1.0, "C": 2.0, "D": 3.0}
    capsys.readouterr()
    assert call(tiny, "mixed", "report", "--study", a) == 0
    assert "**No comparison yet:** followup-luna, of the same plan, is not over" in capsys.readouterr().out
    assert call(tiny, "mixed", "run", "--study", b, *run) == 0
    assert [r["condition"] for r in store.read(root / b / "results.jsonl")[0]] == [SERIAL, LATE, PLAIN, PARALLEL]
    capsys.readouterr()
    assert call(tiny, "mixed", "report", "--study", a) == 0
    assert "counts the 2 comparisons of followup-luna, too" in capsys.readouterr().out


def test_a_part_that_is_not_made_is_ended_before_its_first_run(tiny, capsys):  # noqa: F811
    folder = tiny.path / "mock/reference" / FOLLOWUP_B.name
    assert call(tiny, "mixed", "report", "--study", FOLLOWUP_B.name, "--ended", "its trial failed") == 0
    assert "followup-luna is not made, and the report of followup-deepseek goes without it" in capsys.readouterr().out
    assert runner.ended(folder)["why"] == "its trial failed"
    assert call(tiny, "mixed", "questions", "--study", FOLLOWUP_A.name, "--trial", "a", "--pair", f"{TASK}:1+3") == 0
    assert call(tiny, "mixed", "run", "--study", FOLLOWUP_A.name, "--trial", "a", *server(tiny), "--b-delay", "1") == 0
    capsys.readouterr()
    assert call(tiny, "summary", "--trial", "a", "--server", str(tiny.path / "server.json")) == 0
    text = capsys.readouterr().out  # the forecast is that of the part that is left
    assert go_list(text)["forecast for everything, $"][2] == "yes" and "needs a complete trial" not in text
    assert call(tiny, "mixed", "run", "--study", FOLLOWUP_B.name, *server(tiny)) == 2
    assert "the study was ended on" in capsys.readouterr().err
    assert call(tiny, "mixed", "report", "--study", "deepseek", "--ended", "x") == 2  # has no other part


def test_a_room_that_does_not_work_as_the_condition_says_does_not_count(tiny, monkeypatch):  # noqa: F811
    monkeypatch.setattr(collect, "early_answers", lambda folder: True)
    assert call(tiny, "mixed", "questions", "--study", FOLLOWUP_A.name, "--trial", "a", "--pair", f"{TASK}:1+3") == 0
    call(tiny, "mixed", "run", "--study", FOLLOWUP_A.name, "--trial", "a", *server(tiny), "--b-delay", "1", "--condition", PLAIN)
    made = store.read(tiny.path / "mock/reference/trial-a/results.jsonl")[0]
    assert {r["harness_error"] for r in made} == {"the room works with early answers on"}


@pytest.mark.parametrize("study", [FOLLOWUP_A, FOLLOWUP_B])
def test_a_study_can_be_named(study):
    assert studies.of({"study": study.name}) is study and set(study.together) <= set(studies.STUDIES)
    assert all(b != a and {a, b} <= set(study.conditions) for _, _, a, b, _ in study.primary)


def test_the_files_of_the_plan_fit_the_harness_and_part_a_fits_the_main_study():
    here = Path(__file__).parents[1]
    files = {m: [json.loads((here / f"study-followup/{kind}-{m}.json").read_text()) for kind in ("server", "profile")] for m in ("deepseek", "luna")}
    for server_, profile in files.values():
        check_pin(check_server(server_), profile)
    assert {s["spending_limit"] for s, _ in files.values()} == {25}  # one work folder, one limit
    server_, profile = files["deepseek"]
    old = json.loads((here / "study-deepseek/questions.json").read_text(encoding="utf-8"))["solo"]["config"]
    named = {k: v for k, v in server_.items() if k != "spending_limit"}
    mine = runner.make_config(PREPARED, Settings(model_profile=profile), "deepseek-v4.1-flash-1214", "", server=named)
    other = runner.differences(old, {k: mine.get(k) for k in old})
    assert {name.partition(".")[0] for name in other} <= {"tool", "cooperbench"}, other  # those of this test


SECOND = "## The same times, if a wrong answer counts as the longest time"


def without(text: str, head: str) -> str:
    """The report without this section."""
    before, _, rest = text.partition(head)
    return before + rest[rest.index("\n#") + 1 :]


def audited(study, rows, config=None, read: dict | None = {}, **more) -> str:  # noqa: B006
    others = [mixed_report.Other(name, True, [0.5, 0.5]) for name in study.together]
    return mixed_report.build({**config_of(study), **(config or {})}, MANY, [], rows, {}, read, [], [], None, None, others=others, **more)


def test_a_wrong_answer_counts_as_the_longest_time_in_a_second_look_only():
    """The agent announces an answer after 3 s and never gives it: that is no early answer."""
    rows = rows_of(FOLLOWUP_B, serial=waits(3, 20), serial_late=waits(60, 70), serial_plain=waits(30, 30), parallel=waits(5, 5))
    for r in rows:
        r["asked"]["C"]["right"] = r["asked"]["D"]["right"] = True
    fine = audited(FOLLOWUP_B, rows)
    for r in rows:
        r["asked"]["C"]["right"] = r["condition"] != "serial" or MANY.index(tuple(r["key"][1:4])) >= 20
    text = audited(FOLLOWUP_B, rows)
    first = "## The comparisons named in advance, all blocks"
    table = section(text, first).partition("###")[0]
    assert table == section(fine, first).partition("###")[0] and "B1. answering early" in table  # no say in the verdict
    look = section(text, SECOND)
    assert "| serial | 30 | 20 of 30 | 0 of 30 | 3.1 | - |" in look and "| serial-late | 30 | 0 of 30 | 0 of 30 | - | - |" in look
    (b1,) = (x.split(" | ") for x in look.splitlines() if x.startswith("| B1"))
    (b2,) = (x.split(" | ") for x in look.splitlines() if x.startswith("| B2"))
    assert float(b1[3].split()[0]) > 1 > float(b2[3].split()[0]) and "p, Holm" not in look  # 20 of 30 are the longest time now
    assert look.count("| described, code question") == look.count("| described, progress question") == 4
    (said,) = (x for x in look.splitlines() if x.startswith("- B1"))
    assert "**the second look does not agree with the result:** its median does not lie on the same side of 1" in said
    assert f"`serial` took {b1[3].split()[0]} times as long as `serial-late` {b1[3].partition(' ')[2]}." in said and "in the abstract, too" in said
    assert "- B2. answering early, progress question: by the rule of the plan, the second look does not contradict the result." in look
    assert "set down in the plan before the first counted run" in look and "after the fact" not in look


def test_the_report_says_so_if_only_the_interval_of_the_second_look_includes_1():
    rows = rows_of(FOLLOWUP_A, serial=waits(3, 20), serial_plain=waits(60, 70))
    for r in rows:
        r["asked"]["D"]["right"] = True
        r["asked"]["C"]["right"] = r["condition"] != "serial" or int(r["key"][1][1:].partition("/")[0]) >= 5  # wrong in 5 of 12 tasks
    look = section(audited(FOLLOWUP_A, rows), SECOND)
    (said,) = (x for x in look.splitlines() if x.startswith("- A1"))
    (cell,) = (x.split(" | ")[3] for x in look.splitlines() if x.startswith("| A1"))
    low, high = map(float, cell.partition("[")[2].strip("]").split(", "))
    assert float(cell.split()[0]) < 1 and low < 1 < high
    assert "the result:** its interval includes 1, and that of the result does not. The paper" in said and "same side" not in said


@pytest.mark.parametrize("wrong_in, tested, contradicts", [(4, True, True), (0, True, False), (4, False, False)])
def test_the_report_says_so_if_no_relevant_difference_does_not_hold_in_the_second_look(wrong_in, tested, contradicts):
    """The medians are on one side of 1 and both intervals include 1, but only the first lies wholly between 0.5 and 2."""
    rows = rows_of(FOLLOWUP_A, serial=lambda i: {"C": 23 if (i + 2) % 12 < 5 else 19, "D": 20}, serial_plain=lambda i: {"C": 20.5, "D": 21})
    for r in rows:
        r["asked"]["D"]["right"] = True
        r["asked"]["C"]["right"] = r["condition"] != "serial" or int(r["key"][1][1:].partition("/")[0]) >= wrong_in
    ended = None
    if not tested:  # too few pairs are left for a test
        rows, ended = [r for r in rows if MANY.index(tuple(r["key"][1:4])) < 20], {"at": "2099-01-01T00:00:00+00:00", "why": "x"}
    others = [mixed_report.Other("followup-luna", True, [0.5, 0.5])]
    text = mixed_report.build(config_of(FOLLOWUP_A), MANY, [], rows, {}, {}, [], [], None, ended, others=others)
    assert ("- A1. " in text.partition(SECOND)[0] and "**no relevant difference**" in text.partition(SECOND)[0]) == tested
    (said,) = (x for x in section(text, SECOND).splitlines() if x.startswith("- A1"))
    (cell,) = (x.split(" | ")[3] for x in section(text, SECOND).splitlines() if x.startswith("| A1"))
    low, high = map(float, cell.partition("[")[2].strip("]").split(", "))
    assert float(cell.split()[0]) < 1 and low < 1 < high and (high > 2) == bool(wrong_in)
    only = 'the result:** its interval does not lie wholly between 0.5 and 2, and the result is "no relevant difference". The paper'
    assert (only in said) == contradicts and ("does not contradict the result" in said) != contradicts


def test_the_second_look_needs_the_verdicts_of_the_audit():
    rows = rows_of(FOLLOWUP_A, serial=waits(3, 20))
    text = audited(FOLLOWUP_A, rows, read=None)
    assert "**The audit is missing,**" in section(text, SECOND) and "| serial |" not in section(text, SECOND)


def test_an_earlier_study_has_the_second_look_only_when_asked():
    rows = rows_of(DEEPSEEK, serial=waits(3, 20))
    plain, asked = audited(DEEPSEEK, rows), audited(DEEPSEEK, rows, strict=True)
    assert SECOND not in plain and "| serial | 60 |" in section(asked, SECOND)
    assert "described after the fact" in asked and "does not contradict" not in asked and "does not agree" not in asked  # no rule for it
    assert without(asked, SECOND) == plain


def test_the_report_says_that_the_mark_is_the_harness_s_and_what_it_saved():
    rows = rows_of(FOLLOWUP_B)
    for r in rows:
        r["tokens"] |= {"calls": 10, "input": 1_000_000, "cached": 900_000, "output": 10_000, "cost": 0.03}
    marked = {"server": {"model": "openai/gpt-6-luna", "provider": "openai", "cache_mark": CACHE_MARK}}
    text, plain = audited(FOLLOWUP_B, rows, marked), audited(FOLLOWUP_B, rows)
    assert "The times may differ from those without the mark, too; this was not measured." in text
    assert "The tool sets no mark." in text and "not what the tool costs by itself" in text and "its relay marked" not in plain
    # 30 runs: 40,000 tokens at 0.01, 960,000 at 0.125, 10,000 at 0.5 dollars per million
    assert "| serial | 30 | 0.90 | 3.76 | 4.2 |" in section(text, "### What the runs would have cost without the mark")
    assert "without the mark" not in plain
    for r in rows:  # two of ten calls were refused, so they read nothing
        r["tokens"]["http_429"] = 2
    assert "| serial | 30 | 0.90 | 3.79 | 4.2 |" in section(audited(FOLLOWUP_B, rows, marked), "### What the runs would have cost without the mark")


def test_calls_as_text_are_not_counted_with_a_model_that_does_not_mark_them():
    head = "### Calls of tools that the model wrote as text"
    luna, deepseek = (section(audited(s, rows_of(s)), head) for s in (FOLLOWUP_B, FOLLOWUP_A))
    assert "Not counted" in luna and "| serial |" not in luna and "| serial |" in deepseek


def test_only_part_b_has_a_mark_and_the_server_s_own_form_of_calls():
    here = Path(__file__).parents[1] / "study-followup"
    read = {n: json.loads((here / f"{n}.json").read_text()) for n in ("server-deepseek", "server-luna", "profile-deepseek", "profile-luna")}
    assert "cache_mark" not in check_server(read["server-deepseek"]) and check_server(read["server-luna"])["cache_mark"] == CACHE_MARK
    assert (read["profile-deepseek"]["dialect"], read["profile-luna"]["dialect"]) == ("json_fc", "native_fc")
    assert read["server-deepseek"]["spending_limit"] == read["server-luna"]["spending_limit"]  # one work folder, one limit
    with pytest.raises(UsageError, match="cache_mark"):
        check_server({**read["server-luna"], "cache_mark": "yes"})
