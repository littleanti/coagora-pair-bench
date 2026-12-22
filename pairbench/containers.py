"""Docker: labelled, limited containers, and one session of rooms inside them."""

from __future__ import annotations

import io
import json
import tarfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import docker

from pairbench.inroom import driver
from pairbench.settings import OUT_DIR, RESOLVE, TOOL_DIR, Settings

LABEL = "org.coagora.pair-bench"
#: Second label: which work folder a container belongs to, so that two harnesses on one machine
#: never remove each other's containers.
WORK_LABEL = f"{LABEL}.work"
IN_DIR = "/pairbench/in"
REPO = "/workspace/repo"
#: Longer than anything the driver does after the time limit (stopping, closing the room).
GRACE_S = 240

_INROOM = Path(driver.__file__).parent
#: The state of the working folder as a git tree, whatever the agent did with branches or commits.
_TREE = (
    f"cd {REPO} && cp .git/index /pairbench/index 2>/dev/null; "
    "GIT_INDEX_FILE=/pairbench/index git add -A && GIT_INDEX_FILE=/pairbench/index git write-tree"
)

#: A's change is merged into B's copy the way CooperBench's evaluator does it: each change becomes
#: a commit on the starting commit, then ``git merge`` of A's into B's. B's own test files, which
#: the evaluator leaves out, stay in the folder as uncommitted files. The last line printed is
#: ``<outcome> <seconds that git took>``.
_MERGE = r"""
cd REPO && begin=$(cut -d' ' -f1 /proc/uptime) || exit 1
export GIT_AUTHOR_NAME=dev GIT_AUTHOR_EMAIL=dev@localhost GIT_COMMITTER_NAME=dev GIT_COMMITTER_EMAIL=dev@localhost
say() { echo "$1 $(cut -d' ' -f1 /proc/uptime) $begin" | awk '{printf "%s %.2f\n", $1, $2 - $3}'; exit 0; }
commit() {
  export GIT_INDEX_FILE=IN/merge-index; rm -f $GIT_INDEX_FILE
  git read-tree BASE || exit 1
  if [ -s $1 ]; then git apply --cached --whitespace=nowarn $1 >&2 || return 1; fi
  git commit-tree -p BASE -m "$2" $(git write-tree)
}
theirs=$(commit IN/a.patch "Another change") || say missing_input
mine=$(commit IN/b.patch "My change") || say missing_input
dir=$(git rev-parse --git-dir)
rm -f $dir/MERGE_HEAD $dir/MERGE_MSG $dir/MERGE_MODE $dir/CHERRY_PICK_HEAD $dir/REVERT_HEAD $dir/index.lock
git update-ref HEAD $mine && git read-tree --reset $mine || exit 1
git diff --name-only --diff-filter=d -z BASE $mine | xargs -0 -r git checkout -q $mine -- || exit 1
git update-index -q --refresh >&2
git -c core.hooksPath=/dev/null merge --no-commit --no-ff $theirs >&2 && say clean
[ -n "$(git ls-files -u)" ] && say conflicts
exit 1
"""


def merge_script(repo: str, folder: str, base: str) -> str:
    """Merge ``folder/a.patch`` into ``repo``, whose own change is ``folder/b.patch``."""
    return _MERGE.replace("BASE", base).replace("REPO", repo).replace("IN/", f"{folder}/")


#: What docker-py raises when the daemon refuses, stalls or is gone (requests' errors are OSErrors).
DOCKER_TROUBLE = (docker.errors.DockerException, OSError)


class RoomError(Exception):
    """A container or the Docker daemon failed; says nothing about the tool."""


def trouble(error: Exception) -> str:
    return f"docker: {type(error).__name__}: {str(error)[:300]}"


def connect():
    try:
        client = docker.from_env(timeout=120)
        client.ping()
    except DOCKER_TROUBLE as e:
        raise RoomError(trouble(e)) from None
    return client


def start(client, image: str, settings: Settings, role: str, workdir: str, volumes=None, hosts=None):
    """An idle container that commands are run in."""
    return client.containers.run(
        image,
        ["infinity"],
        entrypoint=["sleep"],
        detach=True,
        init=True,
        working_dir=workdir,
        labels={LABEL: role, WORK_LABEL: settings.work_id},
        mem_limit=settings.memory,
        memswap_limit=settings.memory,
        nano_cpus=int(settings.cpus * 1e9),
        volumes=volumes,
        extra_hosts=hosts,
    )


def leftovers(client, work_id: str) -> list:
    return client.containers.list(all=True, filters={"label": f"{WORK_LABEL}={work_id}"})


def put(container, folder: str, files: dict[str, bytes]) -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(content), 0o644
            tar.addfile(info, io.BytesIO(content))
    container.put_archive(folder, buffer.getvalue())


def sh(container, command: str) -> str:
    return sh_bytes(container, command).decode("utf-8", "replace")


