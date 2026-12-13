"""Score only the caller's scoped candidates with a local mMARCO cross-encoder."""

import hashlib
import math
from pathlib import Path

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from .config import RERANK_HASHES

_MAX_TOKENS = 512
_MAX_ARTIFACT_BYTES = 128 * 1024 * 1024


def _verified(path: Path, name: str) -> bytes:
    file = path / name
    if path.is_symlink() or file.is_symlink() or not file.is_file():
        raise ValueError("Invalid reranker artifact")
    with file.open("rb") as stream:
        data = stream.read(_MAX_ARTIFACT_BYTES + 1)
    if len(data) > _MAX_ARTIFACT_BYTES or hashlib.sha256(data).hexdigest() != RERANK_HASHES[name]:
        raise ValueError("Reranker checksum mismatch")
    return data


def _valid(text: str, limit: int) -> bool:
    return (
        isinstance(text, str)
        and 0 < len(text) <= limit
        and bool(text.strip())
        and "\x00" not in text
    )


class Reranker:
    def __init__(self, path: Path = Path("/reranker")) -> None:
        # Deserialise exactly the bytes whose hashes were checked, without reopening paths.
        self._tokenizer = Tokenizer.from_buffer(_verified(path, "tokenizer.json"))
        self._tokenizer.no_padding()
        self._tokenizer.enable_truncation(max_length=_MAX_TOKENS, strategy="only_first")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        self._model = ort.InferenceSession(
            _verified(path, "model.onnx"), options, providers=["CPUExecutionProvider"]
        )

    def _score(self, query: str, passage: str) -> float:
        try:
            tokens = self._tokenizer.encode(query, passage)
        except Exception as exc:
            # tokenizers raises a plain Exception when the second sequence alone is too long.
            raise ValueError("Invalid reranker text pair") from exc
        if not 1 <= len(tokens.ids) <= _MAX_TOKENS:
            raise ValueError("Invalid reranker input length")
        inputs = {
            "input_ids": np.asarray([tokens.ids], dtype=np.int64),
            "attention_mask": np.asarray([tokens.attention_mask], dtype=np.int64),
        }
        logits = self._model.run(["logits"], inputs)[0]
        if logits.shape != (1, 1) or not math.isfinite(logits.item()):
            raise ValueError("Invalid reranker output")
        return float(logits.item())

    def rank(self, query: str, passages: dict[str, str]) -> list[str]:
        """Return at most four IDs, breaking logit ties by ID independently of input order."""
        if not _valid(query, 8192) or not isinstance(passages, dict) or len(passages) > 12:
            raise ValueError("Invalid reranker request")
        if any(not _valid(key, 128) or not _valid(text, 1024) for key, text in passages.items()):
            raise ValueError("Invalid reranker passage")
        # Score one pair per call so dynamic quantization never mixes different candidates.
        scores = {key: self._score(query, text) for key, text in passages.items()}
        return sorted(scores, key=lambda key: (-scores[key], key))[:4]
