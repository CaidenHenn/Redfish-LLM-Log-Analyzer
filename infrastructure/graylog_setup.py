#!/usr/bin/env python3
"""Idempotently create the GELF HTTP input used by both Python services."""

from __future__ import annotations

import time
from urllib.error import HTTPError, URLError

from shared.graylog_client import request_json


INPUT_TITLE = "Redfish GELF HTTP"
INPUT_TYPE = "org.graylog2.inputs.gelf.http.GELFHttpInput"


def input_configuration() -> dict:
    return {
        "title": INPUT_TITLE,
        "type": INPUT_TYPE,
        "global": True,
        "configuration": {
            "bind_address": "0.0.0.0",
            "port": 12201,
            "recv_buffer_size": 1048576,
            "tcp_keepalive": False,
            "tls_enable": False,
            "tls_cert_file": "",
            "tls_key_file": "",
            "tls_key_password": "",
            "enable_cors": True,
            "idle_writer_timeout": 60,
            "max_chunk_size": 65536,
        },
    }


def run() -> None:
    while True:
        try:
            current = request_json("system/inputs") or {}
            inputs = current.get("inputs", current.get("global", []))
            if any(item.get("title") == INPUT_TITLE for item in inputs):
                print(f"Graylog input already exists: {INPUT_TITLE}", flush=True)
                return
            request_json("system/inputs", "POST", input_configuration())
            print(f"Created Graylog input: {INPUT_TITLE} on port 12201", flush=True)
            return
        except (HTTPError, URLError, TimeoutError) as error:
            print(f"Graylog setup waiting: {type(error).__name__}: {error}", flush=True)
            time.sleep(5)


if __name__ == "__main__":
    run()
