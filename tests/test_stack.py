import hashlib
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from infra import stack
from infra.generation import PROFILES, Serving


class CredentialsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.keys = self.folder / "outside-repository"

    def test_init_does_not_replace_credentials(self) -> None:
        stack.initialize(self.keys)
        original = {f.name: f.read_bytes() for f in self.keys.iterdir()}
        self.assertEqual(set(original), set(stack.KEYS))
        self.assertEqual(len(set(original.values())), len(stack.KEYS))
        stack.initialize(self.keys)
        self.assertEqual(original, {f.name: f.read_bytes() for f in self.keys.iterdir()})

    def test_partial_install_is_never_regenerated(self) -> None:
        self.keys.mkdir(mode=0o700)
        with self.assertRaises(FileNotFoundError):
            stack.initialize(self.keys)
        self.assertFalse(any(self.keys.iterdir()))

    def test_operator_is_optional_and_not_rotated_by_init(self) -> None:
        stack.initialize(self.keys)
        first = stack.operator_headers(self.keys, initialize=True)
        self.assertEqual(stack.operator_headers(self.keys, initialize=True), first)
        self.assertTrue(first["Authorization"].startswith("Basic "))
        password = self.keys / "monitor.password"
        verifier = self.keys / "monitor.htpasswd"
        self.assertNotIn(password.read_bytes().strip(), verifier.read_bytes())
        verifier.write_bytes(b"operator:invalid\n")
        with self.assertRaises(stack.StackError):
            stack.operator_headers(self.keys, initialize=True)
        verifier.unlink()
        with self.assertRaises(FileNotFoundError):
            stack.operator_headers(self.keys, initialize=True)

    def test_operator_port_must_be_distinct(self) -> None:
        for port in (0, 8088, 65536):
            with self.assertRaises(stack.StackError):
                stack.execute("init", "test", self.keys, 8088, monitor_port=port)

    @patch("infra.stack.subprocess.run")
    def test_pull_does_not_fetch_local_builds(self, run: Any) -> None:
        stack.execute("pull", "test", self.keys, 8088, monitor_port=16686)
        args = run.call_args.args[0]
        self.assertTrue(set(stack.MONITORED) <= set(args))
        self.assertNotIn("api", args)
        self.assertNotIn("gateway", args)
        self.assertNotIn("observability/gpu.yaml", args)
        stack.execute("pull", "test", self.keys, 8088, llm="vllm", monitor_port=16686)
        self.assertIn("observability/gpu.yaml", run.call_args.args[0])

    def test_rejects_repeated_or_malformed_credentials(self) -> None:
        stack.initialize(self.keys)
        file = self.keys / "pg_api"
        for bad in (b"", b"bad", (self.keys / "pg_admin").read_bytes()):
            file.write_bytes(bad)
            with self.assertRaises(stack.StackError):
                stack.check_secrets(self.keys)

    def test_rejects_exposed_files_and_links(self) -> None:
        stack.initialize(self.keys)
        file = self.keys / "pg_ingest"
        file.chmod(0o644)
        with self.assertRaises(stack.StackError):
            stack.check_secrets(self.keys)
        file.chmod(0o600)
        os.link(file, self.folder / "second-link")
        with self.assertRaises(stack.StackError):
            stack.check_secrets(self.keys)

    def test_refuses_paths_in_repository_even_through_symlink(self) -> None:
        link = self.folder / "alias"
        link.symlink_to(stack.INFRA, target_is_directory=True)
        with self.assertRaises(stack.StackError):
            stack.initialize(link / "keys")

    @patch("infra.stack.subprocess.run")
    def test_refuses_to_make_new_passwords_for_existing_volumes(self, run: Any) -> None:
        run.return_value.stdout = "test_pg_data\n"
        with self.assertRaisesRegex(stack.StackError, "Existing volumes"):
            stack.execute("init", "test", self.keys, 8088)
        self.assertFalse(self.keys.exists())

    @patch("infra.stack.subprocess.run")
    def test_check_does_not_accept_stale_neo4j_credentials(self, run: Any) -> None:
        stack.initialize(self.keys)
        run.return_value.stdout = "0" * 64 + "  /run/auth/neo4j\n"
        with self.assertRaisesRegex(stack.StackError, "Neo4j credentials differ"):
            stack.execute("check", "test", self.keys, 8088)


