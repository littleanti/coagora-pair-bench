# Runs that the model server itself cut off are not results. Any condition, any outcome: the only test is the reason.
import json, os, shutil, time, fcntl
home = os.path.expanduser("~"); p = home + "/pairbench/study/run/results.jsonl"
lock = open(home + "/pairbench/study/.lock", "a") if os.path.exists(home + "/pairbench/study/.lock") else None
if lock: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
lines = open(p, encoding="utf-8").read().splitlines(); out, n = [], 0
for l in lines:
    r = json.loads(l) if l.strip() else None
    cut = r and not r.get("harness_error") and any(q.get("stop_reason") == "tool_error" and str(q.get("detail")).startswith("LLM call failed") for q in r["people"].values())
    if cut:
        r["voided"] = {"on": time.strftime("%Y-%m-%d"), "counted_before_as": "PASS" if r["passed"] else "FAIL"}
        r["harness_error"] = "voided by hand: the model server cut the request off (model unloaded or connection refused)"
        l = json.dumps(r, ensure_ascii=False, sort_keys=True); n += 1; print("voided", r["key"], r["voided"])
    if l.strip(): out.append(l)
if n:
    b = home + "/coagora-study/results/e5-results-before-void-" + time.strftime("%Y%m%d-%H%M%S") + ".jsonl"; shutil.copy2(p, b); print("backup", b)
    open(p + ".part", "w", encoding="utf-8").write("\n".join(out) + "\n"); os.replace(p + ".part", p)
print("rows", len(out), "voided", n, "counted", sum(not json.loads(l).get("harness_error") for l in out))
