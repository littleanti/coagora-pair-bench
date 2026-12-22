"""Results on disk: one JSON object per line, only ever appended."""

from __future__ import annotations

import fcntl
import json
import os
from contextlib import contextmanager
from pathlib import Path

from pairbench.settings import UsageError


def append(path: Path, row: dict) -> None:
    """Add one line and make sure it is on disk. A line cut off by a crash stays as it is; the new
    one starts on its own line."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "ab+") as f:
        if f.tell() > 0:
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                f.write(b"\n")
        f.write(json.dumps(row, ensure_ascii=False, sort_keys=True).encode() + b"\n")
        f.flush()
        os.fsync(f.fileno())


def read(path: Path) -> tuple[list[dict], int]:
    """``(rows, number of unreadable lines)``."""
    rows, broken = [], 0
    if path.is_file():
        for line in path.read_bytes().split(b"\n"):
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                broken += 1
    return rows, broken


def write(path: Path, value: object, new: bool = True) -> None:
    """Write a file completely or not at all; ``new``: it must not exist yet."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps(value, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    if not new:
        os.replace(part, path)
        return
    try:
        os.link(part, path)
    except FileExistsError:
        raise UsageError(f"{path} exists already and is never overwritten") from None
    finally:
        part.unlink()


@contextmanager
def only_one(folder: Path):
    """Two harness processes on one folder would double runs and disturb each other's timing."""
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / ".lock", "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise UsageError(f"another pairbench process is using {folder}") from None
        yield
