#!/usr/bin/env python3
"""Analyze supported raw events in Graylog and write enriched GELF results back."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from shared.graylog_client import post_gelf, search_messages
from services.analyzer import scoring, state, system_one
from services.analyzer.state import (
    open_state,
    read_state,
    record_flow_transition,
)

POLL_SECONDS = max(1.0, float(os.getenv("ANALYSIS_POLL_INTERVAL_SECONDS", "5")))
SEARCH_TIMERANGE = os.getenv("GRAYLOG_SEARCH_TIMERANGE", "last 30 days")
LLM_MANAGER_URL = os.getenv("LLM_MANAGER_URL", "http://llm-manager:8090").rstrip("/")
LLM_MANAGER_TIMEOUT = max(1.0, float(os.getenv("LLM_MANAGER_TIMEOUT_SECONDS", "10")))
SYSTEM_ONE_TIMEOUT = max(1.0, float(os.getenv("SYSTEM_ONE_TIMEOUT_SECONDS", "180")))
ANALYSIS_BATCH_SIZE = max(1, int(os.getenv("ANALYSIS_BATCH_SIZE", "500")))
SYSTEM_ONE_CONCURRENCY = max(1, int(os.getenv("SYSTEM_ONE_CONCURRENCY", "2")))
SYSTEM_ONE_QUEUE_LOCK = threading.Lock()
SYSTEM_ONE_QUEUE: set[str] = set()
SYSTEM_ONE_EXECUTOR = ThreadPoolExecutor(
    max_workers=SYSTEM_ONE_CONCURRENCY,
    thread_name_prefix="system-one",
)
SYSTEM_ONE_FUTURES: dict[Future, tuple[str, dict, dict]] = {}
ROUTING_RULES_LOCK = threading.Lock()
ROUTING_RULES: list[dict] = []
DETERMINISTIC_POLICY_LOCK = threading.Lock()
DETERMINISTIC_POLICY = scoring.CONFIG

POLICY_INTEGER_LIMITS = {
    "context_size": (1, 1000),
    "context_seconds": (1, 86400),
    "repeat_threshold": (2, 1000),
    "group_threshold": (2, 1000),
}
POLICY_BOOLEAN_FIELDS = {
    "critical_severity_enabled",
    "repeated_pattern_enabled",
    "group_burst_enabled",
    "application_volume_requires_elevated_severity",
}

RULE_SOURCE_TYPES = {"redfish", "application"}
RULE_FIELDS = {
    "severity",
    "message",
    "message_id",
    "sensor_type",
    "entry_type",
    "category",
    "device_id",
    "device_name",
}
RULE_OPERATORS = {"equals", "not_equals", "contains", "not_contains", "regex"}
RULE_ROUTES = {"rules_only", "review"}

EVENT_FIELD_MAP = {
    "source_type": "source_type",
    "source": "source_name",
    "category": "category",
    "details": "details",
    "device_id": "device_id",
    "device_name": "device_name",
    "device_address": "device_address",
    "manufacturer": "manufacturer",
    "model": "model",
    "redfish_id": "redfish_id",
    "created": "event_created",
    "severity": "severity",
    "name": "name",
    "message": "message",
    "message_id": "message_id",
    "entry_type": "entry_type",
    "entry_code": "entry_code",
    "sensor_type": "sensor_type",
    "odata_id": "odata_id",
    "raw_json": "raw_json",
}
RAW_FIELDS = ["timestamp", "event_fingerprint", *EVENT_FIELD_MAP.values()]

LLM_REQUEST_ERRORS = (
    HTTPError,
    URLError,
    TimeoutError,
    json.JSONDecodeError,
    ValueError,
    TypeError,
)


@dataclass
class OllamaResult:
    status: str
    cause: str = ""
    fixes: list[str] = field(default_factory=list)
    confidence: float | None = None
    error: str = ""
    actionable: bool | None = None
    model: str = ""
    tier: str = ""
    system_one_score: float | None = None
    system_one_confidence: float | None = None
    system_one_reasons: list[str] = field(default_factory=list)
    reasoning_used: bool = False
    routing_reasons: list[str] = field(default_factory=list)


def decision_fields(decision: dict, *, reasoning_used: bool) -> dict:
    return {
        "system_one_score": decision.get("score"),
        "system_one_confidence": decision.get("confidence"),
        "system_one_reasons": decision.get("reasons") or [],
        "reasoning_used": reasoning_used,
        "routing_reasons": decision.get("routing_reasons") or [],
    }


def manager_request(
    path: str,
    method: str = "GET",
    body: dict | None = None,
    timeout: float = LLM_MANAGER_TIMEOUT,
) -> dict:
    payload = json.dumps(body).encode() if body is not None else None
    request = Request(
        f"{LLM_MANAGER_URL}{path}",
        data=payload,
        method=method,
        headers={"Accept": "application/json", "Content-Type": "application/json"},
    )
    with urlopen(request, timeout=timeout) as response:
        return json.load(response)


def submit_llm_job(event_id: str, event: dict, analysis: dict) -> dict:
    return manager_request(
        "/v1/jobs", "POST", {"job_id": event_id, "event": event, "analysis": analysis}
    )


def read_llm_job(job_id: str) -> dict:
    return manager_request(f"/v1/jobs/{job_id}")


def validate_routing_rules(rules: object) -> list[dict]:
    if not isinstance(rules, list):
        raise ValueError("rules must be a list")
    if len(rules) > 200:
        raise ValueError("at most 200 routing rules are allowed")
    validated = []
    identifiers = set()
    for index, value in enumerate(rules):
        if not isinstance(value, dict):
            raise ValueError(f"rule {index + 1} must be an object")
        rule = {
            "id": str(value.get("id") or f"rule-{index + 1}").strip(),
            "name": str(value.get("name") or f"Rule {index + 1}").strip(),
            "enabled": value.get("enabled", True) is not False,
            "source_type": str(value.get("source_type") or "").lower(),
            "field": str(value.get("field") or "").lower(),
            "operator": str(value.get("operator") or "").lower(),
            "value": str(value.get("value") or ""),
            "route": str(value.get("route") or "").lower(),
        }
        if not rule["id"] or rule["id"] in identifiers:
            raise ValueError(f"rule {index + 1} requires a unique id")
        if not rule["name"]:
            raise ValueError(f"rule {index + 1} requires a name")
        if rule["source_type"] not in RULE_SOURCE_TYPES:
            raise ValueError(f"rule {rule['name']!r} has an invalid source type")
        if rule["field"] not in RULE_FIELDS:
            raise ValueError(f"rule {rule['name']!r} has an invalid field")
        if rule["operator"] not in RULE_OPERATORS:
            raise ValueError(f"rule {rule['name']!r} has an invalid operator")
        if rule["route"] not in RULE_ROUTES:
            raise ValueError(f"rule {rule['name']!r} has an invalid route")
        if rule["operator"] == "regex":
            try:
                re.compile(rule["value"])
            except re.error as error:
                raise ValueError(
                    f"rule {rule['name']!r} has an invalid regular expression: {error}"
                ) from error
        identifiers.add(rule["id"])
        validated.append(rule)
    return validated


def load_routing_rules(database: sqlite3.Connection | None = None) -> list[dict]:
    owns_database = database is None
    database = database or open_state()
    try:
        row = database.execute(
            "SELECT value FROM analyzer_settings WHERE key = 'routing_rules'"
        ).fetchone()
        rules = validate_routing_rules(json.loads(row[0])) if row else []
        with ROUTING_RULES_LOCK:
            ROUTING_RULES[:] = rules
        return rules
    finally:
        if owns_database:
            database.close()


def save_routing_rules(rules: object) -> list[dict]:
    validated = validate_routing_rules(rules)
    database = open_state()
    try:
        with database:
            database.execute(
                "INSERT OR REPLACE INTO analyzer_settings (key, value) VALUES ('routing_rules', ?)",
                (json.dumps(validated, separators=(",", ":")),),
            )
        with ROUTING_RULES_LOCK:
            ROUTING_RULES[:] = validated
        return validated
    finally:
        database.close()


def validate_deterministic_policy(value: object) -> scoring.ScoringConfig:
    if not isinstance(value, dict):
        raise ValueError("deterministic policy must be an object")
    policy = asdict(scoring.CONFIG)
    unknown = set(value) - set(policy)
    if unknown:
        raise ValueError(f"unknown deterministic policy setting: {sorted(unknown)[0]}")
    for name, limits in POLICY_INTEGER_LIMITS.items():
        if name not in value:
            continue
        candidate = value[name]
        if isinstance(candidate, bool) or not isinstance(candidate, int):
            raise ValueError(f"{name} must be an integer")
        minimum, maximum = limits
        if not minimum <= candidate <= maximum:
            raise ValueError(f"{name} must be between {minimum} and {maximum}")
        policy[name] = candidate
    for name in POLICY_BOOLEAN_FIELDS:
        if name not in value:
            continue
        if not isinstance(value[name], bool):
            raise ValueError(f"{name} must be true or false")
        policy[name] = value[name]
    return scoring.ScoringConfig(**policy)


def deterministic_policy_snapshot() -> dict:
    with DETERMINISTIC_POLICY_LOCK:
        return asdict(DETERMINISTIC_POLICY)


def load_deterministic_policy(
    database: sqlite3.Connection | None = None,
) -> dict:
    global DETERMINISTIC_POLICY
    owns_database = database is None
    database = database or open_state()
    try:
        row = database.execute(
            "SELECT value FROM analyzer_settings WHERE key = 'deterministic_policy'"
        ).fetchone()
        policy = validate_deterministic_policy(json.loads(row[0])) if row else scoring.CONFIG
        with DETERMINISTIC_POLICY_LOCK:
            DETERMINISTIC_POLICY = policy
        return asdict(policy)
    finally:
        if owns_database:
            database.close()


def save_deterministic_policy(value: object) -> dict:
    global DETERMINISTIC_POLICY
    policy = validate_deterministic_policy(value)
    serialized = asdict(policy)
    database = open_state()
    try:
        with database:
            database.execute(
                "INSERT OR REPLACE INTO analyzer_settings (key, value) "
                "VALUES ('deterministic_policy', ?)",
                (json.dumps(serialized, separators=(",", ":")),),
            )
        with DETERMINISTIC_POLICY_LOCK:
            DETERMINISTIC_POLICY = policy
        return serialized
    finally:
        database.close()


def matching_routing_rule(event: dict) -> dict | None:
    source_type = str(event.get("source_type") or "").lower()
    with ROUTING_RULES_LOCK:
        rules = [dict(rule) for rule in ROUTING_RULES]
    for rule in rules:
        if not rule["enabled"] or rule["source_type"] != source_type:
            continue
        actual = str(event.get(rule["field"]) or "")
        expected = rule["value"]
        left, right = actual.casefold(), expected.casefold()
        operator = rule["operator"]
        matched = (
            (operator == "equals" and left == right)
            or (operator == "not_equals" and left != right)
            or (operator == "contains" and right in left)
            or (operator == "not_contains" and right not in left)
            or (
                operator == "regex"
                and re.search(expected, actual, re.IGNORECASE) is not None
            )
        )
        if matched:
            return rule
    return None


def apply_user_routing_rule(event: dict, analysis: dict) -> dict:
    rule = matching_routing_rule(event)
    if not rule:
        return analysis
    analysis["routing_rule"] = {
        "id": rule["id"],
        "name": rule["name"],
        "route": rule["route"],
    }
    analysis["review_required"] = rule["route"] == "review"
    if analysis["review_required"]:
        analysis["review_reasons"] = list(
            dict.fromkeys(
                [
                    *analysis.get("review_reasons", []),
                    f"user_rule:{rule['name']}",
                ]
            )
        )
    return analysis


def state_snapshot() -> dict:
    """Return authoritative analyzer queue counts for monitoring."""
    database = read_state()
    try:
        total = database.execute("SELECT COUNT(1) FROM events").fetchone()[0]
        pending_scoring = database.execute(
            "SELECT COUNT(1) FROM events INDEXED BY idx_events_pending_scoring "
            "WHERE processed = 0 AND llm_job_id = '' AND analysis_json = ''"
        ).fetchone()[0]
        system_one_waiting = database.execute(
            "SELECT COUNT(1) FROM events INDEXED BY idx_events_system_one_waiting "
            "WHERE processed = 0 AND llm_job_id = '' AND analysis_json != ''"
        ).fetchone()[0]
        waiting = database.execute(
            "SELECT COUNT(1) FROM events " "WHERE processed = 0 AND llm_job_id != ''"
        ).fetchone()[0]
        processed = database.execute(
            "SELECT COUNT(1) FROM events WHERE processed = 1"
        ).fetchone()[0]
        screened_row = database.execute(
            "SELECT event_id, event_json, analysis_json FROM events "
            "WHERE final_route = 'screened_out' ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        latest_screened = None
        if screened_row:
            event = json.loads(screened_row[1])
            analysis = json.loads(screened_row[2] or "{}")
            decision = analysis.get("system_one") or {}
            message = str(event.get("message") or "Event")
            if len(message) > 500:
                message = f"{message[:497]}..."
            timestamp = analysis.get("analyzed_at") or event.get("created", "")
            if timestamp == "-":
                timestamp = ""
            latest_screened = {
                "source_event_id": screened_row[0],
                "timestamp": timestamp,
                "device_id": event.get("device_id", ""),
                "device_name": event.get("device_name") or event.get("device_id", ""),
                "severity": event.get("severity", "Unknown"),
                "message": message,
                "pattern": analysis.get("pattern", ""),
                "llm_status": "screened_out",
                "system_one_score": decision.get("score"),
                "system_one_confidence": decision.get("confidence"),
            }
        return {
            "total": total,
            "pending_scoring": pending_scoring,
            "system_one_waiting": system_one_waiting,
            "waiting_reasoning": waiting,
            "processed": processed,
            "latest_system_one_screened": latest_screened,
            "batch_size": ANALYSIS_BATCH_SIZE,
            "system_one_concurrency": SYSTEM_ONE_CONCURRENCY,
        }
    finally:
        database.close()


def reset_testing_state() -> int:
    """Forget analyzer deduplication so Graylog raw events are processed again."""
    database = open_state()
    try:
        count = database.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        with database:
            database.execute("DELETE FROM events")
        with SYSTEM_ONE_QUEUE_LOCK:
            SYSTEM_ONE_QUEUE.clear()
        return count
    finally:
        database.close()


def _utc_cutoff(value: str) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError("history_since must be an ISO date or timestamp") from error
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _event_after_cutoff(event: dict, received_at: str, cutoff: datetime | None) -> bool:
    if cutoff is None:
        return True
    value = str(event.get("created") or received_at or "")
    if not value:
        return False
    try:
        occurred = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    if occurred.tzinfo is None:
        occurred = occurred.replace(tzinfo=timezone.utc)
    return occurred.astimezone(timezone.utc) >= cutoff


def requeue_source_history(source_id: str, history_since: str = "") -> dict:
    """Requeue completed analyzer records without downloading raw data again."""
    cutoff = _utc_cutoff(history_since)
    database = open_state()
    try:
        rows = database.execute(
            "SELECT event_id, received_at, event_json FROM events "
            "WHERE device_id = ? AND processed = 1 ORDER BY received_at, event_id",
            (source_id,),
        ).fetchall()
        event_ids = [
            event_id
            for event_id, received_at, body in rows
            if _event_after_cutoff(json.loads(body), received_at, cutoff)
        ]
        if not event_ids:
            return {
                "source_id": source_id,
                "history_since": history_since,
                "events_queued": 0,
                "jobs_removed": 0,
            }
        manager_result = manager_request(
            "/v1/jobs/reset",
            "POST",
            {"job_ids": event_ids},
            timeout=60,
        )
        with database:
            for offset in range(0, len(event_ids), 500):
                batch = event_ids[offset : offset + 500]
                database.executemany(
                    "UPDATE events SET processed = 0, analysis_json = '', "
                    "llm_job_id = '', final_route = '' WHERE event_id = ?",
                    [(event_id,) for event_id in batch],
                )
                database.executemany(
                    "DELETE FROM flow_transitions WHERE event_id = ?",
                    [(event_id,) for event_id in batch],
                )
        return {
            "source_id": source_id,
            "history_since": history_since,
            "events_queued": len(event_ids),
            "jobs_removed": int(manager_result.get("jobs_removed") or 0),
        }
    finally:
        database.close()


def row_to_event(row: dict) -> tuple[str, str, dict[str, str]] | None:
    event_id = str(row.get("event_fingerprint") or "")
    if not event_id:
        return None
    received_at = str(row.get("timestamp") or "")
    event = {
        target: str(row.get(source) or "") for target, source in EVENT_FIELD_MAP.items()
    }
    return event_id, received_at, event


def refresh_events(database: sqlite3.Connection) -> int:
    rows = search_messages(
        "(pipeline:redfish_raw OR pipeline:application_raw)",
        RAW_FIELDS,
        timerange=SEARCH_TIMERANGE,
        sort_order="desc",
        max_results=5_000,
    )
    inserted = 0
    with database:
        for row in rows:
            converted = row_to_event(row)
            if converted is None:
                continue
            event_id, received_at, event = converted
            # insert or ignore only counts new events
            cursor = database.execute(
                "INSERT OR IGNORE INTO events "
                "(event_id, device_id, received_at, event_json) VALUES (?, ?, ?, ?)",
                (
                    event_id,
                    event["device_id"],
                    received_at,
                    json.dumps(event, separators=(",", ":")),
                ),
            )
            inserted += cursor.rowcount
    return inserted


def analysis_gelf(event: dict[str, str], analysis: dict, ollama: OllamaResult) -> dict:
    source_type = event.get("source_type") or "redfish"
    context_summary = [
        {
            "device_id": item.get("device_id", ""),
            "created": item.get("created", ""),
            "severity": item.get("severity", ""),
            "message_id": item.get("message_id", ""),
            "sensor_type": item.get("sensor_type", ""),
            "message": str(item.get("message", ""))[:512],
        }
        for item in analysis.get("context", [])
        if isinstance(item, dict)
    ]
    published_analysis = {
        key: value for key, value in analysis.items() if key != "context"
    }
    routing_rule = analysis.get("routing_rule") or {}
    return {
        "host": event.get("device_id") or f"{source_type}-analyzer",
        "short_message": f"Analysis: {event.get('message', 'Event')}",
        "timestamp": time.time(),
        "level": 3 if analysis["is_anomaly"] else 6,
        "_pipeline": f"{source_type}_analysis",
        "_source_type": source_type,
        "_source_event_id": analysis["source_event_id"],
        "_analyzed_at": analysis["analyzed_at"],
        "_device_id": event.get("device_id", ""),
        "_device_name": event.get("device_name", ""),
        "_device_address": event.get("device_address", ""),
        "_manufacturer": event.get("manufacturer", ""),
        "_model": event.get("model", ""),
        "_redfish_id": event.get("redfish_id", ""),
        **({"_event_created": event["created"]} if event.get("created") else {}),
        "_severity": event.get("severity", ""),
        "_pattern": analysis["pattern"],
        "_pattern_count": analysis["pattern_count"],
        "_group": analysis["group"],
        "_group_count": analysis["group_count"],
        "_context_count": analysis["context_count"],
        "_context_json": json.dumps(context_summary, separators=(",", ":")),
        "_is_anomaly": str(analysis["is_anomaly"]).lower(),
        "_anomaly_score": analysis["anomaly_score"],
        "_anomaly_reasons": json.dumps(analysis["reasons"], separators=(",", ":")),
        "_review_required": str(
            analysis.get("review_required", analysis["is_anomaly"])
        ).lower(),
        "_review_reasons": json.dumps(
            analysis.get("review_reasons", []), separators=(",", ":")
        ),
        "_routing_rule_name": routing_rule.get("name", ""),
        "_routing_rule_route": routing_rule.get("route", ""),
        "_ollama_status": ollama.status,
        "_ollama_model": ollama.model,
        "_llm_tier": ollama.tier,
        "_system_one_score": (
            "" if ollama.system_one_score is None else ollama.system_one_score
        ),
        "_system_one_confidence": (
            "" if ollama.system_one_confidence is None else ollama.system_one_confidence
        ),
        "_system_one_reasons": json.dumps(
            ollama.system_one_reasons, separators=(",", ":")
        ),
        "_reasoning_used": str(ollama.reasoning_used).lower(),
        "_routing_reasons": json.dumps(ollama.routing_reasons, separators=(",", ":")),
        "_cause": ollama.cause,
        "_suggested_fixes": json.dumps(ollama.fixes, separators=(",", ":")),
        "_confidence": "" if ollama.confidence is None else ollama.confidence,
        "_ollama_error": ollama.error,
        "_actionable": (
            "" if ollama.actionable is None else str(ollama.actionable).lower()
        ),
        "_analysis_json": json.dumps(published_analysis, separators=(",", ":")),
    }


def prepare_event(
    database: sqlite3.Connection, event_id: str, received_at: str, event: dict
) -> dict | None:
    # Keep context isolated by device so similar faults on separate servers do
    # not count as a repeated pattern or subsystem burst for this event.
    with DETERMINISTIC_POLICY_LOCK:
        policy = DETERMINISTIC_POLICY
    context = state.read_context(
        database,
        received_at,
        event.get("device_id", ""),
        policy.context_size,
    )
    analysis = scoring.analyze_event(event_id, event, context, policy)
    apply_user_routing_rule(event, analysis)

    if not analysis.get("review_required", analysis["is_anomaly"]):
        record_flow_transition(database, event_id, "rules_only")
        finalize_event(database, event_id, event, analysis, OllamaResult("not_needed"))
        return None
    record_flow_transition(database, event_id, "system_one")
    # Persist the deterministic result before contacting System 1. This makes
    # the queue durable and, more importantly, lets ingestion/scoring continue
    # independently when optimization has paused or unloaded the model.
    with database:
        database.execute(
            "UPDATE events SET analysis_json = ? WHERE event_id = ?",
            (json.dumps(analysis), event_id),
        )
    return analysis


def request_system_one_decision(event: dict, analysis: dict) -> dict:
    """Run only the network-bound System 1 step; safe for worker threads."""

    if system_one.ENABLED:
        try:
            score = manager_request(
                "/v1/systemone",
                "POST",
                {"event": event, "analysis": analysis},
                timeout=SYSTEM_ONE_TIMEOUT,
            )
            decision = system_one.evaluate(analysis, score)
        except HTTPError as error:
            if error.code == 409:
                # Optimization intentionally paused System 1. Leave this
                # durable candidate queued and give the analyzer loop back
                # immediately so it can poll Graylog and score new events.
                return {"deferred": True}
            decision = system_one.error_fallback(analysis, error)
        except LLM_REQUEST_ERRORS as error:
            decision = system_one.error_fallback(analysis, error)
    else:
        decision = system_one.disabled_decision(analysis)
    return decision


def apply_system_one_decision(
    database: sqlite3.Connection,
    event_id: str,
    event: dict,
    analysis: dict,
    decision: dict,
) -> None:
    """Persist or publish a System 1 decision on the analyzer's main thread."""
    analysis["system_one"] = decision

    # A numeric score proves the manager accepted and completed the System 1
    # request. Paused retries and error fallbacks must remain visibly queued.
    if decision.get("score") is not None:
        record_flow_transition(database, event_id, "system_one_active")

    if not decision["reasoning_required"]:
        record_flow_transition(database, event_id, "system_one_screened_out")
        finalize_event(
            database,
            event_id,
            event,
            analysis,
            OllamaResult(
                status="screened_out",
                confidence=decision.get("confidence"),
                actionable=False,
                model=decision.get("model", ""),
                tier="scoring",
                **decision_fields(decision, reasoning_used=False),
            ),
        )
        return

    try:
        job = submit_llm_job(event_id, event, analysis)
        with database:
            database.execute(
                "UPDATE events SET analysis_json = ?, llm_job_id = ? WHERE event_id = ?",
                (json.dumps(analysis), job["job_id"], event_id),
            )
        record_flow_transition(database, event_id, "reasoning_queued")
        print(
            f"[{event.get('device_id') or 'legacy'}] queued LLM job {event_id[:12]}",
            flush=True,
        )
    except LLM_REQUEST_ERRORS as error:
        finalize_event(
            database,
            event_id,
            event,
            analysis,
            OllamaResult(
                "unavailable",
                error=f"LLM manager unavailable: {type(error).__name__}: {error}",
                model=decision.get("model", ""),
                tier="scoring",
                **decision_fields(decision, reasoning_used=False),
            ),
        )