class ServingTests(unittest.TestCase):
    @patch("infra.stack.subprocess.run")
    def test_vllm_limits_kernel_selection_to_the_pinned_awq_weights(self, run: Any) -> None:
        keys = Path(self.enterContext(TemporaryDirectory())) / "keys"
        with patch.dict(os.environ):
            os.environ.pop("ARCHGUARD_AWQ_KERNEL", None)
            stack.execute("pull", "test", keys, 8088, llm="vllm")
            self.assertEqual(run.call_args.kwargs["env"]["ARCHGUARD_AWQ_KERNEL"], "awq_marlin")
            os.environ["ARCHGUARD_AWQ_KERNEL"] = "awq"
            stack.execute("pull", "test", keys, 8088, llm="vllm")
            self.assertEqual(run.call_args.kwargs["env"]["ARCHGUARD_AWQ_KERNEL"], "awq")
            run.reset_mock()
            os.environ["ARCHGUARD_AWQ_KERNEL"] = "gptq"
            with self.assertRaisesRegex(stack.StackError, "ARCHGUARD_AWQ_KERNEL"):
                stack.execute("pull", "test", keys, 8088, llm="vllm")
            run.assert_not_called()

    def test_artifacts_are_pinned_to_a_revision_and_container_digest(self) -> None:
        for serving in PROFILES.values():
            self.assertRegex(serving.image, r"@sha256:[0-9a-f]{64}$")
            self.assertRegex(serving.revision, r"^[0-9a-f]{40}$")
            for name, digest in serving.hashes.items():
                self.assertEqual(name, Path(name).name)
                self.assertRegex(digest, r"^[0-9a-f]{64}$")

    def test_rejects_mutated_missing_linked_and_unexpected_files_offline(self) -> None:
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=root))
        serving = Serving("test", "rev", {"model": hashlib.sha256(b"valid").hexdigest()}, "image")
        artifact = serving.directory / "model"
        with self.assertRaises(ValueError):
            serving.verify()
        serving.directory.mkdir(parents=True)
        artifact.write_bytes(b"other")
        with self.assertRaises(ValueError):
            serving.verify()
        artifact.write_bytes(b"valid")
        serving.verify()
        artifact.rename(root / "outside")
        artifact.symlink_to(root / "outside")
        with self.assertRaises(ValueError):
            serving.verify()
        artifact.unlink()
        artifact.write_bytes(b"valid")
        (serving.directory / "other").write_bytes(b"extra")
        with self.assertRaises(ValueError):
            serving.verify()


class TopologyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rows: list[dict[str, Any]] = [
            {
                "Service": name,
                "State": "running",
                "Health": "healthy",
                "Networks": "test_graph" if name in {"neo4j", "graph-reader"} else "test_data",
                "Publishers": [{"PublishedPort": 0}],
            }
            for name in stack.DATA_SERVICES
        ]
        self.port = {
            "URL": "127.0.0.1",
            "PublishedPort": 8088,
            "TargetPort": 8088,
            "Protocol": "tcp",
        }
        self.rows.append(
            {
                "Service": "gateway",
                "State": "running",
                "Health": "healthy",
                "Networks": "test_control",
                "Publishers": [self.port],
            }
        )

    def test_graph_facade_separates_worker_and_database(self) -> None:
        for name in ("neo4j", "graph-reader"):
            row = next(r for r in self.rows if r["Service"] == name)
            with patch.dict(row, Networks="test_data"), self.assertRaises(stack.StackError):
                stack.verify_services(self.rows, "test", 8088)
        for name in stack.API_SERVICES:
            network = {"decoder": "none", "publication-worker": "test_data,test_graph"}.get(
                name, "test_data"
            )
            self.rows.append(self.rows[0] | {"Service": name, "Networks": network})
        row = next(r for r in self.rows if r["Service"] == "review-worker")
        with patch.dict(row, Networks="test_data,test_graph"), self.assertRaises(stack.StackError):
            stack.verify_services(self.rows, "test", 8088, api=True)

    def test_only_local_gateway_and_healthy_private_stores(self) -> None:
        stack.verify_services(self.rows, "test", 8088)
        for override in (
            {"Networks": "test_data,test_control"},
            {"Health": "unhealthy"},
            {"State": "restarting"},
            {"Publishers": [self.port]},
        ):
            with self.subTest(override=override), self.assertRaises(stack.StackError):
                stack.verify_services([self.rows[0] | override, *self.rows[1:]], "test", 8088)

    def test_missing_service_or_public_gateway_is_rejected(self) -> None:
        with self.assertRaises(stack.StackError):
            stack.verify_services(self.rows[1:], "test", 8088)
        self.port["URL"] = "0.0.0.0"
        with self.assertRaises(stack.StackError):
            stack.verify_services(self.rows, "test", 8088)

    def test_only_authenticated_proxy_is_published_for_operators(self) -> None:
        networks = {
            "api": "test_data,test_telemetry",
            "review-worker": "test_data,test_telemetry,test_inference",
            "publication-worker": "test_data,test_graph",
            "decoder": "none",
            "llm": "test_inference",
            "grafana": "test_monitoring",
            "jaeger": "test_monitoring",
            "collector": "test_telemetry,test_monitoring",
            "prometheus": "test_telemetry,test_monitoring",
            "gpu": "test_telemetry",
            "monitor": "test_control,test_monitoring",
        }
        for name, network in networks.items():
            row = self.rows[0] | {"Service": name, "Networks": network}
            if name in stack.MONITORED:
                row["Health"] = ""
            if name == "monitor":
                row["Publishers"] = [self.port | {"PublishedPort": 16686, "TargetPort": 8089}]
            self.rows.append(row)

        def verify() -> None:
            stack.verify_services(
                self.rows, "test", 8088, api=True, inference=True, monitor_port=16686, gpu=True
            )

        verify()
        for service, override in (
            ("monitor", {"Health": "unhealthy"}),
            ("prometheus", {"Publishers": [self.port]}),
            ("collector", {"Networks": "test_data,test_telemetry,test_monitoring"}),
            ("review-worker", {"Networks": "test_data,test_inference"}),
            ("gpu", {"Networks": "test_inference"}),
        ):
            row = next(r for r in self.rows if r["Service"] == service)
            with patch.dict(row, override), self.assertRaises(stack.StackError):
                verify()

    def test_api_only_allows_an_offline_decoder_and_private_workers(self) -> None:
        for service in stack.API_SERVICES:
            network = {"decoder": "none", "publication-worker": "test_data,test_graph"}.get(
                service, "test_data"
            )
            self.rows.append(self.rows[0] | {"Service": service, "Networks": network})
        stack.verify_services(self.rows, "test", 8088, api=True)
        next(r for r in self.rows if r["Service"] == "decoder")["Networks"] = "test_data"
        with self.assertRaises(stack.StackError):
            stack.verify_services(self.rows, "test", 8088, api=True)

    def test_inference_network_is_shared_only_with_review_worker(self) -> None:
        for service in stack.API_SERVICES:
            networks = {
                "decoder": "none",
                "review-worker": "test_inference,test_data",
                "publication-worker": "test_data,test_graph",
            }.get(service, "test_data")
            self.rows.append(self.rows[0] | {"Service": service, "Networks": networks})
        self.rows.append(self.rows[0] | {"Service": "llm", "Networks": "test_inference"})
        stack.verify_services(self.rows, "test", 8088, api=True, inference=True)
        for override in ({"Networks": "test_data"}, {"Publishers": [self.port]}):
            with self.assertRaises(stack.StackError):
                stack.verify_services(
                    [*self.rows[:-1], self.rows[-1] | override],
                    "test",
                    8088,
                    api=True,
                    inference=True,
                )
