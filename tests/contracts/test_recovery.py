"""Only stop the intended dependency, and always restore it on a failed assertion."""

import unittest
from unittest.mock import patch

from tests.contracts import check_resilience


class RecoveryTests(unittest.TestCase):
    def test_failed_check_still_restores_dependency(self) -> None:
        with (
            patch.object(check_resilience, "healthy", side_effect=[True, False, True]),
            patch("tests.contracts.check_resilience.subprocess.run") as docker,
            patch("tests.contracts.check_resilience.time.sleep") as pause,
            self.assertRaisesRegex(AssertionError, "test failed"),
            check_resilience.outage("fixture"),
        ):
            raise AssertionError("test failed")
        self.assertEqual(
            [c.args[0] for c in docker.call_args_list],
            [["docker", "stop", "--time", "30", "fixture"], ["docker", "start", "fixture"]],
        )
        pause.assert_called_once()

    def test_never_changes_an_unhealthy_service(self) -> None:
        with (
            patch.object(check_resilience, "healthy", return_value=False),
            patch("tests.contracts.check_resilience.subprocess.run") as docker,
            self.assertRaisesRegex(AssertionError, "healthy"),
            check_resilience.outage("fixture"),
        ):
            self.fail("Unexpected outage")
        docker.assert_not_called()
