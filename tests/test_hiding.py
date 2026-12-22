"""One commit instead of the project's history, and the search for answers. No Docker."""

from __future__ import annotations

import bz2
import gzip
import io
import json
import socket
import subprocess
import sys
import tarfile
import threading
import zipfile
from pathlib import Path

import pytest

from pairbench.containers import one_commit_script
from pairbench.hiding import BLOCK_SHARE, blocks, leaks, telling_lines
from pairbench.inroom import scan, tunnel

ANSWER = [f"def answer_number_{n}(value):" for n in range(4)]
CODE = "\n".join(f"    {line}" for line in ANSWER)


def git(repo, *args: str) -> str:
    who = ["-c", "user.name=t", "-c", "user.email=t@localhost"]
    return subprocess.run(["git", *who, *args], cwd=repo, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path):
    """Like in CooperBench's images: cloned, then set back to an earlier commit."""
    folder = tmp_path / "repo"
    folder.mkdir()
    git(folder, "init", "-q")
    (folder / ".gitignore").write_text("*.log\n")
    (folder / "code.py").write_text("start\n")
    git(folder, "add", ".")
    git(folder, "commit", "-qm", "start")
    start = git(folder, "rev-parse", "HEAD").strip()
    (folder / "code.py").write_text(CODE)
    git(folder, "commit", "-qam", "the answer")
    git(folder, "tag", "v2")
    git(folder, "checkout", "-q", start)
    (folder / "new.txt").write_text("not in git\n")
    (folder / "x.log").write_text("ignored\n")
    return folder


def search(folder) -> dict:
    texts = {"solution 1": ANSWER}
    return scan.search(texts, ((*x, False) for x in scan.git_objects(str(folder / ".git"))))["solution 1"]


def test_a_git_folder_is_read_like_an_archive(repo):
    places = [str(repo / ".git"), str(repo / "code.py")]
    found = scan.search({"solution 1": ANSWER}, ((*x, False) for x in scan.contents(places)))["solution 1"]
    assert found["share"] == 1 and "object" in found["place"]


def test_only_the_starting_state_is_left(repo):
    before = git(repo, "status", "--short", "--ignored"), git(repo, "rev-parse", "HEAD^{tree}")
    assert search(repo)["share"] == 1  # the answer is in a later commit
    done = subprocess.run(["sh", "-c", one_commit_script(str(repo))], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert git(repo, "rev-parse", "HEAD").strip() == done.stdout.strip()
    assert (git(repo, "status", "--short", "--ignored"), git(repo, "rev-parse", "HEAD^{tree}")) == before
    kinds = git(repo, "cat-file", "--batch-all-objects", "--batch-check=%(objecttype)").split()
    assert kinds.count("commit") == 1 and "tag" not in kinds
    assert search(repo)["share"] == 0 and git(repo, "fsck") == ""


def tar_of(content: bytes, name: str, mode: str = "w:gz") -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode=mode) as tar:
        for more in ("a.txt", name):
            info = tarfile.TarInfo(more)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content if more == name else bytes(len(content))))
    return buffer.getvalue()


def packed(kind: str, content: str | bytes = CODE) -> bytes:
    buffer = io.BytesIO()
    if kind == "zip":
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("lib/code.py", content)
    elif kind == "tar.gz":
        with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
            info = tarfile.TarInfo("code.py")
            info.size = len(CODE)
            tar.addfile(info, io.BytesIO(CODE.encode()))
    return buffer.getvalue() if kind != "gz" else gzip.compress(CODE.encode())


def unpacked(content: bytes):
    return (("/cache/x", part, False) for part in scan.parts(io.BytesIO(content)))


def write(folder, names: list[str]) -> None:
    for name in names:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text("x")


def copies(root, tracked: list[str], changed: list[str]) -> list[list[str]]:
    names = {c.rsplit("/", 1)[-1] for c in changed}
    paths = [str(p) for p in root.rglob("*") if p.name in names and "repo" not in p.relative_to(root).parts]
    found = scan.copies(str(root / "repo"), changed, tracked, paths)
    return [[ours, str(theirs).removeprefix(f"{root}/")] for ours, theirs in found]


def test_an_installed_release_is_a_copy_and_a_folder_of_the_same_name_is_not(tmp_path):
    tracked = ["setup.py", "tests/test_a.py"] + [f"src/lib/{n}.py" for n in ("__init__", "a", "b", "utils/c")]
    write(tmp_path / "site/lib", ["__init__.py", "a.py", "b.py", "new.py", "utils/c.py"])
    write(tmp_path / "other/utils", ["c.py"])
    assert copies(tmp_path, tracked, ["src/lib/a.py", "src/lib/utils/c.py"]) == [["src/lib", "site/lib"]]


