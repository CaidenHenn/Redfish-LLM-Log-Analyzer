"""Optional system 1 memory optimization rule driven by analyzer and reasoning backlogs."""

from __future__ import annotations

import json
import os
import socket
import threading
from copy import deepcopy
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from services.llm_manager import state, system_one


OLLAMA_URL = os.getenv("OLLAMA_URL", "http://ollama:11434").rstrip("/")
ANALYZER_URL = os.getenv("ANALYZER_URL", "http://analyzer:8091").rstrip("/")
OLLAMA_TIMEOUT = max(1.0, float(os.getenv("OLLAMA_TIMEOUT_SECONDS", "180")))
OPTIMIZATION_ERRORS = (
    HTTPError,
    URLError,
    TimeoutError,
    socket.timeout,
    json.JSONDecodeError,
    ValueError,
    TypeError,
)

STATE_LOCK = threading.Lock()
RUNTIME_STATE = {
    "active": False,
    "system_entries": 0,
    "decision_backlog": 0,
    "last_unloaded_at": "",
    "error": "",
}


def settings() -> dict:
    return state.optimization_settings()


def update_settings(payload: dict) -> dict:
    current = settings()
    enabled = payload.get("enabled", current["enabled"])
    high = int(payload.get("high_threshold", current["high_threshold"]))
    low = int(payload.get("low_threshold", current["low_threshold"]))
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be a boolean")
    if high < 2 or high > 10000:
        raise ValueError("high_threshold must be between 2 and 10000")
    if low < 0 or low >= high:
        raise ValueError(
            "low_threshold must be non-negative and lower than high_threshold"
        )
    state.save_optimization_settings(enabled=enabled, high=high, low=low)
    evaluate()
    return snapshot()


def _decision_backlog() -> int:
    return state.decision_backlog()


def _system_entries() -> int:
    request = Request(f"{ANALYZER_URL}/status", headers={"Accept": "application/json"})
    with urlopen(request, timeout=5) as response:
        status = json.load(response)
    return int(status.get("pending_scoring", 0))


def unload_system_one_model() -> None:
    body = json.dumps(
        {"model": system_one.MODEL, "stream": False, "keep_alive": 0}
    ).encode()
    request = Request(
        f"{OLLAMA_URL}/api/generate",
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=OLLAMA_TIMEOUT) as response:
        response.read()


def evaluate() -> dict:
    config = settings()
    if not config["enabled"]:
        with STATE_LOCK:
            RUNTIME_STATE["active"] = False
    try:
        system_entries = _system_entries()
        decision_backlog = _decision_backlog()
        with STATE_LOCK:
            active = bool(RUNTIME_STATE["active"])
        should_pause = (
            config["enabled"]
            and decision_backlog > config["high_threshold"]
            and decision_backlog > system_entries
        )
        should_resume = (
            not config["enabled"]
            or decision_backlog <= config["low_threshold"]
        )
        unloaded_at = ""
        if not active and should_pause:
            unload_system_one_model()
            active = True
            unloaded_at = state.utc_now()
        elif active and should_resume:
            active = False
        with STATE_LOCK:
            RUNTIME_STATE.update({
                "active": active,
                "system_entries": system_entries,
                "decision_backlog": decision_backlog,
                "last_unloaded_at": unloaded_at or RUNTIME_STATE["last_unloaded_at"],
                "error": "",
            })
    except OPTIMIZATION_ERRORS as error:
        with STATE_LOCK:
            RUNTIME_STATE["error"] = f"{type(error).__name__}: {error}"
    return snapshot()


def snapshot() -> dict:
    with STATE_LOCK:
        runtime = deepcopy(RUNTIME_STATE)
    return {**settings(), **runtime, "system_one_model": system_one.MODEL}


def system_one_is_paused() -> bool:
    with STATE_LOCK:
        return bool(RUNTIME_STATE["active"])


def loop(stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        evaluate()
        stop_event.wait(1.0)
