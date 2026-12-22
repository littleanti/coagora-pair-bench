"""Numbers from the files a room leaves behind."""

from __future__ import annotations

from pathlib import Path

from pairbench import store


def concurrency(folder: Path) -> dict:
    """Refused writes and lock waits (written by the tool only when turns can overlap)."""
    refused: dict[str, int] = {}
    waits: list[float] = []
    for path in sorted(folder.glob("**/sessions/**/concurrency.jsonl")):
        for row in store.read(path)[0]:
            if row.get("event") == "stale_write":
                reason = str(row.get("reason"))
                refused[reason] = refused.get(reason, 0) + 1
            elif row.get("event") == "lock":
                waits.append(float(row.get("wait_ms") or 0))
    return {
        "refused_writes": refused,
        "locks": len(waits),
        "lock_waits": sum(w >= 1 for w in waits),
        "lock_wait_ms": round(sum(waits), 1),
        "lock_wait_max_ms": round(max(waits, default=0.0), 1),
    }
