"""Pinned ONNX artifacts used by the host preparer and the offline reviewer."""

RERANK_REVISION = "1427fd652930e4ba29e8149678df786c240d8825"
_BASE = (
    f"https://huggingface.co/cross-encoder/mmarco-mMiniLMv2-L12-H384-v1/resolve/{RERANK_REVISION}"
)
RERANK_URLS = {
    "model.onnx": f"{_BASE}/onnx/model_qint8_arm64.onnx",
    "tokenizer.json": f"{_BASE}/tokenizer.json",
}
RERANK_HASHES = {
    "model.onnx": "1825907d6c1a9001ff78124780bbde20a614a8c3df3b63409cf3c72c6fe5c8b4",
    "tokenizer.json": "62c24cdc13d4c9952d63718d6c9fa4c287974249e16b7ade6d5a85e7bbb75626",
}
