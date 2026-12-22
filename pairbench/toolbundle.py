"""The tool under test, installed once and mounted read-only into every task container.

Task images carry their own, different Pythons, and a project's environment must not change because
a tool was installed next to it. So the tool gets its own Python in its own Docker volume. Images
built on Alpine need another C library, hence two flavours.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import docker

from pairbench import containers
from pairbench.settings import TOOL_DIR, UsageError

BUILDERS = {"glibc": "python:3.12-slim", "musl": "python:3.12-alpine"}
PYTHON = "3.12"
UV = "uv==0.9.18"
#: Newer releases of the tool's libraries are not looked at, so that every machine gets the same ones.
#: They matter: a library may hold the solution of a task (hiding.py).
RELEASED_BEFORE = "2026-12-22T00:00:00Z"
_DONE = f"{TOOL_DIR}/READY"
#: Left out where no build of it exists. The tool only imports it if Python has no SQLite; ours has.
_NO_MUSL_BUILD = "pysqlite3-binary; sys_platform == 'never'"


def describe(wheel: Path) -> dict:
    """What is recorded about the tool: version (from the wheel's name) and content."""
    match = re.fullmatch(r"agent_cli-([^-]+)-py3-none-any\.whl", wheel.name)
    if not match or not wheel.is_file():
        raise UsageError(f"not an agent-cli wheel: {wheel.name}")
    return {"version": match[1], "wheel_sha256": hashlib.sha256(wheel.read_bytes()).hexdigest()}


def volume_name(tool: dict, flavour: str) -> str:
    key = f"{tool['wheel_sha256']} {UV} {PYTHON} {BUILDERS[flavour]} {RELEASED_BEFORE}"
    return f"pairbench-tool-{flavour}-{hashlib.sha256(key.encode()).hexdigest()[:12]}"


def flavour_of(client, image: str) -> str:
    """Which C library an image has."""
    output = client.containers.run(
        image, ["-c", "ls /lib/ld-musl-* >/dev/null 2>&1 && echo musl || echo glibc"],
        entrypoint=["sh"], remove=True, labels={containers.LABEL: "probe"}, mem_limit="256m",
        network_mode="none",
    )  # fmt: skip
    return output.decode().strip()


def build(client, wheel: Path, flavour: str) -> dict:
    """Fill the volume unless it is already complete; returns what was installed."""
    tool = describe(wheel)
    name = volume_name(tool, flavour)
    try:
        client.volumes.get(name)
    except docker.errors.NotFound:
        client.volumes.create(name, labels={containers.LABEL: "tool"})
    builder = client.containers.run(
        BUILDERS[flavour], ["7200"], entrypoint=["sleep"], detach=True, init=True,
        labels={containers.LABEL: "prepare"}, mem_limit="2g",
        volumes={name: {"bind": TOOL_DIR, "mode": "rw"}},
    )  # fmt: skip
    try:
        if builder.exec_run(["test", "-f", _DONE]).exit_code != 0:
            # A half-filled volume (interrupted earlier) starts over.
            containers.sh(builder, f"rm -rf {TOOL_DIR}/* && mkdir -p /wheel")
            containers.put(builder, "/wheel", {wheel.name: wheel.read_bytes()})
            overrides = _NO_MUSL_BUILD if flavour == "musl" else ""
            containers.put(builder, "/wheel", {"overrides.txt": overrides.encode()})
            containers.sh(
                builder,
                f"pip install -q --root-user-action=ignore {UV} && cd {TOOL_DIR} && "
                f"export UV_PYTHON_INSTALL_DIR={TOOL_DIR}/python UV_LINK_MODE=copy UV_NO_CACHE=1 && "
                f"export UV_EXCLUDE_NEWER={RELEASED_BEFORE} && "
                f"uv python install -q {PYTHON} && "
                f"uv venv -q --managed-python -p {PYTHON} venv && "
                f"uv pip install -q -p venv/bin/python --overrides /wheel/overrides.txt '/wheel/{wheel.name}[web]' && "
                "{ venv/bin/python -m compileall -q venv >/dev/null || true; } && "
                f"venv/bin/agent-cli --version && touch {_DONE}",
            )
        version = containers.sh(builder, f"{TOOL_DIR}/venv/bin/agent-cli --version").split()[-1]
        packages = containers.sh(
            builder,
            f"cd {TOOL_DIR}/venv/lib/python*/site-packages && ls -d *.dist-info | sed 's/.dist-info//' | sort",
        ).split()
    finally:
        builder.remove(force=True, v=False)
    if version != tool["version"]:
        raise UsageError(f"the wheel says {tool['version']}, the installed tool {version}")
    return {**tool, "volume": name, "packages": packages}
