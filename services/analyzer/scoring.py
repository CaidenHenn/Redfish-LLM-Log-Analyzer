#!/usr/bin/env python3
"""Deterministic anomaly detection and scoring for Redfish events.

This module has no Graylog, Ollama, SQLite, or network responsibilities. Given
one event and its context, it returns the complete scoring decision that the
analyzer can use to decide whether an LLM explanation is warranted.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timezone


SEVERITY_SCORES = {"ok": 0.0, "warning": 0.45, "critical": 0.85}
SCORING_DEBUG = os.getenv("SCORING_DEBUG", "true").lower() in {
    "1", "true", "yes", "on",
}


@dataclass(frozen=True)
class ScoringConfig:
    context_size: int = 20
    context_seconds: int = 900
    repeat_threshold: int = 3
    group_threshold: int = 4
    critical_severity_enabled: bool = True
    repeated_pattern_enabled: bool = True
    group_burst_enabled: bool = True
    application_volume_requires_elevated_severity: bool = True

    @classmethod
    def from_environment(cls) -> "ScoringConfig":
        return cls(
            context_size=max(1, int(os.getenv("CONTEXT_SIZE", "20"))),
            context_seconds=max(1, int(os.getenv("CONTEXT_WINDOW_SECONDS", "900"))),
            repeat_threshold=max(2, int(os.getenv("REPEAT_THRESHOLD", "3"))),
            group_threshold=max(2, int(os.getenv("GROUP_THRESHOLD", "4"))),
        )


CONFIG = ScoringConfig.from_environment()


def parse_time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
    except (AttributeError, ValueError):
        return None


def group_key(event: dict[str, str]) -> str:
    return event.get("sensor_type") or event.get("entry_type") or "General"


def trim_context(
    events: list[dict[str, str]], config: ScoringConfig = CONFIG
) -> list[dict[str, str]]:
    if not events:
        return []
    newest = parse_time(events[-1].get("created", ""))
    if newest is None:
        return events[-config.context_size:]
    kept = []
    for event in events[-config.context_size:]:
        stamp = parse_time(event.get("created", ""))
        if stamp is None or abs((newest - stamp).total_seconds()) <= config.context_seconds:
            kept.append(event)
    return kept


def analyze_event(
    event_id: str,
    current: dict[str, str],
    context: list[dict[str, str]],
    config: ScoringConfig = CONFIG,
) -> dict:
    """Return a deterministic anomaly decision and bounded priority score.

    Anomaly reasons—not the numeric score—control the LLM gate. The score is
    only a sortable indication of evidence strength.
    """
    context = trim_context(context, config)
    pattern = current["message_id"]
    group = group_key(current)
    pattern_count = sum(event["message_id"] == pattern for event in context)
    grouped = [event for event in context if group_key(event) == group]
    severity = current.get("severity", "").lower()
    source_type = current.get("source_type", "").lower()
    # Hardware event streams benefit from recurrence-only signals. Generic
    # application logs are naturally repetitive, so volume becomes meaningful
    # only when the current record also carries warning/critical severity.
    elevated_severity = severity in {
        "warning", "critical", "error", "fatal", "emergency",
    }
    if source_type in {"", "redfish"}:
        volume_is_signal = True
    else:
        volume_is_signal = (
            not config.application_volume_requires_elevated_severity
            or elevated_severity
        )

    if SCORING_DEBUG:
        print(
            f"[scoring] evaluating event={event_id[:12]} "
            f"device={current.get('device_id') or 'unknown'} severity={severity or 'unknown'} "
            f"pattern={pattern or 'none'} group={group} context={len(context)}",
            flush=True,
        )

    reasons: list[str] = []
    review_reasons: list[str] = []
    if config.critical_severity_enabled and severity == "critical":
        reasons.append("critical_severity")
    if (
        config.repeated_pattern_enabled
        and volume_is_signal
        and pattern
        and pattern_count >= config.repeat_threshold
    ):
        reasons.append("repeated_pattern")
    if (
        config.group_burst_enabled
        and volume_is_signal
        and len(grouped) >= config.group_threshold
    ):
        reasons.append("group_burst")

    reasons = list(dict.fromkeys(reasons))
    review_reasons = list(dict.fromkeys(review_reasons))

    score = SEVERITY_SCORES.get(severity, 0.2 if severity else 0.0)

    if (
        config.repeated_pattern_enabled
        and volume_is_signal
        and pattern
        and pattern_count >= config.repeat_threshold
    ):
        score += min(0.35, 0.1 * (pattern_count - config.repeat_threshold + 1))
    if (
        config.group_burst_enabled
        and volume_is_signal
        and len(grouped) >= config.group_threshold
    ):
        score += min(0.25, 0.05 * (len(grouped) - config.group_threshold + 1))

    result = {
        "source_event_id": event_id,
        "analyzed_at": datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z"),
        "pattern": pattern,
        "pattern_count": pattern_count,
        "group": group,
        "group_count": len(grouped),
        "context_count": len(context),
        "context": context,
        "is_anomaly": bool(reasons),
        "review_required": bool(reasons or review_reasons),
        "review_reasons": review_reasons,
        "anomaly_score": round(min(1.0, score), 2),
        "reasons": reasons,
    }
    if SCORING_DEBUG:
        print(
            f"[scoring] decision event={event_id[:12]} "
            f"pattern_count={pattern_count}/{config.repeat_threshold} "
            f"group_count={len(grouped)}/{config.group_threshold} "
            f"score={result['anomaly_score']:.2f} anomaly={result['is_anomaly']} "
            f"reasons={','.join(reasons) or 'none'}",
            flush=True,
        )
    return result
