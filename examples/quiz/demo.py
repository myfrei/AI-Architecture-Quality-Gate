"""Register the optional teaching package. Use only in a dedicated demo deployment."""

import argparse
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]
from examples.quiz.export import export  # noqa: E402
from infra import access, projects  # noqa: E402

from archguard.projects.package import load  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--stack", required=True)
    parser.add_argument(
        "--issue", action="store_true", help="Replace local access files for A and B"
    )
    args = parser.parse_args()
    with TemporaryDirectory() as folder:
        package = Path(folder) / "quiz"
        export(package)
        project, documents = load(package)
        projects.register(args.stack, project, documents, adopt=False)
    for alias, role in (("A", "curator"), ("B", "developer")):
        projects.grant(args.stack, project.project_id, alias, role)
        if args.issue:
            access.execute(args.stack, "issue", alias)
    print("Quiz registered. A is curator, B is developer. Review and publish the five sources.")


if __name__ == "__main__":
    main()