def process_batch(
    database: sqlite3.Connection,
    events: list[tuple[str, str, dict]],
) -> None:
    """Run a bounded deterministic scoring batch without waiting on models."""
    for event_id, received_at, event in events:
        prepare_event(database, event_id, received_at, event)


def process_system_one_batch(
    database: sqlite3.Connection,
    candidates: list[tuple[str, dict, dict]],
) -> int:
    """Attempt a small System 1 batch and return the number that advanced.

    A paused model returns a deferred decision immediately. Those candidates
    remain durably queued in SQLite and cannot block ingestion or scoring.
    """
    advanced = 0
    handled_ids: set[str] = set()

    # Harvest only completed requests. Never wait here: this function runs on
    # the same loop that discovers and deterministically scores new logs.
    for future in [item for item in SYSTEM_ONE_FUTURES if item.done()]:
        event_id, event, analysis = SYSTEM_ONE_FUTURES.pop(future)
        handled_ids.add(event_id)
        try:
            decision = future.result()
        finally:
            with SYSTEM_ONE_QUEUE_LOCK:
                SYSTEM_ONE_QUEUE.discard(event_id)
        if decision.get("deferred"):
            continue
        apply_system_one_decision(database, event_id, event, analysis, decision)
        advanced += 1

    available = SYSTEM_ONE_CONCURRENCY - len(SYSTEM_ONE_FUTURES)
    if available <= 0:
        return advanced
    with SYSTEM_ONE_QUEUE_LOCK:
        active_ids = set(SYSTEM_ONE_QUEUE)
    for event_id, event, analysis in candidates:
        if available <= 0:
            break
        if event_id in active_ids or event_id in handled_ids:
            continue
        with SYSTEM_ONE_QUEUE_LOCK:
            SYSTEM_ONE_QUEUE.add(event_id)
        future = SYSTEM_ONE_EXECUTOR.submit(
            request_system_one_decision, event, analysis
        )
        SYSTEM_ONE_FUTURES[future] = (event_id, event, analysis)
        active_ids.add(event_id)
        available -= 1
    return advanced


