"""``pairbench prepare | pilot | select | run | report``, and
``pairbench mixed questions | run | audit | report``."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from statistics import median

from pairbench import (
    __version__, audit, clock, containers, evaluate, hiding, mixed, mixed_report, plan, report, runner, store, testoutput,
    toolbundle, upstream,
)  # fmt: skip
from pairbench.inroom import scan
from pairbench.settings import (
    CONDITIONS,
    LARGEST_IGNORED_MB,
    Settings,
    UsageError,
    check_label,
    digest,
    make_job,
    read_access,
)

MOCK_PROFILE = {
    "provider": "openai",
    "dialect": "json_fc",
    "context_window": 131072,
    "max_output_tokens": 8192,
    "supports_thinking": False,
}


def _json(path: Path, hint: str) -> dict:
    if not path.is_file():
        raise UsageError(f"{path} is missing: {hint}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        raise UsageError(f"{path} is not valid JSON") from None


def _prepared(work: Path) -> dict:
    prepared = _json(work / "prepared.json", "run 'pairbench prepare' first")
    if prepared["cooperbench"] != upstream.COMMIT:
        raise UsageError("prepared with another CooperBench commit: run 'pairbench prepare' again")
    if prepared.get("largest_ignored_mb") != LARGEST_IGNORED_MB:
        raise UsageError("prepared without this limit for ignored files: run 'pairbench prepare' again")
    upstream.verify(work / "cooperbench")
    upstream.load_evaluator(work / "cooperbench")
    return prepared


def work_id(work: Path) -> str:
    return digest(str(work.resolve()))[:12]


#: The first reason that is looked for; the others are in :mod:`pairbench.hiding`.
TOO_LARGE = "too many ignored files"


def _results(args) -> Path:
    """Mock results live in their own folder and can never meet real ones."""
    return args.work / "mock" / args.mock if args.mock else args.work


# ------------------------------------------------------------------------------ prepare


def prepare(args) -> None:
    source = args.work / "cooperbench"
    upstream.fetch(source)
    upstream.load_evaluator(source)
    dataset = source / "dataset"
    pairs = upstream.candidate_pairs(dataset, args.subset, args.task)
    tasks = list(dict.fromkeys(p[0] for p in pairs))
    client = containers.connect()
    tools = {}
    for flavour in toolbundle.BUILDERS:
        tools[flavour] = toolbundle.build(client, args.wheel, flavour)
        print(f"tool ({flavour}): agent-cli {tools[flavour]['version']} in volume {tools[flavour]['volume']}")
    images: dict[str, dict] = {}
    sizes: dict[str, int] = {}  # MB of ignored files, by task
    seen: dict[str, dict] = {}  # by task and feature: how the hidden tests did
    left_out: list[dict] = []
    for number, task in enumerate(tasks, 1):
        name = upstream.Task(dataset, task).image
        if args.pull_again or not client.images.list(name=name):
            client.images.pull(*name.split(":"))
        image = client.images.get(name)
        images[name] = {"id": image.id, "flavour": toolbundle.flavour_of(client, image.id)}
        print(f"[{number}/{len(tasks)}] {name}", flush=True)
        sizes[task] = _ignored_mb(args, client, image.id)
        checked: dict
        if sizes[task] > LARGEST_IGNORED_MB:
            why = {"reason": TOO_LARGE, "detail": f"{sizes[task]} MB, more than {LARGEST_IGNORED_MB}"}
            features = [f for t, f in plan.features_of(pairs) if t == task]
            checked = {"seen": {}, "left_out": [{"feature": f, **why} for f in features]}
        else:
            checked = _checked(args, client, tools, images[name], name, task, pairs)
        seen[task] = checked["seen"]
        left_out += [{"task": task, **entry} for entry in checked["left_out"]]
        for feature, what in seen[task].items():
            print(f"  feature {feature}: {hiding.in_words(what)}", flush=True)
        for entry in checked["left_out"]:
            print(f"  left out: feature {entry['feature']}, {entry['reason']}: {entry['detail']}", flush=True)
    first = tools["glibc"]
    usable = plan.usable_features(pairs, left_out)
    prepared: dict = {
        "cooperbench": upstream.COMMIT,
        "tool": {"version": first["version"], "wheel_sha256": first["wheel_sha256"]},
        "tools": {f: {"volume": t["volume"], "packages": t["packages"]} for f, t in tools.items()},
        "images": images,
        "pairs": plan.of_features(pairs, usable),
        "features": usable,
        "candidates": len(pairs),
        "left_out": left_out,
        "usable_table": plan.usable_table(pairs, left_out, (TOO_LARGE, *hiding.REASONS))
        + hiding.starting_states(seen, usable),
        "largest_ignored_mb": LARGEST_IGNORED_MB,
        "ignored_mb": sizes,
        "seen": seen,
    }
    path = args.work / "prepared.json"
    if path.exists():
        # Keep what earlier results depend on: images prepared before stay pinned as they were.
        old = _json(path, "")
        prepared["images"] = {**old["images"], **images}
    store.write(path, prepared, new=False)
    print()
    for what, count_features, count_pairs in prepared["usable_table"]:
        print(f"{what:<58}{count_features:>4} features {count_pairs:>4} pairs")
    print("disk space used by Docker: docker system df")


def _ignored_mb(args, client, image: str) -> int:
    """Measured once for an image, and kept beside its checks."""
    path = args.work / "checks.json"
    known = _json(path, "") if path.exists() else {}
    key = f"ignored files in {image}"
    if key not in known:
        settings = Settings(model_profile=MOCK_PROFILE, work_id=work_id(args.work))
        known[key] = {"mb": containers.ignored_mb(client, image, settings)}
        store.write(path, known, new=False)
    return known[key]["mb"]


def _checked(args, client, tools: dict, image: dict, name: str, task: str, pairs: list) -> dict:
    """The checks of :mod:`pairbench.hiding`; done once for an image, a tool, a set of features and the
    code that checks (so a changed limit never meets an old result)."""
    features = [f for t, f in plan.features_of(pairs) if t == task]
    tool = tools[image["flavour"]]
    path = args.work / "checks.json"
    known = _json(path, "") if path.exists() else {}
    code = [Path(module.__file__ or "").read_text("utf-8") for module in (hiding, scan, evaluate, testoutput)]
    code.append(hiding.KNOWN_UNSTABLE.read_text("utf-8"))
    key = digest([image["id"], tool["wheel_sha256"], tool["packages"], sorted(features), code])
    if key not in known:
        # Some hidden tests wait for something to expire; with a clock that jumps they fail now and then.
        if wrong := clock.check(clock.CHECK_S, lambda t: print(t, flush=True)):
            raise UsageError(f"{wrong} just now, so tests can fail that are right. {clock.ADVICE}")
        settings = Settings(model_profile=MOCK_PROFILE, work_id=work_id(args.work))
        dataset = args.work / "cooperbench" / "dataset"
        source = upstream.Task(dataset, task)
        images = {name: image["id"]}
        with clock.Watch() as watch:
            known[key] = hiding.check(
                client, images, tool["volume"], settings, dataset, source, sorted(features),
                lambda t: print(t, flush=True),
            )  # fmt: skip
            wrong = clock.trouble(watch.seen())
        if wrong:
            raise UsageError(f"{wrong} while {task} was checked, so the result is not kept. {clock.ADVICE}")
        store.write(path, known, new=False)
    return known[key]


# ------------------------------------------------------------------------------ pilot and run


#: What the pilot takes over from ``prepare``, besides the settings.
FROM_PREPARE = ("candidates", "pairs", "features", "left_out", "usable_table")


def _lab(args, folder: Path, kind: type[runner.Lab] = runner.Lab, **more) -> runner.Lab:
    prepared = _prepared(args.work)
    if args.mock:
        access, label, profile = runner.MOCK_ACCESS, "mock", MOCK_PROFILE
    else:
        access, label = read_access(), args.model_label
        check_label(label, access)
        if args.model_profile is None:
            raise UsageError("--model-profile is needed: a JSON file that describes the model (see README)")
        profile = _json(args.model_profile, "it describes the model (see README)")
        text = json.dumps(profile)
        if any(value and value in text for value in access.values()):
            raise UsageError("the model profile contains the value of an AGENT_CLI_* variable; it would be saved")
    settings = Settings(
        time_limit_s=args.time_limit, step_limit=args.step_limit,
        memory=args.memory, cpus=args.cpus, eval_timeout_s=args.eval_timeout,
        tool_args=tuple(args.tool_arg), model_profile=profile, work_id=work_id(args.work),
    )  # fmt: skip
    config = runner.make_config(prepared, settings, label, args.mock, **more)
    client = containers.connect()
    for container in containers.leftovers(client, settings.work_id):
        print(f"removing a container left behind by an earlier run: {container.name}")
        container.remove(force=True, v=True)
    return kind(
        client, args.work / "cooperbench" / "dataset", prepared, settings, label,
        access, folder, config, args.mock, args.max_attempts,
        lambda text: print(text, flush=True),
    )  # fmt: skip


def _left(rows: list[dict], left: int) -> str:
    """How long the rest takes if it goes on like this."""
    walls = [r["wall_s"] for r in rows]
    if not walls:
        return f"{left} runs left"
    mean = sum(walls) / len(walls)
    return f"{left} runs left, about {left * mean / 3600:.1f} h at {mean:.0f} s per run so far"


def _candidates(config: dict, first: int | None) -> tuple[list[plan.Pair], list[plan.Feature]]:
    """The pairs to try and their features; if all are tried, also features whose partner was left
    out, because the list may be widened to other pairs."""
    pairs, features = config["pairs"], config["features"]
    if first is not None and not 0 < first <= len(pairs):
        raise UsageError(f"--first must be between 1 and {len(pairs)}, the number of candidate pairs")
    kept: list[plan.Pair] = [(t, a, b) for t, a, b in pairs[:first]]
    return kept, plan.features_of(kept) if len(kept) < len(pairs) else [(t, f) for t, f in features]


def pilot(args) -> None:
    with store.only_one(args.work):
        prepared = _prepared(args.work)
        lab = _lab(args, _results(args) / "pilot", **{k: prepared[k] for k in FROM_PREPARE})
        rows = lab.open()
        pairs, features = _candidates(lab.config, args.first)
        limit = args.limit
        if plan.pilot_next(features, rows):
            lab.check_clock()
        lab.bind()
        while following := plan.pilot_next(features, rows):
            task, feature, n = following
            least, most = plan.pilot_left(features, rows)
            job = (("pilot", task, feature, n), task, [feature], "alone")
            label = f"{least} to {most} left"
            count, complete = lab.work_through([job], limit, label)
            rows = lab.rows()
            if limit is not None:
                limit -= count
            if not complete:
                least, most = plan.pilot_left(features, rows)
                print(f"pilot not complete: at least {_left(rows, least)};")
                print(f"  at most {_left(rows, most)}. The same command goes on from here.")
                return
        _print_tally(plan.tally(pairs, features, rows))
        times = [r["a_finished_s"] for r in plan.usable(rows).values() if r["passed"] and r["a_finished_s"]]
        delay = f" --b-delay {plan.b_delay(times)}" if times else ""
        if times:
            print(
                f"a feature that passed took {median(times):.0f} s (median), {min(times):.0f} s at least; "
                f"B's delay by the rule: {plan.b_delay(times)} s"
            )
        print(f"pilot complete; next: pairbench select{delay}")


def _print_tally(t: dict) -> None:
    print(
        f"{t['features_tried']} features tried: {t['features_dropped_after_first_run']} dropped after the first run, "
        f"{t['features_dropped_after_three_runs']} after three, {t['features_solvable']} solvable alone"
    )
    print(f"{t['pairs_tried']} pairs tried, {t['pairs_left']} left")


def select(args) -> None:
    folder = _results(args)
    if (folder / "run" / "results.jsonl").exists():
        raise UsageError("paired results exist already; the pair list is not chosen again after that")
    config = runner.read_config(folder / "pilot")
    if not 0 <= args.b_delay < config["options"]["time_limit_s"]:
        raise UsageError("B's delay must be shorter than the time limit")
    rows, _ = store.read(folder / "pilot" / "results.jsonl")
    report.check_rows(rows, digest(config))
    pairs, features = _candidates(config, args.first)
    tally = plan.tally(pairs, features, rows)
    alone = plan.solvable(features, rows)
    left = plan.eligible(pairs, alone)
    more: list[plan.Pair] = []
    if len(left) < plan.MIN_PAIRS:
        if len(pairs) < len(config["pairs"]):
            raise UsageError(f"only {len(left)} pairs are left; try all candidates first ('pilot' without --first)")
        more = plan.other_pairs(pairs, features)
        left += plan.eligible(more, alone)
    chosen = plan.choose(left, args.pairs)
    frozen = plan.freeze(
        {
            "rule": plan.RULE,
            "pairs": [{"task": t, "features": [a, b]} for t, a, b in chosen],
            "b_delay_s": args.b_delay,
            "tried": {
                **tally, "pairs_offered": len(config["pairs"]), "pairs_added": len(more),
                "pairs_left_with_added": len(left), "pairs_kept": len(chosen), "left_out": config["left_out"],
                "candidates": config["candidates"], "usable_table": config["usable_table"],
            },
            "asked_for": args.pairs,
            "pilot": {k: v for k, v in config.items() if k not in FROM_PREPARE},
        }
    )
    store.write(folder / "pairs.json", frozen)
    _print_tally(tally)
    if more:
        print(f"fewer than {plan.MIN_PAIRS}: {len(more)} other pairs of the same features added, {len(left)} left")
    print(f"{len(chosen)} pairs kept, B sends {args.b_delay:g} s after A:")
    for task, a, b in chosen:
        print(f"  {task}: {a} + {b}")
    print(f"frozen in {folder / 'pairs.json'} (sha256 {frozen['sha256']})")
    if len(chosen) < plan.MIN_PAIRS:
        print(f"fewer than {plan.MIN_PAIRS} pairs: 'run' refuses this list unless told otherwise")


def run(args) -> None:
    folder = _results(args)
    frozen = _json(folder / "pairs.json", "run 'pairbench select' first")
    pairs = plan.check_frozen(frozen, args.allow_few_pairs)
    fixed = {"pair_list": frozen["sha256"], "b_delay_s": frozen["b_delay_s"]}
    with store.only_one(args.work):
        lab = _lab(args, folder / "run", **fixed, repetitions=args.repetitions)
        mine = {k: v for k, v in lab.config.items() if k not in (*fixed, "repetitions")}
        runner.check_same(frozen["pilot"], mine, "the pilot runs behind this pair list")
        done = plan.usable(lab.open())
        todo = [
            (("run", *p), p[0], [p[1], p[2]], p[3])
            for p in plan.schedule(pairs, args.repetitions)
            if ("run", *p) not in done
        ]
        for condition in CONDITIONS:
            print(f"{condition}: {' '.join(make_job(lab.settings, lab.label, [], condition)['room_cmd'])}")
        if todo:
            lab.check_clock()
        lab.bind()
        count, complete = lab.work_through(todo, args.limit)
        if complete:
            print("all runs done; next: pairbench report")
        else:
            rows = lab.rows()
            left = sum(t[0] not in plan.usable(rows) for t in todo)
            print(f"{count} runs now; {_left(rows, left)}. The same command goes on from here.")


def make_report(args) -> None:
    folder = _results(args)
    pilot_config = runner.read_config(folder / "pilot")
    pilot_rows, _ = store.read(folder / "pilot" / "results.jsonl")
    report.check_rows(pilot_rows, digest(pilot_config))
    frozen = _json(folder / "pairs.json", "run 'pairbench select' first")
    pairs = plan.check_frozen(frozen, allow_few=True)
    fixed = {"pair_list": frozen["sha256"], "b_delay_s": frozen["b_delay_s"]}
    config = {**frozen["pilot"], **fixed, "repetitions": report.MIN_REPETITIONS}
    rows: list[dict] = []
    if runner.bound(folder / "run"):
        config = runner.read_config(folder / "run")
        rows, _ = store.read(folder / "run" / "results.jsonl")
        report.check_rows(rows, digest(config))
        if config["pair_list"] != frozen["sha256"]:
            raise UsageError("the results belong to another pair list; refusing to mix them")
    tried = _candidates(pilot_config, frozen["tried"]["pairs_tried"])
    # The folder of an attempt is made before it starts, its row is written when it has ended.
    begun = Counter(p.parent.name.split("_")[-2] for p in (folder / "run" / "raw").glob("*/attempt-*"))
    text = report.build(config, pairs, rows, report.pilot_section(*tried, pilot_rows), frozen["tried"], begun)
    _put(text, args.output)


def _put(text: str, output: Path | None) -> None:
    if output:
        output.write_text(text, encoding="utf-8")
        print(f"written to {output}")
    else:
        print(text, end="")


# ------------------------------------------------------------------------------ mixed


def mixed_questions(args) -> None:
    folder = _results(args) / "mixed"
    if runner.bound(folder):
        raise UsageError(f"there are runs in {folder} already; the questions are not made again after that")
    source = args.pairs or _results(args) / "pairs.json"
    frozen = _json(source, "run 'pairbench select' first, or name a list with --pairs")
    prepared = _prepared(args.work)
    options = Settings(model_profile=MOCK_PROFILE, work_id=work_id(args.work))
    with store.only_one(args.work):
        state = mixed.read_state(containers.connect(), options)
        made = mixed.make_questions(frozen, prepared, args.work / "cooperbench" / "dataset", state)
        store.write(folder / "questions.json", made)
    for pair in made["pairs"]:
        q, (a, b) = pair["question"], pair["features"]
        print(f"  {pair['task']}: {a} + {b}: {q['kind']} {q['name']} in {q['path']} (one of {q['of']})")
    for pair in made["without"]:
        print(f"  {pair['task']}: {pair['features'][0]} + {pair['features'][1]}: NO QUESTION, {pair['reason']}")
    print(f"{len(made['pairs'])} pairs with a code question, {len(made['without'])} without")
    print(f"frozen in {folder / 'questions.json'} (sha256 {made['sha256']}); next: pairbench mixed run")


def _delays(args) -> dict[str, float]:
    delays = {"B": args.b_delay, "C": args.c_delay, "D": args.d_delay}
    if not all(0 <= d < args.time_limit for d in delays.values()):
        raise UsageError("the delays must be shorter than the time limit")
    return delays


def mixed_run(args) -> None:
    folder = _results(args) / "mixed"
    frozen = _json(folder / "questions.json", "run 'pairbench mixed questions' first")
    pairs = plan.check_frozen(frozen, args.allow_few_pairs)
    with store.only_one(args.work):
        fixed = mixed.fixed(frozen, _delays(args), args.repetitions, args.serial_load)
        lab = _lab(args, folder, mixed.MixedLab, **fixed)
        assert isinstance(lab, mixed.MixedLab)
        lab.frozen = frozen
        if any(a.partition("=")[0] == mixed.LATE_OPTIONS[0] for a in lab.settings.tool_args):
            raise UsageError(f"{mixed.LATE_OPTIONS[0]} is what serial-late differs in, not an option for all")
        if args.serial_load and lab.settings.model_profile.get("provider") == "anthropic":
            raise UsageError("the extra calls of serial-load have the OpenAI form; --no-serial-load leaves it out")
        now = {entry["id"] for entry in lab.prepared["images"].values()}
        if other := sorted(t for t, image in frozen["images"].items() if image not in now):
            raise UsageError(f"the questions were made from another image of {', '.join(other)}")
        usable = {(t, f) for t, f in lab.prepared["features"]}
        for task, a, b in pairs:
            if gone := [f for f in (a, b) if (task, f) not in usable]:
                print(f"note: 'prepare' leaves out {task} feature {gone} now; the pair is run all the same")
        done = plan.usable(lab.open())
        todo = [
            (("mixed", *p), p[0], [p[1], p[2]], p[3])
            for p in mixed.schedule(pairs, args.repetitions, args.serial_load)
            if ("mixed", *p) not in done
        ]
        notes = {
            mixed.CHOICE: ", B into A's turn", mixed.LATE: ", first repetition only",
            mixed.LOAD: ", more calls beside it, first repetition only",
        }  # fmt: skip
        for condition in mixed.conditions(args.serial_load):
            job = mixed.make_job(lab.settings, lab.label, [("B", "", 0)], [], condition)
            print(f"{condition}: {' '.join(job['room_cmd'])}{notes.get(condition, '')}")
        if todo:
            lab.check_clock()
        lab.bind()
        count, complete = lab.work_through(todo, args.limit)
        if complete:
            print("all runs done; next: pairbench mixed audit")
        else:
            rows = lab.rows()
            left = sum(t[0] not in plan.usable(rows) for t in todo)
            print(f"{count} runs now; {_left(rows, left)}. The same command goes on from here.")


def _mixed_results(args) -> tuple[Path, dict, dict, list[dict]]:
    """``(folder, questions, configuration, rows)``."""
    folder = _results(args) / "mixed"
    frozen = _json(folder / "questions.json", "run 'pairbench mixed questions' first")
    plan.check_frozen(frozen, allow_few=True)
    config = runner.read_config(folder)
    rows, _ = store.read(folder / "results.jsonl")
    report.check_rows(rows, digest(config))
    if config["questions"] != frozen["sha256"]:
        raise UsageError("the results belong to other questions; refusing to mix them")
    return folder, frozen, config, rows


def _to_read(folder: Path, frozen: dict, config: dict, rows: list[dict]) -> tuple[list[audit.Answer], dict]:
    """The answers for the second reading, and the sheet for the reader. Only when all runs are done."""
    done = plan.usable(rows)
    pairs = plan.check_frozen(frozen, allow_few=True)
    todo = mixed.schedule(pairs, config["repetitions"], bool(config["serial_load"]))
    if left := sum(("mixed", *p) not in done for p in todo):
        raise UsageError(f"{left} runs are missing; the second reading begins when all are done")

    def answers(key: tuple) -> dict:
        path = runner.raw_folder(folder, key) / f"attempt-{done[key]['attempt']}" / "answers.json"
        return _json(path, "the second reading needs the raw data of the runs")

    given = audit.to_read(done)
    return given, audit.sheet(given, answers, frozen["files"])


def mixed_audit(args) -> None:
    folder, frozen, config, rows = _mixed_results(args)
    given, sheet = _to_read(folder, frozen, config, rows)
    output = args.output or folder / "audit.json"
    store.write(output, sheet)
    print(f"{len(given)} answers to read, written to {output}")
    print("a reader who gets nothing but this file fills in the verdicts; next: pairbench mixed report --audit FILE")


def mixed_make_report(args) -> None:
    folder, frozen, config, rows = _mixed_results(args)
    read = None
    if args.audit:
        given, sheet = _to_read(folder, frozen, config, rows)
        read = audit.verdicts(given, sheet, _json(args.audit, "run 'pairbench mixed audit' first"))
    pairs = plan.check_frozen(frozen, allow_few=True)
    begun = Counter(p.parent.name.split("_")[-2] for p in (folder / "raw").glob("*/attempt-*"))
    _put(mixed_report.build(config, pairs, frozen["without"], rows, begun, read), args.output)


# ------------------------------------------------------------------------------ arguments


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="pairbench", description=__doc__.strip("`\n."))
    top.add_argument("--version", action="version", version=__version__)
    commands = top.add_subparsers(dest="command", required=True)

    def command(name: str, action, text: str, mock: bool = True, among=commands):
        p = among.add_parser(name, help=text, description=text)
        p.set_defaults(action=action)
        p.add_argument("--work", type=Path, default=Path("work"), help="folder for everything (default: work)")
        if mock:
            p.add_argument("--mock", choices=runner.MOCKS, default="",
                           help="scripted model instead of a real one, to check the harness")  # fmt: skip
        return p

    p = command("prepare", prepare, "fetch CooperBench, install the tool, pull the task images", mock=False)
    p.add_argument("--wheel", type=Path, required=True, help="agent-cli wheel to test")
    p.add_argument("--subset", default="flash", help="CooperBench subset (default: flash, 50 pairs)")
    p.add_argument("--task", action="append", default=[], help="only this task, e.g. pallets_jinja_task/task1559")
    p.add_argument("--pull-again", action="store_true", help="look for newer task images")

    defaults = Settings(model_profile=MOCK_PROFILE)

    def options_of_runs(p) -> None:
        p.add_argument("--model-label", default="", help="public name of the model, written into the results")
        p.add_argument("--model-profile", type=Path, help="JSON file: dialect, context_window, ...")
        p.add_argument("--time-limit", type=float, default=defaults.time_limit_s, help="seconds per run")
        p.add_argument("--step-limit", type=int, default=defaults.step_limit, help="model calls per turn, 0: none")
        p.add_argument("--memory", default=defaults.memory, help="memory limit per container")
        p.add_argument("--cpus", type=float, default=defaults.cpus, help="CPU limit per container")
        p.add_argument("--eval-timeout", type=int, default=defaults.eval_timeout_s, help="seconds per test command")
        p.add_argument("--tool-arg", action="append", default=[], help="extra option of 'agent-cli web' (repeatable)")
        p.add_argument("--max-attempts", type=int, default=3, help="tries per run when the harness fails")
        p.add_argument("--limit", type=int, help="stop after this many runs")

    for name, action, text in (
        ("pilot", pilot, "try each feature alone"),
        ("run", run, "run the frozen pairs in all three conditions"),
    ):
        p = command(name, action, text)
        options_of_runs(p)
        if name == "run":
            p.add_argument("--repetitions", type=int, default=report.MIN_REPETITIONS)
            p.add_argument("--allow-few-pairs", action="store_true", help=f"run with fewer than {plan.MIN_PAIRS} pairs")
        else:
            p.add_argument("--first", type=int, help="try only the first N candidate pairs of the list")

    p = command("select", select, "choose and freeze the pairs, before any paired run")
    p.add_argument("--b-delay", type=float, required=True, help="seconds from A's to B's request, in every condition")
    p.add_argument("--pairs", type=int, help="keep only this many, spread over repositories (default: all that are left)")
    p.add_argument("--first", type=int, help="as given to pilot")
    p = command("report", make_report, "summarise the results")
    p.add_argument("--output", type=Path, help="write to this file instead of the screen")

    text = "two features and two questions in one room: another comparison, with the same pairs"
    steps = commands.add_parser("mixed", help=text, description=text).add_subparsers(dest="step", required=True)
    p = command("questions", mixed_questions, "make and freeze the questions, before any run", among=steps)
    p.add_argument("--pairs", type=Path, help="a frozen pair list, e.g. study/pairs.json (default: that of the work folder)")
    p = command("run", mixed_run, "run the pairs in all conditions", among=steps)
    options_of_runs(p)
    p.add_argument("--repetitions", type=int, default=mixed.REPETITIONS)
    p.add_argument("--allow-few-pairs", action="store_true", help=f"run with fewer than {plan.MIN_PAIRS} pairs")
    text = "leave out the diagnostic condition, serial while the model server is kept busy"
    p.add_argument("--no-serial-load", dest="serial_load", action="store_false", help=text)
    for role, delay in mixed.DELAYS.items():
        p.add_argument(f"--{role.lower()}-delay", type=float, default=delay, help=f"seconds from A's to {role}'s request")
    p = command("audit", mixed_audit, "after all runs: write the answers for a blind second reading", among=steps)
    p.add_argument("--output", type=Path, help="the file to write (default: audit.json beside the results)")
    p = command("report", mixed_make_report, "summarise the results", among=steps)
    p.add_argument("--audit", type=Path, metavar="FILE", help="the file of 'mixed audit' with the reader's verdicts, which decide")
    p.add_argument("--output", type=Path, help="write to this file instead of the screen")
    return top


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    args.work = args.work.resolve()
    try:
        args.action(args)
    except (UsageError, containers.RoomError, evaluate.EvaluationError) as e:
        print(f"pairbench: {e}", file=sys.stderr)
        return 2
    except containers.DOCKER_TROUBLE as e:  # also a full disk
        what = containers.trouble(e) if type(e).__module__ != "builtins" else f"{type(e).__name__}: {e}"
        print(f"pairbench: {what}; the same command goes on from here", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nstopped; the same command goes on from here", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
