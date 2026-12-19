"""Create deterministic source archives from committed Git objects. No local configs or keys."""

import argparse
import hashlib
import io
import subprocess
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args], cwd=ROOT, timeout=60)


def bundle(folder: Path) -> None:
    if folder.resolve().is_relative_to(ROOT) or git("status", "--porcelain"):
        raise ValueError("Use a new directory outside a clean checkout")
    revision = git("rev-parse", "HEAD").decode().strip()
    files = {}
    with tarfile.open(fileobj=io.BytesIO(git("archive", "--format=tar", revision))) as archive:
        for member in archive:
            if member.isdir():
                continue
            if not member.isfile() or Path(member.name).parts[0] not in {
                "backend",
                "frontend",
                "infra",
                "tests",
                "examples",
                "docs",
                "README.md",
                "pyproject.toml",
                ".gitignore",
            }:
                raise ValueError("Unexpected release entry")
            data = archive.extractfile(member)
            if data is None:
                raise ValueError(member.name)
            files[member.name] = data.read()
    folder.mkdir(parents=True, exist_ok=False)
    for name in ("ArchGuard-OTUS", "ArchGuard-Core"):
        source = (
            files
            if name.endswith("OTUS")
            else {
                k: v
                for k, v in files.items()
                if k.startswith(("backend/", "infra/", "frontend/"))
                and not k.endswith((".md", ".mjs"))
                and not k.startswith("infra/evaluation/")
            }
        )
        source["REVISION.txt"] = (revision + "\n").encode()
        with zipfile.ZipFile(folder / (name + ".zip"), "x") as output:
            for path, body in sorted(source.items()):
                entry = zipfile.ZipInfo("ArchGuard/" + path)
                entry.external_attr = 0o100644 << 16
                output.writestr(entry, body, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    with (folder / "SHA256SUMS").open("x", encoding="utf-8") as hashes:
        for p in sorted(folder.glob("*.zip")):
            hashes.write(hashlib.sha256(p.read_bytes()).hexdigest() + "  " + p.name + "\n")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    bundle(cli.parse_args().folder)
