"""Local model artifacts. Only explicit preparation may contact the registry."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from infra.ingest import checksum, ensure_artifacts

AWQ_KERNELS = ("awq", "awq_marlin")

_GGUF = {
    "qwen2.5-1.5b-instruct-q4_k_m.gguf": "6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e"
}
_AWQ = {
    "config.json": "ec0c1f5f875ad8bc1f78c5140c22dbdde1b55478442ad358e7a4d9ecf947a327",
    "generation_config.json": "9df8ac8558514924f3481a609f1e5590ab4416efc600b12ad805155d79581c59",
    "merges.txt": "599bab54075088774b1733fde865d5bd747cbcc7a547c5bc12610e874e26f5e3",
    "model-00001-of-00002.safetensors": "4ad6e70f93823a9228931615e04b5e9293854c236fb4bd5f85e27f3b600605ad",
    "model-00002-of-00002.safetensors": "920a8cc9d3c81668f18014a69bb041ab8bab22a31640a713f90f5e7580e2f126",
    "model.safetensors.index.json": "559b6859f37625080bf49eea80806ecc2f859a13b316b7fae2ff4432b6308e36",
    "tokenizer.json": "c0382117ea329cdf097041132f6d735924b697924d6f6fc3945713e96ce87539",
    "tokenizer_config.json": "5b5d4f65d0acd3b2d56a35b56d374a36cbc1c8fa5cf3b3febbbfabf22f359583",
    "vocab.json": "ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910",
}


@dataclass(frozen=True)
class Serving:
    model: str
    revision: str
    hashes: dict[str, str]
    image: str

    @property
    def directory(self) -> Path:
        return Path.home() / ".cache" / "archguard" / self.model / self.revision

    def prepare(self) -> None:
        base = f"https://huggingface.co/Qwen/{self.model}/resolve/{self.revision}"
        ensure_artifacts(self.directory, self.hashes, {f: f"{base}/{f}" for f in self.hashes})
        subprocess.run(["docker", "pull", self.image], check=True, timeout=3600)

    def verify(self) -> None:
        root = self.directory
        if (
            not root.is_dir()
            or root.is_symlink()
            or set(root.iterdir()) != {root / name for name in self.hashes}
        ):
            raise ValueError("Invalid local LLM directory. Run stack.py prepare --llm PROFILE.")
        for name, sha in self.hashes.items():
            path = root / name
            if path.is_symlink() or not path.is_file() or checksum(path) != sha:
                raise ValueError("Local LLM artifact verification failed")

    def environment(self) -> dict[str, str]:
        return {
            "ARCHGUARD_LLM_DIR": str(self.directory),
            "ARCHGUARD_LLM_IMAGE": self.image,
            "ARCHGUARD_LLM_USER": f"{os.getuid()}:{os.getgid()}",
        }


PROFILES = {
    "gguf": Serving(
        "Qwen2.5-1.5B-Instruct-GGUF",
        "91cad51170dc346986eccefdc2dd33a9da36ead9",
        _GGUF,
        "ghcr.io/ggml-org/llama.cpp:server@sha256:1eef6a3a759a0c400eb31cd67ce1a2b881be9fb5f0e1d35368909d2f14fd3316",
    ),
    "vllm": Serving(
        "Qwen2.5-7B-Instruct-AWQ",
        "b25037543e9394b818fdfca67ab2a00ecc7dd641",
        _AWQ,
        "vllm/vllm-openai:v0.14.1@sha256:6bf34e50e2387dc46dc87a9d6a945fdd616a022bccfddd949052f54063ebcb8c",
    ),
}
