"""``pairbench prepare | pilot | select | run | report``,
``pairbench mixed questions | run | audit | report``, and ``pairbench summary`` for trials."""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

from pairbench import (
    __version__, audit, clock, collect, containers, costs, evaluate, hiding, hosted_report, mixed, mixed_report, plan, report, runner, store,
    studies, testoutput, toolbundle, upstream,
)  # fmt: skip
from pairbench.inroom import scan
from pairbench.plan import FROM_PREPARE
from pairbench.settings import (
    CONDITIONS,
    LARGEST_IGNORED_MB,
    Settings,
    UsageError,
    check_label,
    check_pin,
    check_server,
    digest,
    make_job,
    private_values,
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
            wrong = clock.trouble_after(watch)
        if wrong:
            raise UsageError(f"{wrong} while {task} was checked, so the result is not kept. {clock.ADVICE}")
        store.write(path, known, new=False)
    return known[key]


# ------------------------------------------------------------------------------ pilot and run


def _lab(args, folder: Path, kind: type[runner.Lab] = runner.Lab, **more) -> runner.Lab:
    prepared = _prepared(args.work)
    server = check_server(_json(args.server, "it names the model server (see README)")) if args.server else None
    if not server and any("server" in _json(path, "") for path in _results(args).glob("*/config.json")):
        raise UsageError("runs in this work folder used a server from a file: name it again with --server. AGENT_CLI_* is not "
                         "used in its place")  # fmt: skip
    profile: dict = {}
    if args.model_profile and (server or not args.mock):
        profile = _json(args.model_profile, "it describes the model (see README)")
    if args.mock:
        access, label = {**runner.MOCK_ACCESS, **({"server": server} if server else {})}, "mock"
        # The tool shall send to the mock what it would send to the server.
        profile = {**MOCK_PROFILE, **{k: v for k, v in profile.items() if k == "request_fields"}}
    else:
        if not server:
            check_pin({}, profile)  # before anything is read from AGENT_CLI_*
        access, label = read_access(server=server), args.model_label
        check_label(label, access)
        if args.model_profile is None:
            raise UsageError("--model-profile is needed: a JSON file that describes the model (see README)")
        text = json.dumps([profile, server])
        if any(value in text for value in private_values(access)):
            raise UsageError("the model profile or the server file contains the key or the value of an AGENT_CLI_* variable; "
                             "it would be saved")  # fmt: skip
    if server:
        check_pin(server, profile)
        # The limit is not part of what the results depend on, so it can be raised.
        more["server"] = {k: v for k, v in server.items() if k != "spending_limit"}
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


def _trial(args, name: str) -> Path:
    """Where the results go. Those of a trial have a folder and a configuration of their own: no other command reads
    them, and none accepts them."""
    if not args.trial:
        if args.pair or args.condition:
            raise UsageError("--pair and --condition say what a trial runs; give it a name with --trial")
        return _results(args) / name
    if not all(c.isalnum() or c in "._-" for c in args.trial):
        raise UsageError("--trial: letters, digits, '.', '_' and '-' only")
    return _results(args) / f"trial-{args.trial}"


def _chosen(args, pairs: list[plan.Pair]) -> list[plan.Pair]:
    """The pairs that a trial names."""
    known = {f"{t}:{a}+{b}": (t, a, b) for t, a, b in pairs}
    if not args.pair or set(args.pair) - set(known):
        raise UsageError(f"a trial needs --pair, once or more, each one of: {', '.join(known)}")
    return [known[p] for p in dict.fromkeys(args.pair)]


def _of_trial(args, pairs: list[plan.Pair], conditions: tuple[str, ...]) -> dict:
    """What the configuration of a trial has besides."""
    named = [f"{t}:{a}+{b}" for t, a, b in pairs]
    return {"trial": {"name": args.trial, "pairs": named, "conditions": list(conditions)}}


def _next(args, usual: str, hosted: bool = False) -> str:
    if not args.trial:
        return usual
    if hosted:
        alone = "" if studies.STUDIES[args.study].same_questions else "pairbench pilot --once, then "
        return f"{alone}pairbench summary --trial {args.trial} --server FILE"
    return f"pairbench summary --trial {args.trial} --runs <how many of each condition the study will have>"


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
        limit, at_most = args.limit, 1 if args.once else plan.PILOT_RUNS
        if plan.pilot_next(features, rows, at_most):
            lab.check_server()
            lab.check_clock()
        lab.bind()
        while following := plan.pilot_next(features, rows, at_most):
            task, feature, n = following
            least, most = plan.pilot_left(features, rows, at_most)
            job = (("pilot", task, feature, n), task, [feature], "alone")
            label = f"{least} to {most} left"
            count, complete = lab.work_through([job], limit, label)
            rows = lab.rows()
            if limit is not None:
                limit -= count
            if not complete:
                least, most = plan.pilot_left(features, rows, at_most)
                print(f"pilot not complete: at least {_left(rows, least)};")
                print(f"  at most {_left(rows, most)}. The same command goes on from here.")
                return
        if args.once:
            print(f"one solo run of each of {len(features)} features is done; next: pairbench summary --trial NAME --server FILE, which says whether "
                  "the study can be made, and then pairbench mixed questions --study NAME")  # fmt: skip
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
    folder, conditions = _trial(args, "run"), tuple(args.condition or CONDITIONS)
    if args.pairs and not args.trial:
        raise UsageError("--pairs is for a trial; the comparison has the pairs of 'pairbench select'")
    frozen = _json(args.pairs or _results(args) / "pairs.json", "run 'pairbench select' first")
    pairs = plan.check_frozen(frozen, args.allow_few_pairs or bool(args.trial))
    fixed = {"pair_list": frozen["sha256"], "b_delay_s": frozen["b_delay_s"]}
    repetitions = args.repetitions or (1 if args.trial else report.MIN_REPETITIONS)
    if args.trial:
        pairs = _chosen(args, pairs)
        fixed |= _of_trial(args, pairs, conditions)
    with store.only_one(args.work):
        lab = _lab(args, folder, **fixed, repetitions=repetitions)
        if not args.trial:
            mine = {k: v for k, v in lab.config.items() if k not in (*fixed, "repetitions")}
            runner.check_same(frozen["pilot"], mine, "the pilot runs behind this pair list")
        done = plan.usable(lab.open())
        todo = [
            (("run", *p), p[0], [p[1], p[2]], p[3])
            for p in plan.schedule(pairs, repetitions, conditions)
            if ("run", *p) not in done
        ]
        for condition in conditions:
            print(f"{condition}: {' '.join(make_job(lab.settings, lab.label, [], condition)['room_cmd'])}")
        if todo:
            lab.check_server()
            lab.check_clock()
        lab.bind()
        count, complete = lab.work_through(todo, args.limit)
        if complete:
            print(f"all runs done; next: {_next(args, 'pairbench report')}")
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


def _hosted_pairs(args, prepared: dict) -> tuple[dict, dict]:
    """``(list of pairs, what is frozen beside the questions)`` for a study with a hosted model: all usable pairs, in an
    order drawn once with the study's seed, with delays from the solo runs; for a trial, pairs of the same features that
    the study does not have."""
    seed = studies.STUDIES[args.study].seed
    usable, features = ([tuple(p) for p in prepared[k]] for k in ("pairs", "features"))
    if args.pairs:
        raise UsageError("this study has all usable pairs; --pairs is for --study mixed")
    if args.trial:
        pairs = _chosen(args, plan.other_pairs(usable, features))
        more: dict = {}
    else:
        pairs, folder = random.Random(seed).sample(usable, len(usable)), _results(args) / "pilot"
        config = runner.read_config(folder)
        rows, _ = store.read(folder / "results.jsonl")
        report.check_rows(rows, digest(config))
        more = {**mixed.solo(config, rows), "repetitions": _repetitions(args)}
        if not args.earlier and not studies.STUDIES[args.study].together:
            raise UsageError("--earlier names the list of the pairs of the earlier studies (study/pairs.json), for the second table")
        earlier = plan.check_frozen(_json(args.earlier, "it is a frozen list of pairs"), allow_few=True) if args.earlier else []
        if other := set(earlier) - set(pairs):
            raise UsageError(f"{len(other)} of the earlier pairs are not among the usable ones")
        more["earlier_pairs"] = [list(p) for p in earlier]
    rule = "pairs for a trial, none of the study" if args.trial else f"all usable pairs, in an order drawn with the seed {seed}"
    return plan.freeze({"rule": rule, "pairs": [{"task": t, "features": [a, b]} for t, a, b in pairs]}), more


def _repetitions(args) -> int:
    """How many the study has: the number that was asked for, if the forecast after the trial gives the same one."""
    study = studies.STUDIES[args.study]
    if not (args.after_trial and args.repetitions):
        raise UsageError("--repetitions is needed, and --after-trial with the name of the trial whose forecast decides about it: "
                         "'pairbench summary --trial NAME --server FILE' tells the number")  # fmt: skip
    before = _before(args, args.after_trial)
    if studies.of(before.config) != study or not hosted_report.complete(study, before.config, before.trial):
        raise UsageError(f"the trial {args.after_trial} is not a complete one of this study, so there is no forecast")
    if None in before.rest:
        raise UsageError(f"the forecast is for the whole plan, so it needs a complete trial of {' and '.join(study.together)}, too")
    if why := hosted_report.too_much(study, before):
        raise UsageError(f"the plan stops here, before the first run: the forecast is {'; '.join(why)}. The authors decide anew")
    if args.repetitions != (by_rule := hosted_report.repetitions_by_rule(study, before)):
        raise UsageError(f"by the plan it is --repetitions {by_rule}: with {study.repetitions} everything would take "
                         f"{hosted_report.forecast(before, study.repetitions)[0]:.1f} hours, and the limit is {hosted_report.MOST_HOURS}")  # fmt: skip
    return by_rule


def _same_as(args) -> dict:
    if not args.same_as:
        raise UsageError("this study has the questions of an earlier one: name them with --same-as (study-deepseek/questions.json)")
    old = _json(args.same_as, "it is the frozen list of questions of an earlier study")
    plan.check_frozen(old, allow_few=True)
    return old


def _check_same_questions(made: dict, old: dict) -> None:
    """A new ``prepare`` can leave other pairs; a study that is to have those of an earlier one is not made with them."""
    (new_ones, old_ones) = ({f"{p['task']}:{p['features'][0]}+{p['features'][1]}": (p["question"], q["images"][p["task"]]) for p in q["pairs"]} for q in (made, old))
    if wrong := sorted(k for k in {*new_ones, *old_ones} if new_ones.get(k) != old_ones.get(k)):
        raise UsageError(f"{len(wrong)} pairs are not the same as in --same-as, or have another question or image: {', '.join(wrong)}")


def _earlier_questions(args, study: studies.Study) -> dict:
    """Pairs, questions and delays of the study in ``--same-as``, in an order drawn with this study's seed."""
    old = _same_as(args)
    if not {"solo", "delays_s"} <= set(old):
        raise UsageError(f"{args.same_as} has no delays from solo runs")
    kept = {k: v for k, v in old.items() if k not in ("sha256", "solo", "repetitions", "earlier_pairs")}
    kept["pairs"] = random.Random(study.seed).sample(old["pairs"], len(old["pairs"]))
    return plan.freeze({**kept, "repetitions": _repetitions(args), "same_as": {"questions": old["sha256"], "config": old["solo"]["config"]}})


def mixed_questions(args) -> None:
    study = studies.STUDIES[args.study]
    if args.same_as and (args.trial or not study.together):
        raise UsageError(f"--same-as is for --study {studies.FOLLOWUP_A.name} and {studies.FOLLOWUP_B.name}, and not for their trials")
    old = _same_as(args) if study.together and not args.trial else None
    if not study.hosted and (args.trial or args.earlier):
        raise UsageError("--trial, --pair and --earlier are for the questions of a study with a hosted model")
    if (args.repetitions or args.after_trial) and (args.trial or not study.hosted):
        raise UsageError("--repetitions and --after-trial are for the questions of a study with a hosted model itself; elsewhere 'mixed run' takes --repetitions")
    folder = _trial(args, study.name)
    if runner.bound(folder):
        raise UsageError(f"there are runs in {folder} already; the questions are not made again after that")
    prepared = _prepared(args.work)
    more: dict = {}
    earlier = study.same_questions and not args.trial
    if earlier:
        pass
    elif study.hosted:
        frozen, more = _hosted_pairs(args, prepared)
    else:
        source = args.pairs or _results(args) / "pairs.json"
        frozen = _json(source, "run 'pairbench select' first, or name a list with --pairs")
    options = Settings(model_profile=MOCK_PROFILE, work_id=work_id(args.work))
    with store.only_one(args.work):
        if earlier:
            made = _earlier_questions(args, study)
        else:
            state = mixed.read_state(containers.connect(), options)
            made = mixed.make_questions(frozen, prepared, args.work / "cooperbench" / "dataset", state, **more)
            if old:
                _check_same_questions(made, old)
        store.write(folder / "questions.json", made)
    for pair in made["pairs"]:
        q, (a, b) = pair["question"], pair["features"]
        print(f"  {pair['task']}: {a} + {b}: {q['kind']} {q['name']} in {q['path']} (one of {q['of']})")
    for pair in made["without"]:
        print(f"  {pair['task']}: {pair['features'][0]} + {pair['features'][1]}: NO QUESTION, {pair['reason']}")
    print(f"{len(made['pairs'])} pairs with a code question, {len(made['without'])} without")
    if solo := more.get("solo"):
        print(f"{solo['passed']} of {solo['runs']} solo runs passed; B, C and D ask after "
              f"{', '.join(f'{d:g}' for d in more['delays_s'].values())} s; repetitions: {more['repetitions']}")  # fmt: skip
    here = f" --study {study.name}" if study != studies.MIXED else ""
    print(f"frozen in {folder / 'questions.json'} (sha256 {made['sha256']}); next: pairbench mixed run{here}"
          f"{f' --trial {args.trial}' if args.trial else ''}")  # fmt: skip


def _delays(args, study: studies.Study, frozen: dict) -> dict[str, float]:
    asked = {"B": args.b_delay, "C": args.c_delay, "D": args.d_delay}
    given = {role: d for role, d in asked.items() if d is not None}
    if "delays_s" in frozen and given:
        raise UsageError("the delays are frozen with the questions, from the solo runs; leave out --b-delay, --c-delay and --d-delay")
    usual = frozen.get("delays_s") or mixed.DELAYS
    if study.hosted and "B" in given:
        usual = {"C": 2 * given["B"], "D": 3 * given["B"]}
    delays = {**usual, **given}
    if not all(0 <= d < args.time_limit for d in delays.values()):
        raise UsageError("the delays must be shorter than the time limit")
    return delays


def mixed_run(args) -> None:
    study = studies.STUDIES[args.study]
    folder, with_load = _trial(args, study.name), args.serial_load and not study.hosted
    if study.hosted and not args.server:
        raise UsageError("this study is about a hosted model: name it with --server")
    runner.check_ended(folder)
    here = folder if args.trial and study.hosted else _results(args) / study.name
    frozen = _json(here / "questions.json", "run 'pairbench mixed questions' first")
    pairs = plan.check_frozen(frozen, args.allow_few_pairs or bool(args.trial))
    if "repetitions" in frozen and args.repetitions:
        raise UsageError("the repetitions are frozen with the questions; leave out --repetitions")
    repetitions = args.repetitions or (1 if args.trial else frozen.get("repetitions", study.repetitions))
    if args.trial:
        if args.pair or not study.hosted:  # else all for which it has questions
            pairs = _chosen(args, pairs)
        conditions = tuple(args.condition or (study.conditions if study.hosted else studies.CONDITIONS))
        if set(conditions) - set(its_own := study.conditions if study.hosted else studies.conditions(True)):
            raise UsageError(f"the conditions of this study are {', '.join(its_own)}")
        with_load = studies.LOAD in conditions
        whole = study.hosted and set(conditions) == set(study.conditions)
        schedule = study.schedule(pairs, repetitions) if whole else plan.schedule(pairs, repetitions, conditions)
    else:
        conditions = study.conditions if study.hosted else studies.conditions(with_load)
        schedule = study.schedule(pairs, repetitions, with_load)
    with store.only_one(args.work):
        fixed = mixed.fixed(frozen, _delays(args, study, frozen), repetitions, with_load, study)
        fixed |= _of_trial(args, pairs, conditions) if args.trial else {}
        lab = _lab(args, folder, mixed.MixedLab, **fixed)
        assert isinstance(lab, mixed.MixedLab)
        lab.frozen, lab.study = frozen, study
        if study.hosted:
            if missing := [n for n in ("provider", "spending_limit") if n not in lab.access["server"]]:
                raise UsageError(f"the server file needs {' and '.join(missing)} for this study")
            mine = {k: v for k, v in lab.config.items() if k not in fixed}
            if "solo" in frozen:
                runner.check_same(frozen["solo"]["config"], mine, "the solo runs behind the delays")
            if "same_as" in frozen:  # the tool is another one, because the earlier one has no serial-plain
                then = frozen["same_as"]["config"]
                runner.check_same({**then, "tool": None}, {k: mine.get(k) for k in then} | {"tool": None}, "the runs of the study with the same questions")
                was, now_ = ({p for some in c["tool"].get("packages", {}).values() for p in some} for c in (then, mine))
                print(f"packages of the tool that differ from those of that study: {', '.join(sorted(was ^ now_)) or 'none'}")
        if any(a.partition("=")[0] == mixed.EARLY_ANSWERS for a in lab.settings.tool_args):
            raise UsageError(f"{mixed.EARLY_ANSWERS} is what serial-late differs in, not an option for all")
        if with_load and lab.settings.model_profile.get("provider") == "anthropic":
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
            ((study.name, *p), p[0], [p[1], p[2]], p[3])
            for p in schedule
            if (study.name, *p) not in done
        ]
        once = "" if args.trial or study.hosted else ", first repetition only"
        notes = {mixed.CHOICE: ", B into A's turn", mixed.LATE: once, studies.LOAD: f", more calls beside it{once}",
                 studies.QUEUE: ", one message at a time"}  # fmt: skip
        for condition in conditions:
            job = mixed.make_job(lab.settings, lab.label, [("B", "", 0)], [], condition)
            print(f"{condition}: {' '.join(job['room_cmd'])}{notes.get(condition, '')}")
        if todo:
            lab.check_server()
            lab.check_clock()
        lab.bind()
        count, complete = lab.work_through(todo, args.limit)
        if complete:
            more = f" --study {study.name}" if study != studies.MIXED else ""
            print(f"all runs done; next: {_next(args, f'pairbench mixed audit{more}', study.hosted)}")
        else:
            rows = lab.rows()
            left = sum(t[0] not in plan.usable(rows) for t in todo)
            # How long the runs took so far tells the time of one condition, as long as there are few.
            print(f"{count} runs now; {_left([] if study.hosted else rows, left)}. The same command goes on from here.")


