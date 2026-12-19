"""Verify rejection of a synthetic contact field before publication on a local Quiz stack."""

import argparse
import json
import subprocess
from pathlib import Path
from uuid import uuid4

from examples.quiz.request import build
from tests.api.check_api import check
from tests.observability.check_observability import Operator, docker

ROOT = Path(__file__).resolve().parents[2]

# Build an in-memory copy of the bundled registry using the same fixture as the decoder tests.
_FIXTURE = """
import io, sys, pdfplumber
from tests.ingest.test_extract import ownership_pdf
from archguard.ingest.extract import extract
raw = ownership_pdf(sys.argv[1])
with pdfplumber.open(io.BytesIO(raw)) as pdf:
    if sys.argv[1] not in pdf.pages[0].extract_text():
        raise ValueError("Missing test field")
try:
    extract("ownership",raw)
except ValueError as exc:
    if str(exc) != "Unsafe document content":
        raise
else:
    raise ValueError("Expected the decoder to reject the test contact field")
sys.stdout.buffer.write(raw)
"""


def verify(project: str, port: int, monitor: int) -> None:
    check(project != "archguard", "Use a dedicated Quiz project")
    op = Operator(project, port, monitor)
    address = "quiz" + uuid4().hex[:8] + "@example.invalid"
    op.forbidden.append(address)
    raw = docker(
        "run",
        "--rm",
        "--network",
        "none",
        "--pull",
        "never",
        "--read-only",
        "--tmpfs",
        "/tmp",
        "-v",
        f"{ROOT}/backend:/app/backend:ro",
        "-v",
        f"{ROOT}/tests:/app/tests:ro",
        "-v",
        f"{ROOT}/examples:/app/examples:ro",
        "--entrypoint",
        "python",
        "archguard-agent:local",
        "-c",
        _FIXTURE,
        address,
    )
    check(raw.startswith(b"%PDF-"), "Missing test PDF")
    before = op.demo.workspaces()
    failure = op.demo.submit_file("ownership.pdf", raw, 2, 422)
    check(failure["code"] == "INVALID_INPUT", "Unexpected rejection")
    check(op.demo.workspaces() == before, "Rejected document changed a visible revision")
    traces: list[str] = []
    ticket = op.demo.call("B", "reviews", 202, body=build("P05"), key=uuid4().hex, trace_ids=traces)
    report = op.demo.poll("B", "reviews/" + ticket["review_id"], "DONE")
    check(
        report["verdict"] == "BLOCK" and report["revision"] == before[1]["revision"],
        "Unexpected TEAM result",
    )
    check(address not in json.dumps(report), "Rejected field in TEAM report")
    op.wait_for_scrape()
    trace = op.get(f"/jaeger/api/v3/traces/{traces[0]}?raw_traces=true")
    check(trace.get("result", {}).get("resourceSpans"), "Missing TEAM trace")
    check(op.query('{job="archguard",__name__=~"archguard_.*"}'), "Missing metrics")
    for uid in op.ids.values():
        op.clean(
            subprocess.check_output(["docker", "logs", uid], stderr=subprocess.STDOUT, timeout=30)
        )
    print("PDF rejected, TEAM revision stable, contact absent in report and telemetry: OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--monitor-port", type=int, default=16686)
    args = parser.parse_args()
    verify(args.project, args.port, args.monitor_port)
