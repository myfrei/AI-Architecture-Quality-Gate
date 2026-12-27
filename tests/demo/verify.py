"""Verify the extracted ArchGuard project using only Python 3.11+ and its standard library."""

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

from examples.quiz.request import build
from tests.agent.compare import validate as validate_serving
from tests.api.check_api import FILES
from tests.demo import tco
from tests.explanations import score as explanations
from tests.judge import fields
from tests.judge import score as judge
from tests.load.projects import calculate
from tests.load.score import require
from tests.verify_results import verify

ROOT = Path(__file__).resolve().parents[2]
VIEWS = ("C1", "C2", "C3", "C4", "DataFlow", "Deployment", "ER", "MVP", "Sequence")
OTUS_GROUPS = {"G": 4, "K": 3, "A": 7, "S": 7, "M": 3, "D": 9, "O": 2}


def check_links(root: Path, page: Path) -> int:
    """Check relative paths and simple heading fragments in the bundled Markdown."""
    count = 0
    body = re.sub(r"^```.*?^```", "", page.read_text(encoding="utf-8"), flags=re.M | re.S)
    for link in re.findall(r"\]\(([^)]+)\)", body):
        url = urlsplit(link.strip("<>"))
        if url.scheme in ("https", "http"):
            continue
        target = (page.parent / unquote(url.path)).resolve() if url.path else page
        require(
            not url.scheme and not url.netloc and target.is_relative_to(root) and target.exists(),
            f"Missing or non-portable link in {page.name}: {link}",
        )
        if url.fragment:
            headings = re.findall(r"^#+ (.+)$", target.read_text(encoding="utf-8"), re.M)
            anchors = {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in headings}
            require(unquote(url.fragment) in anchors, f"Missing heading: {link}")
        count += 1
    return count


def check_matrix(page: Path) -> int:
    """Keep the OTUS row IDs stable. The submission receipt (D09) lives outside Git."""
    body = page.read_text(encoding="utf-8")
    seen: set[str] = set()
    for key, row in re.findall(r"^\|\s*([A-Z]\d{2})\s*\|(.+)$", body, re.M):
        require(key not in seen, f"Duplicate OTUS requirement: {key}")
        seen.add(key)
        if key != "D09":
            require(re.search(r"\]\([^)]+\)", row), f"No reference for OTUS requirement: {key}")
    expected = {
        f"{group}{index:02d}"
        for group, count in OTUS_GROUPS.items()
        for index in range(1, count + 1)
    }
    require(expected <= seen, f"Missing OTUS requirements: {sorted(expected - seen)}")
    return len(seen)


def documentation(root: Path) -> None:
    docs = root / "docs"
    arch = docs / "architecture"
    add = (arch / "ADD.md").read_text(encoding="utf-8")
    require((arch / "workspace.dsl").stat().st_size > 0, "Empty C4 workspace")
    for view in VIEWS:
        source = ".puml" if view in {"Sequence", "ER", "C4"} else ".dot"
        require((arch / "views" / (view + source)).stat().st_size > 0, f"Empty source: {view}")
        graphic = f"views/{view}.svg"
        svg = ElementTree.parse(arch / graphic).getroot()
        require(graphic in add and svg.tag == "{http://www.w3.org/2000/svg}svg", graphic)
    records = sorted((arch / "decisions").glob("adr-*.md"))
    require(len(records) >= 12, "Incomplete architecture decisions")
    for adr in records:
        require(adr.name in add, f"Unlisted decision: {adr.name}")
    matrix = docs / "otus.md"
    requirements = check_matrix(matrix)
    tco.verify(docs / "economics")
    explanations.verify(docs / "explanations")
    context = docs / "explanations" / "context"
    judge.verify(context)
    fields.verify(context)
    validate_serving(json.loads((docs / "results/serving/gguf.json").read_text()), "gguf")
    pages = [
        root / "README.md",
        matrix,
        docs / "economics/README.md",
        docs / "explanations/README.md",
        docs / "explanations/context/README.md",
        docs / "demo/README.md",
        docs / "results/README.md",
        docs / "results/serving/README.md",
        docs / "acceptance/README.md",
        docs / "acceptance/timing/README.md",
        docs / "acceptance/isolated/README.md",
        docs / "acceptance/owner.md",
        docs / "projects.md",
        root / "examples/quiz/README.md",
        arch / "ADD.md",
    ]
    pages.extend(records)
    for area in ("frontend", "tests", "infra"):
        folder = root / area
        pages.extend(folder.glob("*.md"))
        pages.extend(folder.glob("*/*.md"))
    links = sum(check_links(root, p) for p in pages)
    print(
        f"Documentation OK: both explanation runs, judge controls, TCO, {requirements} OTUS rows, {len(VIEWS)} views, "
        f"{len(records)} ADRs, {links} local links"
    )


