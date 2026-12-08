"""Validation and atomic persistence for dashboard source configuration."""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse


SOURCES_CONFIG_FILE = Path(
    os.getenv(
        "SOURCES_CONFIG_FILE",
        os.getenv("REDFISH_DEVICES_FILE", "/config/devices.json"),
    )
)
REDACTED = "__redacted__"
SECRET_KEYS = {"password", "headers"}


def redact_secrets(value):
    if isinstance(value, list):
        return [redact_secrets(item) for item in value]
    if isinstance(value, dict):
        return {
            key: REDACTED if key in SECRET_KEYS and item else redact_secrets(item)
            for key, item in value.items()
        }
    return value


def restore_secrets(value, previous):
    """Keep stored secrets when the browser sends their redaction marker back."""
    if value == REDACTED:
        return previous
    if isinstance(value, list):
        old_items = previous if isinstance(previous, list) else []
        old_by_id = {
            item.get("id"): item
            for item in old_items
            if isinstance(item, dict) and item.get("id")
        }
        return [
            restore_secrets(
                item,
                old_by_id.get(item.get("id"))
                if isinstance(item, dict) and item.get("id")
                else old_items[index]
                if index < len(old_items)
                else None,
            )
            for index, item in enumerate(value)
        ]
    if isinstance(value, dict):
        old_items = previous if isinstance(previous, dict) else {}
        return {
            key: restore_secrets(item, old_items.get(key))
            for key, item in value.items()
        }
    return value


def load_sources_config(path: Path = SOURCES_CONFIG_FILE) -> dict:
    if not path.is_file():
        return {"devices": []}
    content = path.read_text(encoding="utf-8").strip()
    if not content:
        return {"devices": []}
    document = json.loads(content)
    validate_sources_config(document)
    return document


def _valid_http_url(value: object) -> bool:
    parsed = urlparse(str(value or ""))
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def validate_sources_config(document: object) -> None:
    if not isinstance(document, dict) or not isinstance(document.get("devices"), list):
        raise ValueError("configuration must contain a devices array")
    identifiers = []
    for index, item in enumerate(document["devices"]):
        label = f"source {index + 1}"
        if not isinstance(item, dict):
            raise ValueError(f"{label} must be an object")
        source_type = str(item.get("type") or "").strip().lower()
        source_id = str(item.get("id") or "").strip()
        if source_type not in {"application", "redfish"}:
            raise ValueError(f"{label} has unsupported type {source_type!r}")
        if not source_id or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._-]*", source_id
        ):
            raise ValueError(
                f"{label} requires an id using letters, numbers, dot, dash, or underscore"
            )
        identifiers.append(source_id)
        history_mode = str(item.get("history_mode") or "new_only")
        if history_mode not in {"new_only", "all", "since"}:
            raise ValueError(f"source {source_id!r} has an invalid history policy")
        if history_mode == "since" and not str(item.get("history_since") or ""):
            raise ValueError(f"source {source_id!r} requires a history start date")
        if source_type == "application":
            inputs = item.get("sources")
            if not isinstance(inputs, list) or not inputs:
                raise ValueError(
                    f"application {source_id!r} requires at least one input"
                )
            for source_index, source in enumerate(inputs):
                if not isinstance(source, dict):
                    raise ValueError(
                        f"application {source_id!r} input {source_index + 1} must be an object"
                    )
                kind = str(source.get("type") or "").lower()
                required = {"file": "path", "http": "url", "database": "path"}.get(
                    kind
                )
                if not required:
                    raise ValueError(
                        f"application {source_id!r} has unsupported input type {kind!r}"
                    )
                if not str(source.get(required) or "").strip():
                    raise ValueError(
                        f"application {source_id!r} {kind} input requires {required}"
                    )
                if kind == "http" and not _valid_http_url(source.get("url")):
                    raise ValueError(
                        f"application {source_id!r} HTTP input requires a valid URL"
                    )
                if kind == "database" and not str(source.get("table") or "").strip():
                    raise ValueError(
                        f"application {source_id!r} database input requires table"
                    )
        elif source_type == "redfish":
            connection = item.get("service_root_url") or item.get("entries_url")
            if not _valid_http_url(connection):
                raise ValueError(
                    f"Redfish device {source_id!r} requires a valid service root URL"
                )
            if not (
                item.get("log_sources")
                or item.get("telemetry_sources")
                or item.get("entries_url")
            ):
                raise ValueError(
                    f"Redfish device {source_id!r} requires at least one collection"
                )
    if len(identifiers) != len(set(identifiers)):
        raise ValueError("source ids must be unique")


def save_sources_config(
    document: dict,
    path: Path = SOURCES_CONFIG_FILE,
) -> dict:
    previous = load_sources_config(path) if path.is_file() else {"devices": []}
    restored = restore_secrets(document, previous)
    for item in restored.get("devices", []):
        if isinstance(item, dict):
            mode = str(item.get("history_mode") or "new_only")
            item["history_mode"] = mode
            if mode == "all":
                item.pop("history_since", None)
            elif mode == "new_only" and not item.get("history_since"):
                item["history_since"] = datetime.now(timezone.utc).isoformat(
                    timespec="seconds"
                ).replace("+00:00", "Z")
    validate_sources_config(restored)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(restored, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)
    return redact_secrets(restored)
