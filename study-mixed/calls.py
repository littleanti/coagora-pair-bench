"""The recorded model calls that ``serial-load`` draws from. Standard library only, a few seconds.

    python study-mixed/calls.py    # writes pairbench/e5_calls.json from study/raw.tar.xz

Every answered call of the counted ``parallel`` runs of the first study: input tokens that the server did not have in
its cache, output tokens, and the seconds until the same turn's next call began (null after a turn's last call).
"""

from __future__ import annotations

import datetime
import json
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "pairbench" / "e5_calls.json"
STAMP_S = 0.0002  # a history line may carry a time this much after that of its line in turns.jsonl


def seconds(stamp: str) -> float:
    return datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


def calls_of(rows: list[dict], history: list[dict]) -> list[list]:
    """``turns.jsonl`` has a line per call, written after the tools that the call asked for: the call itself ended
    ``tool_ms`` earlier. Whose turn it was is in the last line of ``history.jsonl`` written before it, except for the
    lines of requests, which come at any time."""
    steps = sorted((seconds(h["ts"]), h["origin_turn"]) for h in history if h["kind"] != "query")
    turns: dict[str, list[dict]] = {}
    for row in rows:
        if row.get("llm_ms") and row.get("ttft_ms") is not None:
            written = seconds(row["timestamp"])
            turn = max(s for s in steps if s[0] <= written + STAMP_S)[1]
            end = written - (row["tool_ms"] or 0) / 1000
            turns.setdefault(turn, []).append({**row, "begun": end - row["llm_ms"] / 1000, "ended": end})
    calls = []
    for own in turns.values():
        own.sort(key=lambda r: r["ended"])
        for call, following in zip(own, [*own[1:], None], strict=True):
            pause = following and round(max(following["begun"] - call["ended"], 0), 2)
            calls.append([call["input_tokens"] or 0, call["output_tokens"] or 0, pause])
    return calls


def build() -> dict:
    lines = (HERE.parent / "study" / "results.jsonl").read_text(encoding="utf-8").splitlines()
    counted = {
        f"{'_'.join(str(k).replace('/', '-') for k in r['key'])}/attempt-{r['attempt']}"
        for r in map(json.loads, lines)
        if r["condition"] == "parallel" and not r["harness_error"]
    }
    files: dict[str, dict[str, list[dict]]] = {}
    with tarfile.open(HERE.parent / "study" / "raw.tar.xz") as archive:
        for member in archive:
            _, _, rest = member.name.partition("/")
            run, name = "/".join(rest.split("/")[:2]), rest.rpartition("/")[2]
            if run in counted and name in ("turns.jsonl", "history.jsonl"):
                source = archive.extractfile(member)
                assert source
                text = source.read().decode("utf-8")
                files.setdefault(run, {})[name] = [json.loads(line) for line in text.split("\n") if line]
    calls = [c for run in sorted(files) for c in calls_of(files[run]["turns.jsonl"], files[run]["history.jsonl"])]
    return {"from": f"study/raw.tar.xz, {len(files)} parallel runs", "calls": calls}


if __name__ == "__main__":
    made = build()
    text = json.dumps(made, separators=(",", ":")).replace("],[", "],\n[")
    OUT.write_text(text + "\n", encoding="utf-8", newline="\n")
    print(f"{len(made['calls'])} calls, {made['from']}; written to {OUT}")