def smoke(root: Path) -> None:
    for name, (_, digest) in FILES.items():
        doc = root / "examples/quiz/sources" / name
        require(hashlib.sha256(doc.read_bytes()).hexdigest() == digest, f"Changed source: {name}")
    for case, verdict, code in (("P03", "PASS", 0), ("P01", "BLOCK", 1), ("U01", "REVIEW", 2)):
        job = subprocess.run(
            [
                sys.executable,
                "-B",
                "-S",
                "-E",
                "-m",
                "archguard",
                "--manifest",
                "../examples/quiz/quiz.json",
            ],
            cwd=root / "backend",
            input=json.dumps(build(case)).encode(),
            capture_output=True,
            timeout=15,
        )
        require(
            job.returncode == code and json.loads(job.stdout)["verdict"] == verdict,
            f"Unexpected CLI result for {case}",
        )
    print("Quiz OK: five source files, P03 PASS, P01 BLOCK, U01 REVIEW")


if __name__ == "__main__":
    documentation(ROOT)
    smoke(ROOT)
    verify(ROOT / "docs/results")
    run = ROOT / "docs/acceptance"
    for folder in (run, run / "timing", run / "isolated"):
        measured = calculate(folder)
        require(
            measured == json.loads((folder / "summary.json").read_text()),
            "Changed project measurements",
        )
        anomalies = sum(
            item["span_anomalies"]
            for window in measured.values()
            for item in window["projects"].values()
        )
        require(anomalies == (7 if folder == run else 0), "Unexpected span anomaly count")
    require(
        (run / "gate.json").read_bytes() == (ROOT / "docs/results/gate.json").read_bytes(),
        "Changed Quiz case, path or citation",
    )
    original = json.loads((run / "outages.json").read_text())
    require(
        original
        == json.loads((ROOT / "docs/results/contracts.json").read_text())["recovery"][
            "observations"
        ],
        "Unexpected recovery result",
    )
    require(
        json.loads((run / "isolated/outages.json").read_text())
        == {
            **original,
            "without_reader": original["without_graph"],
            "reader_restored": original["baseline"],
        },
        "Graph reader recovery differs from expected graph behavior",
    )
    history = json.loads((run / "history.json").read_text())
    require(
        history["legacy"] == history["schema_008"] == history["adopted"]
        and history["legacy"]["review"]["count"] == 18,
        "Migration records changed",
    )
    for folder, checkpoints, count in (
        (run, {"empty", "orders", "quiz", "warehouse"}, 14),
        (run / "isolated", {"empty", "warehouse", "updated"}, 15),
    ):
        records = json.loads((folder / "inventory.json").read_text())
        baseline = records["empty"]
        images = baseline["images"]
        measured_images = json.loads((folder / "quiz/c1.json").read_text())["environment"]["images"]
        require(
            set(records) == checkpoints
            and all(record == baseline for record in records.values())
            and re.fullmatch(r"[a-f0-9]{64}", baseline["services_sha256"])
            and len(images) == count
            and ("graph-reader" in images) == (count == 15)
            and all(re.fullmatch(r"sha256:[a-f0-9]{64}", digest) for digest in images.values())
            and set(measured_images) == {"api", "review-worker", "llm"}
            and measured_images.items() <= images.items(),
            f"Deployment changed in {folder.name}",
        )
    print("All three load series and both deployment inventories agree.")
