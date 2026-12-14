"""Approved package data for legacy regression tests."""

import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any

from examples.quiz.export import export

from archguard.projects.package import Project, load


def demo() -> Project:
    with tempfile.TemporaryDirectory() as root:
        path = Path(root) / "demo"
        export(path)
        return load(path)[0]


def fixture(hashes: dict[str, Any]) -> Project:
    p = demo()
    sources = [s for s in p.sources.values() if s["key"] in hashes]
    rules = [r for r in p.config["rules"] if set(r["bindings"].values()) <= hashes.keys()]
    return replace(p, config={**p.config, "sources": sources, "rules": rules}, hashes=hashes)
