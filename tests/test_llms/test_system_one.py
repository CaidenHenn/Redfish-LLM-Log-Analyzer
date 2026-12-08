"""Manual integration check for the System 1 Ollama scorer.

Run from the repository root with:
    python tests/test_llms/test_system_one.py

OLLAMA_URL may be set when Ollama is not listening on localhost:11434.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from services.llm_manager import system_one  # noqa: E402


EVENT = {
    "device_id": "example-redfish-device",
    "device_name": "Example Redfish Device",
    "severity": "Normal",
    "sensor_type": "Presence",
    "message_id": "BIOS_POST_CMPLT",
    "message": (
        "BIOS_POST_CMPLT: Presence sensor, Device Removed / Device Absent "
        "was asserted"
    ),
}

ANALYSIS = {
    "source_event_id": "manual-system-one-test",
    "anomaly_score": 0.75,
    "reasons": ["repeated_pattern", "group_burst"],
    "pattern_count": 7,
    "group_count": 7,
    "context": [
        {
            "severity": "Normal",
            "sensor_type": "Presence",
            "message_id": "BIOS_POST_CMPLT",
            "message": (
                "BIOS_POST_CMPLT: Presence sensor, Device Inserted / "
                "Device Present was asserted"
            ),
        },
        {
            "severity": "Informational",
            "sensor_type": "Platform",
            "message_id": "LED_HLTH_STATUS",
            "message": "LED_HLTH_STATUS: Platform sensor, AMBER was asserted",
        },
    ],
}


def run() -> dict:
    system_one.OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    result = system_one.score_candidate(EVENT, ANALYSIS)

    required = {"model", "anomaly_score", "is_anomaly", "confidence", "reasons"}
    missing = required.difference(result)
    if missing:
        raise AssertionError(f"System 1 response is missing: {', '.join(sorted(missing))}")
    if not 0 <= result["anomaly_score"] <= 1:
        raise AssertionError("anomaly_score must be between 0 and 1")
    if not 0 <= result["confidence"] <= 1:
        raise AssertionError("confidence must be between 0 and 1")

    print(json.dumps(result, indent=2))
    return result


if __name__ == "__main__":
    try:
        run()
    except HTTPError as error:
        detail = error.read().decode(errors="replace")
        raise SystemExit(f"Ollama returned HTTP {error.code}: {detail}") from error
    except URLError as error:
        raise SystemExit(f"Could not connect to Ollama: {error.reason}") from error
