#!/usr/bin/env python3
"""Small read-only UI for Redfish analysis and Ollama activity."""

from __future__ import annotations

import json
import math
import os
from urllib.parse import urlparse

from shared.graylog_client import search_messages
from services.dashboard.clients import (
    ANALYZER_URL,
    FORWARDER_URL,
    LLM_MANAGER_URL,
    load_analyzer_status,
    load_flow_events,
    load_ingestion_state,
    load_llm_status,
    load_optimization,
    load_routing_rules,
    load_source_activity,
    post_json,
    post_json_payload,
    replay_test_data,
    save_optimization,
    save_routing_rules,
)
from services.dashboard.sources import (
    REDACTED,
    SOURCES_CONFIG_FILE,
    load_sources_config,
    redact_secrets as _redact_secrets,
    restore_secrets as _restore_secrets,
    save_sources_config,
    validate_sources_config,
)


SEARCH_TIMERANGE = os.getenv("DASHBOARD_SEARCH_TIMERANGE", "last 30 days")

ANALYSIS_FIELDS = [
    "timestamp", "analyzed_at", "source_event_id", "source_type", "device_id", "device_name",
    "manufacturer", "model", "redfish_id", "event_created", "severity",
    "pattern", "pattern_count", "group", "group_count", "context_count",
    "is_anomaly", "anomaly_score", "anomaly_reasons", "ollama_status",
    "routing_rule_name", "routing_rule_route",
    "ollama_model", "llm_tier", "system_one_score", "system_one_confidence",
    "system_one_reasons", "reasoning_used", "routing_reasons",
    "cause", "suggested_fixes", "confidence", "ollama_error", "actionable",
    "message", "short_message",
]
RAW_FIELDS = [
    "timestamp", "event_fingerprint", "source_type", "device_id", "device_name", "event_created",
    "severity", "sensor_type", "message", "message_id",
]
COVERAGE_FIELDS = [
    "timestamp", "source_type", "device_id", "device_name", "manufacturer", "model", "status",
    "log_source_count", "telemetry_source_count", "log_sources_json",
    "telemetry_sources_json", "error",
]


def _json_value(value, fallback):
    if isinstance(value, (list, dict)):
        return value
    if not value:
        return fallback
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return fallback


def _truthy(value) -> bool:
    return value is True or str(value).lower() in {"true", "1", "yes"}


def _clean(value, fallback=""):
    """Treat Graylog's dash placeholder the same as an absent value."""
    if value is None:
        return fallback
    cleaned = str(value).strip()
    return fallback if cleaned in {"", "-"} else cleaned


def _number(value, converter, fallback=0):
    try:
        return converter(value)
    except (TypeError, ValueError):
        return fallback


NON_ACTIONABLE_CONCLUSIONS = (
    "no evidence", "no indication", "no sign of", "does not suggest",
    "no malfunction", "no anomaly", "no failure", "normal initialization",
    "standard system initialization", "normal operation", "expected behavior",
)


def actionable_decision(explicit, cause: str, fixes: list[str]) -> bool:
    cleaned = _clean(explicit)
    if cleaned:
        return _truthy(cleaned)
    conclusion = cause.lower()
    return bool(fixes) and not any(marker in conclusion for marker in NON_ACTIONABLE_CONCLUSIONS)


