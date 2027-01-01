"""Run the in-container driver on this machine, against a fake or a real room (no Docker)."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from pairbench import mock_model
from pairbench.inroom import driver, tunnel
from pairbench.load import Load
from pairbench.relay import Relay
from pairbench.settings import PARALLEL, SERIAL, Settings, make_job

ACCESS = {
    "base_url": "http://127.0.0.1:18099/v1",
    "api_key": "sk-fake-3f9a1c77d2",
    "model": "vendor/secret-model-id",
}
PROFILE = {
    "provider": "openai",
    "context_window": 131072,
    "max_output_tokens": 8192,
    "supports_thinking": False,
    "dialect": "json_fc",
}
FAKE_ROOM = Path(__file__).with_name("fake_room.py")


def ended(calls: list[dict]) -> Callable[[dict], None]:
    """A log that keeps calls once they are over."""
    return lambda call: calls.append(call) if call["over"] else None


def model_server(people: dict, access: dict = ACCESS, further: dict | None = None, provider: str = "") -> dict:
    """Start the scripted model in this process; returns the access values that reach it. With ``provider`` it answers
    like OpenRouter."""
    script = {
        "key_sha256": hashlib.sha256(access["api_key"].encode()).hexdigest(),
        "model": access["model"],
        "people": people,
        "further": further,
        "provider": provider,
    }
    server = mock_model.serve(script, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return {**access, "base_url": f"http://127.0.0.1:{server.server_address[1]}/v1"}


def job_for(tmp: Path, room_cmd: list[str] | None, condition=SERIAL, people=2, delay=0.3, **over) -> dict:
    settings = Settings(time_limit_s=over.pop("time_limit_s", 30), model_profile={**PROFILE, **over.pop("profile", {})})
    requests = [("A", "**Title**: feature one", 0.0), ("B", "**Title**: feature two", delay)][:people]
    job = make_job(settings, "test-model", requests, condition)
    (tmp / "repo").mkdir(exist_ok=True)
    job.update(cwd=str(tmp / "repo"), out=str(tmp / "out"), rest_s=5, connect_grace_s=2)
    job["env"].update(HOME=str(tmp / "home"), AGENT_CLI_SESSIONS_DIR=str(tmp / "out" / "sessions"))
    job["answers"]["delay_s"] = 0.1
    job["hold_s"] = {"always": 0.3, "jobs": 2, "unanswered": 3}
    if room_cmd is not None:
        job["room_cmd"] = room_cmd
    else:
        job["room_cmd"][0] = over.pop("tool")
    job.update(over)
    return job


def drive(tmp: Path, job: dict, access: dict, more: dict | None = None, go_after: float = 0.7, log=None) -> dict:
    """The harness's half, as in ``containers``: relay, tunnel and protocol; returns the result.
    ``more``: one further request; ``go_after``: seconds that the room has to come up before the requests."""
    path = tmp / "job.json"
    path.write_text(json.dumps(job), encoding="utf-8")
    relay = Relay(access, job["model_label"], job["model_profile"].get("request_fields"), log)
    pipes = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE}
    if job.get("load"):
        relay.load = Load(relay, job["load"])
    way_out = subprocess.Popen([sys.executable, tunnel.__file__], **pipes)

    def write(data: bytes) -> None:
        way_out.stdin.write(data)
        way_out.stdin.flush()

    ours = tunnel.Tunnel(way_out.stdout.read, write, relay.serve)
    threading.Thread(target=ours.run, daemon=True).start()
    assert ours.ready.wait(10) and ours.port
    command = [sys.executable, driver.__file__, str(path), str(ours.port)]
    process = subprocess.Popen(command, text=True, **pipes)
    answers = {"READY": [f"GO {time.time() + go_after}"], "SETTLED": ["END"]}
    if more:
        answers["SETTLED"].insert(0, "MORE " + json.dumps(more))
    while (line := process.stdout.readline()).split(" ")[0] in answers:
        process.stdin.write(answers[line.split(" ")[0]].pop(0) + "\n")
        process.stdin.flush()
    assert line.strip() == "DONE", line
    assert process.wait(30) == 0
    way_out.stdin.close()
    assert way_out.wait(10) == 0  # the room's end closes with ours
    way_out.stdout.close()
    return {**json.loads((Path(job["out"]) / "driver.json").read_text(encoding="utf-8")), **relay.counts()}


__all__ = ["ACCESS", "FAKE_ROOM", "PARALLEL", "SERIAL", "drive", "job_for", "model_server"]
