"""Ollama decision-model scoring used by the `/v1/systemone` manager endpoint."""

from __future__ import annotations

import json
import os
import threading
from copy import deepcopy
from datetime import datetime, timezone
from urllib.request import Request, urlopen

from services.llm_manager import prompt_profiles


TRUE_VALUES = {"1", "true", "yes", "on"}
MODEL = os.getenv("OLLAMA_FAST_MODEL", os.getenv("OLLAMA_MODEL", "d3:4b"))
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://ollama:11434").rstrip("/")
OLLAMA_TIMEOUT = max(1.0, float(os.getenv("OLLAMA_TIMEOUT_SECONDS", "180")))
DEBUG = os.getenv("SYSTEM_ONE_DEBUG", "false").lower() in TRUE_VALUES
CONTEXT_SIZE = max(0, int(os.getenv("SYSTEM_ONE_CONTEXT_SIZE", "5")))
MAX_STATE_CHARS = max(2048, int(os.getenv("SYSTEM_ONE_MAX_STATE_CHARS", "16000")))
EVENT_BUDGET_CHARS = max(512, int(os.getenv("SYSTEM_ONE_EVENT_BUDGET_CHARS", "8000")))
CONTEXT_BUDGET_CHARS = max(0, int(os.getenv("SYSTEM_ONE_CONTEXT_BUDGET_CHARS", "6000")))
MESSAGE_MAX_CHARS = max(256, int(os.getenv("SYSTEM_ONE_MESSAGE_MAX_CHARS", "2048")))
DETAILS_MAX_CHARS = max(256, int(os.getenv("SYSTEM_ONE_DETAILS_MAX_CHARS", "4096")))
CONTEXT_MESSAGE_MAX_CHARS = max(
    128, int(os.getenv("SYSTEM_ONE_CONTEXT_MESSAGE_MAX_CHARS", "768"))
)
# Retained as the configured-default profile metadata for status/tests. Actual
# requests select their profile dynamically from event.source_type.
PROFILE = prompt_profiles.ACTIVE_PROFILE
SYSTEM_ONE_PROFILE = PROFILE["system_one"]
EVENT_FIELDS = tuple(SYSTEM_ONE_PROFILE["event_fields"])
CONTEXT_FIELDS = tuple(SYSTEM_ONE_PROFILE["context_fields"])
EXCHANGE_LOCK = threading.Lock()
LAST_EXCHANGE: dict | None = None
ACTIVE_EXCHANGES: dict[str, dict] = {}

def debug(message: str) -> None:
    if DEBUG:
        print(f"[system-one] {message}", flush=True)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def begin_exchange(event_id: str, query: dict) -> None:
    with EXCHANGE_LOCK:
        ACTIVE_EXCHANGES[event_id] = {
            "event_id": event_id,
            "executed_at": _utc_now(),
            "query": deepcopy(query),
            "response": None,
            "error": "",
        }


def finish_exchange(
    event_id: str, *, response: dict | None = None, error: str = ""
) -> None:
    global LAST_EXCHANGE
    with EXCHANGE_LOCK:
        exchange = ACTIVE_EXCHANGES.pop(event_id, None)
        if exchange is not None:
            exchange["response"] = deepcopy(response)
            exchange["error"] = error
            exchange["finished_at"] = _utc_now()
            LAST_EXCHANGE = exchange


def last_exchange_snapshot() -> dict | None:
    with EXCHANGE_LOCK:
        if ACTIVE_EXCHANGES:
            return deepcopy(list(ACTIVE_EXCHANGES.values())[-1])
        return deepcopy(LAST_EXCHANGE)


def reset_last_exchange() -> None:
    global LAST_EXCHANGE
    with EXCHANGE_LOCK:
        LAST_EXCHANGE = None
        ACTIVE_EXCHANGES.clear()


def _bounded_text(value: str, limit: int) -> str:
    """Truncate a prompt field while making the omitted size visible."""
    if len(value) <= limit:
        return value
    marker = f"...[truncated {len(value) - limit} chars]"
    if len(marker) >= limit:
        return value[:limit]
    return value[:limit - len(marker)] + marker


def _field_limit(field: str, *, context: bool) -> int:
    if field == "details":
        return DETAILS_MAX_CHARS
    if field in {"message", "raw_json"}:
        return CONTEXT_MESSAGE_MAX_CHARS if context else MESSAGE_MAX_CHARS
    return 512 if context else 1024


