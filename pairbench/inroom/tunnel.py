"""Many connections over one pair of byte streams: the only way out of a room.

A room's container has no network. This file runs in it, listens on the loopback address and passes
each connection on over its own stdin and stdout. The harness holds the other end and gives each
connection to its relay (:mod:`pairbench.relay`), which alone knows the model server.

A frame is a connection's number and a length (32 bit each, big endian), then the content. A frame
without content closes the connection. Frame 0 comes first: the port on which the room's end listens.
Standard library only, because the tool's Python runs it.
"""

from __future__ import annotations

import queue
import socket
import struct
import sys
import threading
from collections.abc import Callable

HEAD = struct.Struct(">II")


class Tunnel:
    """One end. ``read(n)`` returns exactly n bytes, or fewer at the end of the stream."""

    def __init__(
        self,
        read: Callable[[int], bytes],
        write: Callable[[bytes], object],
        accept: Callable[[socket.socket], object] | None = None,
    ) -> None:
        self._read, self._write, self._accept = read, write, accept
        self._writing = threading.Lock()
        self._seen: set[int] = set()
        #: Content on its way to each connection. A queue, so that a connection whose reader is slow
        #: never holds up the others: they may belong to another person's turn.
        self._inward: dict[int, queue.SimpleQueue] = {}
        self.port = 0
        self.ready = threading.Event()

    def send(self, number: int, content: bytes = b"") -> None:
        with self._writing:
            self._write(HEAD.pack(number, len(content)) + content)

    def add(self, number: int, sock: socket.socket) -> None:
        self._seen.add(number)
        self._inward[number] = queue.SimpleQueue()
        for action in (self._outward, self._deliver):
            threading.Thread(target=action, args=(number, sock, self._inward[number]), daemon=True).start()

    def _outward(self, number: int, sock: socket.socket, inward: queue.SimpleQueue) -> None:
        try:
            while content := sock.recv(65536):
                self.send(number, content)
        except OSError:
            pass
        if self._inward.pop(number, None):  # closed on this side: tell the other one
            inward.put(b"")
            try:
                self.send(number)
            except (OSError, ValueError):
                pass  # the whole tunnel is gone

    def _deliver(self, number: int, sock: socket.socket, inward: queue.SimpleQueue) -> None:
        try:
            while content := inward.get():
                sock.sendall(content)
        except OSError:
            pass
        try:
            sock.shutdown(socket.SHUT_RDWR)  # ends _outward's recv
        except OSError:
            pass
        sock.close()

    def run(self) -> None:
        """Pass content on until the other end is gone; then close every connection."""
        try:
            while len(head := self._read(HEAD.size)) == HEAD.size:
                number, length = HEAD.unpack(head)
                content = self._read(length) if length else b""
                if number == 0:
                    self.port = int(content)
                    self.ready.set()
                    continue
                if content and self._accept and number not in self._seen:
                    ours, theirs = socket.socketpair()
                    self.add(number, ours)
                    self._accept(theirs)
                inward = self._inward.get(number) if content else self._inward.pop(number, None)
                if inward:
                    inward.put(content)
        except (OSError, ValueError):
            pass
        finally:
            for inward in list(self._inward.values()):
                inward.put(b"")
            self.ready.set()


def main() -> None:
    def write(data: bytes) -> None:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()

    tunnel = Tunnel(sys.stdin.buffer.read, write)
    listener = socket.create_server(("127.0.0.1", 0))

    def listen() -> None:
        number = 0
        while True:
            sock, _ = listener.accept()
            number += 1
            tunnel.add(number, sock)

    tunnel.send(0, str(listener.getsockname()[1]).encode())
    threading.Thread(target=listen, daemon=True).start()
    tunnel.run()


if __name__ == "__main__":
    main()
