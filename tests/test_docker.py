"""End to end on one small Python task, with Docker and the scripted model.

    PAIRBENCH_DOCKER_TESTS=1 PAIRBENCH_WHEEL=<agent-cli wheel> pytest tests/test_docker.py

``PAIRBENCH_WORK`` keeps the prepared folder between test runs (default: a temporary one).
The reference solutions of features 1 and 4 of the task fit together, those of 1 and 2 collide.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from pairbench import cli, containers, evaluate, hiding, plan, runner, store, testoutput, upstream
from pairbench.inroom import tunnel
from pairbench.relay import Relay
from pairbench.settings import Settings

pytestmark = pytest.mark.docker
TASK = "pallets_jinja_task/task1559"


@pytest.fixture(scope="module")
def work(tmp_path_factory):
    folder = Path(os.environ.get("PAIRBENCH_WORK") or tmp_path_factory.mktemp("work"))
    shutil.rmtree(folder / "mock", ignore_errors=True)
    assert cli.main(["prepare", "--work", str(folder), "--wheel", os.environ["PAIRBENCH_WHEEL"], "--task", TASK]) == 0
    return folder


def run_pairs(work: Path, mock: str, pairs: list[tuple[int, int]], *more: str, delay: float = 1, limit: int = 99) -> dict[tuple, dict]:
    """The chosen pairs once in every condition; ``{(a, b, condition): row}``. A run in which B's request
    was off its time, because the machine was slow just then, is repeated as in a measurement."""
    base = ["--work", str(work), "--mock", mock, *more]
    assert cli.main(["pilot", *base, "--limit", "1"]) == 0
    folder = work / "mock" / mock
    config = runner.read_config(folder / "pilot")
    body = {
        "pairs": [{"task": TASK, "features": list(p)} for p in pairs],
        "b_delay_s": delay,
        "pilot": {k: v for k, v in config.items() if k not in cli.FROM_PREPARE},
    }
    store.write(folder / "pairs.json", plan.freeze(body))
    good: list[dict] = []
    for _ in range(5):
        missing = min(limit, 3 * len(pairs)) - len(good)
        if missing:
            assert cli.main(["run", *base, "--repetitions", "1", "--allow-few-pairs", "--limit", str(missing)]) == 0
        rows = store.read(folder / "run" / "results.jsonl")[0]
        errors = [r["harness_error"] for r in rows if r["harness_error"]]
        assert all(e.startswith("B's request came ") for e in errors), errors
        good = [r for r in rows if not r["harness_error"]]
    assert len(good) == min(limit, 3 * len(pairs)), errors
    return {(*r["features"], r["condition"]): r for r in good}


def stops(rows: dict) -> set[str]:
    return {p["stop_reason"] for r in rows.values() for p in r["people"].values()}


def test_a_hanging_test_ends_at_the_time_limit(work):
    prepared, task = cli._prepared(work), upstream.Task(work / "cooperbench/dataset", TASK)
    settings = Settings(model_profile=cli.MOCK_PROFILE, work_id=cli.work_id(work))
    backend = evaluate.Backend(None, {task.image: prepared["images"][task.image]["id"]}, settings)
    sandbox = backend.create_sandbox(task.image, 3, containers.REPO)
    try:
        started = time.monotonic()
        result = sandbox.exec("sh", "-c", "echo begun > /tmp/x; echo begun; sleep 60 & sleep 60")
        assert time.monotonic() - started < 20 and backend.timed_out
        assert result.returncode == -1
        assert sandbox.exec("cat", "/tmp/x").returncode == 0  # the next feature can still be tested
    finally:
        sandbox.terminate()


def test_a_container_that_stops_under_the_tests_is_no_failed_test(work):
    prepared, task = cli._prepared(work), upstream.Task(work / "cooperbench/dataset", TASK)
    settings = Settings(model_profile=cli.MOCK_PROFILE, work_id=cli.work_id(work))
    backend = evaluate.Backend(None, {task.image: prepared["images"][task.image]["id"]}, settings)
    sandbox = backend.create_sandbox(task.image, 60, containers.REPO)
    try:
        assert sandbox.exec("false").returncode == 1
        threading.Timer(2, lambda: sandbox._container.kill()).start()
        with pytest.raises(containers.DOCKER_TROUBLE):
            sandbox.exec("bash", "-c", "echo t::a PASSED; sleep 30")
    finally:
        sandbox.terminate()


def test_the_ignored_files_of_the_image_are_there_when_the_tests_start(work):
    """The project's script deletes them first (``git clean -x``), and without a network no installer
    could make them again. What a change or a test wrote there does not come back with them."""
    prepared, task = cli._prepared(work), upstream.Task(work / "cooperbench/dataset", TASK)
    image = prepared["images"][task.image]["id"]
    settings = Settings(model_profile=cli.MOCK_PROFILE, work_id=cli.work_id(work))
    listing = "find . -path ./.git -prune -o -type f -exec sha256sum {} + | sort -k2"
    made = "src/Jinja2.egg-info/PKG-INFO"  # by the installation, when the image was built
    room = containers.start(containers.connect(), image, settings, "test", containers.REPO)
    try:
        before = containers.sh(room, f"cd {containers.REPO} && {listing}")
        containers.sh(room, containers.one_commit_script(containers.REPO))
        assert containers.sh(room, f"cd {containers.REPO} && {listing}") == before and made in before
        assert made in containers.sh(room, f"cd {containers.REPO} && git status --short --ignored -uall")
    finally:
        room.remove(force=True, v=True)
    sandbox = evaluate.Backend(None, {task.image: image}, settings).create_sandbox(task.image, 60, containers.REPO)
    try:
        spoil = f"echo spoilt >> {made}; echo x > {Path(made).parent}/planted.py; echo x > new.py; echo x >> setup.py"
        for clean in ("git clean -fdx", "git clean -xfd 2>/dev/null || true", "git clean --force -d -x"):
            done = sandbox.exec("bash", "-c", f"set -e; {spoil}; git reset -q --hard; {clean}; {listing}")
            files = [line for line in done.stdout_read().splitlines() if "  ./" in line]
            assert done.returncode == 0 and files == before.splitlines()
        done = sandbox.exec("bash", "-c", f"{spoil}; git clean -fd; cat {Path(made).parent}/planted.py")
        assert done.returncode == 0  # a script that keeps them keeps them as they are
    finally:
        sandbox.terminate()


def test_a_newer_copy_of_the_project_is_found_and_tested(work, monkeypatch):
    """Like a library that the tool brings along: a copy with feature 1 in it, outside the repository."""
    prepared, task = cli._prepared(work), upstream.Task(work / "cooperbench/dataset", TASK)
    image, volume = prepared["images"][task.image], prepared["tools"]["glibc"]["volume"]
    settings = Settings(model_profile=cli.MOCK_PROFILE, work_id=cli.work_id(work))
    client, start = containers.connect(), containers.start

    def start_with_copy(client, image, settings, role, *args, **kw):
        box = start(client, image, settings, role, *args, **kw)
        if role == "check":
            containers.put(box, "/tmp", {"f.patch": task.reference(1).encode()})
            containers.sh(box, f"cd {containers.REPO} && git apply /tmp/f.patch && mkdir -p /opt/lib && "
                               "cp -r src/jinja2 /opt/lib/ && git reset -q --hard && rm /tmp/f.patch")  # fmt: skip
        return box

    monkeypatch.setattr(containers, "start", start_with_copy)
    found = hiding.look(client, image["id"], volume, settings, task, [1, 2])
    assert {leak["text"] for leak in hiding.leaks(found)} >= {"solution 1"}
    assert all(leak["place"].startswith("/opt/lib/jinja2/") and leak["text"].endswith("1") for leak in hiding.leaks(found))
    images, dataset = {task.image: image["id"]}, work / "cooperbench/dataset"
    copies = {"/opt/lib/jinja2": found["copies"]["/opt/lib/jinja2"]}
    first, seen = hiding.judge(client, images, settings, dataset, task, 1, copies)
    assert first["reason"] == hiding.READABLE and first["place"] == "/opt/lib/jinja2" and first["share"] == 1
    assert seen["installs"] == [] and hiding.judge(client, images, settings, dataset, task, 2, copies)[0] is None


def test_nothing_of_the_merge_is_left_in_the_room(work):
    prepared = cli._prepared(work)
    image, settings = next(iter(prepared["images"].values()))["id"], Settings(model_profile=cli.MOCK_PROFILE, work_id=cli.work_id(work))
    room = object.__new__(containers.RoomContainer)
    room.container = containers.start(containers.connect(), image, settings, "room", containers.REPO)
    try:
        containers.sh(room.container, f"mkdir -p {containers.IN_DIR}")
        room.base = containers.sh(room.container, containers.one_commit_script(containers.REPO)).split()[-1]
        new = "diff --git a/{0} b/{0}\nnew file mode 100644\n--- /dev/null\n+++ b/{0}\n@@ -0,0 +1 @@\n+{0}\n"
        assert room.merge(new.format("a.txt"), new.format("b.txt"))["status"] == "clean"
        assert containers.sh(room.container, f"ls -A {containers.IN_DIR}; ls {containers.REPO}/?.txt").split() == [
            f"{containers.REPO}/a.txt", f"{containers.REPO}/b.txt"
        ]  # fmt: skip
    finally:
        room.container.remove(force=True, v=True)


def test_a_large_change_is_scored(work):
    """CooperBench alone cannot take a patch of more than about 98 KB: it writes it with one argument."""
    prepared, task = cli._prepared(work), upstream.Task(work / "cooperbench/dataset", TASK)
    images = {task.image: prepared["images"][task.image]["id"]}
    settings, client = Settings(model_profile=cli.MOCK_PROFILE, work_id=cli.work_id(work)), containers.connect()
    lines = [f"+line {n} with 'quotes' and naïve $letters" for n in range(8000)]
    head = "diff --git a/big.txt b/big.txt\nnew file mode 100644\n--- /dev/null\n+++ b/big.txt\n"
    big = head + f"@@ -0,0 +1,{len(lines)} @@\n" + "\n".join(lines) + "\n"
    assert len(big) > 300_000
    for patch, passes in ((task.reference(1).rstrip("\n") + "\n" + big, True), (big, False)):
        assert evaluate.trial(client, images, settings, work / "cooperbench/dataset", task, 1, patch)["passed"] is passes


def test_a_change_that_needs_a_new_package_fails_and_one_can_see_why(work):
    """Without a network it cannot be installed. The same solution without the package passes."""
    prepared, task = cli._prepared(work), upstream.Task(work / "cooperbench/dataset", TASK)
    images = {task.image: prepared["images"][task.image]["id"]}
    settings, client = Settings(model_profile=cli.MOCK_PROFILE, work_id=cli.work_id(work)), containers.connect()
    box = containers.start(client, images[task.image], settings, "test", containers.REPO)
    try:
        containers.put(box, "/tmp", {"f.patch": task.reference(1).encode()})
        patch = containers.sh(
            box,
            f"cd {containers.REPO} && git apply /tmp/f.patch && sed -i 's/install_requires=./&\"tomli-w\", /' setup.py && "
            "sed -i '1i import tomli_w' src/jinja2/ext.py && git diff",
        )
    finally:
        box.remove(force=True, v=True)
    assert '"tomli-w"' in patch and "+import tomli_w" in patch
    done = evaluate.trial(client, images, settings, work / "cooperbench/dataset", task, 1, patch)
    assert not done["passed"] and any(line.startswith("failed: ") for line in done["installs"]), done


@pytest.mark.parametrize("feature", [1, 2])
def test_a_network_changes_no_verdict(work, monkeypatch, feature):
    """CooperBench's scripts as they are, with a network and their own installers."""
    prepared, task = cli._prepared(work), upstream.Task(work / "cooperbench/dataset", TASK)
    images = {task.image: prepared["images"][task.image]["id"]}
    settings = Settings(model_profile=cli.MOCK_PROFILE, work_id=cli.work_id(work))
    start, client = containers.start, containers.connect()

    def verdicts() -> list[tuple]:
        done = [evaluate.trial(client, images, settings, work / "cooperbench/dataset", task, feature, patch)
                for patch in (evaluate.NOTHING, None)]  # fmt: skip
        return [(d["passed"], testoutput.read_names(d["output"])) for d in done]

    offline = verdicts()
    monkeypatch.setattr(containers, "start", lambda *a, **kw: start(*a, **{**kw, "network": "bridge"}))
    monkeypatch.setattr(evaluate, "_INSTALLER", '#!/bin/sh\nPATH=${PATH#*:} exec "${0##*/}" "$@"\n')
    assert verdicts() == offline and [passed for passed, _ in offline] == [False, True]


