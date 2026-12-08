#!/usr/bin/env python3
"""Durable worker orchestration for Ollama inference jobs."""

from __future__ import annotations

import json
import socket
import threading
from urllib.error import HTTPError, URLError

from services.llm_manager import (
    optimization,
    prompt_profiles,
    reasoning,
    state,
    system_one,
)

REASONING_MODEL = reasoning.MODEL
INFERENCE_ERRORS = (
    HTTPError,
    URLError,
    TimeoutError,
    socket.timeout,
    json.JSONDecodeError,
    ValueError,
    TypeError,
)

SYSTEM_ONE_STATE_LOCK = threading.Lock()
SYSTEM_ONE_STATE = {
    "active": {},
    "completed": 0,
    "failed": 0,
    "recent": [],
}

# Compatibility names for callers that inspect reasoning activity directly.
begin_reasoning_exchange = reasoning.begin_exchange
finish_reasoning_exchange = reasoning.finish_exchange
reasoning_exchange_snapshot = reasoning.exchange_snapshot
reset_reasoning_exchange = reasoning.reset_exchange


def begin_system_one(event: dict, analysis: dict) -> dict:
    profile = prompt_profiles.profile_for_event(event)
    activity = {
        "event_id": str(analysis.get("source_event_id") or ""),
        "device_id": str(event.get("device_id") or ""),
        "device_name": str(
            event.get("device_name") or event.get("device_id") or "Unknown device"
        ),
        "severity": str(event.get("severity") or "Unknown"),
        "message": str(event.get("message") or "Redfish event"),
        "model": system_one.MODEL,
        "profile": prompt_profiles.profile_summary(profile),
        "phase": "scoring candidate",
        "started_at": state.utc_now(),
    }
    with SYSTEM_ONE_STATE_LOCK:
        SYSTEM_ONE_STATE["active"][activity["event_id"]] = activity
    return activity


def finish_system_one(
    activity: dict,
    status: str,
    result: dict | None = None,
) -> None:
    record = {
        **activity,
        "status": status,
        "finished_at": state.utc_now(),
        "score": None if result is None else result.get("anomaly_score"),
        "confidence": None if result is None else result.get("confidence"),
        "is_anomaly": None if result is None else result.get("is_anomaly"),
    }
    with SYSTEM_ONE_STATE_LOCK:
        SYSTEM_ONE_STATE["active"].pop(activity["event_id"], None)
        SYSTEM_ONE_STATE[status] += 1
        SYSTEM_ONE_STATE["recent"] = [record, *SYSTEM_ONE_STATE["recent"]][:10]


def system_one_snapshot() -> dict:
    with SYSTEM_ONE_STATE_LOCK:
        active = list(SYSTEM_ONE_STATE["active"].values())
        return {
            "worker": "busy" if active else "idle",
            "model": system_one.MODEL,
            "profile": prompt_profiles.profile_summary(),
            "current": active[0] if active else None,
            "active": active,
            "counts": {
                "completed": SYSTEM_ONE_STATE["completed"],
                "failed": SYSTEM_ONE_STATE["failed"],
            },
            "recent": list(SYSTEM_ONE_STATE["recent"]),
            "last_exchange": system_one.last_exchange_snapshot(),
        }


def reset_testing_state() -> dict:
    """Clear queued inference and in-memory scoring activity for a clean replay."""
    jobs_removed = state.reset_jobs()
    with SYSTEM_ONE_STATE_LOCK:
        SYSTEM_ONE_STATE.update(
            {"active": {}, "completed": 0, "failed": 0, "recent": []}
        )
    system_one.reset_last_exchange()
    reasoning.reset_exchange()
    return {"reset": True, "jobs_removed": jobs_removed}


def queue_job(payload: dict) -> dict:
    job_id = str(payload.get("job_id") or "").strip()
    event = payload.get("event")
    analysis = payload.get("analysis")
    if not job_id or not isinstance(event, dict) or not isinstance(analysis, dict):
        raise ValueError("job_id, event, and analysis are required")
    return state.queue_job(job_id, event, analysis, REASONING_MODEL)


def get_job(job_id: str) -> dict | None:
    return state.get_job(job_id, REASONING_MODEL)


def snapshot() -> dict:
    jobs = state.job_snapshot(REASONING_MODEL)
    return {
        **jobs,
        "model": REASONING_MODEL,
        "system_one_model": system_one.MODEL,
        "system_one": system_one_snapshot(),
        "prompt_profile": prompt_profiles.profile_summary(),
        "available_prompt_profiles": prompt_profiles.available_profiles(),
        "reasoning_exchange": reasoning.exchange_snapshot(),
        "optimization": optimization.snapshot(),
    }


def claim_next() -> dict | None:
    return state.claim_next()


def finish(
    job_id: str,
    status: str,
    result: dict | None = None,
    error: str = "",
) -> None:
    state.finish(job_id, status, result, error)


def worker_step() -> bool:
    job = state.claim_next()
    if not job:
        return False
    try:
        result = {
            **reasoning.explain(job["event"], job["analysis"]),
            "model": REASONING_MODEL,
            "tier": "reasoning",
            "reasoning_used": True,
        }
        state.finish(job["job_id"], "complete", result)
    except INFERENCE_ERRORS as error:
        state.finish(
            job["job_id"],
            "unavailable",
            error=f"{type(error).__name__}: {error}",
        )
    return True


def worker_loop(stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        if not worker_step():
            stop_event.wait(0.5)
