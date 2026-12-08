#!/usr/bin/env python3
"""Poll multiple Redfish LogEntry collections and forward new events to Graylog."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sqlite3
import ssl
import threading
import time
from collections.abc import Sequence
from contextlib import asynccontextmanager
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

import uvicorn
from fastapi import Body, FastAPI, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from shared.graylog_client import post_gelf
from services.forwarder.application import (
    Application,
    event_gelf,
    load_applications,
    poll_application,
    read_source,
)
from services.forwarder.history import event_at_or_after, validate_history_policy
from services.forwarder.source_diagnostics import check_source_connection

DEVICES_FILE = Path(os.getenv("REDFISH_DEVICES_FILE", "/config/devices.json"))
POLL_SECONDS = max(0.1, float(os.getenv("POLL_INTERVAL_SECONDS", "10")))
TELEMETRY_SECONDS = max(10.0, float(os.getenv("TELEMETRY_INTERVAL_SECONDS", "60")))
STATE_PATH = Path(os.getenv("FORWARDER_STATE_PATH", "/data/forwarder.db"))
CONTROL_HOST = os.getenv("FORWARDER_CONTROL_HOST", "0.0.0.0")
CONTROL_PORT = int(os.getenv("FORWARDER_CONTROL_PORT", "8092"))

SYSLOG_LEVEL = {"critical": 2, "warning": 4, "ok": 6}
REDFISH_DATE_WITH_SPACE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)$"
)


@dataclass(frozen=True)
class Device:
    """Connection and identity settings for one management controller."""

    device_id: str
    name: str
    entries_url: str = ""
    service_root_url: str = ""
    username: str = ""
    password: str = ""
    manufacturer: str = ""
    model: str = ""
    verify_tls: bool = True
    ca_file: str = ""
    log_sources: tuple[str, ...] = ()
    telemetry_sources: tuple[tuple[str, str], ...] = ()
    history_mode: str = "new_only"
    history_since: str = ""

    @property
    def base_url(self) -> str:
        return self.service_root_url or self.entries_url


@dataclass(frozen=True)
class SourceSnapshot:
    """One validated source configuration loaded from devices.json."""

    signature: tuple[int, int] | None = None
    devices: tuple[Device, ...] = ()
    applications: tuple[Application, ...] = ()


LAST_TELEMETRY: dict[str, float] = {}
POLL_WAKE_EVENT = threading.Event()
INGESTION_ENABLED = threading.Event()
SOURCE_ACTIVITY: dict[str, deque] = defaultdict(lambda: deque(maxlen=100))
SOURCE_ACTIVITY_LOCK = threading.Lock()
POLLING_STATE_LOCK = threading.Lock()
POLLING_ERROR = ""


def record_activity(
    source_id: str,
    source_type: str,
    level: str,
    message: str,
    **details,
) -> None:
    """Keep a bounded, in-memory operational feed for each configured source."""
    event = {
        "id": time.time_ns(),
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "source_id": source_id,
        "source_type": source_type,
        "level": level,
        "message": message,
        "details": details,
    }
    with SOURCE_ACTIVITY_LOCK:
        SOURCE_ACTIVITY[source_id].append(event)


def source_activity(source_id: str, limit: int = 100) -> list[dict]:
    with SOURCE_ACTIVITY_LOCK:
        return list(reversed(SOURCE_ACTIVITY.get(source_id, ())))[
            : max(1, min(limit, 100))
        ]


def load_configured_sources() -> (
    tuple[list[Device], list[Application]]
):
    """Load and validate every configured ingestion adapter as one snapshot."""
    return (
        load_devices(),
        load_applications(DEVICES_FILE),
    )


def reload_sources_if_changed(
    config_signature: tuple[int, int] | None,
) -> SourceSnapshot | None:
    """Load and report a new source snapshot only when devices.json changes.

    All source types are loaded before anything is returned, so a validation
    failure cannot partially replace the caller's last known-good snapshot.
    """
    stat = DEVICES_FILE.stat()
    current_signature = (stat.st_mtime_ns, stat.st_size)
    if current_signature == config_signature:
        return None

    devices, applications = load_configured_sources()
    set_polling_error()
    print(
        "Source configuration loaded: "
        f"{len(devices)} Redfish, {len(applications)} application",
        flush=True,
    )
    for device in devices:
        record_activity(
            device.device_id, "redfish", "info", "Source configuration loaded"
        )
    for application in applications:
        record_activity(
            application.application_id,
            "application",
            "info",
            "Source configuration loaded",
        )
    return SourceSnapshot(
        current_signature,
        tuple(devices),
        tuple(applications),
    )


def set_polling_error(message: str = "") -> None:
    global POLLING_ERROR
    with POLLING_STATE_LOCK:
        POLLING_ERROR = message


def polling_error() -> str:
    with POLLING_STATE_LOCK:
        return POLLING_ERROR


class SourceControlRequest(BaseModel):
    source_id: str


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Start the polling worker when FastAPI starts the service."""
    threading.Thread(
        target=run_polling,
        name="forwarder-polling",
        daemon=True,
    ).start()
    yield


