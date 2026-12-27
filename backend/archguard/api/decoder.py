"""Bounded decoder subprocesses in a container without network or credentials."""

import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from archguard import ipc
from archguard.ingest.config import MAX_BYTES, SOURCES

SOCKET = Path("/ipc/decoder/extract.sock")
_MAX_RESULT = 2 * MAX_BYTES


def slots() -> int:
    raw = os.getenv("ARCHGUARD_DECODER_SLOTS", "1")
    if raw not in {"1", "2"}:
        raise ValueError("ARCHGUARD_DECODER_SLOTS must be 1 or 2")
    return int(raw)


_slot = threading.BoundedSemaphore(slots())


def decode(key: str, raw: bytes) -> dict[str, Any]:
    from .access import Fault

    if not _slot.acquire(blocking=False):
        raise Fault(429, "CAPACITY")
    try:
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(105)
            conn.connect(str(SOCKET))
            ipc.send(conn, key.encode("ascii"))
            ipc.send(conn, raw)
            result = ipc.receive(conn, _MAX_RESULT)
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
    key = ipc.receive(conn, 80).decode("ascii")
    raw = ipc.receive(conn, MAX_BYTES)
    if key not in SOURCES or not raw:
        raise ValueError("Invalid document")
    try:
        job = subprocess.run(
            [sys.executable, "-m", "archguard.ingest", "extract", key],
            input=raw,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=95,
        )
    except subprocess.SubprocessError:
        return
    ipc.send(conn, job.stdout if job.returncode == 0 and len(job.stdout) <= _MAX_RESULT else b"")


def main() -> None:
    ipc.serve(SOCKET, _serve, slots())


if __name__ == "__main__":
    main()