def test_the_way_out_of_a_room_adds_little(work, capsys):
    """Events with the time at which they were sent, read in a container without a network and, to
    compare, read directly. The clock is the same: a container shares it with this machine."""
    events, listener = 200, socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        while True:
            sock, _ = listener.accept()
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.recv(65536)
            sock.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n")
            for _ in range(events):
                sock.sendall(f"data: {time.time()}\n".encode())
                time.sleep(0.005)
            sock.close()

    threading.Thread(target=serve, daemon=True).start()
    reader = (
        "import http.client, statistics, sys, time\n"
        "begun = time.time(); c = http.client.HTTPConnection('127.0.0.1', int(sys.argv[1]))\n"
        "c.request('POST', '/v1/x', '{}'); a = c.getresponse()\n"
        "late = [time.time() - float(line.split()[1]) for line in a]\n"
        "print(len(late), statistics.median(late) * 1000, sorted(late)[int(len(late) * 0.99)] * 1000)\n"
    )
    prepared, task = cli._prepared(work), upstream.Task(work / "cooperbench/dataset", TASK)
    settings = Settings(model_profile=cli.MOCK_PROFILE, work_id=cli.work_id(work))
    port, client = listener.getsockname()[1], containers.connect()
    relay = Relay({"base_url": f"http://127.0.0.1:{port}/v1", "api_key": "", "model": "x"}, "x")
    volume = {prepared["tools"]["glibc"]["volume"]: {"bind": containers.TOOL_DIR, "mode": "ro"}}
    box = containers.start(client, prepared["images"][task.image]["id"], settings, "test", containers.REPO, volume)
    try:
        python = f"{containers.TOOL_DIR}/venv/bin/python"
        containers.put(box, "/tmp", {"tunnel.py": Path(tunnel.__file__).read_bytes(), "reader.py": reader.encode()})
        room = containers.Process(client, box, [python, "-I", "/tmp/tunnel.py"])
        ours = tunnel.Tunnel(room.read, room.write, relay.serve)
        threading.Thread(target=ours.run, daemon=True).start()
        assert ours.ready.wait(30) and ours.port
        through = containers.sh(box, f"{python} -I /tmp/reader.py {ours.port}").split()
        direct = subprocess.run([sys.executable, "-I", "-c", reader, str(port)], capture_output=True, text=True)
    finally:
        box.remove(force=True, v=True)
    (count, middle, worst), (_, here, _) = (map(float, line) for line in (through, direct.stdout.split()))
    with capsys.disabled():
        print(f"\nan event arrives {middle:.2f} ms after it was sent (median; 99 of 100 within {worst:.2f} ms), directly {here:.2f} ms")
    assert count == events and middle < 20 and worst < 200


