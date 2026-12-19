"""Export the two verified Quiz routes to a local, self-contained operator view."""

from __future__ import annotations

import argparse
import inspect
import re
import subprocess
from pathlib import Path
from typing import Any

from examples.quiz.score import FACTS
from tests.quality.check_quality import probe

ROOT = Path(__file__).resolve().parents[2]
ROUTES = [["F02", "F04"], ["F03", "F05"]]


def read_routes(labels: dict[str, Any]) -> list[list[str]]:
    """Run inside the worker. Only fixture aliases may leave this process."""
    from archguard.ingest.database import connect
    from archguard.retrieval import graph, store

    expected = {tuple(fields): alias for alias, fields in labels.items()}
    with connect("agent") as db:
        active = store.load(db, "FULL", "quiz")
        view = graph.verified(active)
        if view.scope != "FULL" or view != active:
            raise ValueError("Incomplete graph")
        aliases = {
            f.id: expected[(f.document, f.page, f.subject, f.predicate, f.object, f.qualifier)]
            for f in view.facts
        }
        if len(aliases) != len(labels) or set(aliases.values()) != set(labels):
            raise ValueError("Unexpected Quiz registry")
        topics = sorted(f.subject for f in view.document("connector-table"))
        paths = graph.routes(view, topics)
        if not paths.complete or active != store.load(db, "FULL", "quiz"):
            raise ValueError("Incomplete or changed snapshot")
        return sorted([aliases[a], aliases[b]] for a, b in paths.paths)


def collect(project: str) -> object:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", project) or project == "archguard":
        raise ValueError("Choose a dedicated Quiz project")
    script = (
        "from __future__ import annotations\nimport json, sys\n"
        + inspect.getsource(read_routes)
        + "\nprint(json.dumps(read_routes(json.load(sys.stdin))))"
    )
    return probe(project, "review-worker", script, FACTS)


_STYLE = """
*{box-sizing:border-box}
body{margin:0;color:#132639;background:white;font:18px/1.45 system-ui,sans-serif}
header{background:#0e1e32;color:#fff}
.bar,main{width:min(92%,1360px);margin:auto}
.bar,footer,.facts{display:flex;align-items:center}
.bar{height:74px;gap:18px;font-size:19px;color:#c5d3e1}
strong{font-size:24px;color:#fff;letter-spacing:-.6px}
.bar span{margin-left:auto}
.bar i{height:24px;border-left:1px solid #536478}
main{padding-top:48px}
h1{font-size:42px;letter-spacing:-1.4px;margin:0 0 6px;line-height:1.2}
p{margin:0;color:#526579}
.facts{justify-content:space-between;gap:16px;margin-bottom:38px}
.facts b{font-size:18px;color:#006756;white-space:nowrap;display:flex;align-items:center;gap:10px}
.facts svg{width:26px;height:26px}
.graph{border:1px solid #cedae3;border-radius:16px;overflow:hidden}
section{display:grid;grid-template-columns:24fr 16fr 17fr 16fr 24fr;align-items:center;
gap:1.2%;padding:42px 2.4%;color:#526579;background:#f7f9fc;text-align:center}
section:first-child{color:#006e60;background:#ecf8f6;border-bottom:1px solid #cedae3}
.node{border:2px solid #afbfce;border-radius:12px;padding:20px 4px;background:white}
section:first-child .node{border-color:#008775}
code{display:block;color:#112a3c;font:bold clamp(14px,1.43vw,21px)/1.5 Menlo,monospace;
letter-spacing:-.5px}
small{display:block;font:600 16px/1.5 system-ui,sans-serif;margin-bottom:6px}
.edge{font:600 clamp(13px,1.16vw,17px)/1.25 Menlo,monospace}
.edge div{display:flex;align-items:center;height:25px}
.edge div:before,.edge div:after{content:""}
.edge div:before{flex:1;background:currentColor;height:3px}
.edge div:after{border:8px solid transparent;border-left:14px solid currentColor;border-right:0}
.edge span{font-size:16px;font-weight:500}
footer{justify-content:space-between;gap:18px;margin:26px 0;color:#435970}
footer b{margin-right:12px;color:#132639}
.note{border-top:1px solid #dde4eb;padding:22px 0;font-size:17px}
@media(max-width:1100px){
  section{grid-template-columns:1fr;padding:16px;gap:8px}
  .edge div{width:38px;transform:rotate(90deg);height:44px;margin:auto}
  .node{padding:10px}.bar,.facts,footer{flex-wrap:wrap;height:auto;padding:15px 0}
  .bar span{margin:0}.bar i{display:none}main{padding-top:20px}
  h1{font-size:30px}.facts{margin-bottom:10px}
}
"""


def render(paths: object) -> str:
    if not isinstance(paths, list) or paths != ROUTES:
        raise ValueError("Unexpected Quiz routes")
    rows = []
    for left, right in paths:
        _, _, topic, consumes, service, _ = FACTS[left]
        _, _, _, writes, table, _ = FACTS[right]
        rows.append(f"""<section>
<div class="node"><small>Топик</small><code>{topic}</code></div>
<div class="edge">{consumes}<div></div><span>{left}</span></div>
<div class="node"><small>Обработчик</small><code>{service}</code></div>
<div class="edge">{writes}<div></div><span>{right}</span></div>
<div class="node"><small>Таблица</small><code>{table}</code></div>
</section>""")
    return f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ArchGuard · Маршруты доставки Quiz</title><style>{_STYLE}</style></head>
<body><header><div class="bar"><strong>ArchGuard</strong><i></i>Quiz
<span>Neo4j &nbsp; / &nbsp; Снимок FULL</span></div></header>
<main><div class="facts"><div><h1>Маршруты доставки</h1>
<p>Какая таблица изменится после обработки события?</p></div>
<b><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
<circle cx="12" cy="12" r="10"/><path d="M7 12l3 3 7-7"/></svg>
Проверено {len(FACTS)} из {len(FACTS)} фактов</b></div>
<div class="graph">{"".join(rows)}</div>
<footer><span><b>F02 · F03</b>connector-table.pdf · стр. 2</span>
<span><b>F04 · F05</b>delivery-flow.png · стр. 1</span></footer>
<p class="note">Здесь показаны только опубликованные связи. Изменения из патча
добавляются при проверке и остаются в отчёте.</p></main></body></html>
"""


def export(project: str, output: Path) -> None:
    if output.suffix != ".html" or output.resolve().is_relative_to(ROOT):
        raise ValueError("Choose a new HTML file outside the repository")
    html = render(collect(project))
    with output.open("x", encoding="utf-8") as file:
        file.write(html)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--project", required=True)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    try:
        export(args.project, args.output)
    except (ValueError, AssertionError, OSError, subprocess.SubprocessError):
        cli.exit(1, "Cannot export Quiz. Check the FULL snapshot, worker and output path.\n")
