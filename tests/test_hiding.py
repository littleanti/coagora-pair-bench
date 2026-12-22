"""One commit instead of the project's history, and the search for answers. No Docker."""

from __future__ import annotations

import gzip
import io
import socket
import subprocess
import tarfile
import threading
import zipfile

import pytest

from pairbench.containers import one_commit_script
from pairbench.hiding import leaks, telling_lines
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
    return scan.search(texts, scan.git_objects(str(folder / ".git")))["solution 1"]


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


def packed(kind: str) -> bytes:
    buffer = io.BytesIO()
    if kind == "zip":
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("lib/code.py", CODE)
    elif kind == "tar.gz":
        with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
            info = tarfile.TarInfo("code.py")
            info.size = len(CODE)
            tar.addfile(info, io.BytesIO(CODE.encode()))
    return buffer.getvalue() if kind != "gz" else gzip.compress(CODE.encode())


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
    found = scan.search({"tests 1": ANSWER}, iter([("/cache/x", packed(kind))]))
    assert found == {"tests 1": {"share": 1.0, "place": "/cache/x"}}


def test_the_best_place_counts_and_half_of_the_lines_give_it_away():
    places = [("/a", "\n".join(ANSWER[:1]).encode()), ("/b", "\r\n".join(ANSWER[:2]).encode())]
    found = scan.search({"solution 1": ANSWER, "tests 1": ["something quite different"]}, iter(places))
    assert found["solution 1"] == {"share": 0.5, "place": "/b"} and found["tests 1"]["share"] == 0
    assert [leak["text"] for leak in leaks(found)] == ["solution 1"]
    assert leaks(scan.search({"solution 1": ANSWER}, iter(places[:1]))) == []


def test_lines_that_say_nothing_are_not_searched_for():
    patch = "+++ b/code.py\n+    a_new_function_name()\n+    else:\n+    known_already(x)\n-    a_line_taken_away()\n"
    assert telling_lines(patch, {"known_already(x)"}) == ["a_new_function_name()"]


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