def test_a_module_at_the_root_of_its_repository_is_found_under_another_name(tmp_path):
    tracked = ["mux.go", "chi.go", "tree.go", "README.md", "middleware/logger.go"]
    write(tmp_path / "mod/chi@v5.0.9", ["mux.go", "chi.go", "tree.go", "middleware/logger.go"])
    write(tmp_path / "mod/gorilla", ["mux.go", "route.go"])
    assert copies(tmp_path, tracked, ["mux.go"]) == [["", "mod/chi@v5.0.9"]]


@pytest.mark.parametrize("kind", ["zip", "tar.gz", "gz"])
def test_archives_are_looked_into(kind):
    found = scan.search({"tests 1": ANSWER}, unpacked(packed(kind)))
    assert found == {"tests 1": {"share": 1.0, "place": "/cache/x"}}


@pytest.mark.parametrize("mode", ["w", "w:gz", "w:xz"])
@pytest.mark.parametrize("inner", ["zip", "tar.gz", "gz"])
def test_archives_in_a_tar_file_are_looked_into(mode, inner):
    outer = tar_of(packed(inner), f"lib.{inner}", mode)
    assert scan.search({"solution 1": ANSWER}, unpacked(outer))["solution 1"]["share"] == 1
    assert scan.search({"solution 1": ANSWER}, unpacked(tar_of(CODE.encode(), "code.py", mode)))["solution 1"]["share"] == 1
    cut = outer[: len(outer) * 9 // 10]
    list(scan.parts(io.BytesIO(cut)))  # a damaged one is no error


def test_files_are_read_whole_or_in_pieces_that_overlap(tmp_path, monkeypatch):
    monkeypatch.setattr(scan, "LARGE", 1000)
    monkeypatch.setattr(scan, "OVERLAP", 400)
    (tmp_path / "large.bin").write_bytes(b"\x01\x00" * 450 + CODE.encode() + b"\x00\x02" * 900)
    (tmp_path / "large.zip").write_bytes(packed("zip") + bytes(2000))
    places = [(path, content, False) for path, content in scan.contents([str(p) for p in sorted(tmp_path.iterdir())])]
    assert [len(content) for _, content, _ in places][:2] == [1000, 1400]
    for name in ("large.bin", "large.zip"):
        mine = [p for p in places if p[0].endswith(name)]
        assert scan.search({"solution 1": ANSWER}, iter(mine))["solution 1"]["share"] == 1, name


@pytest.mark.parametrize("pack", [gzip.compress, bz2.compress, lambda content: packed("zip", content)])
def test_an_archive_that_grows_without_end_is_left_at_some_point(monkeypatch, pack):
    monkeypatch.setattr(scan, "LARGE", 1 << 16)
    monkeypatch.setattr(scan, "MOST", 1 << 20)
    content = pack(CODE.encode() + bytes(50_000_000))
    lengths = [len(part) for part in scan.parts(io.BytesIO(content))]
    assert max(lengths) < 1 << 18 and sum(lengths) < 1 << 23
    assert scan.search({"solution 1": ANSWER}, unpacked(content))["solution 1"]["share"] == 1


def test_a_damaged_archive_is_read_as_it_is():
    assert scan.search({"solution 1": ANSWER}, unpacked(b"PK\x03\x04" + CODE.encode()))["solution 1"]["share"] >= 0.75
    inner = packed("zip", gzip.compress(CODE.encode()))
    assert scan.search({"solution 1": ANSWER}, unpacked(inner))["solution 1"]["share"] == 1


def test_a_part_of_the_search_that_is_killed_is_an_error_and_no_endless_wait(tmp_path):
    code = (
        "import os, sys; sys.path.insert(0, sys.argv[1]); import scan\n"
        "scan._part = lambda work: os.kill(os.getpid(), 9)\nscan.files = lambda skip: ['/etc/hostname']\n"
        "scan._part.__qualname__ = '_part'; scan._part.__module__ = 'scan'\nscan.main()\n"
    )
    job = {"repo": "/r", "skip": [], "texts": {}, "blocks": {}, "changed": [], "tracked": []}
    command = [sys.executable, "-c", code, str(Path(scan.__file__).parent)]
    done = subprocess.run(command, input=json.dumps(job) + "\n", capture_output=True, text=True, timeout=60)
    assert done.returncode != 0 and done.stdout == "" and "BrokenProcessPool" in done.stderr


def test_the_parts_of_the_search_are_put_together():
    def part(share: float, own: float) -> tuple:
        form = {"share": share, "place": f"/{share}", "own": own}
        return {"tests 1": {"share": share, "place": f"/{share}"}}, [{"text": "x", "same": form, "alike": form}]

    answers, found = scan.merged([part(0.2, 0.9), part(0.5, 0.1), part(0.1, 0.0)])
    assert answers == {"tests 1": {"share": 0.5, "place": "/0.5"}}
    assert found[0]["same"] == found[0]["alike"] == {"share": 0.5, "place": "/0.5", "own": 0.9}


def test_the_best_place_counts_and_half_of_the_lines_give_it_away():
    places = [("/a", "\n".join(ANSWER[:1]).encode(), False), ("/b", "\r\n".join(ANSWER[:2]).encode(), False)]
    found = scan.search({"solution 1": ANSWER, "tests 1": ["something quite different"]}, iter(places))
    assert found["solution 1"] == {"share": 0.5, "place": "/b"} and found["tests 1"]["share"] == 0
    assert [leak["text"] for leak in leaks({"answers": found, "blocks": []})] == ["solution 1"]
    assert leaks({"answers": scan.search({"solution 1": ANSWER}, iter(places[:1])), "blocks": []}) == []


def test_lines_that_say_nothing_are_not_searched_for(tmp_path):
    patch = "+++ b/code.py\n+    a_new_function_name()\n+    else:\n+    known_already(x)\n-    a_line_taken_away()\n"
    (tmp_path / "code.py").write_text("if x:\r\n\tknown_already(x)\r\n")
    lines = {"solution 1": telling_lines(patch), "tests 1": ["known_already(x)"]}
    assert lines["solution 1"] == ["a_new_function_name()", "known_already(x)"]
    assert scan.new_lines(lines, str(tmp_path), ["code.py", "gone.py"]) == {"solution 1": ["a_new_function_name()"]}


FUNCTION = '''
def split_opt(value, *, keep=False):
    """Take an option apart."""
    first = value[:1]
    if first.isalnum():  # no prefix at all
        return "", value
    if value[1:2] == first and not keep:
        return value[:2], value[2:]
    raise ValueError(f"cannot take {value!r} apart")
'''
OTHER = '''
def join_all(parts, sep=", "):
    lines = []
    for index, part in enumerate(parts):
        lines.append(f"{index}: {part.strip()}")
        if index > 100:
            break
    return sep.join(lines)
'''


def as_patch(*added: str) -> str:
    code = "\n".join(f"+{line}" for text in added for line in text.strip("\n").split("\n"))
    return f"diff --git a/lib/a.py b/lib/a.py\n--- a/lib/a.py\n+++ b/lib/a.py\n@@ -1,2 +1,9 @@\n import os\n{code}\n+\n x = 1\n"


def searched(patch: str, places: dict[str, str], own: str = "") -> list[dict]:
    wanted = scan.Blocks({"solution 1": blocks(patch)})
    found = [("repo/a.py", own.encode(), True)] + [(name, code.encode(), False) for name, code in places.items()]
    answers = scan.search({"solution 1": telling_lines(patch)}, iter(found), wanted)
    return leaks({"answers": answers, "blocks": wanted.found})


def test_a_patch_is_taken_apart_into_functions():
    first, second = blocks(as_patch(FUNCTION, "import re", OTHER))
    assert first.startswith("def split_opt") and second.startswith("def join_all")
    assert blocks(as_patch("x = 2")) == []


def test_one_function_of_a_solution_in_a_file_of_another_name_is_found():
    """Like a library that ships a part of another one: most of the solution is not there, the file and
    the function have other names, and it was written anew here and there."""
    part = FUNCTION.replace("split_opt", "_SplitOpt").replace("    ", "\t").replace("no prefix at all", "plain")
    part = part.replace("Take an option apart.", "Internal.").replace("*, keep=False", "*, keep: bool = False")
    patch = as_patch(FUNCTION, OTHER, OTHER.replace("join_all", "join_some").replace("100", "len(sep) + 7"))
    lines = scan.search({"solution 1": telling_lines(patch)}, iter([("/x", part.encode(), False)]))
    assert lines["solution 1"]["share"] < 0.5  # the search for lines misses it
    (leak, *_) = searched(patch, {"/tool/vendored/zz.txt": f"import sys\n{part}\nvalue = 3\n"})
    assert leak["place"] == "/tool/vendored/zz.txt" and leak["share"] >= BLOCK_SHARE["same"]


def test_a_function_whose_names_were_changed_is_found_by_its_shape():
    part = FUNCTION
    for old, new in (("split_opt", "cut"), ("value", "word"), ("first", "head"), ("keep", "whole"), ("cannot take", "no")):
        part = part.replace(old, new)
    (leak,) = searched(as_patch(FUNCTION), {"/lib/other.py": part})
    assert "without names" in leak["detail"] and leak["share"] >= BLOCK_SHARE["alike"]


def test_a_function_deep_in_a_very_long_file_is_found(monkeypatch):
    monkeypatch.setattr(scan, "CODE", 3000)
    monkeypatch.setattr(scan, "CODE_OVERLAP", 1000)
    for before in range(2000, 5000, 370):  # wherever the pieces are cut
        code = "x = [1, 2]\n" * (before // 11) + FUNCTION + "y = {3}\n" * 900
        assert searched(as_patch(FUNCTION), {"/lib/long.py": code.replace("isalnum", "isalpha")}) != []


def test_the_shape_of_a_short_block_says_nothing():
    short = "def size(self, unit=1):\n    return self.height * unit + self.margin(unit)\n"
    other = "def rate(self, base=1):\n    return self.amount * base + self.fee(base)\n"
    assert len(blocks(as_patch(short))) == 1 and searched(as_patch(short), {"/lib/other.py": other}) == []
    assert searched(as_patch(short), {"/lib/other.py": f"import x\n\n{short}"}) != []


def test_a_table_with_equal_rows_has_no_shape_of_its_own():
    names = ("connect", "delete", "get", "head", "options", "patch", "post", "put", "trace")
    table = "var names = map[kind]string{\n" + "".join(f"\tm{n}: http.Method{n},\n" for n in names) + "}\n"
    other = "var rules = map[op]string{\n" + "".join(f"\tOp{n}: ssa.Rule{n * 2},\n" for n in "abcdefghi") + "}\n"
    assert searched(as_patch(table), {"/go/other.go": other}) == []
    assert searched(as_patch(table), {"/go/copy.go": f"package x\n\n{table}"}) != []


def test_other_code_and_what_the_starting_state_has_already_are_no_answer():
    assert searched(as_patch(FUNCTION), {"/lib/other.py": OTHER * 3}) == []
    assert searched(as_patch(FUNCTION), {"/lib/a.py": FUNCTION}, own=FUNCTION.replace("keep", "all"))[1:] == []
    parts = [line for text in (FUNCTION, OTHER) for line in text.split("\n") if line.strip()]
    scattered = "\n".join(f"{line}\n" + "z = z + 1\n" * 60 for line in parts)
    assert [x for x in searched(as_patch(FUNCTION), {"/lib/big.py": scattered}) if "block" in x["detail"]] == []


def pipe_ends():
    """Two tunnels joined back to back; the second gives new connections to ``taken``."""
    left, right = socket.socketpair()
    taken: list[socket.socket] = []
    ends = []
    for sock, accept in ((left, None), (right, taken.append)):
        file = sock.makefile("rb")
        ends.append(tunnel.Tunnel(file.read, sock.sendall, accept))
        threading.Thread(target=ends[-1].run, daemon=True).start()
    return ends[0], taken, (left, right)


def connection(end: tunnel.Tunnel, number: int) -> socket.socket:
    ours, theirs = socket.socketpair()
    end.add(number, theirs)
    ours.settimeout(5)
    return ours


def answer(taken: list, count: int) -> socket.socket:
    for _ in range(500):
        if len(taken) >= count:
            taken[count - 1].settimeout(5)
            return taken[count - 1]
        threading.Event().wait(0.01)
    raise AssertionError("no connection arrived")


def test_a_connection_that_is_not_read_does_not_hold_up_another():
    end, taken, _ = pipe_ends()
    slow, quick = connection(end, 1), connection(end, 2)
    slow.sendall(b"a")
    slow_server = answer(taken, 1)
    big = b"x" * 20_000_000
    threading.Thread(target=slow_server.sendall, args=(big,), daemon=True).start()  # nobody reads it yet
    quick.sendall(b"hello")
    server = answer(taken, 2)
    assert server.recv(100) == b"hello"
    server.sendall(b"answer")
    server.close()
    assert quick.recv(100) == b"answer" and quick.recv(100) == b""  # closed after its content
    received = 0
    while received < len(big):
        received += len(slow.recv(1 << 20))
    assert received == len(big)


def test_hanging_up_reaches_the_other_side():
    end, taken, (left, _) = pipe_ends()
    client = connection(end, 1)
    client.sendall(b"question")
    server = answer(taken, 1)
    assert server.recv(100) == b"question"
    client.close()
    assert server.recv(100) == b""
    other = connection(end, 2)
    left.shutdown(socket.SHUT_RDWR)  # the whole tunnel ends: no connection is left hanging
    assert other.recv(100) == b""
