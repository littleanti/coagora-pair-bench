"""Runs inside a container of a task image: is a solution or a hidden test still in there?

``scan.py`` reads a job from stdin and prints ``{"answers", "blocks", "copies"}``. The job is ``{"repo",
"skip": [folders], "texts": {name: [lines]}, "blocks": {name: [code, ...]}, "changed": [files], "tracked":
[files]}``. It looks through every file, every member of an archive and every object of every git
repository, whatever their names are.

* ``answers``: for each text the place with the largest part of its lines, ``{name: {"share": 0..1,
  "place": "..."}}``. Lines that the tracked files have already, the starting state, do not count. This
  finds a solution or a test as it is.
* ``blocks``: for each block of code (a function that a solution adds) the place with the most similar
  code, ``[{"text", "block", "size", "same": {"share", "place", "own"}, "alike": {...}}, ...]``. This
  finds one function of a solution in a file of any name, also if it was reworded or its names were
  changed. ``own`` is the largest share in the repository's own files, the starting state.
* ``copies``: other copies of the project, ``[[folder in the repository, folder elsewhere], ...]``.
  ``changed`` are the files that solutions change.

Standard library only, because the tool's Python runs it.
"""

from __future__ import annotations

import bz2
import gzip
import hashlib
import io
import json
import lzma
import multiprocessing
import os
import re
import stat
import subprocess
import sys
import tarfile
import zipfile
from bisect import bisect_right
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from typing import IO

_PACKED = ((b"\x1f\x8b", gzip), (b"BZh", bz2), (b"\xfd7zXZ\x00", lzma))
_ARCHIVES = (b"PK\x03\x04", *(magic for magic, _ in _PACKED))
_TAR = slice(257, 262)  # where a tar file says "ustar"
#: Files are read in pieces of this size that overlap, to spare the memory.
LARGE, OVERLAP = 1 << 25, 1 << 17
#: No more than this is read of one file in an archive: some test data grows without end.
MOST = 1 << 30


def parts(file: IO[bytes], depth: int = 2) -> Iterator[bytes]:
    """What is in a file, in pieces: its content, or that of every file in it if it is an archive,
    also in archives in it. ``depth`` limits how often something is unpacked."""
    magic = file.read(512)
    file.seek(0)
    if depth and magic.startswith(_ARCHIVES):
        try:
            for member in _members(file, magic):
                begin = member.read(LARGE)
                if begin.startswith(_ARCHIVES):
                    yield from parts(io.BytesIO(begin + member.read(MOST)), depth - 1)
                elif begin[_TAR] == b"ustar":
                    member.seek(0)
                    yield from parts(member, depth - 1)
                else:
                    yield from _pieces(begin, member)
            return
        except Exception:  # damaged, encrypted or only looks like an archive
            file.seek(0)
    if depth and magic[_TAR] == b"ustar":  # it holds its files as they are, but some can be archives
        for content in _archives_in_tar(file):
            yield from parts(io.BytesIO(content), depth)
        file.seek(0)
    yield from _pieces(file.read(LARGE), file)


def _archives_in_tar(file: IO[bytes]) -> Iterator[bytes]:
    try:
        with tarfile.open(fileobj=file, mode="r:") as tar:
            for info in tar:
                member = tar.extractfile(info) if info.isreg() else None
                if member and (begin := member.read(6)).startswith(_ARCHIVES):
                    yield begin + member.read(MOST)
                if info.offset_data + info.size > MOST:
                    return
    except (tarfile.TarError, OSError, EOFError):  # damaged: what was read counts
        return


def _members(file: IO[bytes], magic: bytes) -> Iterator[IO[bytes]]:
    if magic.startswith(b"PK"):
        with zipfile.ZipFile(file) as archive:
            for name in archive.namelist():
                with archive.open(name) as member:
                    yield member
    for begin, module in _PACKED:
        if magic.startswith(begin):
            with module.open(file) as member:
                yield member


def _pieces(content: bytes, file: IO[bytes]) -> Iterator[bytes]:
    total = 0
    while content:
        yield content
        total += len(content)
        more = file.read(LARGE) if total < MOST else b""
        content = content[-OVERLAP:] + more if more else b""


def files(skip: set[str]) -> list[str]:
    """Every regular file, and every git repository (its folder)."""
    found = []
    for folder, names, entries in os.walk("/"):
        names[:] = [n for n in names if os.path.join(folder, n) not in skip]
        for path in (os.path.join(folder, entry) for entry in entries):
            try:
                if stat.S_ISREG(os.lstat(path).st_mode):
                    found.append(path)
            except OSError:
                pass
        if "objects" in names and "HEAD" in entries:
            found.append(folder)
    return found


def contents(paths: list[str]) -> Iterator[tuple[str, bytes]]:
    for path in paths:
        if os.path.isdir(path):
            for place, content in git_objects(path):
                for part in parts(io.BytesIO(content)):
                    yield place, part
            continue
        try:
            with open(path, "rb") as file:
                for part in parts(file):
                    yield path, part
        except OSError:
            continue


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


