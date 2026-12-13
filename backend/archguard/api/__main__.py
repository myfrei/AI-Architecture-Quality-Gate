"""Serve the proxy over a private Unix socket, never a published TCP port."""

import logging

import uvicorn

if __name__ == "__main__":
    logging.getLogger("python_multipart").setLevel(logging.CRITICAL)
    uvicorn.run(
        "archguard.api.http:app",
        uds="/http/api.sock",
        access_log=False,
        log_level="warning",
        proxy_headers=False,
        ws="none",
        timeout_keep_alive=5,
    )
