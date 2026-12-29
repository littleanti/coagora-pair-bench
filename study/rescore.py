"""Score the attempts that the harness threw away only because the time of day drifted slowly (LOG D17).

Rule fixed on 2026-12-25 and -28: clock speed within the tolerance, no other trouble, and moved / wall <= 0.0001.
For each run the FIRST such attempt counts instead of the one that was made after it. The patches are the saved ones and
the scoring is the harness's own code. As a control, the attempt that was counted is scored again in the same way."""
import json, os, sys, re, time
from pathlib import Path
os.chdir(os.path.expanduser("~/coagora-study/pair-bench")); sys.path.insert(0, os.getcwd())
from pairbench import builds, containers, evaluate, store, upstream
from pairbench.settings import Settings
from pairbench.upstream import Task
work = Path(os.path.expanduser("~/pairbench/study")); run = work / "run"; out = Path(os.path.expanduser("~/coagora-study/results/e5-rescored.json"))
upstream.load_evaluator(work / "cooperbench")
rows = [json.loads(l) for l in open(run / "results.jsonl", encoding="utf-8") if l.strip()]
DRIFT = re.compile(r"^this machine's clock moved by [\d.]+ s in all$")
first = {}
for r in rows:
    if DRIFT.match(r.get("harness_error") or "") and abs(r["clock_ratio"] - 1) <= .005 and r["clock_jump_s"] / r["wall_s"] <= .0001:
        first.setdefault(json.dumps(r["key"]), r)
counted = {json.dumps(r["key"]): r for r in rows if not r.get("harness_error")}
prepared = json.load(open(work / "prepared.json")); images = {n: e["id"] for n, e in prepared["images"].items()}
settings = Settings(model_profile=json.load(open("profile.json")), work_id=json.load(open(work / "prepared.json")).get("work_id", "rescore"))
client = containers.connect(); dataset = work / "cooperbench" / "dataset"
def text(p): return p.read_bytes().decode("utf-8") if p.is_file() else None
def score(r):
    d = run / "raw" / "_".join(str(k).replace("/", "-") for k in r["key"]) / f"attempt-{r['attempt']}"
    sep = r["condition"] == "separate"; task = Task(dataset, r["task"])
    patches = [text(d / f"room-{n}" / "patch.diff") for n in ((1, 2) if sep else (1,))]
    joined = (text(d / "room-2" / "resolved.diff") or text(d / "room-2" / "merged.diff")) if sep else None
    assert [len(p.encode()) for p in patches] == r["patch_bytes"], "saved patches differ from the row"
    s = evaluate.score(client, images, settings, dataset, task, r["features"], r["condition"], patches, joined)
    seen = prepared["seen"].get(task.id, {}); usual = {l for f in r["features"] for l in seen.get(str(f), {}).get("installs", [])}
    builds.check(client, images, settings, task, joined if sep else patches[0], s, usual)
    further = json.load(open(d / "room-2" / "driver.json"))["further"].get("B") if sep else None
    return s, further
done = []
with store.only_one(work):
    for k, r in first.items():
        s, further = score(r); c = counted[k]; again, _ = score(c)
        p = r["people"]; fin = all(q["stop_reason"] == "finished" for q in p.values()) and (not further or further["stop_reason"] == "finished")
        both = max(q["ended_s"] for q in p.values()) - p["A"]["sent_s"] + ((further["ended_s"] - further["sent_s"]) if further else 0)
        e = {"key": r["key"], "attempt": r["attempt"], "passed": s["passed"], "tests": [{a: b for a, b in t.items() if a != "output"} for t in s["tests"]],
             "a_finished_s": round(p["A"]["ended_s"] - p["A"]["sent_s"], 3) if p["A"]["stop_reason"] == "finished" else None,
             "both_finished_s": round(both, 3) if fin else None, "stops": {n: q["stop_reason"] for n, q in p.items()}, "merge": s["merge"],
             "instead_of": {"attempt": c["attempt"], "passed": c["passed"], "a_finished_s": c["a_finished_s"], "both_finished_s": c["both_finished_s"]},
             "control": {"scored_then": c["passed"], "scored_now": again["passed"]}}
        done.append(e); print(e["key"][1:], "attempt", e["attempt"], "PASS" if e["passed"] else "FAIL", [t["passed"] for t in e["tests"]], e["stops"], "both", e["both_finished_s"], "| instead of", e["instead_of"], "| control", e["control"], flush=True)
out.write_text(json.dumps(done, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"); print("written", len(done))
