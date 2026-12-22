"""``pairbench prepare | pilot | select | run | report``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pairbench import __version__, containers, plan, report, runner, store, toolbundle, upstream
from pairbench.settings import Settings, UsageError, check_label, digest, read_access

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
    upstream.verify(work / "cooperbench")
    upstream.load_evaluator(work / "cooperbench")
    return prepared


def work_id(work: Path) -> str:
    return digest(str(work.resolve()))[:12]


def _results(args) -> Path:
    """Mock results live in their own folder and can never meet real ones."""
    return args.work / "mock" / args.mock if args.mock else args.work


# ------------------------------------------------------------------------------ prepare


def prepare(args) -> None:
    source = args.work / "cooperbench"
    upstream.fetch(source)
    upstream.load_evaluator(source)
    dataset = source / "dataset"
    features = upstream.choose_features(dataset, args.subset, args.task)
    client = containers.connect()
    tools = {}
    for flavour in toolbundle.BUILDERS:
        tools[flavour] = toolbundle.build(client, args.wheel, flavour)
        print(f"tool ({flavour}): agent-cli {tools[flavour]['version']} in volume {tools[flavour]['volume']}")
    images = {}
    for number, task in enumerate(features, 1):
        name = upstream.Task(dataset, task).image
        if args.pull_again or not client.images.list(name=name):
            client.images.pull(*name.split(":"))
        image = client.images.get(name)
        images[name] = {"id": image.id, "flavour": toolbundle.flavour_of(client, image.id)}
        print(f"[{number}/{len(features)}] {name}")
    first = tools["glibc"]
    prepared = {
        "cooperbench": upstream.COMMIT,
        "tool": {"version": first["version"], "wheel_sha256": first["wheel_sha256"]},
        "tools": {f: {"volume": t["volume"], "packages": t["packages"]} for f, t in tools.items()},
        "images": images,
        "features": features,
    }
    path = args.work / "prepared.json"
    if path.exists():
        # Keep what earlier results depend on: images prepared before stay pinned as they were.
        old = _json(path, "")
        prepared["images"] = {**old["images"], **images}
        path.unlink()
    store.write_new(path, prepared)
    count = sum(map(len, features.values()))
    print(f"{len(features)} tasks, {count} features, {len(upstream.pairs_of(features))} possible pairs")
    print("disk space used by Docker: docker system df")


# ------------------------------------------------------------------------------ pilot and run


def _lab(args, folder: Path, **more) -> runner.Lab:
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
        b_delay_s=args.b_delay, time_limit_s=args.time_limit, step_limit=args.step_limit,
        memory=args.memory, cpus=args.cpus, eval_timeout_s=args.eval_timeout,
        tool_args=tuple(args.tool_arg), model_profile=profile, work_id=work_id(args.work),
    )  # fmt: skip
    config = runner.make_config(prepared, settings, label, args.mock, **more)
    client = containers.connect()
    for container in containers.leftovers(client, settings.work_id):
        print(f"removing a container left behind by an earlier run: {container.name}")
        container.remove(force=True, v=True)
    return runner.Lab(
        client, args.work / "cooperbench" / "dataset", prepared, settings, label,
        runner.in_container(access), folder, config, args.mock, args.max_attempts,
        lambda text: print(text, flush=True),
    )  # fmt: skip


def _left(rows: list[dict], left: int) -> str:
    """How long the rest takes if it goes on like this."""
    walls = [r["wall_s"] for r in rows]
    if not walls:
        return f"{left} runs left"
    mean = sum(walls) / len(walls)
    return f"{left} runs left, about {left * mean / 3600:.1f} h at {mean:.0f} s per run so far"


def pilot(args) -> None:
    with store.only_one(args.work):
        lab = _lab(args, _results(args) / "pilot", features=_prepared(args.work)["features"])
        rows = lab.open()
        limit = args.limit
        while todo := plan.pilot_todo(lab.config["features"], rows):
            jobs = [(("pilot", t, f, n), t, [f], "alone") for t, f, n in todo]
            count, complete = lab.work_through(jobs, limit)
            rows = lab.rows()
            if limit is not None:
                limit -= count
            if not complete:
                left = len(plan.pilot_todo(lab.config["features"], rows))
                print(f"pilot not complete: at least {_left(rows, left)}. The same command goes on from here.")
                return
        alone = plan.solvable(lab.config["features"], rows)
        print(f"pilot complete: {sum(map(len, alone.values()))} features solvable alone; next: pairbench select")


def select(args) -> None:
    folder = _results(args)
    if (folder / "run" / "results.jsonl").exists():
        raise UsageError("paired results exist already; the pair list is not chosen again after that")
    config = runner.read_config(folder / "pilot")
    rows, _ = store.read(folder / "pilot" / "results.jsonl")
    report.check_rows(rows, digest(config))
    alone = plan.solvable(config["features"], rows)
    eligible = upstream.pairs_of(alone)
    chosen = plan.choose(eligible, args.pairs)
    frozen = plan.freeze(
        {
            "rule": plan.RULE,
            "pairs": [{"task": t, "features": [a, b]} for t, a, b in chosen],
            "tried": {
                "features": sum(map(len, config["features"].values())),
                "features_solvable": sum(map(len, alone.values())),
                "pairs": len(upstream.pairs_of(config["features"])),
                "eligible": len(eligible),
                "kept": len(chosen),
            },
            "asked_for": args.pairs,
            "pilot": {k: v for k, v in config.items() if k != "features"},
        }
    )
    store.write_new(folder / "pairs.json", frozen)
    tried = frozen["tried"]
    print(f"tried {tried['features']} features, {tried['features_solvable']} solvable alone")
    print(f"{tried['pairs']} possible pairs, {tried['eligible']} eligible, {tried['kept']} kept")
    for task, a, b in chosen:
        print(f"  {task}: {a} + {b}")
    print(f"frozen in {folder / 'pairs.json'} (sha256 {frozen['sha256']})")
    if len(chosen) < plan.MIN_PAIRS:
        print(f"fewer than {plan.MIN_PAIRS} pairs: 'run' refuses this list unless told otherwise")


def run(args) -> None:
    folder = _results(args)
    frozen = _json(folder / "pairs.json", "run 'pairbench select' first")
    pairs = plan.check_frozen(frozen, args.allow_few_pairs)
    with store.only_one(args.work):
        lab = _lab(args, folder / "run", pair_list=frozen["sha256"], repetitions=args.repetitions)
        mine = {k: v for k, v in lab.config.items() if k not in ("pair_list", "repetitions")}
        # The delay plays no part when a feature is tried alone; everything else must be as it was.
        same = {**frozen["pilot"], "options": {**frozen["pilot"]["options"], "b_delay_s": args.b_delay}}
        runner.check_same(same, mine, "the pilot runs behind this pair list")
        done = plan.usable(lab.open())
        todo = [
            (("run", *p), p[0], [p[1], p[2]], p[3])
            for p in plan.schedule(pairs, args.repetitions)
            if ("run", *p) not in done
        ]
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
    config, rows = None, []
    if (folder / "run" / "config.json").is_file():
        config = runner.read_config(folder / "run")
        rows, _ = store.read(folder / "run" / "results.jsonl")
        report.check_rows(rows, digest(config))
        if config["pair_list"] != frozen["sha256"]:
            raise UsageError("the results belong to another pair list; refusing to mix them")
    else:
        config = {**frozen["pilot"], "pair_list": frozen["sha256"], "repetitions": report.MIN_REPETITIONS}
    section = report.pilot_section(pilot_config["features"], pilot_rows)
    text = report.build(config, pairs, rows, section, frozen["tried"])
    if args.output:
        args.output.write_text(text, encoding="utf-8")
        print(f"written to {args.output}")
    else:
        print(text, end="")


# ------------------------------------------------------------------------------ arguments


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="pairbench", description=__doc__.strip("`\n."))
    top.add_argument("--version", action="version", version=__version__)
    commands = top.add_subparsers(dest="command", required=True)

    def command(name: str, action, text: str, mock: bool = True):
        p = commands.add_parser(name, help=text, description=text)
        p.set_defaults(action=action)
        p.add_argument("--work", type=Path, default=Path("work"), help="folder for everything (default: work)")
        if mock:
            p.add_argument("--mock", choices=runner.MOCKS, default="",
                           help="scripted model instead of a real one, to check the harness")  # fmt: skip
        return p

    p = command("prepare", prepare, "fetch CooperBench, install the tool, pull the task images", mock=False)
    p.add_argument("--wheel", type=Path, required=True, help="agent-cli wheel to test")
    p.add_argument("--subset", default="flash", help="CooperBench subset: flash or lite (default: flash)")
    p.add_argument("--task", action="append", default=[], help="only this task, e.g. pallets_jinja_task/task1559")
    p.add_argument("--pull-again", action="store_true", help="look for newer task images")

    defaults = Settings(model_profile=MOCK_PROFILE)
    for name, action, text in (
        ("pilot", pilot, "try each feature alone"),
        ("run", run, "run the frozen pairs in all three conditions"),
    ):
        p = command(name, action, text)
        p.add_argument("--model-label", default="", help="public name of the model, written into the results")
        p.add_argument("--model-profile", type=Path, help="JSON file: dialect, context_window, ...")
        p.add_argument("--b-delay", type=float, default=defaults.b_delay_s, help="seconds from A's to B's request")
        p.add_argument("--time-limit", type=float, default=defaults.time_limit_s, help="seconds per run")
        p.add_argument("--step-limit", type=int, default=defaults.step_limit, help="model calls per turn, 0: none")
        p.add_argument("--memory", default=defaults.memory, help="memory limit per container")
        p.add_argument("--cpus", type=float, default=defaults.cpus, help="CPU limit per container")
        p.add_argument("--eval-timeout", type=int, default=defaults.eval_timeout_s, help="seconds per test command")
        p.add_argument("--tool-arg", action="append", default=[], help="extra option of 'agent-cli web' (repeatable)")
        p.add_argument("--max-attempts", type=int, default=3, help="tries per run when the harness fails")
        p.add_argument("--limit", type=int, help="stop after this many runs")
        if name == "run":
            p.add_argument("--repetitions", type=int, default=report.MIN_REPETITIONS)
            p.add_argument("--allow-few-pairs", action="store_true", help=f"run with fewer than {plan.MIN_PAIRS} pairs")

    p = command("select", select, "choose and freeze the pairs, before any paired run")
    p.add_argument("--pairs", type=int, default=plan.MIN_PAIRS, help=f"how many (default: {plan.MIN_PAIRS})")
    p = command("report", make_report, "summarise the results")
    p.add_argument("--output", type=Path, help="write to this file instead of the screen")
    return top


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    args.work = args.work.resolve()
    try:
        args.action(args)
    except (UsageError, containers.RoomError) as e:
        print(f"pairbench: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nstopped; the same command goes on from here", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