def test_answers_are_in_the_history_and_gone_from_a_room(work):
    """The image as it is gives answers away; the room does not. The first half shows that the
    search finds what is there."""
    prepared, task = cli._prepared(work), upstream.Task(work / "cooperbench/dataset", TASK)
    image, volume = prepared["images"][task.image], prepared["tools"]["glibc"]["volume"]
    settings = Settings(model_profile=cli.MOCK_PROFILE, work_id=cli.work_id(work))
    before = hiding.look(containers.connect(), image["id"], volume, settings, task, task.features(), history=True)
    leaks = hiding.leaks(before)
    assert leaks and all("/.git object " in leak["place"] for leak in leaks)
    after = hiding.look(containers.connect(), image["id"], volume, settings, task, task.features())
    assert set(after["answers"]) == set(before["answers"]) and len(after["blocks"]) == len(before["blocks"]) > 0
    assert hiding.leaks(after) == []
    assert not [e for e in prepared["left_out"] if e["reason"] == hiding.READABLE]


def test_our_merge_agrees_with_the_conflicts_that_cooperbench_records(work):
    """All 45 pairs of the task: the merge in B's copy against ``gold_conflict_report.json``."""
    dataset = work / "cooperbench/dataset"
    prepared, task = cli._prepared(work), upstream.Task(dataset, TASK)
    report = json.loads((dataset / "gold_conflict_report.json").read_text(encoding="utf-8"))["all_results"]
    known = {(r["f1"], r["f2"]): r["has_conflict"] for r in report if f"{r['repo']}/task{r['task_id']}" == TASK}
    settings = Settings(model_profile=cli.MOCK_PROFILE, work_id=cli.work_id(work))
    box = containers.start(containers.connect(), prepared["images"][task.image]["id"], settings, "test", containers.REPO)
    try:
        base = containers.sh(box, f"cd {containers.REPO} && git rev-parse HEAD").strip()
        script = containers.merge_script(containers.REPO, "/tmp", base)
        found = {}
        for a, b in known:
            theirs, mine = (evaluate.as_scored(task.reference(f)).encode() for f in (a, b))
            containers.put(box, "/tmp", {"a.patch": theirs, "b.patch": mine})
            clean = f"cd {containers.REPO} && git reset -q --hard {base} && git clean -fdq && git apply /tmp/b.patch"
            containers.sh(box, clean)
            found[a, b] = containers.sh(box, script).split()[-2] == "conflicts"
    finally:
        box.remove(force=True, v=True)
    assert len(known) == 45 and sum(known.values()) == 8 and found == known