def normalize_analysis(row: dict) -> dict:
    """Convert Graylog's string-heavy row into a stable browser payload."""
    status = _clean(row.get("ollama_status"), "not_needed")
    timestamp = (
        _clean(row.get("analyzed_at"))
        or _clean(row.get("timestamp"))
        or _clean(row.get("event_created"))
    )
    message = (
        _clean(row.get("message"))
        or _clean(row.get("short_message"))
        or _clean(row.get("pattern"))
        or "Redfish event"
    ).removeprefix("Analysis: ")
    manufacturer = _clean(row.get("manufacturer"))
    model = _clean(row.get("model"))
    cause = _clean(row.get("cause"))
    fixes = _json_value(row.get("suggested_fixes"), [])
    return {
        "timestamp": timestamp,
        "event_created": _clean(row.get("event_created")),
        "source_event_id": _clean(row.get("source_event_id")),
        "source_type": _clean(row.get("source_type"), "redfish"),
        "device_id": _clean(row.get("device_id")),
        "device_name": _clean(row.get("device_name")) or _clean(row.get("device_id")) or "Unknown device",
        "device_detail": " / ".join(filter(None, [manufacturer, model])),
        "redfish_id": _clean(row.get("redfish_id")),
        "severity": _clean(row.get("severity"), "Unknown"),
        "message": message,
        "pattern": _clean(row.get("pattern")),
        "pattern_count": _number(row.get("pattern_count"), int),
        "group": _clean(row.get("group"), "General"),
        "group_count": _number(row.get("group_count"), int),
        "context_count": _number(row.get("context_count"), int),
        "is_anomaly": _truthy(row.get("is_anomaly")),
        "score": _number(row.get("anomaly_score"), float),
        "reasons": _json_value(row.get("anomaly_reasons"), []),
        "llm_queried": status != "not_needed",
        "llm_status": status,
        "llm_model": _clean(row.get("ollama_model")),
        "llm_tier": _clean(row.get("llm_tier")),
        "system_one_score": _number(row.get("system_one_score"), float, None),
        "system_one_confidence": _number(
            row.get("system_one_confidence"), float, None
        ),
        "system_one_reasons": _json_value(row.get("system_one_reasons"), []),
        "reasoning_used": _truthy(row.get("reasoning_used")),
        "routing_reasons": _json_value(row.get("routing_reasons"), []),
        "routing_rule_name": _clean(row.get("routing_rule_name")),
        "routing_rule_route": _clean(row.get("routing_rule_route")),
        "cause": cause,
        "fixes": fixes,
        "actionable": actionable_decision(row.get("actionable"), cause, fixes),
        "confidence": _number(row.get("confidence"), float, None),
        "llm_error": _clean(row.get("ollama_error")),
    }


def load_analyses() -> list[dict]:
    rows = search_messages(
        "(pipeline:redfish_analysis OR pipeline:application_analysis)",
        ANALYSIS_FIELDS,
        timerange=SEARCH_TIMERANGE,
        sort_order="desc",
        max_results=5_000,
    )
    latest = {}
    without_event_id = []
    for row in rows:
        item = normalize_analysis(row)
        event_id = item.get("source_event_id")
        if event_id:
            latest.setdefault(event_id, item)
        else:
            without_event_id.append(item)
    return [*latest.values(), *without_event_id]


def load_raw_events() -> list[dict]:
    rows = search_messages(
        "(pipeline:redfish_raw OR pipeline:application_raw)",
        RAW_FIELDS,
        timerange=SEARCH_TIMERANGE,
        sort_order="desc",
        max_results=5_000,
    )
    return [
        {
            "event_id": _clean(row.get("event_fingerprint")),
            "timestamp": _clean(row.get("timestamp")) or _clean(row.get("event_created")),
            "device_id": _clean(row.get("device_id")),
            "device_name": _clean(row.get("device_name")) or _clean(row.get("device_id")) or "Unknown device",
            "source_type": _clean(row.get("source_type"), "redfish"),
            "severity": _clean(row.get("severity"), "Unknown"),
            "sensor_type": _clean(row.get("sensor_type"), "General"),
            "message": _clean(row.get("message")) or _clean(row.get("message_id")) or "Event",
        }
        for row in rows
    ]


def load_coverage() -> list[dict]:
    rows = search_messages(
        "pipeline:redfish_coverage",
        COVERAGE_FIELDS,
        timerange=SEARCH_TIMERANGE,
        sort_order="desc",
        max_results=5_000,
    )
    latest: dict[str, dict] = {}
    for row in rows:
        device_id = _clean(row.get("device_id"))
        if device_id and device_id not in latest:
            log_sources = _json_value(row.get("log_sources_json"), [])
            telemetry_sources = _json_value(row.get("telemetry_sources_json"), [])
            latest[device_id] = {
                "timestamp": _clean(row.get("timestamp")),
                "device_id": device_id,
                "device_name": _clean(row.get("device_name")) or device_id,
                "source_type": _clean(row.get("source_type"), "redfish"),
                "device_detail": " / ".join(filter(None, [_clean(row.get("manufacturer")), _clean(row.get("model"))])),
                "status": _clean(row.get("status"), "unknown"),
                "log_sources": _number(row.get("log_source_count"), int),
                "telemetry_sources": _number(row.get("telemetry_source_count"), int),
                "log_source_list": [urlparse(str(url)).path or str(url) for url in log_sources],
                "telemetry_source_list": [
                    {"path": urlparse(str(item[0])).path or str(item[0]), "type": str(item[1])}
                    for item in telemetry_sources if isinstance(item, list) and len(item) >= 2
                ],
                "error": _clean(row.get("error")),
            }
    return list(latest.values())