def _mixed_results(args) -> tuple[Path, dict, dict, list[dict]]:
    """``(folder, questions, configuration, rows)``."""
    folder = _results(args) / args.study
    frozen = _json(folder / "questions.json", "run 'pairbench mixed questions' first")
    plan.check_frozen(frozen, allow_few=True)
    config = runner.read_config(folder)
    rows, _ = store.read(folder / "results.jsonl")
    report.check_rows(rows, digest(config))
    if config["questions"] != frozen["sha256"]:
        raise UsageError("the results belong to other questions; refusing to mix them")
    return folder, frozen, config, rows


def _to_read(folder: Path, frozen: dict, config: dict, rows: list[dict]) -> tuple[list[audit.Answer], dict]:
    """The answers for the second reading, and the sheet for the reader. Only when all runs are done, or the study was
    ended: then those of its complete blocks."""
    ended, study = runner.ended(folder), studies.of(config)
    done = plan.usable(mixed_report.until_the_end(rows, ended))
    todo = study.schedule(plan.check_frozen(frozen, allow_few=True), config["repetitions"], bool(config["serial_load"]))
    left = sum((study.name, *p) not in done for p in todo)
    if left and not ended:
        raise UsageError(f"{left} runs are missing; the second reading begins when all are done")
    if left and not (done := mixed_report.whole_blocks(study, done)):
        raise UsageError("no block is complete, so there is nothing to read")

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
    here = f" --study {args.study}" if args.study != studies.MIXED.name else ""
    print(f"a reader who gets nothing but this file fills in the verdicts; next: pairbench mixed report{here} --audit FILE")


