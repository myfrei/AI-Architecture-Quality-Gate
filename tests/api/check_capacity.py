"""Send simultaneous fixture imports to an isolated Quiz stack before publication."""

import argparse
import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from tests.api.check_api import FILES, ROOT, Demo, check


def burst(api: Demo, slots: int) -> dict[str, int]:
    files = ("delivery-flow.png", "adr-cdc.png", "sockets.png")[: slots + 1]
    start = Barrier(len(files), timeout=10)

    def send(name: str) -> str:
        data = (ROOT / "examples/quiz/sources" / name).read_bytes()
        check(hashlib.sha256(data).hexdigest() == FILES[name][1], "Fixture changed")
        start.wait()
        result = api.submit_file(name, data, 1, (202, 429))
        if result.get("code") == "CAPACITY":
            return name
        check(result.get("status") == "PENDING", "Unexpected import result")
        return ""

    begin = time.monotonic()
    with ThreadPoolExecutor(len(files)) as pool:
        retry = list(filter(None, pool.map(send, files)))
    duration = round((time.monotonic() - begin) * 1000)
    check(len(files) - len(retry) == slots, "Burst did not fill the expected decoder slots")
    for name in retry:
        api.upload(name)
    return {
        "slots": slots,
        "accepted": slots,
        "capacity": len(retry),
        "retry_ok": len(retry),
        "burst_ms": duration,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--project", required=True)
    cli.add_argument("--port", required=True, type=int)
    cli.add_argument("--slots", choices=(1, 2), type=int, required=True)
    args = cli.parse_args()
    print(json.dumps(burst(Demo(args.project, args.port), args.slots)))
