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

from pairbench.inroom import driver, tunnel
from pairbench.load import Load
from pairbench.relay import Refused, Relay, RelayError, scrub
from pairbench.settings import IN_DIR, OUT_DIR, REPO, RESOLVE, TOOL_DIR, Settings, UsageError

LABEL = "org.coagora.pair-bench"
#: Second label: which work folder a container belongs to, so that two harnesses on one machine
#: never remove each other's containers.
WORK_LABEL = f"{LABEL}.work"
#: Longer than anything the driver does after the time limit (stopping, closing the room).
GRACE_S = 240

#: A shorter key (``EMPTY``, ``default``) may stand in any code.
MIN_KEY = 12

_INROOM = Path(driver.__file__).parent
#: The state of the working folder as a git tree, whatever the agent did with branches or commits.
_TREE = (
    f"cd {REPO} && cp .git/index /pairbench/index 2>/dev/null; "
    "GIT_INDEX_FILE=/pairbench/index git add -A && GIT_INDEX_FILE=/pairbench/index git write-tree"
)

#: CooperBench's images hold the project's whole history, with later commits that contain features and
#: hidden tests. A room gets one commit with the starting state; no other git object stays.
_ONE_COMMIT = r"""
cd REPO && [ "$(git rev-parse --absolute-git-dir)" = "$(pwd -P)/.git" ] || exit 1
new=$(mktemp -d) && git init -q $new && git -C $new symbolic-ref HEAD refs/heads/main || exit 1
export GIT_AUTHOR_NAME=dev GIT_AUTHOR_EMAIL=dev@localhost GIT_COMMITTER_NAME=dev GIT_COMMITTER_EMAIL=dev@localhost
export GIT_AUTHOR_DATE='2000-01-01T00:00:00Z' GIT_COMMITTER_DATE='2000-01-01T00:00:00Z'
start=$(git commit-tree 'HEAD^{tree}' -m 'Start') || exit 1
echo $start | git pack-objects --revs --stdout -q > $new/pack || exit 1
git -C $new index-pack --stdin < $new/pack >&2 && git -C $new update-ref refs/heads/main $start || exit 1
[ ! -f .git/info/exclude ] || cp .git/info/exclude $new/.git/info/exclude
cp .git/index $new/.git/index && rm -rf .git && mv $new/.git .git && rm -rf $new || exit 1
[ "$(git rev-list --all --reflog --count)" = 1 ] && [ "$(git rev-parse HEAD)" = $start ] || exit 1
git update-index -q --refresh >&2
echo $start
"""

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


def one_commit_script(repo: str) -> str:
    """Replace the repository's history by one commit with the same files; prints that commit."""
    return _ONE_COMMIT.replace("REPO", repo)


def merge_script(repo: str, folder: str, base: str) -> str:
    """Merge ``folder/a.patch`` into ``repo``, whose own change is ``folder/b.patch``."""
    return _MERGE.replace("BASE", base).replace("REPO", repo).replace("IN/", f"{folder}/")


#: What docker-py raises when the daemon refuses, stalls or is gone (requests' errors are OSErrors).
DOCKER_TROUBLE = (docker.errors.DockerException, OSError)


class RoomError(Exception):
    """A container or the Docker daemon failed; says nothing about the tool."""


def trouble(error: Exception) -> str:
    return f"docker: {type(error).__name__}: {str(error)[:300]}"


def connect(timeout: int = 120):
    """``timeout``: how long docker may be silent, also while a command in a container is."""
    try:
        client = docker.from_env(timeout=timeout)
        client.ping()
    except DOCKER_TROUBLE as e:
        raise RoomError(trouble(e)) from None
    return client


def start(client, image: str, settings: Settings, role: str, workdir: str, volumes=None, network: str = "none"):
    """An idle container that commands are run in. It has no network unless asked for."""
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
        network_mode=network,
        hostname="workspace",
        extra_hosts={"workspace": "127.0.0.1"},
    )


def leftovers(client, work_id: str) -> list:
    return client.containers.list(all=True, filters={"label": f"{WORK_LABEL}={work_id}"})


def put(container, folder: str, files: dict[str, bytes], mode: int = 0o644) -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(content), mode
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


#: Size on disk; a file with several names counts once. No such file: 0. Anything that goes wrong is an error.
_IGNORED_SIZE = f"""set -e; cd {REPO}
git ls-files -z --others --ignored --exclude-standard --directory > /tmp/ignored
xargs -0 -r sh -c 'for f; do find "./$f" -type f -exec stat -c "%d:%i %b %B" {{}} + || exit; done' sh < /tmp/ignored > /tmp/sizes
awk '!seen[$1]++ {{ sum += $2 * $3 }} END {{ printf "%d", (sum + 1048575) / 1048576 }}' /tmp/sizes"""