def finalize_event(
    database: sqlite3.Connection,
    event_id: str,
    event: dict,
    analysis: dict,
    ollama: OllamaResult,
) -> None:
    """Publish a completed analysis and checkpoint its final processing state."""

    # Build the enriched GELF document and send it back to Graylog before marking
    # the event complete. If publishing fails, the database remains unprocessed so
    # the analyzer can retry the event during a later pass.
    post_gelf(analysis_gelf(event, analysis, ollama))

    # Atomically save the deterministic analysis and the final route taken through
    # the model pipeline. The transaction commits when this context exits normally.
    with database:
        database.execute(
            "UPDATE events SET processed = 1, analysis_json = ?, final_route = ? "
            "WHERE event_id = ?",
            (json.dumps(analysis), ollama.status, event_id),
        )

    # Emit a concise operational record for container logs. Limit the fingerprint
    # to its first 12 characters so the event remains identifiable but readable.
    print(
        f"[{event.get('device_id') or 'legacy'}] analyzed {event_id[:12]}: "
        f"anomaly={analysis['is_anomaly']} score={analysis['anomaly_score']} ollama={ollama.status}",
        flush=True,
    )


def complete_llm_jobs(database: sqlite3.Connection) -> int:
    completed = 0
    for event_id, event, analysis in state.waiting_jobs(database):
        try:
            job = read_llm_job(event_id)
        except LLM_REQUEST_ERRORS:
            continue
        if job.get("status") == "running":
            record_flow_transition(database, event_id, "reasoning_active")
            continue
        if job.get("status") not in {"complete", "unavailable"}:
            continue
        result = job.get("result") or {}
        record_flow_transition(database, event_id, "reasoning_active")
        record_flow_transition(
            database,
            event_id,
            "actionable" if result.get("actionable") else "analysis_complete",
        )
        decision = analysis.get("system_one") or {
            "score": None,
            "confidence": None,
            "reasons": [],
            "routing_reasons": ["legacy_reasoning_job"],
        }
        ollama = OllamaResult(
            status=job["status"],
            cause=result.get("cause", ""),
            fixes=result.get("fixes") or [],
            confidence=result.get("confidence"),
            error=job.get("error", ""),
            actionable=result.get("actionable"),
            model=result.get("model", job.get("model", "")),
            tier=result.get("tier", ""),
            **decision_fields(decision, reasoning_used=job["status"] == "complete"),
        )
        finalize_event(database, event_id, event, analysis, ollama)
        completed += 1
    return completed


