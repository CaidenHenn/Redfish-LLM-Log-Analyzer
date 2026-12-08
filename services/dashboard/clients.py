"""HTTP clients for dashboard calls to internal services."""

from __future__ import annotations

import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


LLM_MANAGER_URL = os.getenv("LLM_MANAGER_URL", "http://llm-manager:8090").rstrip("/")
ANALYZER_URL = os.getenv("ANALYZER_URL", "http://analyzer:8091").rstrip("/")
FORWARDER_URL = os.getenv("FORWARDER_URL", "http://log-forwarder:8092").rstrip("/")


class UpstreamError(RuntimeError):
    """An internal service returned an unsuccessful response."""


def request_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict | None = None,
    timeout: float = 10,
) -> dict:
    body = json.dumps(payload).encode() if payload is not None else None
    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = Request(url, data=body, method=method, headers=headers)
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except HTTPError as error:
        try:
            detail = json.loads(error.read().decode()).get("error")
        except (UnicodeDecodeError, json.JSONDecodeError, AttributeError):
            detail = None
        raise UpstreamError(
            detail or f"upstream returned HTTP {error.code}"
        ) from error
    except (URLError, TimeoutError, OSError, json.JSONDecodeError) as error:
        raise UpstreamError(f"{type(error).__name__}: {error}") from error


def load_llm_status() -> dict:
    request = Request(f"{LLM_MANAGER_URL}/v1/status", headers={"Accept": "application/json"})
    with urlopen(request, timeout=5) as response:
        return json.load(response)


def load_optimization() -> dict:
    request = Request(f"{LLM_MANAGER_URL}/v1/optimization", headers={"Accept": "application/json"})
    with urlopen(request, timeout=5) as response:
        return json.load(response)


def save_optimization(payload: dict) -> dict:
    request = Request(
        f"{LLM_MANAGER_URL}/v1/optimization",
        data=json.dumps(payload).encode(),
        method="PUT",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    with urlopen(request, timeout=10) as response:
        return json.load(response)


def load_analyzer_status() -> dict:
    request = Request(f"{ANALYZER_URL}/status", headers={"Accept": "application/json"})
    with urlopen(request, timeout=15) as response:
        return json.load(response)


def load_routing_rules() -> dict:
    request = Request(f"{ANALYZER_URL}/routing-rules", headers={"Accept": "application/json"})
    with urlopen(request, timeout=5) as response:
        return json.load(response)


def save_routing_rules(payload: dict) -> dict:
    request = Request(
        f"{ANALYZER_URL}/routing-rules",
        data=json.dumps(payload).encode(),
        method="PUT",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urlopen(request, timeout=10) as response:
            return json.load(response)
    except HTTPError as error:
        try:
            detail = json.loads(error.read().decode()).get("error")
        except (UnicodeDecodeError, json.JSONDecodeError, AttributeError):
            detail = None
        raise RuntimeError(detail or f"upstream returned HTTP {error.code}") from error


def load_flow_events(after_id: int, limit: int) -> dict:
    request = Request(
        f"{ANALYZER_URL}/flow-events?after={after_id}&limit={limit}",
        headers={"Accept": "application/json"},
    )
    with urlopen(request, timeout=5) as response:
        return json.load(response)


def post_json(url: str) -> dict:
    request = Request(url, data=b"{}", method="POST", headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=10) as response:
        return json.load(response)


def post_json_payload(url: str, payload: dict) -> dict:
    request = Request(
        url,
        data=json.dumps(payload).encode(),
        method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urlopen(request, timeout=60) as response:
            return json.load(response)
    except HTTPError as error:
        try:
            detail = json.loads(error.read().decode()).get("error")
        except (UnicodeDecodeError, json.JSONDecodeError, AttributeError):
            detail = None
        raise RuntimeError(detail or f"upstream returned HTTP {error.code}") from error


def load_source_activity(source_id: str, limit: int = 100) -> dict:
    query = urlencode({"source_id": source_id, "limit": max(1, min(limit, 100))})
    request = Request(
        f"{FORWARDER_URL}/activity?{query}",
        headers={"Accept": "application/json"},
    )
    with urlopen(request, timeout=5) as response:
        return json.load(response)


def load_ingestion_state() -> dict:
    request = Request(f"{FORWARDER_URL}/ingestion-state", headers={"Accept": "application/json"})
    with urlopen(request, timeout=5) as response:
        return json.load(response)


def replay_test_data() -> dict:
    manager = post_json(f"{LLM_MANAGER_URL}/v1/test/reset")
    analyzer = post_json(f"{ANALYZER_URL}/test/replay")
    return {
        "reset": True,
        "jobs_removed": manager.get("jobs_removed", 0),
        "events_queued_for_replay": analyzer.get("events_forgotten", 0),
    }

def load_llm_status() -> dict:
    return request_json(f"{LLM_MANAGER_URL}/v1/status", timeout=5)


def load_optimization() -> dict:
    return request_json(f"{LLM_MANAGER_URL}/v1/optimization", timeout=5)


def save_optimization(payload: dict) -> dict:
    return request_json(
        f"{LLM_MANAGER_URL}/v1/optimization",
        method="PUT",
        payload=payload,
    )


def load_analyzer_status() -> dict:
    return request_json(f"{ANALYZER_URL}/status", timeout=15)


def load_routing_rules() -> dict:
    return request_json(f"{ANALYZER_URL}/routing-rules", timeout=5)


def save_routing_rules(payload: dict) -> dict:
    return request_json(
        f"{ANALYZER_URL}/routing-rules",
        method="PUT",
        payload=payload,
    )


def load_deterministic_policy() -> dict:
    return request_json(f"{ANALYZER_URL}/deterministic-policy", timeout=5)


def save_deterministic_policy(payload: dict) -> dict:
    return request_json(
        f"{ANALYZER_URL}/deterministic-policy",
        method="PUT",
        payload=payload,
    )


def load_flow_events(after_id: int, limit: int) -> dict:
    query = urlencode({"after": after_id, "limit": limit})
    return request_json(f"{ANALYZER_URL}/flow-events?{query}", timeout=5)


def post_json(url: str) -> dict:
    return request_json(url, method="POST", payload={})


def post_json_payload(url: str, payload: dict) -> dict:
    return request_json(url, method="POST", payload=payload, timeout=60)


def load_source_activity(source_id: str, limit: int = 100) -> dict:
    query = urlencode({"source_id": source_id, "limit": max(1, min(limit, 100))})
    return request_json(f"{FORWARDER_URL}/activity?{query}", timeout=5)


def load_ingestion_state() -> dict:
    return request_json(f"{FORWARDER_URL}/ingestion-state", timeout=5)


def replay_test_data() -> dict:
    manager = post_json(f"{LLM_MANAGER_URL}/v1/test/reset")
    analyzer = post_json(f"{ANALYZER_URL}/test/replay")
    return {
        "reset": True,
        "jobs_removed": manager.get("jobs_removed", 0),
        "events_queued_for_replay": analyzer.get("events_forgotten", 0),
    }
