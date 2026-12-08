#!/usr/bin/env python3
"""Dependency-free Redfish event-log simulator.

The service exposes one mutable event log through both common Redfish paths:

* ``/redfish/v1/Systems/1/LogServices/EventLog``
* ``/redfish/v1/Managers/BMC/LogServices/SEL``

It supports service discovery, paginated LogEntry collections, Basic auth,
ClearLog, and test-only reset/injection endpoints.  ``forwarder.py`` polls the
LogEntry collection and publishes new records to Graylog; this module knows
nothing about Graylog or the later analysis pipeline.
"""

from __future__ import annotations

import base64
import json
import os
import threading
from copy import deepcopy
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse


# ---------------------------------------------------------------------------
# Runtime configuration
# ---------------------------------------------------------------------------

HOST = os.getenv("REDFISH_HOST", "0.0.0.0")
PORT = int(os.getenv("REDFISH_PORT", "8000"))
USERNAME = os.getenv("REDFISH_USERNAME", "simulator")
PASSWORD = os.getenv("REDFISH_PASSWORD", "")
REQUIRE_AUTH = os.getenv("REDFISH_REQUIRE_AUTH", "false").lower() in {"1", "true", "yes"}
DEFAULT_PAGE_SIZE = max(1, int(os.getenv("REDFISH_PAGE_SIZE", "3")))

# ---------------------------------------------------------------------------
# Redfish routes
# ---------------------------------------------------------------------------

SERVICE_ROOT_PATH = "/redfish/v1"
SYSTEM_PATH = f"{SERVICE_ROOT_PATH}/Systems/1"
SYSTEM_LOG_PATH = f"{SYSTEM_PATH}/LogServices/EventLog"
SYSTEM_ENTRIES_PATH = f"{SYSTEM_LOG_PATH}/Entries"
MANAGER_PATH = f"{SERVICE_ROOT_PATH}/Managers/BMC"
MANAGER_LOG_PATH = f"{MANAGER_PATH}/LogServices/SEL"
MANAGER_ENTRIES_PATH = f"{MANAGER_LOG_PATH}/Entries"

ENTRY_COLLECTION_PATHS = {SYSTEM_ENTRIES_PATH, MANAGER_ENTRIES_PATH}
CLEAR_LOG_PATHS = {
    f"{SYSTEM_LOG_PATH}/Actions/LogService.ClearLog",
    f"{MANAGER_LOG_PATH}/Actions/LogService.ClearLog",
}


# ---------------------------------------------------------------------------
# Deterministic sample data
# ---------------------------------------------------------------------------


SEED_ENTRIES = [
    {
        "Id": "1",
        "Name": "Power supply warning",
        "EntryType": "Event",
        "Severity": "Warning",
        "Created": "2026-11-12T14:00:01Z",
        "Message": "Power Supply 2 input voltage is outside the normal range.",
        "MessageId": "Base.1.18.PowerSupplyVoltageOutOfRange",
        "MessageArgs": ["2"],
        "EntryCode": "Assert",
        "SensorType": "PowerSupply",
        "SensorNumber": 2,
        "Oem": {"Simulator": {"Raw": "PSU2: VIN_LOW", "Facility": "hardware"}},
    },
    {
        "Id": "2",
        "Name": "Thermal event",
        "EntryType": "Event",
        "Severity": "Critical",
        "Created": "2026-11-12T14:03:17Z",
        "Message": "CPU 1 temperature exceeded the upper critical threshold.",
        "MessageId": "Base.1.18.TemperatureAboveUpperCritical",
        "MessageArgs": ["CPU 1", "92", "90"],
        "EntryCode": "Assert",
        "SensorType": "Temperature",
        "SensorNumber": 1,
        "Oem": {"Simulator": {"Raw": "CPU1_TEMP=92C", "Facility": "thermal"}},
    },
    {
        "Id": "3",
        "Name": "Login succeeded",
        "EntryType": "Event",
        "Severity": "OK",
        "Created": "2026-11-12T14:04:52Z",
        "Message": "A management user logged in successfully.",
        "MessageId": "Security.1.0.LoginSuccess",
        "MessageArgs": ["admin", "192.0.2.44"],
        "EntryCode": "Assert",
        "SensorType": "Security",
        "Oem": {"Simulator": {"Raw": "LOGIN admin FROM 192.0.2.44", "Facility": "audit"}},
    },
    {
        "Id": "4",
        "Name": "Drive predictive failure",
        "EntryType": "Event",
        "Severity": "Warning",
        "Created": "2026-11-12T14:08:09Z",
        "Message": "Drive Bay 4 reports a predictive failure.",
        "MessageId": "Storage.1.16.DrivePredictiveFailure",
        "MessageArgs": ["4"],
        "EntryCode": "Assert",
        "SensorType": "DriveSlot",
        "SensorNumber": 4,
        "Oem": {"Simulator": {"Raw": "SMART PREDICTIVE_FAILURE SLOT=4", "Facility": "storage"}},
    },
    {
        "Id": "5",
        "Name": "Network link down",
        "EntryType": "Event",
        "Severity": "Warning",
        "Created": "2026-11-12T14:11:33Z",
        "Message": "Network adapter port 1 link is down.",
        "MessageId": "NetworkDevice.1.0.LinkDown",
        "MessageArgs": ["1"],
        "EntryCode": "Assert",
        "SensorType": "Network",
        "SensorNumber": 1,
        "Oem": {"Simulator": {"Raw": "LINK_DOWN eno1", "Facility": "network"}},
    },
    {
        "Id": "6",
        "Name": "Thermal event cleared",
        "EntryType": "Event",
        "Severity": "OK",
        "Created": "2026-11-12T14:13:48Z",
        "Message": "CPU 1 temperature returned to the normal range.",
        "MessageId": "Base.1.18.TemperatureNormal",
        "MessageArgs": ["CPU 1", "71"],
        "EntryCode": "Deassert",
        "SensorType": "Temperature",
        "SensorNumber": 1,
        "Oem": {"Simulator": {"Raw": "CPU1_TEMP=71C", "Facility": "thermal"}},
    },
]