app = FastAPI(
    title="Log Forwarder",
    docs_url="/docs",
    redoc_url=None,
    lifespan=lifespan,
)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/ingestion-state")
def ingestion_state() -> dict:
    return {"running": INGESTION_ENABLED.is_set(), "error": polling_error()}


@app.post("/ingestion/start")
def start_ingestion():
    try:
        load_configured_sources()
    except Exception as error:
        message = f"Invalid source configuration: {type(error).__name__}: {error}"
        set_polling_error(message)
        return JSONResponse(
            status_code=422,
            content={"running": False, "error": message},
        )
    set_polling_error()
    INGESTION_ENABLED.set()
    POLL_WAKE_EVENT.set()
    return {"running": True}


@app.post("/ingestion/pause")
def pause_ingestion() -> dict:
    INGESTION_ENABLED.clear()
    POLL_WAKE_EVENT.set()
    return {"running": False}


@app.get("/activity")
def activity(
    source_id: str = Query(min_length=1),
    limit: int = Query(default=100, ge=1, le=100),
):
    source_id = source_id.strip()
    if not source_id:
        return JSONResponse(status_code=422, content={"error": "source_id is required"})
    return {"source_id": source_id, "items": source_activity(source_id, limit)}


@app.post("/poll-now", status_code=202)
def poll_now() -> dict:
    running = INGESTION_ENABLED.is_set()
    if running:
        POLL_WAKE_EVENT.set()
    return {"poll_triggered": running, "ingestion_running": running}


@app.post("/test-source")
def test_source(payload: SourceControlRequest = Body(...)):
    source_id = payload.source_id.strip()
    if not source_id:
        return JSONResponse(status_code=422, content={"error": "source_id is required"})
    try:
        return check_source_connection(source_id, DEVICES_FILE, _device, fetch_json)
    except ValueError as error:
        return JSONResponse(status_code=422, content={"error": str(error)})
    except Exception as error:
        return JSONResponse(
            status_code=500,
            content={"error": f"{type(error).__name__}: {error}"},
        )


def _secret(config: dict, value_key: str, env_key: str) -> str:
    """Resolve a credential directly or through the named environment variable."""
    environment_name = str(config.get(env_key) or "")
    if environment_name:
        return os.getenv(environment_name, "")
    return str(config.get(value_key) or "")


