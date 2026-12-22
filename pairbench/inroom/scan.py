"""Runs inside a container of a task image: is a solution or a hidden test still in there?

``scan.py`` reads ``{"skip": [folders], "texts": {name: [lines]}}`` from stdin. It looks through every
file, every member of an archive and every object of every git repository, and prints for each text
the place that holds the largest part of its lines: ``{name: {"share": 0..1, "place": "..."}}``.
Standard library only, because the tool's Python runs it.
"""

from __future__ import annotations

import bz2
import gzip
import io
import json
import lzma
import os
import stat
import subprocess
import sys
import zipfile
from collections.abc import Iterator

_PACKED = ((b"\x1f\x8b", gzip), (b"BZh", bz2), (b"\xfd7zXZ\x00", lzma))


def unpacked(content: bytes, depth: int = 2) -> Iterator[bytes]:
    """The content, and what is in it if it is an archive. (A tar file holds its files as they are.)"""
    yield content
    if not depth:
        return
    try:
        if content.startswith(b"PK\x03\x04"):
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                for name in archive.namelist():
                    yield from unpacked(archive.read(name), depth - 1)
        for magic, module in _PACKED:
            if content.startswith(magic):
                yield from unpacked(module.decompress(content), depth - 1)
    except Exception:  # damaged, encrypted or only looks like an archive
        return


def files(skip: set[str]) -> Iterator[tuple[str, bytes]]:
    for folder, names, entries in os.walk("/"):
        names[:] = [n for n in names if os.path.join(folder, n) not in skip]
        for entry in entries:
            path = os.path.join(folder, entry)
            try:
                if stat.S_ISREG(os.lstat(path).st_mode):
                    with open(path, "rb") as file:
                        yield path, file.read()
            except OSError:
                pass
        if "objects" in names and "HEAD" in entries:
            yield from git_objects(folder)


def git_objects(folder: str) -> Iterator[tuple[str, bytes]]:
    """Every object of a repository, also those that no branch leads to."""
    command = ["git", "-c", "safe.directory=*", f"--git-dir={folder}", "cat-file"]
    command += ["--batch", "--batch-all-objects", "--buffer"]
    with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
        assert process.stdout is not None
        while head := process.stdout.readline().split():
            if len(head) != 3:
                raise SystemExit(f"git cat-file in {folder}: {head!r}")
            content = process.stdout.read(int(head[2]) + 1)
            yield f"{folder} object {head[0].decode()}", content
    if process.returncode:
        raise SystemExit(f"git cat-file in {folder} failed")


def search(texts: dict[str, list[str]], places: Iterator[tuple[str, bytes]]) -> dict[str, dict]:
    wanted: dict[bytes, list[str]] = {}
    for name, lines in texts.items():
        for line in lines:
            wanted.setdefault(line.encode(), []).append(name)
    best: dict[str, dict] = {name: {"share": 0.0, "place": ""} for name in texts}
    for place, content in places:
        for part in unpacked(content):
            # In a tar file or a program, text borders on zero bytes instead of line ends.
            borders = part.replace(b"\0", b"\n")
            found = wanted.keys() & {line.strip() for line in borders.splitlines()}
            counts: dict[str, int] = {}
            for name in (name for line in found for name in wanted[line]):
                counts[name] = counts.get(name, 0) + 1
            for name, count in counts.items():
                share = round(count / len(texts[name]), 3)
                if share > best[name]["share"]:
                    best[name] = {"share": share, "place": place}
    return best


if __name__ == "__main__":
    job = json.loads(sys.stdin.readline())
    print(json.dumps(search(job["texts"], files({"/proc", "/sys", "/dev", *job["skip"]}))), flush=True)
