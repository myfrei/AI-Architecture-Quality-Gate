MODEL_REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"
MODEL_VERSION = "intfloat/multilingual-e5-small@" + MODEL_REVISION
MODEL_HASHES = {
    "model.onnx": "ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665",
    "tokenizer.json": "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
}
CORE_SOURCES = {
    "adr-cdc": ("TEAM", "APPLIES_TO"),
    "connector-table": ("FULL", "CONSUMED_BY"),
    "delivery-flow": ("FULL", "WRITES"),
}
SOURCES = {
    **CORE_SOURCES,
    "ownership": ("TEAM", "OWNS"),
    "sockets": ("FULL", "APPLIES_TO"),
}
ROUTE_SOURCES = {"connector-table", "delivery-flow"}
MAX_BYTES = 10 * 1024 * 1024
MAX_PAGES = 20
MAX_PIXELS = 20_000_000
MAX_FACTS = 128
MAX_BATCH = 64 * 1024 * 1024