def joined(box, base: str, theirs: str, mine: str) -> tuple[str, str]:
    """Merge like in B's copy: ``(status, all changes there)``."""
    containers.put(box, "/tmp", {"mine.patch": mine.encode()})
    containers.put(box, "/tmp", {f"{n}.patch": evaluate.as_scored(p).encode() for n, p in (("a", theirs), ("b", mine))})
    containers.sh(box, f"cd {containers.REPO} && git reset -q --hard {base} && git clean -fdq && git apply /tmp/mine.patch")
    status = containers.sh(box, containers.merge_script(containers.REPO, "/tmp", base)).split()[-2]
    return status, containers.sh(box, f"cd {containers.REPO} && git add -A && git diff --binary --cached {base}")


def test_a_merged_change_with_a_binary_file_is_scored_like_any_other(work):
    """test_merged loses the content of binary files and then cannot apply the change. Without such a
    file, its verdict and ours are the same, for good changes and for incomplete ones."""
    prepared, dataset = cli._prepared(work), work / "cooperbench/dataset"
    task, client = upstream.Task(dataset, TASK), containers.connect()
    images = {name: entry["id"] for name, entry in prepared["images"].items()}
    settings, evaluator = Settings(model_profile=cli.MOCK_PROFILE, work_id=cli.work_id(work)), upstream.load_evaluator()
    a, b = task.reference(1), task.reference(4)
    box = containers.start(client, images[task.image], settings, "test", containers.REPO)
    try:
        base = containers.sh(box, f"cd {containers.REPO} && git rev-parse HEAD").strip()
        containers.put(box, "/tmp", {"r.patch": a.encode()})
        picture = f"cd {containers.REPO} && git apply /tmp/r.patch && head -c 3000 /dev/urandom > src/jinja2/x.bin"
        containers.sh(box, picture)
        with_binary = containers.sh(box, f"cd {containers.REPO} && git add -A && git diff --binary --cached {base}")
        cases = {name: (pair, joined(box, base, *pair)) for name, pair in
                 {"good": (a, b), "incomplete": (evaluate.NOTHING, b), "binary": (with_binary, b)}.items()}  # fmt: skip
    finally:
        box.remove(force=True, v=True)
    assert "GIT binary patch" in cases["binary"][1][1]
    verdicts, original = {}, evaluator.test_merged
    for name, (patches, (status, whole)) in cases.items():
        theirs: list[dict] = []
        evaluator.test_merged = lambda *a, seen=theirs, **k: seen.append(original(*a, **k)) or seen[-1]
        try:
            ours = evaluate.score(client, images, settings, dataset, task, [1, 4], "separate", list(patches), whole)
        finally:
            evaluator.test_merged = original
        assert status == ours["merge"]["status"] == "clean", name
        verdicts[name] = ([theirs[0][f"feature{n}"]["passed"] for n in (1, 2)], [t["passed"] for t in ours["tests"]])
    assert verdicts == {"good": ([True, True], [True, True]), "incomplete": ([False, True], [False, True]),
                        "binary": ([False, False], [True, True])}  # fmt: skip


