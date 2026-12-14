"""Offline administration of ArchGuard project packages."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from archguard.projects.package import load  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("validate").add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        project, _ = load(args.directory)
        print(
            f"{project.project_id} version={project.version} base_sha={project.base_sha} rules_sha={project.rules_sha}"
        )
    except (OSError, ValueError, RecursionError) as error:
        parser.error(str(error) if type(error) is ValueError else "INVALID_PACKAGE")


if __name__ == "__main__":
    main()