def ignored_mb(client, image: str, settings: Settings) -> int:
    """How many MB of files that git ignores the project has in this image."""
    box = start(client, image, settings, "check", REPO)
    try:
        return int(sh(box, _IGNORED_SIZE))
    finally:
        box.remove(force=True, v=True)


@dataclass
class Outcome:
    """What a session leaves: per room the driver's result and the change as text."""

    results: list[dict]
    patches: list[str]
    #: ``separate`` only: ``{"status", "seconds"}`` of the merge in B's copy, and everything that is
    #: changed there in the end: with A's change merged, after conflicts as B's agent left it. None if
    #: there is no such copy (the merge failed, and B's agent was not asked).
    merge: dict | None = None
    joined: str | None = None


class Process:
    """A command in a container, with its stdin and stdout."""

    def __init__(self, client, container, command: list[str], workdir: str = REPO) -> None:
        self._container = container
        run = client.api.exec_create(container.id, command, stdin=True, tty=False, stderr=False, workdir=workdir)
        self._stream = client.api.exec_start(run["Id"], socket=True)
        self._socket = getattr(self._stream, "_sock", self._stream)
        self._frame = b""  # what has arrived of docker's current frame
        self._output = b""

    def write(self, data: bytes) -> None:
        self._socket.sendall(data)

    def _more(self, timeout: float | None) -> bool:
        """Wait for output; False at its end. Docker puts 8 bytes before each piece: kind and length."""
        self._socket.settimeout(timeout)
        chunk = self._socket.recv(65536)
        self._frame += chunk
        while len(self._frame) >= 8:
            end = 8 + int.from_bytes(self._frame[4:8], "big")
            if len(self._frame) < end:
                break
            self._output += self._frame[8:end]
            self._frame = self._frame[end:]
        return bool(chunk)

    def read(self, count: int) -> bytes:
        """``count`` bytes of output, fewer at its end."""
        while len(self._output) < count and self._more(None):
            pass
        data, self._output = self._output[:count], self._output[count:]
        return data

    def line(self, timeout: float) -> str:
        """The next line of output."""
        deadline = time.monotonic() + timeout
        while b"\n" not in self._output:
            try:
                if not self._more(max(deadline - time.monotonic(), 0.01)):
                    raise RoomError(f"the process in the container ended without a result{self._oom()}")
            except TimeoutError:
                raise RoomError("the process in the container did not answer in time") from None
        line, _, self._output = self._output.partition(b"\n")
        return line.decode("utf-8", "replace").strip()

    def _oom(self) -> str:
        self._container.reload()
        return " (container out of memory)" if self._container.attrs["State"].get("OOMKilled") else ""

    def close(self) -> None:
        self._stream.close()


