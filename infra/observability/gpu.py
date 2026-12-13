"""Report only the load of the single device assigned to this server."""

import subprocess
from collections.abc import Iterator
from threading import Event

from prometheus_client import CollectorRegistry, start_http_server
from prometheus_client.core import GaugeMetricFamily


class Utilization:
    def collect(self) -> Iterator[GaugeMetricFamily]:
        try:
            output = subprocess.run(
                ["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=2,
            ).stdout
            percent = int(output.strip())
        except (OSError, ValueError, subprocess.SubprocessError):
            return
        if 0 <= percent <= 100:
            yield GaugeMetricFamily(
                "archguard_gpu_utilization_ratio", "GPU utilization", value=percent / 100
            )


if __name__ == "__main__":
    registry = CollectorRegistry()
    registry.register(Utilization())
    start_http_server(9464, registry=registry)
    Event().wait()