def summary(items: list[dict]) -> dict:
    calls = [item for item in items if item["llm_queried"]]
    return {
        "total": len(items),
        "anomalies": sum(item["is_anomaly"] for item in items),
        "llm_calls": len(calls),
        "llm_complete": sum(item["llm_status"] == "complete" for item in calls),
        "llm_unavailable": sum(item["llm_status"] == "unavailable" for item in calls),
    }


FILTER_FIELDS = ("source_type", "device_id", "severity", "llm_status", "llm_tier")


def filter_options(items: list[dict]) -> dict[str, list[str]]:
    """Return stable distinct values for each analysis column filter."""
    return {
        field: sorted(
            {str(item.get(field) or "") for item in items if item.get(field)},
            key=str.casefold,
        )
        for field in FILTER_FIELDS
    }


def filtered_analyses(items: list[dict], filters: dict[str, str]) -> list[dict]:
    """Apply the dashboard's analysis filters before pagination."""
    route = filters.get("route", "all")
    query = filters.get("q", "").strip().casefold()
    anomaly = filters.get("anomaly", "any")
    actionable = filters.get("actionable", "any")

    output = []
    for item in items:
        if route == "queried" and not item["llm_queried"]:
            continue
        if route == "skipped" and item["llm_queried"]:
            continue
        if any(
            filters.get(field) and str(item.get(field) or "") != filters[field]
            for field in FILTER_FIELDS
        ):
            continue
        if anomaly in {"true", "false"} and item["is_anomaly"] != (anomaly == "true"):
            continue
        if actionable in {"true", "false"} and item["actionable"] != (actionable == "true"):
            continue
        if query and query not in json.dumps(item, default=str).casefold():
            continue
        output.append(item)
    return output


def analysis_page(
    items: list[dict], filters: dict[str, str], page: int, page_size: int,
    sort: str = "newest", sort_direction: str = "desc",
) -> dict:
    """Filter the full result set, then return a bounded page and metadata."""
    matched = filtered_analyses(items, filters)
    source_filters = {**filters, "device_id": "", "q": ""}
    source_candidates = filtered_analyses(items, source_filters)
    source_by_id = {}
    for item in source_candidates:
        source_id = str(item.get("device_id") or "").strip()
        if source_id and source_id not in source_by_id:
            source_by_id[source_id] = {
                "id": source_id,
                "name": str(item.get("device_name") or source_id),
                "type": str(item.get("source_type") or ""),
            }
    source_options = sorted(
        source_by_id.values(), key=lambda option: (option["name"].casefold(), option["id"].casefold())
    )
    if sort == "source":
        matched.sort(
            key=lambda item: (
                str(item.get("device_name") or item.get("device_id") or "").casefold(),
                str(item.get("source_type") or "").casefold(),
                str(item.get("timestamp") or ""),
            ),
            reverse=sort_direction == "desc",
        )
    total = len(matched)
    pages = max(1, math.ceil(total / page_size))
    page = min(max(1, page), pages)
    start = (page - 1) * page_size
    actionables = [
        item for item in items
        if item["llm_status"] == "complete" and item["actionable"] and item["fixes"]
    ][:12]
    return {
        "summary": summary(items),
        "items": matched[start:start + page_size],
        "actionables": actionables,
        "filter_options": filter_options(items),
        "source_options": source_options,
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total": total,
            "pages": pages,
        },
    }


def load_live_events(limit: int = 30) -> list[dict]:
    analyses = {item["source_event_id"]: item for item in load_analyses()}
    manager = load_llm_status()
    current_id = (manager.get("current") or {}).get("job_id")
    queued_ids = {job.get("job_id") for job in manager.get("queued", [])}
    system_one_ids = {
        item.get("event_id")
        for item in (manager.get("system_one") or {}).get("active", [])
    }
    output = []
    for event in load_raw_events()[:limit]:
        event_id = event["event_id"]
        analysis = analyses.get(event_id)
        if event_id in system_one_ids:
            route, worthy = "system_one_active", True
        elif event_id == current_id:
            route, worthy = "llm_active", True
        elif event_id in queued_ids:
            route, worthy = "llm_queued", True
        elif analysis and analysis["is_anomaly"]:
            route, worthy = f"llm_{analysis['llm_status']}", True
        elif analysis:
            route, worthy = "rules_only", False
        else:
            route, worthy = "pending_scoring", None
        output.append({**event, "route": route, "analysis_worthy": worthy})
    return output


# HTTP routes and static-file serving live in services.dashboard.api.