def sh_bytes(container, command: str) -> bytes:
    code, output = container.exec_run(["sh", "-c", command], demux=True)
    if code != 0:
        error = ((output[1] or b"") + (output[0] or b"")).decode("utf-8", "replace")
        raise RoomError(f"a command in the container failed: {error.strip()[-300:]}")
    return output[0] or b""


@dataclass
class Outcome:
    """What a session leaves: per room the driver's result and the change as text."""

    results: list[dict]
    patches: list[str]
    #: ``separate`` only: ``{"status", "seconds"}`` of the merge in B's copy, and B's whole change
    #: after the further request if there was one.
    merge: dict | None = None
    resolved: str | None = None


class RoomContainer:
    """One container with one room."""

    def __init__(self, client, image, volume, settings: Settings, job: dict, access: dict, mock) -> None:
        self.client, self.job, self.access = client, job, access
        hosts = {"host.docker.internal": "host-gateway", **({mock["host"]: "127.0.0.1"} if mock else {})}
        mounts = {volume: {"bind": TOOL_DIR, "mode": "ro"}}
        self.container = start(client, image, settings, "room", REPO, mounts, hosts)
        self.patch_is_utf8 = True
        self._socket = None
        self._buffer = b""
        self._mock = mock
        self._done = False

    def begin(self) -> None:
        """Copy the driver in, remember the state of the repository, open the room."""
        sh(self.container, f"mkdir -p {IN_DIR} {OUT_DIR} && printf '.agent-cli/\\n' >> {REPO}/.git/info/exclude")
        files = {
            "driver.py": (_INROOM / "driver.py").read_bytes(),
            "job.json": json.dumps(self.job, ensure_ascii=False).encode(),
        }
        python = f"{TOOL_DIR}/venv/bin/python"
        if self._mock:
            files["mock_model.py"] = (_INROOM / "mock_model.py").read_bytes()
            files["mock.json"] = json.dumps(self._mock["script"], ensure_ascii=False).encode()
        put(self.container, IN_DIR, files)
        self.base = sh(self.container, f"cd {REPO} && git rev-parse HEAD").strip()
        self.before = sh(self.container, _TREE).strip()
        if self._mock:
            command = [python, "-I", f"{IN_DIR}/mock_model.py", f"{IN_DIR}/mock.json", str(self._mock["port"])]
            self.container.exec_run(command, detach=True)
            sh(self.container, f"{python} -I -c 'import socket,time\nfor i in range(50):\n try: socket.create_connection((\"127.0.0.1\",{self._mock['port']})).close(); break\n except OSError: time.sleep(0.1)'")  # fmt: skip
        api = self.client.api
        run = api.exec_create(
            self.container.id, [python, "-I", f"{IN_DIR}/driver.py", f"{IN_DIR}/job.json"],
            stdin=True, tty=False, stderr=False, workdir=REPO,
        )  # fmt: skip
        self._socket = api.exec_start(run["Id"], socket=True)
        # The only way the address, the key and the model id enter the container.
        self._write(json.dumps(self.access) + "\n")

    def _raw(self):
        return getattr(self._socket, "_sock", self._socket)

    def _write(self, text: str) -> None:
        self._raw().sendall(text.encode())

    def read_line(self, timeout: float) -> str:
        """Next line the driver prints (docker multiplexes the stream in 8-byte-headed frames)."""
        sock, deadline = self._raw(), time.monotonic() + timeout
        while b"\n" not in self._buffer:
            left = deadline - time.monotonic()
            if left <= 0:
                raise RoomError("the driver did not answer in time")
            sock.settimeout(min(left, 30))
            try:
                head = self._exactly(sock, 8)
                self._buffer += self._exactly(sock, int.from_bytes(head[4:], "big"))
            except TimeoutError:
                if self._half_read:
                    raise RoomError("the connection to the driver stalled") from None
        line, _, self._buffer = self._buffer.partition(b"\n")
        return line.decode("utf-8", "replace").strip()

    _half_read = False

    def _exactly(self, sock, count: int) -> bytes:
        data = b""
        while len(data) < count:
            self._half_read = bool(data) or count != 8
            chunk = sock.recv(count - len(data))
            if not chunk:
                raise RoomError(f"the driver ended without a result{self._oom()}")
            data += chunk
        self._half_read = False
        return data

    def _oom(self) -> str:
        self.container.reload()
        return " (container out of memory)" if self.container.attrs["State"].get("OOMKilled") else ""

    def say(self, text: str) -> None:
        self._write(text + "\n")

    def settled(self, timeout: float) -> dict | None:
        """The state of the requests once they are over; None if the driver gave up."""
        word, _, rest = self.read_line(timeout).partition(" ")
        self._done = word == "DONE"
        return json.loads(rest) if word == "SETTLED" else None

    def end(self) -> None:
        if not self._done:
            self.say("END")
            self.read_line(GRACE_S)
            self._done = True

    def patch(self, keep: Path, name: str) -> str:
        """All changes in the working folder since the start; also kept as a file."""
        after = sh(self.container, _TREE).strip()
        command = f"cd {REPO} && git diff --binary --no-color --no-ext-diff {self.before} {after}"
        raw = sh_bytes(self.container, command)
        # The evaluator takes patches as text. Bytes that are not UTF-8 are lost there, so say it.
        patch = raw.decode("utf-8", "replace")
        self.patch_is_utf8 &= patch.encode() == raw
        patch = driver.scrub(patch, self.access)
        keep.mkdir(parents=True, exist_ok=True)
        (keep / name).write_text(patch, encoding="utf-8", newline="\n")
        return patch

    def merge(self, theirs: str, mine: str) -> dict:
        """Merge another change into this copy; both patches as the evaluator would use them."""
        put(self.container, IN_DIR, {"a.patch": theirs.encode(), "b.patch": mine.encode()})
        status, seconds = sh(self.container, merge_script(REPO, IN_DIR, self.base)).split()[-2:]
        return {"status": status, "seconds": float(seconds)}

    def collect(self, keep: Path) -> dict:
        """The driver's result; the room's files go to ``keep``, scrubbed."""
        stream, _ = self.container.get_archive(OUT_DIR)
        archive = io.BytesIO(b"".join(stream))
        result = {}
        with tarfile.open(fileobj=archive) as tar:
            for member in tar:
                if not member.isfile():
                    continue  # links and devices of an untrusted container stay there
                name = Path(member.name).relative_to("out")
                if ".." in name.parts:
                    continue
                source = tar.extractfile(member)
                content = source.read() if source else b""
                text = driver.scrub(content.decode("utf-8", "surrogateescape"), self.access)
                target = keep / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(text.encode("utf-8", "surrogateescape"))
                if name.as_posix() == "driver.json":
                    result = json.loads(text)
        if not result:
            raise RoomError("the driver left no result")
        return {**result, "patch_is_utf8": self.patch_is_utf8}

    def remove(self) -> None:
        try:
            if self._socket is not None:
                self._socket.close()
            self.container.remove(force=True, v=True)
        except DOCKER_TROUBLE:
            pass  # the next start removes what this work folder left behind