def _other(folder: Path) -> mixed_report.Other:
    if not runner.bound(folder):
        return mixed_report.Other(folder.name, runner.ended(folder) is not None, [])
    config, rows = runner.read_config(folder), store.read(folder / "results.jsonl")[0]
    report.check_rows(rows, digest(config))
    frozen = _json(folder / "questions.json", "it belongs to the results")
    pairs = plan.check_frozen(frozen, allow_few=True)
    if config["questions"] != frozen["sha256"]:
        raise UsageError(f"the results of {folder.name} belong to other questions; refusing to mix them")
    return mixed_report.other_part(config, pairs, rows, runner.ended(folder))


def mixed_make_report(args) -> None:
    study, root = studies.STUDIES[args.study], _results(args)
    if args.ended:
        with store.only_one(args.work):  # no run is under way, and none begins meanwhile
            if begun_ := runner.bound(root / study.name) or not study.together:
                _mixed_results(args)
            if not study.hosted:
                raise UsageError("--ended is for a study with a hosted model, whose plan has a rule for this")
            store.write(root / study.name / "ended.json", {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "why": args.ended})
        if not begun_:
            print(f"{study.name} is not made, and the report of {' and '.join(study.together)} goes without it")
            return
    folder, frozen, config, rows = _mixed_results(args)
    read = None
    if args.audit:
        given, sheet = _to_read(folder, frozen, config, rows)
        read = audit.verdicts(given, sheet, _json(args.audit, "run 'pairbench mixed audit' first"))
    pairs = plan.check_frozen(frozen, allow_few=True)
    rows = mixed.recount_edits(rows, folder)
    begun = Counter(p.parent.name.split("_")[-2] for p in (folder / "raw").glob("*/attempt-*"))

    def as_text(row: dict) -> int | None:
        return collect.calls_as_text(runner.raw_folder(folder, row["key"]) / f"attempt-{row['attempt']}")

    def told(row: dict) -> int | None:
        return collect.told_to_answer(runner.raw_folder(folder, row["key"]) / f"attempt-{row['attempt']}")

    text = mixed_report.build(
        config, pairs, frozen["without"], rows, begun, read, costs.calls(folder / "calls.jsonl"),
        store.read(folder / "blocks.jsonl")[0], [(t, a, b) for t, a, b in frozen.get("earlier_pairs", [])], runner.ended(folder), as_text,
        [_other(root / name) for name in study.together], told, args.wrong_as_longest,
    )  # fmt: skip
    _put(text, args.output)


