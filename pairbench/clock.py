"""Is this machine's clock right?

All times of a run come from ``CLOCK_MONOTONIC``, whose speed the system adjusts; ``CLOCK_MONOTONIC_RAW`` is
the hardware's and nobody adjusts it. The time of day can also be set, forwards or backwards. That changes no
time of a run, but a hidden test that waits for something to expire can fail because of it. Containers have
the clocks of the machine.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

#: So much may the speed differ from the hardware's, and so far may the time of day move in all.
SPEED_TOLERANCE, JUMP_TOLERANCE_S = 0.005, 0.1
#: So long is the look before the first run. In WSL the time of day was set back every 29 s.
CHECK_S, MOCK_CHECK_S = 35.0, 1.0
ADVICE = (
    "In WSL two services can fight over the clock. Run 'sudo systemctl disable --now systemd-timesyncd', "
    "then 'wsl --shutdown' in Windows, and start the command again."
)


def read() -> tuple[float, float, float]:
    """The clock of all times, the hardware's, and how far the time of day is ahead of the first."""
    while True:
        first, raw, day = time.monotonic(), time.clock_gettime(time.CLOCK_MONOTONIC_RAW), time.time()
        if time.monotonic() - first < 0.01:  # else something came in between, and they do not belong together
            return first, raw, day - first


class Watch:
    """Looks at the clocks while something runs: ``with Watch() as watch``."""

    def __enter__(self) -> Watch:
        self._lock, self._ended = threading.Lock(), threading.Event()
        self._begin = read()
        self._least = self._most = self._begin[2]
        self._thread = threading.Thread(target=self._look_often, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_) -> None:
        self._ended.set()
        self._thread.join()

    def _look_often(self) -> None:
        while not self._ended.wait(0.2):
            self.seen()

    def seen(self) -> dict:
        """Since the beginning: how fast the clock ran (1 is right), and how far the time of day moved in
        all; several jumps in one direction add up."""
        with self._lock:
            now = read()
            self._least, self._most = min(self._least, now[2]), max(self._most, now[2])
            speed = (now[0] - self._begin[0]) / (now[1] - self._begin[1])
            return {"clock_ratio": round(speed, 5), "clock_jump_s": round(self._most - self._least, 3)}


def trouble(seen: dict) -> str:
    """What is wrong with the clock, in words, or nothing."""
    speed, jump = seen["clock_ratio"] - 1, seen["clock_jump_s"]
    found = []
    if abs(speed) > SPEED_TOLERANCE:
        found.append(f"ran {abs(speed):.1%} too {'fast' if speed > 0 else 'slow'}")
    if jump > JUMP_TOLERANCE_S:
        found.append(f"moved by {jump:.1f} s in all")
    return f"this machine's clock {' and '.join(found)}" if found else ""


def check(seconds: float, say: Callable[[str], None]) -> str:
    """Watch for so long, or until something is wrong; what is wrong, or nothing."""
    say(f"looking at this machine's clock for up to {seconds:.0f} s")
    with Watch() as watch:
        for wait in [10.0] * int(seconds // 10) + [seconds % 10]:  # the speed needs some seconds to be judged
            time.sleep(wait)
            if wrong := trouble(watch.seen()):
                break
        return wrong