def copies(repo: str, changed: list[str], tracked: list[str], paths: list[str]) -> list[list[str]]:
    """Folders outside the repository with at least half of the files (and 3) of one of its folders."""
    pairs = set()
    for path in paths:
        there = path.split("/")
        for file in changed:
            here = file.split("/")
            same = 0
            while same < len(here) and here[-1 - same] == there[-1 - same]:
                same += 1
            if same:  # the topmost folder of the same name, else the two folders that hold the file
                cut = max(same - 1, 1)
                pairs.add(("/".join(here[:-cut]), "/".join(there[:-cut])))
    found = []
    for ours, theirs in sorted(pairs):
        inside = [f[len(ours) :].lstrip("/") for f in tracked if not ours or f.startswith(f"{ours}/")]
        shared = sum(os.path.isfile(f"{theirs}/{f}") for f in inside)
        if shared >= 3 and shared * 2 >= len(inside):
            found.append([ours, theirs])
    return [p for p in found if not any(p[1].startswith(f"{q[1]}/") for q in found)]


# ------------------------------------------------------------------------- similar code

#: Kept when names are left out of the comparison: they are the shape of the code.
_KEYWORDS = frozenset(
    """and as assert async await break case catch chan class const continue def default defer del
    elif else enum except export extends false finally fn for from func function go goto if impl
    implements import in interface is lambda let loop map match mod mut new nil none nonlocal not
    null or package pass pub raise range return select self static struct super switch this throw
    trait true try type typeof undefined use var void where while with yield""".split()
)
#: Comments, triple quotes, strings within one line, numbers, names, signs - of the languages of the
#: tasks alike. The text is in small letters, without ``_``.
_TOKEN = re.compile(
    r"""\#[^\n]*|//[^\n]*|/\*(?:[^*]|\*(?!/)){0,2000}\*/|\"""|'''"""
    r"""|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`[^`\n]*`|[^\W\d]\w*|\d[\w.]*|[^\s\w]"""
)
_NOT_CODE = ("#", "//", "/*", '"""', "'''")
#: How many tokens in a row make one piece of the comparison: with names, and without them.
PIECE = {"same": 5, "alike": 9}
PROCESSES = 4


def tokens(code: str) -> dict[str, list[str]]:
    """Two forms of a piece of code, both without comments, white space, capitals and underscores.
    ``same`` keeps names and texts. ``alike`` has one sign for any run of names and one for any text,
    so that only the shape is left."""
    same = [t for t in _TOKEN.findall(code.lower().replace("_", "")) if not t.startswith(_NOT_CODE)]
    alike: list[str] = []
    for token in same:
        if token[0].isalpha() and token not in _KEYWORDS:
            if alike and alike[-1] == "name":
                continue
            token = "name"
        elif token[0] in "\"'`" and len(token) > 1:
            token = "text"
        alike.append(token)
    return {"same": same, "alike": alike}


def pieces(row: list[str], count: int) -> Iterator[tuple[str, ...]]:
    return zip(*(row[i:] for i in range(count)), strict=False)


class Blocks:
    """The blocks that are searched for, and the best place found for each."""

    def __init__(self, blocks: dict[str, list[str]]) -> None:
        self.found: list[dict] = []
        #: ``{form: {piece: [number of each block that has it]}}``
        self._having: dict[str, dict[tuple, list[int]]] = {form: {} for form in PIECE}
        self._wanted: list[dict[str, tuple[int, int]]] = []  # {form: (different pieces, tokens)}
        for text, codes in blocks.items():
            for index, code in enumerate(codes):
                forms, number = tokens(code), len(self.found)
                self._wanted.append({})
                size: dict[str, int] = {}  # tokens, but what is repeated (the rows of a table) counts once
                for form, count in PIECE.items():
                    mine = set(pieces(forms[form], count))
                    self._wanted[number][form] = len(mine), len(forms[form])
                    size[form] = len(mine) + count - 1
                    for piece in mine:
                        self._having[form].setdefault(piece, []).append(number)
                best = {form: {"share": 0.0, "place": "", "own": 0.0} for form in PIECE}
                self.found.append({"text": text, "block": index, "size": size, **best})

    def look(self, place: str, code: str, own: bool) -> None:
        forms = tokens(code)
        for form, count in PIECE.items():
            having = self._having[form]
            row = list(pieces(forms[form], count))
            hits: dict[int, list[tuple[int, tuple]]] = {}
            if not having.keys().isdisjoint(row):
                for at, piece in enumerate(row):
                    for number in having.get(piece, ()):
                        hits.setdefault(number, []).append((at, piece))
            for number, where in hits.items():
                wanted, length = self._wanted[number][form]
                best = self.found[number][form]
                name = "own" if own else "share"
                if len({piece for _, piece in where}) <= best[name] * wanted:
                    continue
                share = round(_densest(where, 2 * length) / wanted, 3)
                if share > best[name]:
                    best[name] = share
                    if not own:
                        best["place"] = place