# ------------------------------------------------------------------------------ trials


def summary(args) -> None:
    """Of trials only. A comparison tells nothing by condition before all of its runs are done."""
    before = _before(args, args.trial)
    config, trial, study = before.config, before.trial, studies.of(before.config)
    server = check_server(_json(args.server, "it names the model server (see README)")) if args.server else {}
    if study.hosted and "spending_limit" not in server:
        raise UsageError("name the server file with --server: whether the study can be made depends on its spending_limit")
    whole = before.pairs * study.repetitions if study.hosted else 1
    print(costs.summary(config, trial.rows, trial.calls, args.runs or whole, trial.blocks), end="")
    if study.hosted:
        print("\n" + hosted_report.go(study, before, server["spending_limit"]), end="")


def _before(args, name: str) -> hosted_report.Before:
    """The trial of this name and, for a study with a hosted model, what else was made before it."""
    root = _results(args)
    config = runner.read_config(root / f"trial-{name}")
    study, solo, pairs = studies.of(config), None, 0
    parts = {f.name: _part(f) for f in sorted(root.iterdir()) if f.is_dir() and f.name != study.name}
    trial = parts[f"trial-{name}"]
    report.check_rows(trial.rows, digest(config))
    if study.hosted:
        pairs = len(_json(args.work / "prepared.json", "run 'pairbench prepare' first")["pairs"])
        if runner.bound(root / "pilot") and not study.same_questions:
            alone = runner.read_config(root / "pilot")
            report.check_rows(parts["pilot"].rows, digest(alone))
            same = {k: v for k, v in alone.items() if k not in FROM_PREPARE}
            runner.check_same(same, {k: config.get(k) for k in same}, "the solo runs and this trial")
            solo = alone, parts["pilot"]
    rest, reserved = [], 0
    for other in (studies.STUDIES[name] for name in study.together if not runner.ended(root / name)):
        left = _rest(root, other, pairs)
        its_solo = root / "pilot"
        if left and not other.same_questions and (not runner.bound(its_solo) or mixed.solo_runs(runner.read_config(its_solo), _part(its_solo).rows)[1]):
            left = None  # its solo runs are still to be made
        if left is None and other.most_dollars:  # it can be planned later
            reserved += other.most_dollars
        else:
            rest.append(left)
    mine = [part for folder, part in parts.items() if runner.bound(root / folder) and runner.read_config(root / folder).get("study", "" if study.same_questions else study.name) == study.name]
    return hosted_report.Before(config, trial, solo, list(parts.values()), pairs, rest, reserved, mine)


