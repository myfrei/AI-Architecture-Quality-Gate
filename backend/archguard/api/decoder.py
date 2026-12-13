"""One bounded job at a time in a separate container with no network or credentials."""

import hashlib
import json
import socket
import struct
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from archguard.ingest.config import MAX_BYTES, SOURCES

SOCKET = Path("/ipc/decoder/extract.sock")
_HEADER = struct.Struct("!I")
_MAX_RESULT = 2 * MAX_BYTES
_slot = threading.BoundedSemaphore()


def _read_exact(conn: socket.socket, size: int) -> bytes:
    buf = bytearray()
    while len(buf) < size:
        part = conn.recv(min(size - len(buf), 65536))
        if not part:
            raise ValueError("Truncated frame")
        buf.extend(part)
    return bytes(buf)


def _receive(conn: socket.socket, limit: int) -> bytes:
    (size,) = _HEADER.unpack(_read_exact(conn, _HEADER.size))
    if size > limit:
        raise ValueError("Frame too large")
    return _read_exact(conn, size)


def _send(conn: socket.socket, blob: bytes) -> None:
    conn.sendall(_HEADER.pack(len(blob)))
    conn.sendall(blob)


def decode(key: str, raw: bytes) -> dict[str, Any]:
    from .access import Fault

    if not _slot.acquire(blocking=False):
        raise Fault(429, "CAPACITY")
    try:
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(105)
            conn.connect(str(SOCKET))
            _send(conn, key.encode("ascii"))
            _send(conn, raw)
            result = _receive(conn, _MAX_RESULT)
        if not result:
            raise Fault(422, "INVALID_INPUT")
        value = json.loads(result)
        if not isinstance(value, dict) or value.get("sha256") != hashlib.sha256(raw).hexdigest():
            raise Fault(503, "UNAVAILABLE")
        return value
    finally:
        _slot.release()


def _serve(conn: socket.socket) -> None:
    conn.settimeout(10)
    key = _receive(conn, 80).decode("ascii")
    raw = _receive(conn, MAX_BYTES)
    if key not in SOURCES or not raw:
        raise ValueError("Invalid document")
    job = subprocess.run(
        [sys.executable, "-m", "archguard.ingest", "extract", key],
        input=raw,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=95,
    )
    _send(conn, job.stdout if job.returncode == 0 and len(job.stdout) <= _MAX_RESULT else b"")


def main() -> None:
    if SOCKET.is_socket():
        SOCKET.unlink()
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(SOCKET))
        SOCKET.chmod(0o600)
        listener.listen(1)
        while True:
            conn, _ = listener.accept()
            with conn:
                try:
                    _serve(conn)
                except (ValueError, OSError, subprocess.SubprocessError):
                    continue


if __name__ == "__main__":
    main()