def test_the_scoring_trap_is_real_and_avoided(work):
    """A's change alone holds both features and conflicts with B's. The evaluator reports the pair
    as passed; for us two changes that do not merge are not a pass."""
    prepared = cli._prepared(work)
    task = upstream.Task(work / "cooperbench/dataset", TASK)
    images = {name: entry["id"] for name, entry in prepared["images"].items()}
    settings = Settings(model_profile=cli.MOCK_PROFILE, work_id=cli.work_id(work))
    patches = [task.solution(), task.reference(2)]
    evaluator, seen = upstream.load_evaluator(), []
    original = evaluator.test_merged
    evaluator.test_merged = lambda *a, **k: seen.append(original(*a, **k)) or seen[-1]
    try:
        scored = evaluate.score(containers.connect(), images, settings, work / "cooperbench/dataset", task, [1, 2],
                                "separate", patches)  # fmt: skip
    finally:
        evaluator.test_merged = original
    assert seen[0]["merge"]["status"] == "conflicts" and seen[0]["both_passed"] is True
    assert scored["merge"]["status"] == "conflicts" and scored["passed"] is False


def test_reference_solutions(work, monkeypatch):
    seen: list[str] = []
    networks: list[list[str]] = []
    inside: list[str] = []
    remove = containers.RoomContainer.remove

    def inspect_and_remove(self):
        self.container.reload()
        execs = [self.client.api.exec_inspect(e) for e in self.container.attrs["ExecIDs"] or []]
        seen.append(str(self.container.attrs) + str(execs))
        # The copy has a settings folder of its own, and that is not part of the patch.
        containers.sh(self.container, f"test -d {containers.REPO}/.agent-cli")
        networks.append(containers.sh(self.container, "ls /sys/class/net").split())
        # (The brackets keep the pattern from finding this very command.)
        places = "/pairbench /root /tmp /workspace /proc/[0-9]*/environ /proc/[0-9]*/cmdline"
        inside.append(containers.sh(self.container, f"grep -rlaE 'pairbench-moc[k]' {places} 2>/dev/null; true"))
        remove(self)

    monkeypatch.setattr(containers.RoomContainer, "remove", inspect_and_remove)
    rows = run_pairs(work, "reference", [(1, 4), (1, 2)])
    assert stops(rows) == {"finished"}
    for condition in ("separate", "serial", "parallel"):
        row = rows[1, 4, condition]
        assert row["passed"], row
        assert row["tokens"]["input"] > 0 and row["tokens"]["unreported"] == 0
        assert row["b_off_s"] == pytest.approx(0, abs=0.5)
        assert row["overlap"] and row["both_finished_s"] > row["a_finished_s"] - 0.01
    assert rows[1, 4, "separate"]["merge"]["status"] == "clean" and rows[1, 4, "separate"]["resolution"] is None
    assert rows[1, 4, "serial"]["b_joined_a_turn"]
    assert rows[1, 4, "serial"]["both_finished_s"] == rows[1, 4, "serial"]["a_finished_s"]
    assert not rows[1, 4, "parallel"]["b_joined_a_turn"] and rows[1, 4, "parallel"]["concurrency"]["locks"] > 0

    collision = rows[1, 2, "separate"]  # B's agent was asked once and resolved it
    assert collision["merge"]["status"] == "conflicts" and not collision["merge"]["passed_as_merged"]
    assert collision["passed"] and collision["resolution"]["stop_reason"] == "finished", collision
    ends = [p["ended_s"] for p in collision["people"].values()]
    used = collision["merge"]["seconds"] + collision["resolution"]["seconds"]
    assert collision["both_finished_s"] == pytest.approx(max(ends) + used - collision["people"]["A"]["sent_s"], abs=0.01)
    assert not [p for p in work.rglob("*.diff") if ".agent-cli" in p.read_text(encoding="utf-8")]

    secret = [runner.MOCK_ACCESS["api_key"], runner.MOCK_ACCESS["model"], "pairbench-mock-path"]
    files = [p for p in work.rglob("*") if p.is_file() and "cooperbench" not in p.relative_to(work).parts[0]]
    assert len(files) > 50
    for value in secret:
        assert not [p for p in files if value.encode() in p.read_bytes()], value
    assert len(seen) >= 9 and not any(v in text for text in seen for v in secret)  # one or two for each attempt
    assert set(inside) == {""} and networks == [["lo"]] * len(seen)  # nothing private in a room, and no way out


