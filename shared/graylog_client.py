#!/usr/bin/env python3
"""Small standard-library client for Graylog GELF ingestion and search."""

from __future__ import annotations

import base64
import json
import os
from urllib.parse import urljoin
from urllib.request import Request, urlopen


GELF_URL = os.getenv("GRAYLOG_GELF_URL", "http://graylog:12201/gelf")
API_URL = os.getenv("GRAYLOG_API_URL", "http://graylog:9000/api/").rstrip("/") + "/"
USERNAME = os.getenv("GRAYLOG_USERNAME", "admin")
PASSWORD = os.getenv("GRAYLOG_PASSWORD", "")
TIMEOUT = max(1.0, float(os.getenv("GRAYLOG_TIMEOUT_SECONDS", "30")))


def _basic_auth() -> str:
    token = base64.b64encode(f"{USERNAME}:{PASSWORD}".encode()).decode()
    return f"Basic {token}"


def request_json(path: str, method: str = "GET", body: dict | None = None):
    payload = json.dumps(body).encode() if body is not None else None
    request = Request(
        urljoin(API_URL, path.lstrip("/")),
        data=payload,
        method=method,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": _basic_auth(),
            "X-Requested-By": "redfish-simulator",
        },
    )
    with urlopen(request, timeout=TIMEOUT) as response:
        data = response.read()
        return json.loads(data) if data else None


def post_gelf(message: dict) -> None:
    """Send one uncompressed GELF message; Graylog returns HTTP 202."""
    payload = {"version": "1.1", **message}
    request = Request(
        GELF_URL,
        data=json.dumps(payload, separators=(",", ":")).encode(),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=TIMEOUT) as response:
        if response.status != 202:
            raise RuntimeError(f"Graylog GELF input returned HTTP {response.status}")


def search_messages(
    query: str,
    fields: list[str],
    *,
    timerange: str = "last 30 days",
    page_size: int = 200,
    sort_order: str = "asc",
    max_results: int = 10_000,
) -> list[dict]:
    """Read all matching rows through Graylog's Search Scripting API."""
    found: list[dict] = []
    offset = 0
    while offset < max_results:
        requested_size = min(page_size, max_results - offset)
        result = request_json(
            "search/messages",
            "POST",
            {
                "query": query,
                "fields": fields,
                "from": offset,
                "size": requested_size,
                "timerange": {"type": "keyword", "keyword": timerange},
                "sort": "timestamp",
                "sort_order": sort_order,
            },
        ) or {"schema": [], "datarows": []}
        schema = [column.get("field", "") for column in result.get("schema", [])]
        rows = [dict(zip(schema, row)) for row in result.get("datarows", [])]
        found.extend(rows)
        if len(rows) < requested_size:
            return found
        offset += len(rows)
    return found
