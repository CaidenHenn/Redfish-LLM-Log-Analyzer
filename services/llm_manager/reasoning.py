"""Prompt construction, Ollama inference, and reasoning exchange diagnostics."""

from __future__ import annotations

import json
import os
import threading
from copy import deepcopy
from urllib.request import Request, urlopen

from services.llm_manager import prompt_profiles
from services.llm_manager.state import utc_now


OLLAMA_URL = os.getenv("OLLAMA_URL", "http://ollama:11434").rstrip("/")
MODEL = os.getenv(
    "OLLAMA_REASONING_MODEL", os.getenv("OLLAMA_MODEL", "qwen3.5:9b-q4_K_M")
)
TIMEOUT = max(1.0, float(os.getenv("OLLAMA_TIMEOUT_SECONDS", "180")))

EXCHANGE_LOCK = threading.Lock()
CURRENT_EXCHANGE: dict | None = None
LAST_EXCHANGE: dict | None = None


def begin_exchange(event_id: str, query: dict) -> None:
    global CURRENT_EXCHANGE
    with EXCHANGE_LOCK:
        CURRENT_EXCHANGE = {
            "event_id": event_id,
            "executed_at": utc_now(),
            "query": deepcopy(query),
            "response": None,
            "error": "",
        }


def finish_exchange(*, response: dict | None = None, error: str = "") -> None:
    global CURRENT_EXCHANGE, LAST_EXCHANGE
    with EXCHANGE_LOCK:
        if CURRENT_EXCHANGE is None:
            return
        safe_response = deepcopy(response)
        if isinstance(safe_response, dict) and isinstance(
            safe_response.get("message"), dict
        ):
            safe_response["message"].pop("thinking", None)
        record = CURRENT_EXCHANGE
        record["response"] = safe_response
        record["error"] = error
        record["finished_at"] = utc_now()
        LAST_EXCHANGE = record
        CURRENT_EXCHANGE = None


def exchange_snapshot() -> dict:
    with EXCHANGE_LOCK:
        return {
            "current": deepcopy(CURRENT_EXCHANGE),
            "last": deepcopy(LAST_EXCHANGE),
        }


def reset_exchange() -> None:
    global CURRENT_EXCHANGE, LAST_EXCHANGE
    with EXCHANGE_LOCK:
        CURRENT_EXCHANGE = None
        LAST_EXCHANGE = None


def explain(event: dict, analysis: dict) -> dict:
    profile = prompt_profiles.profile_for_event(event)
    reasoning_profile = profile["reasoning"]
    event_prompt = {"event_id": analysis["source_event_id"]}
    event_prompt.update(
        prompt_profiles.select_fields(event, reasoning_profile["event_fields"])
    )
    context = [
        prompt_profiles.select_fields(item, reasoning_profile["context_fields"])
        for item in analysis.get("context", [])
        if isinstance(item, dict)
    ]
    prompt = {
        "profile": prompt_profiles.profile_summary(profile),
        "task": reasoning_profile["task"],
        "rules": reasoning_profile["rules"],
        "event": event_prompt,
        "detector": {
            "score": analysis["anomaly_score"],
            "reasons": analysis["reasons"],
            "pattern_count": analysis["pattern_count"],
            "group_count": analysis["group_count"],
        },
        "context": context,
    }
    if analysis.get("system_one"):
        prompt["system_one_score"] = analysis["system_one"]
    schema = {
        "type": "object",
        "properties": {
            "cause": {"type": "string"},
            "fixes": {"type": "array", "items": {"type": "string"}},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
            "actionable": {
                "type": "boolean",
                "description": "True only when evidence supports a concrete operator remediation; false for normal, informational, no-fault, or monitor-only conclusions.",
            },
        },
        "required": ["cause", "fixes", "confidence", "actionable"],
    }
    query = {
        "model": MODEL,
        "stream": False,
        "think": False,
        "keep_alive": "10m",
        "format": schema,
        "options": {"temperature": 0.1, "num_predict": 2048},
        "messages": [
            {"role": "system", "content": reasoning_profile["system_prompt"]},
            {"role": "user", "content": json.dumps(prompt, separators=(",", ":"))},
        ],
    }
    begin_exchange(str(analysis.get("source_event_id", "")), query)
    request = Request(
        f"{OLLAMA_URL}/api/chat",
        data=json.dumps(query).encode(),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    envelope = None
    try:
        with urlopen(request, timeout=TIMEOUT) as response:
            envelope = json.load(response)
        parsed = json.loads(envelope.get("message", {}).get("content", ""))
        cause = str(parsed.get("cause", "")).strip()
        fixes = [
            str(item).strip()
            for item in parsed.get("fixes", [])
            if str(item).strip()
        ]
        confidence = max(0.0, min(1.0, float(parsed.get("confidence", 0.0))))
        actionable = parsed.get("actionable")
        if not isinstance(actionable, bool):
            raise ValueError("Ollama returned an invalid actionable decision")
        if not cause or not fixes:
            raise ValueError("Ollama returned an incomplete explanation")
    except Exception as error:
        finish_exchange(
            response=envelope,
            error=f"{type(error).__name__}: {error}",
        )
        raise
    finish_exchange(response=envelope)
    return {
        "cause": cause,
        "fixes": fixes,
        "confidence": confidence,
        "actionable": actionable,
    }