def test_a_conflict_that_stays_unresolved_is_a_failed_pair(work):
    (row,) = run_pairs(work, "stubborn", [(1, 2)], limit=1).values()
    assert row["condition"] == "separate" and row["merge"]["status"] == "conflicts"
    assert row["resolution"]["stop_reason"] == "finished" and not row["passed"]
    assert row["harness_error"] == ""


def test_a_model_that_does_nothing_fails_everywhere(work):
    rows = run_pairs(work, "nothing", [(1, 4)])
    assert not any(r["overlap"] for r in rows.values())  # A was done long before B sent
    assert len(rows) == 3 and not any(r["passed"] for r in rows.values())
    assert stops(rows) == {"finished"}


def test_time_limit(work):
    rows = run_pairs(work, "hang", [(1, 4)], "--time-limit", "8")
    assert stops(rows) == {"time_limit"} and not any(r["passed"] for r in rows.values())
    assert all(r["tokens"]["unreported"] == r["tokens"]["calls"] > 0 for r in rows.values())


def test_crashed_room(work):
    rows = run_pairs(work, "crash", [(1, 4)], "--time-limit", "60")
    assert stops(rows) == {"tool_error"} and not any(r["passed"] for r in rows.values())


def test_nothing_is_left_running(work):
    assert containers.leftovers(containers.connect(), cli.work_id(work)) == []