def _device(config: dict) -> Device:
    source_type = str(config.get("type") or "").strip().lower()
    if source_type != "redfish":
        raise ValueError(f"unsupported Redfish source type: {source_type!r}")
    device_id = str(config.get("id") or "").strip()
    entries_url = str(config.get("entries_url") or "").strip()
    service_root_url = str(config.get("service_root_url") or "").strip().rstrip("/")
    if not device_id:
        raise ValueError("every Redfish device requires a non-empty id")
    connection_url = service_root_url or entries_url
    parsed = urlparse(connection_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(
            f"device {device_id!r} requires a valid service_root_url or entries_url"
        )
    configured_logs = config.get("log_sources") or (
        [entries_url] if entries_url else []
    )
    configured_telemetry = config.get("telemetry_sources") or []
    if not isinstance(configured_logs, list) or not isinstance(
        configured_telemetry, list
    ):
        raise ValueError(f"device {device_id!r} sources must be lists")
    log_sources = tuple(
        urljoin(connection_url + "/", str(path)) for path in configured_logs
    )
    telemetry_sources = tuple(
        (
            urljoin(connection_url + "/", str(item.get("path") or "")),
            str(item.get("type") or "resource"),
        )
        for item in configured_telemetry
        if isinstance(item, dict) and item.get("path")
    )
    if not log_sources and not telemetry_sources:
        raise ValueError(
            f"device {device_id!r} requires at least one configured source"
        )
    history_mode, history_since = validate_history_policy(
        config.get("history_mode"), config.get("history_since")
    )
    return Device(
        device_id=device_id,
        name=str(config.get("name") or device_id),
        entries_url=entries_url,
        service_root_url=service_root_url,
        username=_secret(config, "username", "username_env"),
        password=_secret(config, "password", "password_env"),
        manufacturer=str(config.get("manufacturer") or ""),
        model=str(config.get("model") or ""),
        verify_tls=config.get("verify_tls", True) is not False,
        ca_file=str(config.get("ca_file") or ""),
        log_sources=log_sources,
        telemetry_sources=telemetry_sources,
        history_mode=history_mode,
        history_since=history_since,
    )


def load_devices(path: Path = DEVICES_FILE) -> list[Device]:
    """Load Redfish definitions, retaining the old single-device env fallback."""
    if path.is_file():
        content = path.read_text(encoding="utf-8").strip()
        if not content:
            return []
        document = json.loads(content)
        definitions = document.get("devices", [])
    else:
        definitions = [
            {
                "type": "redfish",
                "id": os.getenv("REDFISH_DEVICE_ID", "redfish-device"),
                "name": os.getenv("REDFISH_DEVICE_NAME", "Redfish device"),
                "entries_url": os.getenv(
                    "REDFISH_ENTRIES_URL",
                    "http://redfish-mock:8000/redfish/v1/Systems/1/LogServices/EventLog/Entries",
                ),
                "service_root_url": os.getenv("REDFISH_SERVICE_ROOT_URL", ""),
                "username": os.getenv("REDFISH_USERNAME", ""),
                "password": os.getenv("REDFISH_PASSWORD", ""),
            }
        ]
    if not isinstance(definitions, list):
        raise ValueError("Redfish device configuration must contain a devices list")
    if not all(isinstance(item, dict) for item in definitions):
        raise ValueError("every device configuration must be an object")
    redfish_definitions = [
        item
        for item in definitions
        if str(item.get("type") or "").strip().lower() == "redfish"
    ]
    devices = [_device(item) for item in redfish_definitions]
    identifiers = [device.device_id for device in devices]
    if len(identifiers) != len(set(identifiers)):
        raise ValueError("Redfish device ids must be unique")
    return devices


def tls_context(device: Device) -> ssl.SSLContext | None:
    if not device.base_url.lower().startswith("https://"):
        return None
    if not device.verify_tls:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        return context
    return ssl.create_default_context(cafile=device.ca_file or None)


def same_origin(base_url: str, candidate_url: str) -> bool:
    """Prevent credentials from following a Redfish link to another host."""
    base = urlparse(base_url)
    candidate = urlparse(candidate_url)
    return (base.scheme.lower(), base.netloc.lower()) == (
        candidate.scheme.lower(),
        candidate.netloc.lower(),
    )


def fetch_json(device: Device, url: str) -> dict:
    if not same_origin(device.base_url, url):
        raise ValueError(f"device {device.device_id!r} returned a cross-origin link")
    headers = {"Accept": "application/json"}
    if device.username:
        credentials = base64.b64encode(
            f"{device.username}:{device.password}".encode()
        ).decode()
        headers["Authorization"] = f"Basic {credentials}"
    with urlopen(
        Request(url, headers=headers), timeout=10, context=tls_context(device)
    ) as response:
        return json.load(response)


def fetch_collection(device: Device, collection_url: str) -> list[dict]:
    """Read every collection page and expand link-only Member objects."""
    entries: list[dict] = []
    url = collection_url
    while url:
        page = fetch_json(device, url)
        for member in page.get("Members", []):
            member_url = member.get("@odata.id") if isinstance(member, dict) else ""
            # Real BMCs may return only an @odata.id in a collection. The local
            # simulator returns expanded entries, so support both representations.
            if member_url and not any(
                key in member for key in ("Id", "Message", "MessageId", "Created")
            ):
                member = fetch_json(device, urljoin(url, member_url))
            if isinstance(member, dict):
                entries.append(member)
        next_link = page.get("Members@odata.nextLink")
        url = urljoin(url, next_link) if next_link else ""
    return entries


def normalize_redfish_date(value: object) -> str:
    """Convert vendor date-time separators to an ISO 8601-compatible form."""
    text = str(value or "").strip()
    match = REDFISH_DATE_WITH_SPACE.fullmatch(text)
    return f"{match.group(1)}T{match.group(2)}" if match else text


def fingerprint(entry: dict, device_id: str = "") -> str:
    """Create a stable identity that cannot collide between two devices."""
    stable_identity = {
        "device_id": device_id,
        "Id": entry.get("Id"),
        "Created": normalize_redfish_date(entry.get("Created")),
        "MessageId": entry.get("MessageId"),
        "Message": entry.get("Message"),
    }
    canonical = json.dumps(stable_identity, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def gelf_message(entry: dict, signature: str, device: Device) -> dict:
    """Translate a Redfish LogEntry and its source identity into GELF fields."""
    severity = str(entry.get("Severity", ""))
    return {
        "host": device.device_id,
        "short_message": entry.get("Message", "Redfish event"),
        "full_message": json.dumps(entry, separators=(",", ":")),
        "timestamp": time.time(),
        "level": SYSLOG_LEVEL.get(severity.lower(), 5),
        "_pipeline": "redfish_raw",
        "_source_type": "redfish",
        "_device_id": device.device_id,
        "_device_name": device.name,
        "_device_address": urlparse(device.base_url).hostname or "",
        "_manufacturer": device.manufacturer,
        "_model": device.model,
        "_event_fingerprint": signature,
        "_redfish_id": entry.get("Id", ""),
        "_event_created": normalize_redfish_date(entry.get("Created")),
        "_severity": severity,
        "_name": entry.get("Name", ""),
        "_message_id": entry.get("MessageId", ""),
        "_entry_type": entry.get("EntryType", ""),
        "_entry_code": entry.get("EntryCode", ""),
        "_sensor_type": entry.get("SensorType", ""),
        "_odata_id": entry.get("@odata.id", ""),
        "_raw_json": json.dumps(entry, separators=(",", ":")),
        "_source_kind": "log",
    }


def _resource_health(document: object, path: str = "resource") -> list[dict]:
    findings: list[dict] = []
    if isinstance(document, list):
        for index, item in enumerate(document):
            findings.extend(_resource_health(item, f"{path}[{index}]"))
        return findings
    if not isinstance(document, dict):
        return findings

    status = document.get("Status")
    if isinstance(status, dict):
        health = str(status.get("Health") or status.get("HealthRollup") or "")
        if health.lower() in {"warning", "critical"}:
            findings.append({"path": path, "kind": "health", "value": health})

    reading_fields = (
        "ReadingCelsius",
        "ReadingVolts",
        "ReadingAmps",
        "ReadingWatts",
        "Reading",
    )
    reading = next(
        (
            document.get(name)
            for name in reading_fields
            if isinstance(document.get(name), (int, float))
        ),
        None,
    )
    if reading is not None:
        thresholds = (
            ("UpperThresholdFatal", "critical", "upper"),
            ("UpperThresholdCritical", "critical", "upper"),
            ("UpperThresholdNonCritical", "warning", "upper"),
            ("LowerThresholdFatal", "critical", "lower"),
            ("LowerThresholdCritical", "critical", "lower"),
            ("LowerThresholdNonCritical", "warning", "lower"),
        )
        for field, severity, direction in thresholds:
            threshold = document.get(field)
            if not isinstance(threshold, (int, float)):
                continue
            breached = (
                reading >= threshold if direction == "upper" else reading <= threshold
            )
            if breached:
                findings.append(
                    {
                        "path": path,
                        "kind": field,
                        "value": reading,
                        "threshold": threshold,
                        "severity": severity,
                    }
                )
                break

    for name, value in document.items():
        if name not in {"Status", "Oem"}:
            findings.extend(_resource_health(value, f"{path}.{name}"))
    return findings


def telemetry_gelf(device: Device, url: str, category: str, document: dict) -> dict:
    status = document.get("Status") if isinstance(document.get("Status"), dict) else {}
    return {
        "host": device.device_id,
        "short_message": f"Telemetry: {device.name} {category} {document.get('Name') or document.get('Id') or url}",
        "timestamp": time.time(),
        "level": 6,
        "_pipeline": "redfish_telemetry",
        "_source_type": "redfish",
        "_source_kind": "telemetry",
        "_device_id": device.device_id,
        "_device_name": device.name,
        "_device_address": urlparse(device.base_url).hostname or "",
        "_manufacturer": device.manufacturer,
        "_model": device.model,
        "_resource_uri": url,
        "_resource_type": category,
        "_resource_name": str(document.get("Name") or document.get("Id") or ""),
        "_health": str(status.get("Health") or status.get("HealthRollup") or ""),
        "_state": str(status.get("State") or ""),
        "_sampled_at": datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z"),
        "_raw_json": json.dumps(document, separators=(",", ":")),
    }


def telemetry_alert_gelf(
    device: Device, url: str, category: str, document: dict, findings: list[dict]
) -> tuple[str, dict]:
    critical = any(
        item.get("severity") == "critical"
        or str(item.get("value", "")).lower() == "critical"
        for item in findings
    )
    signature = hashlib.sha256(
        json.dumps(
            {"device": device.device_id, "url": url, "findings": findings},
            sort_keys=True,
        ).encode()
    ).hexdigest()
    severity = "Critical" if critical else "Warning"
    message = f"{category.title()} telemetry reported {len(findings)} health or threshold issue(s)"
    entry = {
        "Id": f"telemetry-{signature[:16]}",
        "Created": datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z"),
        "Severity": severity,
        "Message": message,
        "MessageId": f"Telemetry.{category}.HealthAlert",
        "EntryType": "TelemetryAlert",
        "SensorType": category.title(),
        "@odata.id": url,
        "Oem": {"Collector": {"Findings": findings}},
    }
    payload = gelf_message(entry, signature, device)
    payload["_source_kind"] = "telemetry_alert"
    return signature, payload


def open_state() -> sqlite3.Connection:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    database = sqlite3.connect(STATE_PATH)
    database.execute(
        "CREATE TABLE IF NOT EXISTS forwarded "
        "(fingerprint TEXT PRIMARY KEY, forwarded_at TEXT DEFAULT CURRENT_TIMESTAMP)"
    )
    database.execute(
        "CREATE TABLE IF NOT EXISTS source_baselines "
        "(source_id TEXT PRIMARY KEY, history_since TEXT NOT NULL, "
        "initialized_at TEXT DEFAULT CURRENT_TIMESTAMP)"
    )
    database.commit()
    return database


def was_forwarded(database: sqlite3.Connection, signature: str) -> bool:
    return (
        database.execute(
            "SELECT 1 FROM forwarded WHERE fingerprint = ?", (signature,)
        ).fetchone()
        is not None
    )


def mark_forwarded(database: sqlite3.Connection, signature: str) -> None:
    database.execute(
        "INSERT OR IGNORE INTO forwarded (fingerprint) VALUES (?)", (signature,)
    )
    database.commit()


def post_if_new(database: sqlite3.Connection, signature: str, payload: dict) -> bool:
    """Post one GELF document and checkpoint it only after a successful send."""
    if was_forwarded(database, signature):
        return False
    post_gelf(payload)
    mark_forwarded(database, signature)
    return True


def history_allows(device: Device, entry: dict) -> bool:
    """Apply a device's backfill window without checkpointing skipped entries."""
    if device.history_mode != "since":
        return True
    created = normalize_redfish_date(entry.get("Created"))
    return event_at_or_after(created, device.history_since)


def baseline_existing_redfish_history(
    database: sqlite3.Connection, device: Device
) -> tuple[bool, int]:
    """Checkpoint everything visible when a start-fresh device is first polled."""
    if device.history_mode != "new_only":
        return False, 0
    row = database.execute(
        "SELECT history_since FROM source_baselines WHERE source_id = ?",
        (device.device_id,),
    ).fetchone()
    if row and row[0] == device.history_since:
        return False, 0

    signatures = {
        fingerprint(entry, device.device_id)
        for url in device.log_sources
        for entry in fetch_collection(device, url)
    }
    with database:
        database.executemany(
            "INSERT OR IGNORE INTO forwarded (fingerprint) VALUES (?)",
            [(signature,) for signature in signatures],
        )
        database.execute(
            "INSERT OR REPLACE INTO source_baselines "
            "(source_id, history_since, initialized_at) "
            "VALUES (?, ?, CURRENT_TIMESTAMP)",
            (device.device_id, device.history_since),
        )
    return True, len(signatures)


def baseline_existing_application_history(
    database: sqlite3.Connection, application: Application
) -> tuple[bool, int]:
    """Checkpoint records visible when an application is first enabled."""
    if application.history_mode != "new_only":
        return False, 0
    row = database.execute(
        "SELECT history_since FROM source_baselines WHERE source_id = ?",
        (application.application_id,),
    ).fetchone()
    if row and row[0] == application.history_since:
        return False, 0

    signatures = []
    for source in application.sources:
        for record in read_source(source):
            signature, _payload = event_gelf(application, source, record)
            signatures.append(signature)
    with database:
        database.executemany(
            "INSERT OR IGNORE INTO forwarded (fingerprint) VALUES (?)",
            [(signature,) for signature in signatures],
        )
        database.execute(
            "INSERT OR REPLACE INTO source_baselines "
            "(source_id, history_since, initialized_at) "
            "VALUES (?, ?, CURRENT_TIMESTAMP)",
            (application.application_id, application.history_since),
        )
    return True, len(signatures)


def poll_log_sources(
    database: sqlite3.Connection, device: Device, urls: tuple[str, ...]
) -> tuple[int, list[str]]:
    """Fetch and forward new log entries from each configured device log source."""

    # Count how many previously unseen entries are successfully sent to Graylog.
    forwarded = 0
    # Collect errors separately so one failed log source does not stop the others.
    failures: list[str] = []
    # A device may expose multiple Redfish log-entry collection URLs.
    for entries_url in urls:
        try:
            # Fetch all entries from this collection, including paginated results.
            for entry in fetch_collection(device, entries_url):
                # Skip entries outside the device's configured history window.
                if not history_allows(device, entry):
                    continue
                # Create a stable, device-specific ID used to detect duplicates.
                signature = fingerprint(entry, device.device_id)
                # Convert the Redfish entry into a GELF message for Graylog.
                payload = gelf_message(entry, signature, device)
                # Record which Redfish collection produced this entry.
                payload["_log_source_uri"] = entries_url

                # Send the entry only if its signature has not been recorded before.
                # The Boolean result becomes 1 when sent or 0 when already seen.
                forwarded += int(post_if_new(database, signature, payload))
        except Exception as error:
            # Record this source's error and continue polling the remaining URLs.
            failures.append(
                f"{urlparse(entries_url).path}: {type(error).__name__}: {error}"
            )

    # Return the number sent to Graylog and any source-specific error messages.
    return forwarded, failures


def poll_telemetry_sources(
    database: sqlite3.Connection, device: Device, sources: tuple[tuple[str, str], ...]
) -> tuple[int, int, list[str]]:
    samples = 0
    alerts = 0
    failures: list[str] = []
    bucket = int(time.time() // TELEMETRY_SECONDS)
    for url, category in sources:
        try:
            document = fetch_json(device, url)
            snapshot_signature = hashlib.sha256(
                f"telemetry:{device.device_id}:{url}:{bucket}".encode()
            ).hexdigest()
            samples += int(
                post_if_new(
                    database,
                    snapshot_signature,
                    telemetry_gelf(device, url, category, document),
                )
            )
            findings = _resource_health(document)
            if findings:
                alert_signature, payload = telemetry_alert_gelf(
                    device, url, category, document, findings
                )
                alerts += int(post_if_new(database, alert_signature, payload))
        except Exception as error:
            failure = f"{urlparse(url).path}: {type(error).__name__}: {error}"
            failures.append(failure)
            print(f"[{device.device_id}] telemetry source failed {failure}", flush=True)
    return samples, alerts, failures


def post_coverage(device: Device, status: str = "ok", error: str = "") -> None:
    post_gelf(
        {
            "host": device.device_id,
            "short_message": f"Redfish coverage: {device.name}",
            "timestamp": time.time(),
            "level": 6 if status == "ok" else 4,
            "_pipeline": "redfish_coverage",
            "_device_id": device.device_id,
            "_source_type": "redfish",
            "_device_name": device.name,
            "_manufacturer": device.manufacturer,
            "_model": device.model,
            "_status": status,
            "_log_source_count": len(device.log_sources),
            "_telemetry_source_count": len(device.telemetry_sources),
            "_log_sources_json": json.dumps(device.log_sources),
            "_telemetry_sources_json": json.dumps(device.telemetry_sources),
            "_error": error,
        }
    )


def poll_device(database: sqlite3.Connection, device: Device) -> tuple[int, list[str]]:
    """Poll one Redfish device and periodically publish its coverage status."""
    # New-only devices record their current entries once, before forwarding begins.
    baselined, baseline_count = baseline_existing_redfish_history(database, device)
    if baselined:
        record_activity(
            device.device_id,
            "redfish",
            "info",
            f"Start-fresh baseline created; skipped {baseline_count} existing event(s)",
            historical_events_skipped=baseline_count,
        )

    # Event logs are checked on every cycle; telemetry runs on its slower schedule.
    forwarded, failures = poll_log_sources(database, device, device.log_sources)
    now = time.time()
    telemetry_due = now - LAST_TELEMETRY.get(device.device_id, 0) >= TELEMETRY_SECONDS
    if not telemetry_due:
        # Report log failures immediately instead of waiting for the next coverage update.
        if failures:
            post_coverage(device, "degraded", "; ".join(failures))
        return forwarded, failures

    samples, alerts, telemetry_failures = poll_telemetry_sources(
        database, device, device.telemetry_sources
    )
    failures.extend(telemetry_failures)
    LAST_TELEMETRY[device.device_id] = now
    post_coverage(device, "degraded" if failures else "ok", "; ".join(failures))
    print(
        f"[{device.device_id}] coverage: {len(device.log_sources)} log source(s), "
        f"{len(device.telemetry_sources)} telemetry source(s); "
        f"sampled={samples}, alerts={alerts}",
        flush=True,
    )
    return forwarded, failures


def poll_redfish_sources(
    database: sqlite3.Connection,
    devices: Sequence[Device],
) -> None:
    """Poll every Redfish source without letting one failure stop the others."""
    for device in devices:
        try:
            forwarded, failures = poll_device(database, device)
            record_activity(
                device.device_id,
                "redfish",
                "warning" if failures else "success" if forwarded else "info",
                (
                    f"Poll completed; forwarded {forwarded} new event(s)"
                    if forwarded
                    else "Poll completed; no new events"
                ),
                forwarded=forwarded,
                failures=failures,
            )
            if forwarded:
                print(
                    f"[{device.device_id}] forwarded {forwarded} new event(s)",
                    flush=True,
                )
        except Exception as error:
            record_activity(
                device.device_id,
                "redfish",
                "error",
                "Poll failed",
                error=f"{type(error).__name__}: {error}",
            )
            print(
                f"[{device.device_id}] poll failed: "
                f"{type(error).__name__}: {error}",
                flush=True,
            )


def poll_application_sources(
    database: sqlite3.Connection,
    applications: Sequence[Application],
) -> None:
    """Baseline and poll each configured application source independently."""
    for application in applications:
        try:
            baselined, baseline_count = baseline_existing_application_history(
                database, application
            )
            if baselined:
                record_activity(
                    application.application_id,
                    "application",
                    "info",
                    f"Start-now baseline created; skipped {baseline_count} existing event(s)",
                    historical_events_skipped=baseline_count,
                )
            forwarded, failures = poll_application(database, application, post_if_new)
            record_activity(
                application.application_id,
                "application",
                "warning" if failures else "success" if forwarded else "info",
                (
                    f"Poll completed; forwarded {forwarded} new event(s)"
                    if forwarded
                    else "Poll completed; no new events"
                ),
                forwarded=forwarded,
                failures=failures,
            )
            if forwarded:
                print(
                    f"[{application.application_id}] forwarded {forwarded} new application event(s)",
                    flush=True,
                )
            for failure in failures:
                print(
                    f"[{application.application_id}] source failed {failure}",
                    flush=True,
                )
        except Exception as error:
            record_activity(
                application.application_id,
                "application",
                "error",
                "Poll failed",
                error=f"{type(error).__name__}: {error}",
            )
            print(
                f"[{application.application_id}] poll failed: "
                f"{type(error).__name__}: {error}",
                flush=True,
            )


def run_polling() -> None:
    # Main forwarding loop started by the FastAPI lifespan handler.
    # Keep the last configuration snapshot that loaded successfully.
    snapshot = SourceSnapshot()
    # Open the durable checkpoint database and initialize its core tables.
    database = open_state()
    while True:
        # The worker thread always exists, but only polls after an explicit start.
        if not INGESTION_ENABLED.is_set():
            # Start and pause requests wake this event immediately.
            POLL_WAKE_EVENT.wait()
            POLL_WAKE_EVENT.clear()
            continue

        # Reload source definitions only when the atomically saved config changes.
        # A failed reload leaves the last known-good snapshot active.
        try:
            updated = reload_sources_if_changed(snapshot.signature)
            if updated is not None:
                snapshot = updated
        except Exception as error:
            message = (
                f"Source configuration reload failed: {type(error).__name__}: {error}"
            )
            set_polling_error(message)
            suffix = (
                "retaining current sources"
                if snapshot.signature is not None
                else "no sources loaded"
            )
            print(f"{message}; {suffix}", flush=True)

        # Each source family owns its baseline, polling, and activity reporting.
        poll_redfish_sources(database, snapshot.devices)
        poll_application_sources(database, snapshot.applications)

        # Sleep until the normal interval expires or an API/config action asks
        # the worker to react immediately.
        POLL_WAKE_EVENT.wait(POLL_SECONDS)
        POLL_WAKE_EVENT.clear()


def run() -> None:
    uvicorn.run(app, host=CONTROL_HOST, port=CONTROL_PORT)


if __name__ == "__main__":
    run()
