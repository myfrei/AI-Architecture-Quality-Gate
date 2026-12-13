import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

try:
    import numpy as np
    import onnxruntime as ort

    from archguard.retrieval import rerank
except ModuleNotFoundError as exc:
    if exc.name not in {"numpy", "onnxruntime", "tokenizers"}:
        raise
    raise unittest.SkipTest("Requires local cross-encoder dependencies") from exc


class RerankTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        tokenizer = self.enterContext(patch.object(rerank, "Tokenizer"))
        self.tokenizer = tokenizer.from_buffer.return_value
        self.tokenizer.encode.return_value = Mock(ids=[0, 3, 2], attention_mask=[1, 1, 1])
        self.session = self.enterContext(patch.object(ort, "InferenceSession"))
        self.model = self.session.return_value
        with patch.object(rerank, "_verified", side_effect=[b"tokenizer", b"weights"]):
            self.ranker = rerank.Reranker(self.folder)

    def test_artifacts_verified_before_inference(self) -> None:
        for name in ("model.onnx", "tokenizer.json"):
            file = self.folder / name
            file.write_bytes(b"modified")
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "checksum"):
                rerank._verified(self.folder, name)
        link = self.folder / "link"
        link.symlink_to(self.folder / "model.onnx")
        with self.assertRaisesRegex(ValueError, "artifact"):
            rerank._verified(self.folder, "link")

    def test_on_cpu_query_first_and_only_query_may_be_truncated(self) -> None:
        query = "Где хранится статус? " * 200
        self.model.run.return_value = [np.array([[-5.0]])]
        self.assertEqual(self.ranker.rank(query, {"a": "Выдержка"}), ["a"])
        self.assertEqual(self.session.call_args.args[0], b"weights")
        self.assertEqual(self.session.call_args.kwargs["providers"], ["CPUExecutionProvider"])
        self.tokenizer.enable_truncation.assert_called_once_with(
            max_length=512, strategy="only_first"
        )
        self.tokenizer.encode.assert_called_once_with(query, "Выдержка")
        outputs, tensors = self.model.run.call_args.args
        self.assertEqual(outputs, ["logits"])
        self.assertEqual(tensors["input_ids"].tolist(), [[0, 3, 2]])
        self.assertEqual(tensors["attention_mask"].tolist(), [[1, 1, 1]])
        self.assertEqual(tensors["input_ids"].dtype, np.int64)

    def test_descending_order_stable_ties_and_limit(self) -> None:
        passages = {key: key.upper() for key in "decab"}
        self.assertEqual(self.ranker.rank("query", {}), [])
        self.model.run.assert_not_called()
        for order, scores in (
            (passages, [-5, 1, 0, 1, 1]),
            (dict(reversed(passages.items())), [1, 1, 0, 1, -5]),
        ):
            self.model.run.side_effect = [[np.array([[v]])] for v in scores]
            self.assertEqual(self.ranker.rank("query", order), ["a", "b", "e", "c"])

    def test_invalid_input_rejected_before_encoding(self) -> None:
        for query, passages in (
            (" ", {}),
            ("q" * 8193, {}),
            ("q", {"key": " \n"}),
            ("q", {"valid": "text", "": "text"}),
            ("q", {"key": "\x00"}),
            ("q", {"key": "x" * 1025}),
            ("q", {str(i): "text" for i in range(13)}),
        ):
            with self.assertRaises(ValueError):
                self.ranker.rank(query, passages)
        self.tokenizer.encode.assert_not_called()
        self.model.run.assert_not_called()

    def test_invalid_output_does_not_invent_a_ranking(self) -> None:
        for value in (np.array([[np.inf]]), np.array([[np.nan]]), np.array([[1.0, 2.0]])):
            self.model.run.return_value = [value]
            with self.assertRaisesRegex(ValueError, "output"):
                self.ranker.rank("query", {"id": "text"})

    def test_failed_or_oversized_encoding_never_reaches_model(self) -> None:
        self.tokenizer.encode.side_effect = [Exception("truncation"), Mock(ids=[1] * 513)]
        for _ in range(2):
            with self.assertRaises(ValueError):
                self.ranker.rank("query", {"id": "text"})
        self.model.run.assert_not_called()
