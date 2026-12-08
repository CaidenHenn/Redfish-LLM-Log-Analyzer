"""Collect generic application events and normalize them for Graylog.

The module is intentionally split into five stages:

1. Parse ``type: application`` entries from ``devices.json``.
2. Read records from a file, HTTP endpoint, or SQLite table.
3. Map source-specific fields into the shared application event shape.
4. Build a stable fingerprint and GELF payload.
5. Forward unseen records through the caller's deduplication function.

Transport-specific code stays in the ``*_records`` functions. Adding another
transport should not require changes to event normalization or LLM prompting.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from urllib.request import Request, urlopen

from services.forwarder.history import event_at_or_after, validate_history_policy


# ---------------------------------------------------------------------------
# Configuration model and shared constants
# ---------------------------------------------------------------------------


IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
DEFAULT_FIELDS = {
    "id": "id",
    "timestamp": "timestamp",
    "severity": "severity",
    "message": "message",
    "category": "category",
    "event_type": "type",
}
SEVERITY = {
    "trace": ("OK", 7), "debug": ("OK", 7), "info": ("OK", 6),
    "notice": ("OK", 5), "ok": ("OK", 6), "normal": ("OK", 6),
    "warn": ("Warning", 4), "warning": ("Warning", 4),
    "error": ("Critical", 3), "critical": ("Critical", 2),
    "fatal": ("Critical", 2), "emergency": ("Critical", 0),
}
MAX_MESSAGE_CHARS = max(
    256, int(os.getenv("APPLICATION_MAX_MESSAGE_CHARS", "4096"))
)
MAX_RAW_CHARS = max(
    1024, int(os.getenv("APPLICATION_MAX_RAW_CHARS", "20000"))
)


@dataclass(frozen=True)
class ApplicationSource:
    """One configured input belonging to an application."""

    source_id: str
    source_type: str
    config: dict


@dataclass(frozen=True)
class Application:
    """An application identity plus its inputs and default field mapping."""

    application_id: str
    name: str
    sources: tuple[ApplicationSource, ...]
    field_map: dict
    history_mode: str = "new_only"
    history_since: str = ""


# ---------------------------------------------------------------------------
# Configuration loading and validation
# ---------------------------------------------------------------------------


def load_applications(path: Path) -> list[Application]:
    """Load top-level entries explicitly marked ``type: application``."""
    if not path.is_file():
        return []
    content = path.read_text(encoding="utf-8").strip()
    if not content:
        return []
    document = json.loads(content)
    definitions = document.get("devices", [])
    if not isinstance(definitions, list):
        raise ValueError("device configuration must contain a devices list")
    applications = []
    for definition in definitions:
        if not isinstance(definition, dict):
            raise ValueError("every device configuration must be an object")
        if str(definition.get("type") or "").strip().lower() != "application":
            continue
        application_id = str(definition.get("id") or "").strip()
        if not application_id:
            raise ValueError("every application requires a non-empty id")
        configured_sources = definition.get("sources")
        if not isinstance(configured_sources, list) or not configured_sources:
            raise ValueError(f"application {application_id!r} requires a non-empty sources list")
        sources = []
        for index, value in enumerate(configured_sources):
            if not isinstance(value, dict):
                raise ValueError(f"application {application_id!r} source {index} must be an object")
            source_type = str(value.get("type") or "").strip().lower()
            if source_type not in {"file", "http", "database"}:
                raise ValueError(
                    f"application {application_id!r} source {index} has unsupported type {source_type!r}"
                )
            source_id = str(value.get("id") or f"{source_type}-{index + 1}").strip()
            sources.append(ApplicationSource(source_id, source_type, value))
        field_map = {**DEFAULT_FIELDS, **(definition.get("field_map") or {})}
        history_mode, history_since = validate_history_policy(
            definition.get("history_mode"), definition.get("history_since")
        )
        applications.append(Application(
            application_id, str(definition.get("name") or application_id),
            tuple(sources), field_map,
            history_mode, history_since,
        ))
    identifiers = [item.application_id for item in applications]
    if len(identifiers) != len(set(identifiers)):
        raise ValueError("application ids must be unique")
    return applications


# ---------------------------------------------------------------------------
# Shared record extraction helpers
# ---------------------------------------------------------------------------


def _nested(value: object, path: str) -> object:
    """Read a dot-separated path such as ``payload.events`` from a mapping."""
    current = value
    for part in path.split(".") if path else []:
        if isinstance(current, dict):
            current = current.get(part)
        else:
            return None
    return current


def _records(value: object, records_path: str = "") -> list[dict]:
    """Convert one object or an array of objects into a record list."""
    selected = _nested(value, records_path) if records_path else value
    if isinstance(selected, dict):
        return [selected]
    if isinstance(selected, list):
        return [item for item in selected if isinstance(item, dict)]
    raise ValueError("source response did not contain an object or list of objects")


# ---------------------------------------------------------------------------
# Transport readers
# ---------------------------------------------------------------------------


def _file_records(config: dict) -> list[dict]:
    """Read JSON, JSONL, or plain-text lines from a mounted log file."""
    path = Path(str(config.get("path") or ""))
    if not path.is_file():
        raise ValueError(f"log file does not exist: {path}")
    log_format = str(config.get("format") or "auto").lower()
    limit = max(1, int(config.get("max_records") or 1000))
    if log_format == "json" or (
        log_format == "auto" and path.suffix.lower() == ".json"
    ):
        value = json.loads(path.read_text(encoding="utf-8"))
        records_path = str(config.get("records_path") or "")
        return _records(value, records_path)[-limit:]
    recent: deque[dict] = deque(maxlen=limit)
    with path.open(encoding=str(config.get("encoding") or "utf-8"), errors="replace") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                value = {"message": line.rstrip("\r\n"), "line": line_number}
            if isinstance(value, dict):
                recent.append(value)
    return list(recent)


def _http_records(config: dict) -> list[dict]:
    """Fetch JSON records from one HTTP endpoint."""
    url = str(config.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        raise ValueError("HTTP application source requires an http:// or https:// URL")
    headers = {str(key): str(value) for key, value in (config.get("headers") or {}).items()}
    headers_env = str(config.get("headers_env") or "")
    if headers_env and os.getenv(headers_env):
        headers.update(json.loads(os.environ[headers_env]))
    headers.setdefault("Accept", "application/json")
    timeout = float(config.get("timeout_seconds") or 10)
    with urlopen(Request(url, headers=headers), timeout=timeout) as response:
        value = json.load(response)
    limit = max(1, int(config.get("max_records") or 1000))
    return _records(value, str(config.get("records_path") or ""))[-limit:]


def _database_records(config: dict) -> list[dict]:
    """Read the newest rows from a SQLite table through a read-only connection."""
    if str(config.get("driver") or "sqlite").lower() != "sqlite":
        raise ValueError("only the sqlite database driver is currently available")
    path = Path(str(config.get("path") or ""))
    table = str(config.get("table") or "")
    order_column = str(config.get("order_column") or config.get("id_column") or "id")
    if not path.is_file():
        raise ValueError(f"SQLite database does not exist: {path}")
    if not IDENTIFIER.fullmatch(table) or not IDENTIFIER.fullmatch(order_column):
        raise ValueError("database table and order column must be simple SQL identifiers")
    limit = max(1, min(10000, int(config.get("max_records") or 1000)))
    database = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    database.row_factory = sqlite3.Row
    try:
        rows = database.execute(
            f'SELECT * FROM "{table}" ORDER BY "{order_column}" DESC LIMIT ?', (limit,)
        ).fetchall()
        return [dict(row) for row in reversed(rows)]
    finally:
        database.close()


def read_source(source: ApplicationSource) -> list[dict]:
    """Dispatch a configured source to its transport reader."""
    if source.source_type == "file":
        return _file_records(source.config)
    if source.source_type == "http":
        return _http_records(source.config)
    return _database_records(source.config)


# ---------------------------------------------------------------------------
# Normalization and GELF output
# ---------------------------------------------------------------------------


def _field(record: dict, mapping: dict, name: str, *fallbacks: str) -> object:
    """Resolve a mapped field and then try common unconfigured aliases."""
    configured = str(mapping.get(name) or "")
    value = _nested(record, configured) if configured else None
    if value not in (None, ""):
        return value
    return next((record[key] for key in fallbacks if record.get(key) not in (None, "")), "")


def _preview(value: str, limit: int) -> tuple[str, bool]:
    """Bound a GELF text field while making truncation explicit."""
    if len(value) <= limit:
        return value, False
    marker = f"\n...[truncated {len(value) - limit} characters]"
    return value[:limit] + marker, True


def event_gelf(
    application: Application,
    source: ApplicationSource,
    record: dict,
    *,
    event_source_type: str = "application",
) -> tuple[str, dict]:
    """Normalize one source record and return its fingerprint and GELF payload."""
    mapping = {**application.field_map, **(source.config.get("field_map") or {})}
    event_id = str(_field(record, mapping, "id", "event_id", "uuid"))
    created = str(_field(record, mapping, "timestamp", "time", "created", "date"))
    message = str(
        _field(record, mapping, "message", "msg", "event", "description")
        or "Application event"
    )
    message, message_truncated = _preview(message, MAX_MESSAGE_CHARS)
    category = str(_field(record, mapping, "category", "logger", "component", "service"))
    event_type = str(_field(record, mapping, "event_type", "event_type", "name"))
    raw_severity = str(_field(record, mapping, "severity", "level", "log_level"))
    severity, level = SEVERITY.get(raw_severity.lower(), (raw_severity or "Unknown", 5))
    identity = {"application": application.application_id, "source": source.source_id}
    identity["id" if event_id else "record"] = event_id or record
    signature = hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()
    pattern = event_type or category or "application.event"
    complete_raw_json = json.dumps(record, separators=(",", ":"), default=str)
    raw_sha256 = hashlib.sha256(complete_raw_json.encode()).hexdigest()
    raw_json, raw_truncated = _preview(complete_raw_json, MAX_RAW_CHARS)
    return signature, {
        "host": application.application_id,
        "short_message": message,
        "full_message": message,
        "timestamp": time.time(),
        "level": level,
        "_pipeline": f"{event_source_type}_raw",
        "_source_type": event_source_type,
        "_source_kind": source.source_type,
        "_source_name": source.source_id,
        "_device_id": application.application_id,
        "_device_name": application.name,
        "_event_fingerprint": signature,
        "_event_created": created,
        "_severity": severity,
        "_message_id": pattern,
        "_entry_type": event_type or category or "Application",
        "_sensor_type": category or event_type or "Application",
        "_name": event_type or category,
        "_category": category,
        "_details": raw_json,
        "_raw_json": "",
        "_message_truncated": str(message_truncated).lower(),
        "_raw_truncated": str(raw_truncated).lower(),
        "_raw_sha256": raw_sha256,
        "_raw_size": len(complete_raw_json.encode()),
    }


# ---------------------------------------------------------------------------
# Poll orchestration
# ---------------------------------------------------------------------------


def poll_application(
    database: sqlite3.Connection,
    application: Application,
    post_if_new,
) -> tuple[int, list[str]]:
    """Poll every source independently so one failure does not block the rest."""
    forwarded = 0
    failures = []
    for source in application.sources:
        try:
            for record in read_source(source):
                signature, payload = event_gelf(application, source, record)
                if not history_allows(application, payload):
                    continue
                forwarded += int(post_if_new(database, signature, payload))
        except Exception as error:
            failures.append(f"{source.source_id}: {type(error).__name__}: {error}")
    return forwarded, failures


def history_allows(application: Application, payload: dict) -> bool:
    """Apply an explicitly selected application-history window."""
    if application.history_mode in {"all", "new_only"}:
        return True
    return event_at_or_after(payload.get("_event_created"), application.history_since)
