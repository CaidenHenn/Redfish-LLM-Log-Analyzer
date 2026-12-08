"""Shared history-policy validation and timestamp comparisons."""

from __future__ import annotations

from datetime import datetime, timezone


HISTORY_MODES = frozenset({"new_only", "since", "all"})


def validate_history_policy(mode: object, history_since: object) -> tuple[str, str]:
    """Normalize one source policy and reject unsafe or ambiguous settings."""
    normalized_mode = str(mode or "new_only").strip().lower()
    normalized_since = str(history_since or "").strip()
    if normalized_mode not in HISTORY_MODES:
        raise ValueError(f"unsupported history mode {normalized_mode!r}")
    if normalized_mode in {"new_only", "since"} and not normalized_since:
        raise ValueError(f"history mode {normalized_mode!r} requires history_since")
    if normalized_since and _parse_timestamp(normalized_since) is None:
        raise ValueError("history_since must be an ISO date or timestamp")
    return normalized_mode, normalized_since


def event_at_or_after(event_created: object, history_since: object) -> bool:
    """Compare ISO timestamps in UTC, failing closed for missing/invalid values."""
    event_time = _parse_timestamp(event_created)
    cutoff = _parse_timestamp(history_since)
    return event_time is not None and cutoff is not None and event_time >= cutoff


def _parse_timestamp(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)
