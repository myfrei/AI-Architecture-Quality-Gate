"""Length-prefixed messages over a private Unix socket, with bounded concurrency."""

import socket
import struct
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

_HEADER = struct.Struct("!I")


def _read_exact(conn: socket.socket, size: int) -> bytes:
    buf = bytearray()
    while len(buf) < size:
        part = conn.recv(min(size - len(buf), 65536))
        if not part:
            raise ValueError("Truncated frame")
        buf.extend(part)
    return bytes(buf)


def receive(conn: socket.socket, limit: int) -> bytes:
    (size,) = _HEADER.unpack(_read_exact(conn, _HEADER.size))
    if size > limit:
        raise ValueError("Frame too large")
    return _read_exact(conn, size)


def send(conn: socket.socket, blob: bytes) -> None:
    conn.sendall(_HEADER.pack(len(blob)))
    conn.sendall(blob)


def serve(path: Path, handle: Callable[[socket.socket], None], slots: int) -> None:
    capacity = threading.BoundedSemaphore(slots)

    def run(conn: socket.socket) -> None:
        try:
            with conn:
                conn.settimeout(10)
                handle(conn)
        except (OSError, ValueError):
            # No partial replies, input bytes or connection details in the log.
            pass
        finally:
            capacity.release()

    if path.is_socket():
        path.unlink()
    with socket.socket(socket.AF_UNIX) as listener, ThreadPoolExecutor(slots) as pool:
        listener.bind(str(path))
        path.chmod(0o600)
        listener.listen(slots)
        while True:
            # Do not enqueue file descriptors or documents in an unbounded task queue.
            capacity.acquire()
            conn, _ = listener.accept()
            pool.submit(run, conn)