def _compact_fields(
    value: dict,
    fields: tuple[str, ...],
    *,
    budget: int,
    context: bool,
) -> dict:
    """Select profile fields while enforcing both field and record budgets."""
    output = {}
    remaining = max(0, budget)
    for field in fields:
        raw = value.get(field, "")
        if isinstance(raw, (dict, list)):
            raw = json.dumps(raw, separators=(",", ":"), default=str)
        if isinstance(raw, str):
            allowance = min(_field_limit(field, context=context), remaining)
            compact = _bounded_text(raw, allowance) if allowance else ""
            remaining = max(0, remaining - len(compact))
        else:
            compact = raw
            remaining = max(0, remaining - len(str(raw)))
        output[field] = compact
    return output


def _state(event: dict, analysis: dict) -> str:
    profile = prompt_profiles.profile_for_event(event)
    system_one_profile = profile["system_one"]
    event_fields = tuple(system_one_profile["event_fields"])
    context_fields = tuple(system_one_profile["context_fields"])
    candidates = [
        item for item in analysis.get("context", [])[-CONTEXT_SIZE:]
        if isinstance(item, dict)
    ] if CONTEXT_SIZE else []
    event_budget = min(EVENT_BUDGET_CHARS, max(512, MAX_STATE_CHARS - 1024))
    available_context = max(0, MAX_STATE_CHARS - event_budget - 1024)
    context_budget = min(CONTEXT_BUDGET_CHARS, available_context)
    per_context_budget = context_budget // len(candidates) if candidates else 0
    context = [
        _compact_fields(
            item, context_fields, budget=per_context_budget, context=True
        )
        for item in candidates
    ]
    value = {
        "profile": prompt_profiles.profile_summary(profile),
        "event": _compact_fields(
            event, event_fields, budget=event_budget, context=False
        ),
        "detector": {
            "score": analysis.get("anomaly_score", 0.0),
            "reasons": analysis.get("reasons", []),
            "pattern_count": analysis.get("pattern_count", 0),
            "group_count": analysis.get("group_count", 0),
        },
        "context": context,
    }
    encoded = json.dumps(value, separators=(",", ":"))
    while len(encoded) > MAX_STATE_CHARS and value["context"]:
        value["context"].pop(0)
        encoded = json.dumps(value, separators=(",", ":"))
    if len(encoded) > MAX_STATE_CHARS:
        overflow = len(encoded) - MAX_STATE_CHARS
        reduced_budget = max(256, event_budget - overflow - 128)
        value["event"] = _compact_fields(
            event, event_fields, budget=reduced_budget, context=False
        )
        encoded = json.dumps(value, separators=(",", ":"))
    return encoded


def _questions(event: dict) -> dict:
    system_one_profile = prompt_profiles.profile_for_event(event)["system_one"]
    return {
        "is_anomaly": {
            "type": "noul",
            "instructions": system_one_profile["question"],
        }
    }


def _probability(answers: dict, name: str) -> float:
    answer = answers.get(name, {})
    probability = float(answer.get("noul", 0.0))
    return max(0.0, min(1.0, probability))


def score_candidate(event: dict, analysis: dict) -> dict:
    event_id = str(analysis.get("source_event_id", ""))[:12]
    debug(
        f"judging event={event_id} device={event.get('device_id') or 'unknown'} "
        f"deterministic_score={float(analysis.get('anomaly_score', 0.0)):.2f}"
    )
    state = _state(event, analysis)
    debug(
        f"payload event={event_id} context={len(json.loads(state)['context'])} "
        f"chars={len(state)}"
    )
    query = {
        "model": MODEL,
        "state": state,
        "questions": _questions(event),
        "keep_alive": "10m",
    }
    body = json.dumps(query).encode()
    begin_exchange(event_id, query)
    request = Request(
        f"{OLLAMA_URL}/v1/systemone",
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=OLLAMA_TIMEOUT) as response:
            envelope = json.load(response)
    except Exception as error:
        finish_exchange(event_id, error=f"{type(error).__name__}: {error}")
        raise
    finish_exchange(event_id, response=envelope)

    answers = envelope.get("answers")
    if not isinstance(answers, dict) or "is_anomaly" not in answers:
        raise ValueError("System 1 returned no anomaly decision")
    anomaly_score = _probability(answers, "is_anomaly")
    is_anomaly = anomaly_score >= 0.5
    confidence = abs(anomaly_score - 0.5) * 2.0
    reasons = [str(reason) for reason in analysis.get("reasons", [])] if is_anomaly else []
    result = {
        "model": str(envelope.get("model") or MODEL),
        "anomaly_score": anomaly_score,
        "is_anomaly": is_anomaly,
        "confidence": confidence,
        "reasons": reasons,
    }
    debug(
        f"judgment event={event_id} score={anomaly_score:.2f} "
        f"anomaly={is_anomaly} confidence={confidence:.2f} "
        f"reasons={','.join(reasons) or 'none'}"
    )
    return result
