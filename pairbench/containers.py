"""Docker: labelled, limited containers, and one session of rooms inside them."""

from __future__ import annotations

import io
import json
import tarfile
import threading
import time
from pathlib import Path

import docker

from pairbench.inroom import driver
from pairbench.settings import OUT_DIR, TOOL_DIR, Settings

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


class RoomError(Exception):
    """A container or the Docker daemon failed; says nothing about the tool."""


def connect():
    client = docker.from_env(timeout=120)
    client.ping()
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


class RoomContainer:
    """One container with one room; ``begin`` … ``go`` … ``finish``."""

    def __init__(self, client, image, volume, settings: Settings, job: dict, access: dict, mock) -> None:
        self.client, self.job, self.access = client, job, access
        hosts = {"host.docker.internal": "host-gateway", **({mock["host"]: "127.0.0.1"} if mock else {})}
        mounts = {volume: {"bind": TOOL_DIR, "mode": "ro"}}
        self.container = start(client, image, settings, "room", REPO, mounts, hosts)
        self._socket = None
        self._buffer = b""
        self._mock = mock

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

    def go(self, start_wall: float) -> None:
        self._write(f"GO {start_wall:.3f}\n")

    def finish(self, keep: Path) -> tuple[dict, str]:
        """``(driver result, patch)``; the room's files go to ``keep``, scrubbed."""
        after = sh(self.container, _TREE).strip()
        raw_patch = sh_bytes(self.container, f"cd {REPO} && git diff --binary --no-color --no-ext-diff {self.before} {after}")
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
        # The evaluator takes patches as text. Bytes that are not UTF-8 are lost there, so say it.
        patch = raw_patch.decode("utf-8", "replace")
        result["patch_is_utf8"] = patch.encode() == raw_patch
        patch = driver.scrub(patch, self.access)
        (keep / "patch.diff").write_text(patch, encoding="utf-8", newline="\n")
        return result, patch

    def remove(self) -> None:
        try:
            if self._socket is not None:
                self._socket.close()
            self.container.remove(force=True, v=True)
        except docker.errors.APIError:
            pass


def session(client, image: str, volume: str, settings: Settings, jobs: list[dict], access: dict,
            keep: list[Path], mocks: list | None = None) -> list[tuple[dict, str]]:  # fmt: skip
    """Run one room per job at the same time; every room gets the same start signal."""
    rooms: list[RoomContainer] = []
    try:
        for job, mock in zip(jobs, mocks or [None] * len(jobs), strict=True):
            rooms.append(RoomContainer(client, image, volume, settings, job, access, mock))
        _each(rooms, RoomContainer.begin)
        ready = [r.read_line(300) for r in rooms]
        if all(line.startswith("READY ") for line in ready):
            begin = max(float(line.split()[1]) for line in ready) + 1.0
            for room in rooms:
                room.go(begin)
            for room in rooms:
                room.read_line(settings.time_limit_s + GRACE_S)
        else:  # a room that could not open has already written why; let the others give up too
            for room, line in zip(rooms, ready, strict=True):
                if line.startswith("READY "):
                    room._write("STOP\n")
                    room.read_line(GRACE_S)
        return [room.finish(folder) for room, folder in zip(rooms, keep, strict=True)]
    except (docker.errors.DockerException, OSError) as e:
        raise RoomError(driver.scrub(f"docker: {type(e).__name__}: {str(e)[:300]}", access)) from None
    finally:
        for room in rooms:
            room.remove()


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
