"""Local E5 passage encoder. Nothing here resolves models over the network."""

import hashlib
from pathlib import Path

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from .config import MODEL_HASHES


class Encoder:
    def __init__(self, path: Path = Path("/model")) -> None:
        for name, expected in MODEL_HASHES.items():
            file = path / name
            if file.is_symlink() or not file.is_file():
                raise ValueError("Invalid model file")
            with file.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                    raise ValueError("Model checksum mismatch")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        self.model = ort.InferenceSession(
            str(path / "model.onnx"), options, providers=["CPUExecutionProvider"]
        )
        self.names = {value.name for value in self.model.get_inputs()}
        self.tokenizer = Tokenizer.from_file(str(path / "tokenizer.json"))
        self.tokenizer.no_padding()
        self.tokenizer.no_truncation()

    def passage(self, text: str) -> list[float]:
        tokens = self.tokenizer.encode("passage: " + text)
        if not 1 <= len(tokens.ids) <= 320:
            raise ValueError("Invalid evidence length")
        values = {
            "input_ids": tokens.ids,
            "attention_mask": tokens.attention_mask,
            "token_type_ids": tokens.type_ids,
        }
        inputs = {name: np.asarray([values[name]], dtype=np.int64) for name in self.names}
        # One unpadded passage per call, so the mask covers the entire sequence.
        states = self.model.run(None, inputs)[0]
        if states.shape != (1, len(tokens.ids), 384):
            raise ValueError("Unexpected encoder output")
        vector = states[0].mean(axis=0)
        norm = np.linalg.norm(vector)
        if not np.isfinite(norm) or norm <= 0:
            raise ValueError("Invalid embedding")
        return [float(v) for v in vector / norm]
