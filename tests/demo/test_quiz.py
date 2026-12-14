"""Discover the optional demonstration suite when its package is installed."""

from importlib.util import find_spec
from unittest import TestLoader, TestSuite


def load_tests(loader: TestLoader, tests: TestSuite, pattern: str | None) -> TestSuite:
    if find_spec("examples.quiz"):
        for name in ("test_acceptance", "test_graph"):
            tests.addTests(loader.loadTestsFromName("examples.quiz." + name))
    return tests