def session(client, image: str, volume: str, settings: Settings, jobs: list[dict], access: dict,
            keep: list[Path], mocks: list | None = None,
            as_scored: Callable[[str], str] | None = None) -> Outcome:  # fmt: skip
    """Run one room per job at the same time; every room gets the same start signal.

    With ``as_scored`` (``separate``) the first room's change is merged into the second room's copy
    when both are done, and its person asks once more if there are conflicts. ``as_scored`` gives a
    patch the form in which the evaluator merges it."""
    rooms: list[RoomContainer] = []
    try:
        for job, mock in zip(jobs, mocks or [None] * len(jobs), strict=True):
            rooms.append(RoomContainer(client, image, volume, settings, job, access, mock))
        _each(rooms, RoomContainer.begin)
        ready = [r.read_line(300) for r in rooms]
        if all(line.startswith("READY ") for line in ready):
            begin = max(float(line.split()[1]) for line in ready) + 1.0
            for room in rooms:
                room.say(f"GO {begin:.3f}")
            states = [r.settled(settings.time_limit_s + GRACE_S) for r in rooms]
        else:  # a room that could not open has already written why; let the others give up too
            states = [None]
            for room, line in zip(rooms, ready, strict=True):
                room._done = line == "DONE"
        merge = resolved = None
        whole = all(states)
        patches = [r.patch(k, "patch.diff") for r, k in zip(rooms, keep, strict=True)] if whole else []
        if whole and as_scored:
            merge = rooms[1].merge(as_scored(patches[0]), as_scored(patches[1]))
            if merge["status"] == "conflicts" and _ask_again(rooms[1], states, merge, settings):
                resolved = rooms[1].patch(keep[1], "resolved.diff")
        for room in rooms:
            room.end()
        results = [r.collect(k) for r, k in zip(rooms, keep, strict=True)]
        return Outcome(results, patches, merge, resolved)
    except DOCKER_TROUBLE as e:
        raise RoomError(driver.scrub(trouble(e), access)) from None
    finally:
        for room in rooms:
            room.remove()


def last_end(people: list[dict]) -> float:
    return max(p["ended_s"] for p in people)


def _ask_again(room: RoomContainer, states: list, merge: dict, settings: Settings) -> bool:
    """B's one further request. The time limit covers the whole run: what the requests and the
    merge have used is gone. The harness's own steps in between cost nobody time."""
    people = [p for state in states for p in state["people"].values()]
    left = settings.time_limit_s - last_end(people) - merge["seconds"]
    if left <= 0 or not states[1]["room_alive"]:
        return False
    room.say("MORE " + json.dumps({"text": RESOLVE, "limit_s": left}))
    return room.settled(left + GRACE_S) is not None


def _each(items: list, action) -> None:
    errors: list[Exception] = []

    def run(item) -> None:
        try:
            action(item)
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=run, args=(i,)) for i in items]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        raise errors[0]