class RoomContainer:
    """One container with one room. It has no network; model calls leave through a tunnel."""

    def __init__(self, client, image, volume, settings: Settings, job: dict, access: dict, log=None, say=None) -> None:
        self.client, self.job, self.access = client, job, access
        self.relay = Relay(access, job["model_label"], job["model_profile"].get("request_fields"), log, say)
        if job.get("load"):
            self.relay.load = Load(self.relay, job["load"])
        self.container = start(client, image, settings, "room", REPO, {volume: {"bind": TOOL_DIR, "mode": "ro"}})
        self.patch_is_utf8 = self.patch_saved_as_is = True
        self._processes: list[Process] = []
        self._done = False

    def begin(self) -> None:
        """Hide the project's history, remember the state of the files, open the room."""
        self.relay.preflight()
        self.base = sh(self.container, one_commit_script(REPO)).split()[-1]
        # The test script names the files that hidden tests go into; only the evaluation needs it.
        sh(self.container, "rm -f /usr/local/bin/runner.sh")
        sh(self.container, f"mkdir -p {IN_DIR} {OUT_DIR} && printf '.agent-cli/\\n' >> {REPO}/.git/info/exclude")
        self.before = sh(self.container, _TREE).strip()
        files = {f"{name}.py": (_INROOM / f"{name}.py").read_bytes() for name in ("driver", "tunnel")}
        put(self.container, IN_DIR, {**files, "job.json": json.dumps(self.job, ensure_ascii=False).encode()})
        way_out = self._python("tunnel.py")
        ours = tunnel.Tunnel(way_out.read, way_out.write, self.relay.serve)
        threading.Thread(target=ours.run, daemon=True).start()
        if not ours.ready.wait(60) or not ours.port:
            raise RoomError("the way out of the room did not open")
        self._driver = self._python("driver.py", f"{IN_DIR}/job.json", str(ours.port))

    def _python(self, script: str, *args: str) -> Process:
        command = [f"{TOOL_DIR}/venv/bin/python", "-I", f"{IN_DIR}/{script}", *args]
        self._processes.append(Process(self.client, self.container, command))
        return self._processes[-1]

    def read_line(self, timeout: float) -> str:
        return self._driver.line(timeout)

    def say(self, text: str) -> None:
        self._driver.write(f"{text}\n".encode())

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
        key = self.access.get("api_key") or ""
        if len(key) >= MIN_KEY and key.encode() in raw:  # it never was in the room, so something is wrong
            raise RoomError("the change contains the model server's key; nothing was saved or tested")
        # The evaluator takes patches as text. Bytes that are not UTF-8 are lost there, so say it.
        patch = raw.decode("utf-8", "replace")
        self.patch_is_utf8 &= patch.encode() == raw
        # Tested as it is. No private value was in the room; the saved copy is cleaned all the same.
        saved = scrub(patch, self.access, words=False)
        self.patch_saved_as_is &= saved == patch
        keep.mkdir(parents=True, exist_ok=True)
        (keep / name).write_text(saved, encoding="utf-8", newline="\n")
        return patch

    def merge(self, theirs: str, mine: str) -> dict:
        """Merge another change into this copy; both patches as the evaluator would use them."""
        put(self.container, IN_DIR, {"a.patch": theirs.encode(), "b.patch": mine.encode()})
        status, seconds = sh(self.container, merge_script(REPO, IN_DIR, self.base)).split()[-2:]
        sh(self.container, f"rm -f {IN_DIR}/*")  # B's agent may go on in this room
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
                text = scrub(content.decode("utf-8", "surrogateescape"), self.access, words=False)
                target = keep / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(text.encode("utf-8", "surrogateescape"))
                if name.as_posix() == "driver.json":
                    result = json.loads(text)
        if not result:
            raise RoomError("the driver left no result")
        kept = {"patch_is_utf8": self.patch_is_utf8, "patch_saved_as_is": self.patch_saved_as_is}
        return {**result, **self.relay.counts(), **kept}

    def remove(self) -> None:
        if self.relay.load:
            self.relay.load.end()
        try:
            for process in self._processes:
                process.close()
            self.container.remove(force=True, v=True)
        except DOCKER_TROUBLE:
            pass  # the next start removes what this work folder left behind


def session(client, image: str, volume: str, settings: Settings, jobs: list[dict], access: dict,
            keep: list[Path],
            as_scored: Callable[[str], str] | None = None,
            log: Callable[[dict], None] | None = None,
            say: Callable[[str], None] | None = None) -> Outcome:  # fmt: skip
    """Run one room per job at the same time; every room gets the same start signal.

    With ``as_scored`` (``separate``) the first room's change is merged into the second room's copy
    when both are done, and its person asks once more if there are conflicts. ``as_scored`` gives a
    patch the form in which the evaluator merges it. ``log`` takes every call to the model server, and ``say`` what the
    person at the screen should know meanwhile."""
    rooms: list[RoomContainer] = []
    try:
        for job in jobs:
            rooms.append(RoomContainer(client, image, volume, settings, job, access, log, say))
        _each(rooms, RoomContainer.begin)
        ready = [r.read_line(300) for r in rooms]
        for room in rooms:  # running by now; the agent need not find who is who and what is measured
            sh(room.container, f"rm -f {IN_DIR}/*")
        if all(line.startswith("READY ") for line in ready):
            begin = max(float(line.split()[1]) for line in ready) + 1.0
            for room in rooms:
                room.say(f"GO {begin:.3f}")
            states = [r.settled(settings.time_limit_s + GRACE_S) for r in rooms]
        else:  # a room that could not open has already written why; let the others give up too
            states = [None]
            for room, line in zip(rooms, ready, strict=True):
                room._done = line == "DONE"
        merge = joined = None
        whole = all(states)
        patches = [r.patch(k, "patch.diff") for r, k in zip(rooms, keep, strict=True)] if whole else []
        if whole and as_scored:
            merge = rooms[1].merge(as_scored(patches[0]), as_scored(patches[1]))
            if merge["status"] == "clean":
                joined = rooms[1].patch(keep[1], "merged.diff")
            elif merge["status"] == "conflicts" and _ask_again(rooms[1], states, merge, settings):
                joined = rooms[1].patch(keep[1], "resolved.diff")
        for room in rooms:
            room.end()
        results = [r.collect(k) for r, k in zip(rooms, keep, strict=True)]
        return Outcome(results, patches, merge, joined)
    except Refused as e:  # no reason to exclude an attempt, so there is none
        raise UsageError(str(e)) from None
    except RelayError as e:
        raise RoomError(scrub(str(e), access)) from None
    except DOCKER_TROUBLE as e:
        raise RoomError(scrub(trouble(e), access)) from None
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
