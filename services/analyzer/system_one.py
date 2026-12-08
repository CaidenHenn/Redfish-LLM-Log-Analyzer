"""Analyzer-side policy for results returned by the System 1 scoring endpoint."""

from __future__ import annotations

import os


TRUE_VALUES = {"1", "true", "yes", "on"}

ENABLED = os.getenv("SYSTEM_ONE_ENABLED", "true").lower() in TRUE_VALUES
DEBUG = os.getenv("SYSTEM_ONE_DEBUG", "false").lower() in TRUE_VALUES
REASONING_THRESHOLD = max(
    0.0, min(1.0, float(os.getenv("SYSTEM_ONE_REASONING_THRESHOLD", "0.50")))
)
MIN_CONFIDENCE = max(
    0.0, min(1.0, float(os.getenv("SYSTEM_ONE_MIN_CONFIDENCE", "0.65")))
)
FORCE_REASONING_SCORE = max(
    0.0, min(1.0, float(os.getenv("SYSTEM_ONE_FORCE_REASONING_SCORE", "0.85")))
)


def debug(message: str) -> None:
    if DEBUG:
        print(f"[system-one] {message}", flush=True)


def _event_id(analysis: dict) -> str:
    return str(analysis.get("source_event_id", ""))[:12]


def disabled_decision(analysis: dict) -> dict:
    debug(f"event={_event_id(analysis)} bypassed; send_to_reasoning")
    return {
        "enabled": False, "model": "", "score": None, "confidence": None,
        "reasons": [], "reasoning_required": True,
        "routing_reasons": ["system_one_disabled"],
    }


def evaluate(analysis: dict, result: dict) -> dict:
    """Apply local safety gates to a structured `/v1/systemone` response."""
    routing_reasons = []
    if float(analysis.get("anomaly_score", 0.0)) >= FORCE_REASONING_SCORE:
        routing_reasons.append("deterministic_high_score")
    if result["confidence"] < MIN_CONFIDENCE:
        routing_reasons.append("system_one_uncertain")
    if result["is_anomaly"] and result["anomaly_score"] >= REASONING_THRESHOLD:
        routing_reasons.append("system_one_anomaly")
    reasoning_required = bool(routing_reasons)
    debug(
        f"event={_event_id(analysis)} score={result['anomaly_score']:.2f} "
        f"confidence={result['confidence']:.2f} route="
        f"{','.join(routing_reasons) if reasoning_required else 'screened_out'}"
    )
    return {
        "enabled": True,
        "model": str(result.get("model") or ""),
        "score": result["anomaly_score"],
        "confidence": result["confidence"],
        "reasons": result["reasons"],
        "reasoning_required": reasoning_required,
        "routing_reasons": routing_reasons or ["screened_out"],
    }


def error_fallback(analysis: dict, error: BaseException) -> dict:
    debug(
        f"event={_event_id(analysis)} endpoint_failed={type(error).__name__}; "
        "send_to_reasoning"
    )
    return {
        "enabled": True, "model": "", "score": None, "confidence": None,
        "reasons": [], "reasoning_required": True,
        "routing_reasons": ["system_one_error"],
    }