ENTRY_LOCK = threading.RLock()
ENTRIES = deepcopy(SEED_ENTRIES)


# ---------------------------------------------------------------------------
# Event-store and Redfish document helpers
# ---------------------------------------------------------------------------

def utc_now() -> str:
    """Return a Redfish-compatible UTC timestamp."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def resource(odata_id: str, odata_type: str, **values) -> dict:
    """Create the common OData envelope used by every Redfish resource."""
    return {
        "@odata.context": f"{SERVICE_ROOT_PATH}/$metadata",
        "@odata.id": odata_id,
        "@odata.type": odata_type,
        **values,
    }


def with_odata(entry: dict, collection_path: str = SYSTEM_ENTRIES_PATH) -> dict:
    """Copy an internal event and add its collection-specific Redfish URI."""
    item = deepcopy(entry)
    item.setdefault("@odata.type", "#LogEntry.v1_15_0.LogEntry")
    item["@odata.id"] = f"{collection_path}/{item['Id']}"
    return item


def entry_snapshot(collection_path: str) -> list[dict]:
    """Return a consistent copy of all events for one Redfish collection."""
    with ENTRY_LOCK:
        return [with_odata(entry, collection_path) for entry in ENTRIES]


def find_entry(entry_id: str, collection_path: str) -> dict | None:
    with ENTRY_LOCK:
        match = next((entry for entry in ENTRIES if entry["Id"] == entry_id), None)
        return with_odata(match, collection_path) if match else None


def clear_entries() -> None:
    with ENTRY_LOCK:
        ENTRIES.clear()


def reset_entries() -> int:
    with ENTRY_LOCK:
        ENTRIES[:] = deepcopy(SEED_ENTRIES)
        return len(ENTRIES)


def inject_entry(values: dict) -> dict:
    """Create one event using caller values plus useful simulator defaults."""
    with ENTRY_LOCK:
        next_id = str(max((int(entry["Id"]) for entry in ENTRIES), default=0) + 1)
        entry = {
            "Id": next_id,
            "Name": values.get("Name", "Injected test event"),
            "EntryType": values.get("EntryType", "Event"),
            "Severity": values.get("Severity", "Warning"),
            "Created": values.get("Created", utc_now()),
            "Message": values.get("Message", "An injected test event occurred."),
            "MessageId": values.get("MessageId", "Simulator.1.0.InjectedEvent"),
            "MessageArgs": values.get("MessageArgs", []),
            "EntryCode": values.get("EntryCode", "Assert"),
            "SensorType": values.get("SensorType", "Other"),
            "Oem": values.get(
                "Oem",
                {"Simulator": {"Raw": values.get("Raw", "INJECTED_EVENT")}},
            ),
        }
        ENTRIES.append(entry)
        return deepcopy(entry)


def collection_member(odata_id: str) -> dict:
    return {"@odata.id": odata_id}


def single_member_collection(path: str, name: str, member_path: str) -> dict:
    return resource(
        path,
        "#LogServiceCollection.LogServiceCollection",
        Name=name,
        **{"Members@odata.count": 1},
        Members=[collection_member(member_path)],
    )


def log_service(path: str, service_id: str, name: str, description: str) -> dict:
    return resource(
        path,
        "#LogService.v1_8_0.LogService",
        Id=service_id,
        Name=name,
        Description=description,
        DateTime=utc_now(),
        DateTimeLocalOffset="+00:00",
        OverWritePolicy="WrapsWhenFull",
        Entries=collection_member(f"{path}/Entries"),
        Actions={
            "#LogService.ClearLog": {
                "target": f"{path}/Actions/LogService.ClearLog"
            }
        },
    )


# ---------------------------------------------------------------------------
# HTTP and route handling
# ---------------------------------------------------------------------------

class RedfishHandler(BaseHTTPRequestHandler):
    """Serve the small Redfish resource tree and test-control endpoints."""

    server_version = "RedfishLogSimulator/1.0"

    # ----- HTTP plumbing -------------------------------------------------

    def log_message(self, fmt: str, *args) -> None:
        print(f"{self.address_string()} - {fmt % args}", flush=True)

    def _is_authorized(self) -> bool:
        if not REQUIRE_AUTH or urlparse(self.path).path == "/health":
            return True
        credentials = base64.b64encode(f"{USERNAME}:{PASSWORD}".encode()).decode()
        return self.headers.get("Authorization") == f"Basic {credentials}"

    def _authorize_request(self) -> bool:
        if self._is_authorized():
            return True
        self._send(
            401,
            {
                "error": {
                    "code": "Base.1.18.NoValidSession",
                    "message": "Authentication required.",
                }
            },
            {"WWW-Authenticate": 'Basic realm="Redfish"'},
        )
        return False

    def _send(self, status: int, body=None, headers: dict | None = None) -> None:
        payload = json.dumps(body, indent=2).encode() if body is not None else b""
        self.send_response(status)
        if body is not None:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("OData-Version", "4.0")
        self.send_header("Cache-Control", "no-store")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    def _send_error(self, status: int, code: str, message: str) -> None:
        self._send(status, {"error": {"code": code, "message": message}})

    def _read_json(self) -> dict | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            return json.loads(self.rfile.read(length)) if length else {}
        except (ValueError, json.JSONDecodeError):
            return None

    # ----- GET routing ---------------------------------------------------

    def do_GET(self) -> None:
        if not self._authorize_request():
            return

        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)

        static_routes = {
            "/health": self._get_health,
            SERVICE_ROOT_PATH: self._get_service_root,
            f"{SERVICE_ROOT_PATH}/Systems": self._get_systems,
            SYSTEM_PATH: self._get_system,
            f"{SYSTEM_PATH}/LogServices": self._get_system_log_services,
            SYSTEM_LOG_PATH: self._get_system_log,
            f"{SERVICE_ROOT_PATH}/Managers": self._get_managers,
            MANAGER_PATH: self._get_manager,
            f"{MANAGER_PATH}/LogServices": self._get_manager_log_services,
            MANAGER_LOG_PATH: self._get_manager_log,
        }
        handler = static_routes.get(path)
        if handler:
            handler(path)
        elif path in ENTRY_COLLECTION_PATHS:
            self._get_entries(path, query)
        elif collection_path := self._matching_entry_collection(path):
            self._get_entry(path, collection_path)
        else:
            self._send_error(
                404,
                "Base.1.18.ResourceMissingAtURI",
                f"No simulated resource exists at {path}.",
            )

    @staticmethod
    def _matching_entry_collection(path: str) -> str | None:
        return next(
            (
                collection
                for collection in ENTRY_COLLECTION_PATHS
                if path.startswith(f"{collection}/")
            ),
            None,
        )

    def _get_health(self, _path: str) -> None:
        with ENTRY_LOCK:
            count = len(ENTRIES)
        self._send(200, {"status": "ok", "entries": count})

    def _get_service_root(self, path: str) -> None:
        self._send(
            200,
            resource(
                path,
                "#ServiceRoot.v1_15_0.ServiceRoot",
                Id="RootService",
                Name="Simulated Redfish Service",
                RedfishVersion="1.18.0",
                UUID="7f46084e-2b67-4c44-9457-000000000001",
                Systems=collection_member(f"{SERVICE_ROOT_PATH}/Systems"),
                Managers=collection_member(f"{SERVICE_ROOT_PATH}/Managers"),
            ),
        )

    def _get_systems(self, path: str) -> None:
        self._send(
            200,
            resource(
                path,
                "#ComputerSystemCollection.ComputerSystemCollection",
                Name="Computer System Collection",
                **{"Members@odata.count": 1},
                Members=[collection_member(SYSTEM_PATH)],
            ),
        )

    def _get_system(self, path: str) -> None:
        self._send(
            200,
            resource(
                path,
                "#ComputerSystem.v1_23_0.ComputerSystem",
                Id="1",
                Name="Simulated Server",
                Manufacturer="Example Hardware",
                Model="Parser Test Node",
                SerialNumber="SIM-0001",
                PowerState="On",
                Status={"State": "Enabled", "Health": "Warning"},
                LogServices=collection_member(f"{path}/LogServices"),
            ),
        )

    def _get_system_log_services(self, path: str) -> None:
        self._send(
            200,
            single_member_collection(
                path, "Log Service Collection", SYSTEM_LOG_PATH
            ),
        )

    def _get_system_log(self, path: str) -> None:
        self._send(
            200,
            log_service(
                path,
                "EventLog",
                "System Event Log",
                "Mutable simulated event log",
            ),
        )

    def _get_managers(self, path: str) -> None:
        self._send(
            200,
            resource(
                path,
                "#ManagerCollection.ManagerCollection",
                Name="Manager Collection",
                **{"Members@odata.count": 1},
                Members=[collection_member(MANAGER_PATH)],
            ),
        )

    def _get_manager(self, path: str) -> None:
        self._send(
            200,
            resource(
                path,
                "#Manager.v1_18_0.Manager",
                Id="BMC",
                Name="Simulated BMC",
                ManagerType="BMC",
                FirmwareVersion="0.0.simulated",
                Status={"State": "Enabled", "Health": "OK"},
                LogServices=collection_member(f"{path}/LogServices"),
            ),
        )

    def _get_manager_log_services(self, path: str) -> None:
        self._send(
            200,
            single_member_collection(
                path, "Manager Log Service Collection", MANAGER_LOG_PATH
            ),
        )

    def _get_manager_log(self, path: str) -> None:
        self._send(
            200,
            log_service(
                path,
                "SEL",
                "BMC System Event Log",
                "Manager view of the simulated event log",
            ),
        )

    def _get_entries(self, path: str, query: dict) -> None:
        try:
            skip = max(0, int(query.get("$skip", ["0"])[0]))
            top = max(1, int(query.get("$top", [str(DEFAULT_PAGE_SIZE)])[0]))
        except ValueError:
            self._send_error(
                400,
                "Base.1.18.QueryParameterValueTypeError",
                "$skip and $top must be integers.",
            )
            return

        all_entries = entry_snapshot(path)
        body = resource(
            path,
            "#LogEntryCollection.LogEntryCollection",
            Name="System Event Log Entries",
            **{"Members@odata.count": len(all_entries)},
            Members=all_entries[skip : skip + top],
        )
        if skip + top < len(all_entries):
            body["Members@odata.nextLink"] = (
                f"{path}?$skip={skip + top}&$top={top}"
            )
        self._send(200, body)

    def _get_entry(self, path: str, collection_path: str) -> None:
        item = find_entry(path.rsplit("/", 1)[-1], collection_path)
        if item:
            self._send(200, item)
        else:
            self._send_error(
                404, "Base.1.18.ResourceMissingAtURI", "Log entry not found."
            )

    # ----- POST routing and mutations -----------------------------------

    def do_POST(self) -> None:
        if not self._authorize_request():
            return

        path = urlparse(self.path).path.rstrip("/")
        if path in CLEAR_LOG_PATHS:
            self._clear_log()
        elif path == "/test/reset":
            self._reset_log()
        elif path == "/test/inject":
            self._inject_event()
        else:
            self._send_error(
                404, "Base.1.18.ResourceMissingAtURI", "POST endpoint not found."
            )

    def _clear_log(self) -> None:
        clear_entries()
        self._send(204)

    def _reset_log(self) -> None:
        self._send(200, {"reset": True, "count": reset_entries()})

    def _inject_event(self) -> None:
        values = self._read_json()
        if not isinstance(values, dict):
            self._send_error(
                400, "Base.1.18.MalformedJSON", "Request body is not valid JSON."
            )
            return
        entry = with_odata(inject_entry(values))
        self._send(201, entry, {"Location": entry["@odata.id"]})


# ---------------------------------------------------------------------------
# Process entry point
# ---------------------------------------------------------------------------

def run() -> None:
    print(f"Redfish log simulator listening on http://{HOST}:{PORT}", flush=True)
    print(f"Authentication {'required' if REQUIRE_AUTH else 'disabled'}", flush=True)
    ThreadingHTTPServer((HOST, PORT), RedfishHandler).serve_forever()


if __name__ == "__main__":
    run()
