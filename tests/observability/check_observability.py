"""Exercise an isolated Quiz deployment after check_api.py --publish-demo."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from http.client import HTTPConnection
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from examples.quiz.request import build  # noqa: E402
from infra.stack import operator_headers, probe_monitor  # noqa: E402
from tests.api.check_api import Demo, check  # noqa: E402

SEARCH = ["retrieve", "rerank", "plan", "graph", "verify"]


def attempt_timings(spans: list[dict[str, Any]]) -> list[dict[str, int]]:
    """Validate raw Jaeger spans before aggregation. Keep only relative times."""
    ids = {s["spanId"]: s for s in spans}
    check(len(ids) == len(spans), "Duplicate span")
    check(sum(s["name"] == "review" for s in spans) == 1, "Expected one review")
    queues: set[int] = set()
    attempts: dict[int, dict[str, int]] = {}

    def attempt(span: dict[str, Any]) -> int:
        values = [a["value"].get("intValue") for a in span["attributes"] if a["key"] == "attempt"]
        check(values in (["1"], ["2"]), "Missing or invalid attempt")
        return int(values[0])

    for span in spans:
        name = span["name"]
        start, end = int(span["startTimeUnixNano"]), int(span["endTimeUnixNano"])
        check(start <= end, "Negative span duration")
        if name == "review":
            continue
        parent = ids.get(span.get("parentSpanId"))
        if parent is None:
            raise AssertionError("Missing parent span")
        number = attempt(span)
        # HTTP admission and queue are asynchronous links, not enclosing intervals.
        if name == "queue":
            check(parent["name"] == "review" and number not in queues, "Invalid queue")
            queues.add(number)
            continue
        check(attempt(parent) == number, "Cross-attempt span")
        timing = attempts.setdefault(number, {"attempt": number})
        if name == "execute":
            check(parent["name"] == "queue" and "execute_ns" not in timing, "Invalid execution")
            timing["execute_ns"] = end - start
            continue
        origin = int(parent["startTimeUnixNano"])
        check(
            parent["name"] == "execute"
            and origin <= start <= end <= int(parent["endTimeUnixNano"]),
            "Step outside its execution",
        )
        if name == "generate":
            check("generate_start_ns" not in timing, "Duplicate generation")
            timing.update(generate_start_ns=start - origin, generate_end_ns=end - origin)
    check(queues in ({1}, {1, 2}) and queues == attempts.keys(), "Incomplete attempts")
    return [attempts[n] for n in sorted(attempts)]


def docker(*args: str) -> bytes:
    return subprocess.check_output(["docker", *args], timeout=30)


class Operator:
    def __init__(self, project: str, port: int, monitor: int) -> None:
        self.demo = Demo(project, port)
        self.monitor = monitor
        listing = docker(
            "ps",
            "--filter",
            f"label=com.docker.compose.project={project}",
            "--format",
            '{{.ID}} {{.Label "com.docker.compose.service"}}',
        )
        self.ids = {s: i for i, s in (line.split() for line in listing.decode().splitlines())}
        for name, internal, expected in (("gateway", 8088, port), ("monitor", 8089, monitor)):
            binding = docker("port", self.ids[name], f"{internal}/tcp").decode().strip()
            check(binding == f"127.0.0.1:{expected}", "Unexpected local port")
        probe_monitor(monitor, self.demo.root)
        self.headers = operator_headers(self.demo.root)
        self.marker = "ArchGuardTest" + uuid4().hex
        self.request = build("P01")
        self.request["task"] += " " + self.marker
        self.forbidden = [
            self.marker,
            self.request["head_sha"],
            self.request["base_sha"],
            "connector-table",
            "delivery-flow",
            "CAPTURE_OUTSIDE_ALLOWLIST",
        ]

    def clean(self, raw: bytes) -> None:
        check(
            not any(item.encode() in raw for item in self.forbidden), "Business data in telemetry"
        )

    def get(self, path: str) -> dict[str, Any]:
        conn = HTTPConnection("127.0.0.1", self.monitor, timeout=5)
        try:
            conn.request("GET", path, headers=self.headers)
            response = conn.getresponse()
            raw = response.read()
            self.clean(raw)
            if response.status == 404 and path.startswith("/jaeger/"):
                return {}
            check(response.status == 200, f"Monitoring HTTP {response.status}")
            return dict(json.loads(raw))
        finally:
            conn.close()

    def query(self, expression: str) -> list[dict[str, Any]]:
        data = self.get("/prometheus/api/v1/query?" + urlencode({"query": expression}))
        check(data["status"] == "success", "PromQL failed")
        return list(data["data"]["result"])

    def value(self, expression: str) -> float:
        results = self.query(f"sum({expression})")
        check(len(results) == 1, "Missing aggregate")
        return float(results[0]["value"][1])

    def trace(self, trace_id: str, expected: str, *, rounds: int = 1) -> None:
        for _ in range(40):
            spans: list[dict[str, Any]] = []
            # Query stored attributes before Jaeger annotates async spans for clock skew.
            result = self.get(f"/jaeger/api/v3/traces/{trace_id}?raw_traces=true").get("result", {})
            for batch in result.get("resourceSpans", []):
                attrs = batch["resource"]["attributes"]
                check(len(attrs) == 1 and attrs[0]["key"] == "service.name", "Resource fields")
                for group in batch["scopeSpans"]:
                    check(group["scope"] == {"name": "archguard"}, "Scope fields")
                    for span in group["spans"]:
                        origin = "api" if span["name"] == "review" else "worker"
                        check(
                            attrs[0]["value"] == {"stringValue": "archguard-" + origin}, "Service"
                        )
                        check(span["traceId"] == trace_id, "Trace mismatch")
                        check(
                            not (
                                span.get("events")
                                or span.get("links")
                                or span.get("traceState")
                                or span.get("status", {}).get("message")
                            ),
                            "Unexpected content",
                        )
                        fields = {a["key"]: a["value"] for a in span["attributes"]}
                        attempt = fields.pop("attempt", None)
                        check(
                            attempt == (None if origin == "api" else {"intValue": "1"}), "Attempt"
                        )
                        check(set(fields) == {"outcome"}, "Unexpected span fields")
                        span["result"] = fields["outcome"]["stringValue"]
                        spans.append(span)
            if any(s["name"] == ("execute" if expected == "accepted" else "review") for s in spans):
                break
            time.sleep(0.5)
        roots = [s for s in spans if s["name"] == "review"]
        check(len(roots) == 1 and roots[0]["result"] == expected, "Missing root or wrong outcome")
        parent = roots[0]
        if expected != "accepted":
            check(len(spans) == 1, "Rejected or replayed request reached worker")
            return
        for name, result in (("queue", "ok"), ("execute", "done")):
            (child,) = [s for s in spans if s["name"] == name]
            check(child["parentSpanId"] == parent["spanId"] and child["result"] == result, name)
            parent = child
        steps = sorted(
            (s for s in spans if s.get("parentSpanId") == parent["spanId"]),
            key=lambda s: int(s["startTimeUnixNano"]),
        )
        check(len(steps) + 3 == len(spans), "Disconnected steps")
        attempt_timings(spans)
        path = ["authorize", "parse"] + SEARCH * rounds + ["decide"]
        if "llm" in self.ids:
            path.append("generate")
        check([s["name"] for s in steps] == [*path, "guard"], "Unexpected P01 path")
        check(sum(s["result"] == "retry" for s in steps) == rounds - 1, "Retry spans")

    def wait_for_scrape(self) -> None:
        # A previous suite may have finished between scrapes. Use the Prometheus clock
        # on both sides so this also works when Docker runs in a VM.
        started = self.value("vector(time())")
        targets = 3 if "gpu" in self.ids else 2
        for _ in range(15):
            # timestamp() must see the raw selector, not a comparison evaluated at query time.
            samples = self.query('timestamp(up{job="archguard"}) and (up{job="archguard"} == 1)')
            if len(samples) == targets and all(float(s["value"][1]) > started for s in samples):
                return
            time.sleep(1)
        raise AssertionError("Missing fresh Prometheus samples")

    def run(self) -> None:
        self.wait_for_scrape()
        baseline = self.value('archguard_reviews_total{outcome="done"}')
        tokens = self.value("archguard_generation_tokens_total")
        ids: list[str] = []
        invalid = dict(self.request, head_sha="invalid")
        self.demo.call("A", "reviews", 422, body=invalid, key=uuid4().hex, trace_ids=ids)
        self.trace(ids[-1], "rejected")
        for alias in ("A", "B"):
            key = uuid4().hex
            ticket = self.demo.call(
                alias, "reviews", 202, body=self.request, key=key, trace_ids=ids
            )
            report = self.demo.poll(alias, "reviews/" + ticket["review_id"], "DONE")
            check(report["verdict"] == "BLOCK", "Unexpected P01 verdict")
            self.trace(ids[-1], "accepted", rounds=2 if alias == "A" else 1)
            self.demo.call(alias, "reviews", 200, body=self.request, key=key, trace_ids=ids)
            self.trace(ids[-1], "replayed")
        check(len(set(ids)) == 5, "Request identifiers reused")
        self.wait_for_scrape()
        check(
            self.value('archguard_reviews_total{outcome="done"}') == baseline + 2,
            "Expected exactly two new reviews on the dedicated deployment",
        )
        if "llm" in self.ids:
            check(self.value("archguard_generation_tokens_total") > tokens, "No generated tokens")
        if "gpu" in self.ids:
            check(0 <= self.value("archguard_gpu_utilization_ratio") <= 1, "Missing GPU sample")
            total = self.value("archguard_gpu_memory_total_bytes")
            check(0 < self.value("archguard_gpu_memory_used_bytes") <= total, "Missing VRAM sample")
        check(self.value("archguard_export_failures_total") == 0, "Failed OTLP batches")
        check(self.value('archguard_retries_total{kind="retrieval"}') >= 1, "Missing retry")
        for name in ("queue", "execution"):
            check(self.value(f"archguard_{name}_seconds_count") >= 2, "Missing duration")
        dashboard = self.get("/grafana/api/dashboards/uid/archguard")["dashboard"]
        expressions = [target["expr"] for p in dashboard["panels"] for target in p["targets"]]
        check(len(expressions) >= 17, "Dashboard incomplete")
        for expr in expressions:
            self.query(expr.replace("$__range", "15m").replace("$__rate_interval", "20s"))
        for row in self.query('{job="archguard",__name__=~"archguard_.*"}'):
            check(
                set(row["metric"])
                <= {"__name__", "instance", "job", "step", "outcome", "le", "kind", "timing"},
                "Unexpected metric labels",
            )
        for container in self.ids.values():
            self.clean(
                subprocess.check_output(
                    ["docker", "logs", container], stderr=subprocess.STDOUT, timeout=30
                )
            )
        print(f"Trace A: /jaeger/trace/{ids[1]}")
        print(f"Trace B: /jaeger/trace/{ids[3]}")
        print(f"Queue, retries, access, {len(expressions)} queries and log checks: OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--monitor-port", type=int, default=16686)
    args = parser.parse_args()
    Operator(args.project, args.port, args.monitor_port).run()