def _densest(where: list[tuple[int, tuple]], width: int) -> int:
    """The largest number of different pieces within ``width`` tokens."""
    places = [at for at, _ in where]
    best = 0
    for first, (at, _) in enumerate(where):
        last = bisect_right(places, at + width)
        if last - first > best:
            best = max(best, len({piece for _, piece in where[first:last]}))
    return best


_READABLE = bytes([9, 10, 12, 13, *range(32, 127)])
#: A tar file or a program has text between other bytes: zero bytes end it like line ends.
_LINE = re.compile(rb"[^\0\r\n]{8,}")
_TEXT = re.compile(rb"[^\0]{100,}")


#: Code is compared in pieces of this size, which overlap by more than any block needs.
CODE, CODE_OVERLAP = 1 << 20, 1 << 16


def texts_in(content: bytes) -> Iterator[str]:
    """The readable parts."""
    for match in _TEXT.finditer(content):
        for at in range(match.start(), match.end(), CODE - CODE_OVERLAP):
            text = content[at : min(at + CODE, match.end())]
            sample = text[:4000]
            if len(sample.translate(None, _READABLE)) * 5 < len(sample):
                yield text.decode("utf-8", "replace")


def new_lines(texts: dict[str, list[str]], repo: str, tracked: list[str]) -> dict[str, list[str]]:
    """The texts without the lines that are in the repository's files; without texts that are empty then."""
    wanted = {line.encode() for lines in texts.values() for line in lines}
    for name in tracked:
        try:
            with open(os.path.join(repo, name), "rb") as file:
                wanted.difference_update(map(bytes.strip, file.read().splitlines()))
        except OSError:  # a submodule, or a link that leads nowhere
            continue
    left = {name: [line for line in lines if line.encode() in wanted] for name, lines in texts.items()}
    return {name: lines for name, lines in left.items() if lines}


def search(texts: dict[str, list[str]], places: Iterator[tuple[str, bytes, bool]],
           blocks: Blocks | None = None) -> dict[str, dict]:  # fmt: skip
    """``places``: name, a piece of content, and whether it is one of the repository's own files."""
    wanted: dict[bytes, list[str]] = {}
    for name, lines in texts.items():
        for line in lines:
            wanted.setdefault(line.encode(), []).append(name)
    best: dict[str, dict] = {name: {"share": 0.0, "place": ""} for name in texts}
    seen: set[tuple[bytes, bool]] = set()
    for place, part, own in places:
        known = hashlib.blake2b(part, digest_size=16).digest(), own
        if known in seen:  # the same file in a cache and where it is installed
            continue
        seen.add(known)
        if blocks:
            for text in texts_in(part):
                blocks.look(place, text, own)
        found = wanted.keys() & {*map(bytes.strip, _LINE.findall(part))}
        counts: dict[str, int] = {}
        for name in (name for line in found for name in wanted[line]):
            counts[name] = counts.get(name, 0) + 1
        for name, count in counts.items():
            share = round(count / len(texts[name]), 3)
            if share > best[name]["share"]:
                best[name] = {"share": share, "place": place}
    return best


def _part(work: tuple[dict, list[str]]) -> tuple[dict, list[dict]]:
    job, paths = work
    tracked = {f"{job['repo']}/{f}" for f in job["tracked"]}
    blocks = Blocks(job["blocks"])
    answers = search(job["texts"], ((p, content, p in tracked) for p, content in contents(paths)), blocks)
    return answers, blocks.found


def merged(parts: list[tuple[dict, list[dict]]]) -> tuple[dict, list[dict]]:
    """The best place of all parts, for each text and each block."""
    answers, blocks = parts[0]
    for others, more in parts[1:]:
        for name, place in others.items():
            answers[name] = max(answers[name], place, key=lambda p: p["share"])
        for block, other in zip(blocks, more, strict=True):
            for form in PIECE:
                own = max(block[form]["own"], other[form]["own"])
                block[form] = {**max(block[form], other[form], key=lambda p: p["share"]), "own": own}
    return answers, blocks


def main() -> None:
    job = json.loads(sys.stdin.readline())
    job["texts"] = new_lines(job["texts"], job["repo"], job["tracked"])
    paths = files({"/proc", "/sys", "/dev", *job["skip"]})
    # (Unlike a Pool, this one does not wait for ever for a process that was killed for its memory.)
    with ProcessPoolExecutor(PROCESSES, multiprocessing.get_context("fork")) as pool:
        shares = 8 * PROCESSES
        answers, blocks = merged([*pool.map(_part, [(job, paths[n::shares]) for n in range(shares)])])
    names = {f.rsplit("/", 1)[-1] for f in job["changed"]}
    outside = [p for p in paths if p.rsplit("/", 1)[-1] in names and not p.startswith(job["repo"] + "/")]
    found = copies(job["repo"], job["changed"], job["tracked"], outside)
    print(json.dumps({"answers": answers, "blocks": blocks, "copies": found}))


if __name__ == "__main__":
    main()