def run_once(database: sqlite3.Connection, *, refresh: bool = True) -> bool:
    """Advance each analyzer stage once and report whether work remains."""
    # NEW RAW EVENTS
    # On scheduled refresh passes, discover raw events that have arrived in
    # Graylog and checkpoint any previously unseen events in the local database.
    # Intermediate passes skip the Graylog query and drain already queued work.
    inserted = refresh_events(database) if refresh else 0

    # LLM WORK FORWARDING
    # Publish reasoning jobs that completed since the last pass before starting
    # more work. This keeps finished results from waiting behind a large import.
    completed = complete_llm_jobs(database)

    # Load events that have not received deterministic scoring yet. Process only
    # one bounded batch so scoring cannot monopolize the analyzer loop.
    pending = state.pending_events(database, ANALYSIS_BATCH_SIZE + 1)
    batch = pending[:ANALYSIS_BATCH_SIZE]
    if batch:
        process_batch(database, batch)

    # Deterministic scoring may queue events for System 1. Harvest completed
    # System 1 requests and use available worker capacity to submit more.
    system_one_advanced = process_system_one_batch(
        database,
        state.waiting_system_one_events(database, SYSTEM_ONE_CONCURRENCY),
    )

    # A fast reasoning request may have completed while scoring or System 1 was
    # running, so check once more and publish it without waiting for another pass.
    completed += complete_llm_jobs(database)

    # If the pending list exceeded this pass's batch, more deterministic work is
    # immediately available. Any activity also requests another pass right away;
    # False tells the outer loop it is safe to wait briefly before checking again.
    remaining = len(pending) > len(batch)
    return bool(inserted or batch or system_one_advanced or completed or remaining)


def run_analysis(stop_event: threading.Event) -> None:
    """Discover and process events until the API lifecycle requests shutdown."""
    database = open_state()
    load_routing_rules(database)
    load_deterministic_policy(database)
    next_refresh_at = 0.0
    print("Analyzing Redfish and application raw events", flush=True)
    try:
        while not stop_event.is_set():
            now = time.monotonic()
            refresh_due = now >= next_refresh_at
            if refresh_due:
                next_refresh_at = now + POLL_SECONDS
            try:
                did_work = run_once(database, refresh=refresh_due)
            except Exception as error:
                print(f"analysis failed: {type(error).__name__}: {error}", flush=True)
                did_work = False
            if did_work:
                continue

            # Keep reasoning completion responsive while avoiding a tight idle
            # loop. Graylog discovery remains on its configured poll interval.
            until_refresh = max(0.05, next_refresh_at - time.monotonic())
            stop_event.wait(min(1.0, until_refresh))
    finally:
        SYSTEM_ONE_EXECUTOR.shutdown(wait=False, cancel_futures=True)
        database.close()


# The HTTP entry point and process lifecycle live in services.analyzer.api.