def _rest(root: Path, study: studies.Study, pairs: int) -> tuple[hosted_report.Part, float] | None:
    """What is still to be made of another study of the same plan: its last complete trial, and how many times the size of
    it. None if there is no such trial."""
    trials = []
    for folder in root.glob("trial-*"):
        config, part = runner.read_config(folder) if runner.bound(folder) else {}, _part(folder)
        if config and studies.of(config) == study and hosted_report.complete(study, config, part):
            trials.append((max(r["started_at"] for r in part.rows), len(config["trial"]["pairs"]) * config["repetitions"], part))
    if not trials:
        return None
    _, blocks, part = max(trials, key=lambda t: t[0])
    frozen = root / study.name / "questions.json"
    repetitions = _json(frozen, "")["repetitions"] if frozen.is_file() else study.repetitions
    made = len(plan.usable(_part(root / study.name).rows)) / len(study.conditions)
    return part, max(0.0, pairs * repetitions - made) / blocks


def _part(folder: Path) -> hosted_report.Part:
    rows, blocks = (store.read(folder / name)[0] for name in ("results.jsonl", "blocks.jsonl"))
    return hosted_report.Part(rows, costs.calls(folder / "calls.jsonl"), blocks)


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
        text = "JSON file: base_url, model, key_variable, provider, spending_limit; used instead of AGENT_CLI_*"
        p.add_argument("--server", type=Path, metavar="FILE", help=text)
        p.add_argument("--time-limit", type=float, default=defaults.time_limit_s, help="seconds per run")
        p.add_argument("--step-limit", type=int, default=defaults.step_limit, help="model calls per turn, 0: none")
        p.add_argument("--memory", default=defaults.memory, help="memory limit per container")
        p.add_argument("--cpus", type=float, default=defaults.cpus, help="CPU limit per container")
        p.add_argument("--eval-timeout", type=int, default=defaults.eval_timeout_s, help="seconds per test command")
        p.add_argument("--tool-arg", action="append", default=[], help="extra option of 'agent-cli web' (repeatable)")
        p.add_argument("--max-attempts", type=int, default=3, help="tries per run when the harness fails")
        p.add_argument("--limit", type=int, help="stop after this many runs")

    def options_of_trials(p, conditions: tuple[str, ...]) -> None:
        p.add_argument("--trial", metavar="NAME", help="only the pairs named with --pair, once, into a folder of their own")
        p.add_argument("--pair", action="append", default=[], metavar="TASK:A+B", help="a pair for the trial (repeatable)")
        p.add_argument("--condition", nargs="+", choices=conditions, help="the conditions of the trial")

    for name, action, text in (
        ("pilot", pilot, "try each feature alone"),
        ("run", run, "run the frozen pairs in all three conditions"),
    ):
        p = command(name, action, text)
        options_of_runs(p)
        if name == "run":
            options_of_trials(p, CONDITIONS)
            p.add_argument("--pairs", type=Path, help="a frozen pair list for a trial (default: that of the work folder)")
            p.add_argument("--repetitions", type=int, help=f"default: {report.MIN_REPETITIONS}, in a trial 1")
            p.add_argument("--allow-few-pairs", action="store_true", help=f"run with fewer than {plan.MIN_PAIRS} pairs")
        else:
            p.add_argument("--first", type=int, help="try only the first N candidate pairs of the list")
            p.add_argument("--once", action="store_true", help="one run of each feature, for the delays of a study with a hosted model")

    p = command("select", select, "choose and freeze the pairs, before any paired run")
    p.add_argument("--b-delay", type=float, required=True, help="seconds from A's to B's request, in every condition")
    p.add_argument("--pairs", type=int, help="keep only this many, spread over repositories (default: all that are left)")
    p.add_argument("--first", type=int, help="as given to pilot")
    p = command("report", make_report, "summarise the results")
    p.add_argument("--output", type=Path, help="write to this file instead of the screen")

    p = command("summary", summary, "what a trial did and cost, by condition")
    p.add_argument("--trial", metavar="NAME", required=True, help="as given to 'run' or 'mixed run'")
    p.add_argument("--server", type=Path, metavar="FILE", help="a hosted model: the server file, for its spending_limit")
    p.add_argument("--runs", type=int, help="tell what this many runs of each condition would cost (default: 1, or as many as the study with a hosted model has)")

    text = "two features and two questions in one room: several studies, with pairs of the first comparison"
    steps = commands.add_parser("mixed", help=text, description=text).add_subparsers(dest="step", required=True)

    def of_study(p) -> None:
        p.add_argument("--study", choices=list(studies.STUDIES), default=studies.MIXED.name, help="default: %(default)s")

    p = command("questions", mixed_questions, "make and freeze the questions, before any run", among=steps)
    of_study(p)
    p.add_argument("--trial", metavar="NAME", help="questions for a trial of a study with a hosted model, for the pairs named with --pair")
    p.add_argument("--pair", action="append", default=[], metavar="TASK:A+B", help="a pair for the trial (repeatable)")
    p.add_argument("--earlier", type=Path, metavar="FILE", help="--study deepseek: the pairs of its second table, study/pairs.json")
    p.add_argument("--repetitions", type=int, choices=(1, 2), help="a hosted model: the number that the forecast gives; frozen with the questions")
    p.add_argument("--after-trial", metavar="NAME", help="a hosted model: the trial whose forecast decides about --repetitions")
    text = "the follow-up studies: the frozen questions of the study whose pairs and questions they have, and part A its delays"
    p.add_argument("--same-as", type=Path, metavar="FILE", help=text)
    p.set_defaults(condition=None)
    p.add_argument("--pairs", type=Path, help="a frozen pair list, e.g. study/pairs.json (default: that of the work folder)")
    p = command("run", mixed_run, "run the pairs in all conditions", among=steps)
    options_of_runs(p)
    of_study(p)
    options_of_trials(p, (*studies.conditions(True), studies.QUEUE, studies.PLAIN))
    p.add_argument("--repetitions", type=int, help="default: as in the plan of the study or as frozen with the questions, in a trial 1")
    p.add_argument("--allow-few-pairs", action="store_true", help=f"run with fewer than {plan.MIN_PAIRS} pairs")
    text = "leave out the diagnostic condition, serial while the model server is kept busy"
    p.add_argument("--no-serial-load", dest="serial_load", action="store_false", help=text)
    for role, delay in mixed.DELAYS.items():
        text = f"seconds from A's to {role}'s request (default {delay:g}; a hosted model: frozen with the questions)"
        p.add_argument(f"--{role.lower()}-delay", type=float, help=text)
    p = command("audit", mixed_audit, "after all runs: write the answers for a blind second reading", among=steps)
    of_study(p)
    p.add_argument("--output", type=Path, help="the file to write (default: audit.json beside the results)")
    p = command("report", mixed_make_report, "summarise the results", among=steps)
    of_study(p)
    text = "a hosted model: end the study for this reason and report on the blocks that are complete; no run is added after that"
    p.add_argument("--ended", metavar="WHY", help=text)
    p.add_argument("--audit", type=Path, metavar="FILE", help="the file of 'mixed audit' with the reader's verdicts, which decide")
    text = "add the second look in which a wrong answer counts as the longest time (the follow-up studies always have it)"
    p.add_argument("--wrong-as-longest", action="store_true", help=text)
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
