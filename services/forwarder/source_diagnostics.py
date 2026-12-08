"""Non-destructive connection checks used by the dashboard's source tester."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from services.forwarder.application import load_applications, read_source


def _run_check(name: str, target: str, operation: Callable[[], object]) -> dict:
    """Run one connection check and return its result instead of raising."""
    started = time.monotonic()
    try:
        detail = operation()
        return {
            "name": name,
            "target": target,
            "ok": True,
            "detail": str(detail),
            "duration_ms": round((time.monotonic() - started) * 1000),
        }
    except Exception as error:
        return {
            "name": name,
            "target": target,
            "ok": False,
            "detail": f"{type(error).__name__}: {error}",
            "duration_ms": round((time.monotonic() - started) * 1000),
        }


def _redfish_collection_detail(payload: dict) -> str:
    members = payload.get("Members")
    if isinstance(members, list):
        return f"Collection returned {len(members)} member(s)"
    return f"HTTP JSON object with {len(payload)} fields"


def check_source_connection(
    source_id: str,
    devices_file: Path,
    build_redfish_device: Callable[[dict], Any],
    fetch_redfish_json: Callable[[Any, str], dict],
) -> dict:
    """Read configured endpoints without forwarding or changing checkpoints."""
    started = time.monotonic()
    document = json.loads(devices_file.read_text(encoding="utf-8"))
    definition = next(
        (
            item
            for item in document.get("devices", [])
            if str(item.get("id") or "") == source_id
        ),
        None,
    )
    if not definition:
        raise ValueError(f"source {source_id!r} is not saved in devices.json")

    source_type = str(definition.get("type") or "").lower()
    checks: list[dict] = []
    if source_type == "redfish":
        device = build_redfish_device(definition)
        if device.service_root_url:
            checks.append(
                _run_check(
                    "Service root",
                    device.service_root_url,
                    lambda: (
                        "HTTP JSON object with "
                        f"{len(fetch_redfish_json(device, device.service_root_url))} fields"
                    ),
                )
            )
        for url in device.log_sources:
            checks.append(
                _run_check(
                    "Log collection",
                    url,
                    lambda url=url: _redfish_collection_detail(
                        fetch_redfish_json(device, url)
                    ),
                )
            )
        for url, category in device.telemetry_sources:
            checks.append(
                _run_check(
                    f"Telemetry ({category})",
                    url,
                    lambda url=url: (
                        "HTTP JSON object with "
                        f"{len(fetch_redfish_json(device, url))} fields"
                    ),
                )
            )
    elif source_type == "application":
        application = next(
            item
            for item in load_applications(devices_file)
            if item.application_id == source_id
        )
        for source in application.sources:
            target = str(
                source.config.get("url")
                or source.config.get("path")
                or source.source_id
            )
            checks.append(
                _run_check(
                    f"{source.source_type.title()} input",
                    target,
                    lambda source=source: f"Read {len(read_source(source))} record(s)",
                )
            )
    else:
        raise ValueError(f"unsupported source type {source_type!r}")

    return {
        "source_id": source_id,
        "source_type": source_type,
        "ok": bool(checks) and all(check["ok"] for check in checks),
        "checks": checks,
        "duration_ms": round((time.monotonic() - started) * 1000),
    }
