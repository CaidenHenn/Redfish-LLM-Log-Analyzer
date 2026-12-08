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
import random
import threading
import time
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
PROFILE_NAME = os.getenv("REDFISH_SIMULATOR_PROFILE", "poweredge-r760").strip().lower()
EVENT_INTERVAL_SECONDS = max(
    0.1, float(os.getenv("REDFISH_EVENT_INTERVAL_SECONDS", "8"))
)
EVENT_JITTER_SECONDS = max(
    0.0, float(os.getenv("REDFISH_EVENT_JITTER_SECONDS", "3"))
)
MAX_ENTRIES = max(10, int(os.getenv("REDFISH_MAX_ENTRIES", "500")))
RANDOM_SEED = os.getenv("REDFISH_RANDOM_SEED", PROFILE_NAME)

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
CHASSIS_PATH = f"{SERVICE_ROOT_PATH}/Chassis/1"
THERMAL_PATH = f"{CHASSIS_PATH}/Thermal"
POWER_PATH = f"{CHASSIS_PATH}/Power"

ENTRY_COLLECTION_PATHS = {SYSTEM_ENTRIES_PATH, MANAGER_ENTRIES_PATH}
CLEAR_LOG_PATHS = {
    f"{SYSTEM_LOG_PATH}/Actions/LogService.ClearLog",
    f"{MANAGER_LOG_PATH}/Actions/LogService.ClearLog",
}


# ---------------------------------------------------------------------------
# Deterministic sample data
# ---------------------------------------------------------------------------

PROFILES = {
    "poweredge-r760": {
        "name": "Compute Node R760-01",
        "manufacturer": "Dell Inc.",
        "model": "PowerEdge R760",
        "serial": "CNWS400R76001",
        "manager": "iDRAC9",
        "firmware": "7.10.30.00",
        "uuid": "7f46084e-2b67-4c44-9457-000000000761",
        "base_temp": 64,
        "base_watts": 548,
        "events": (
            ("Warning", "Power supply redundancy lost", "Power Supply 2 lost input power; redundancy is degraded.", "PSU.1.0.RedundancyLost", "PowerSupply", "PSU2 AC_LOST"),
            ("OK", "Power supply redundancy restored", "Power Supply 2 input power was restored; redundancy is normal.", "PSU.1.0.RedundancyRestored", "PowerSupply", "PSU2 AC_RESTORED"),
            ("Warning", "Correctable memory error", "A correctable memory error was detected on DIMM A7.", "Memory.1.0.CorrectableECC", "Memory", "MEM ECC_CORR DIMM=A7"),
            ("Critical", "Drive failure", "Physical disk 0:1:5 changed to a failed state.", "Storage.1.16.DriveFailed", "DriveSlot", "PDR32 DISK=0:1:5 STATE=FAILED"),
            ("Warning", "Temperature threshold crossed", "System board inlet temperature exceeded its upper warning threshold.", "Thermal.1.0.UpperWarning", "Temperature", "INLET_TEMP_HIGH"),
            ("OK", "Temperature returned to normal", "System board inlet temperature returned to the normal range.", "Thermal.1.0.Normal", "Temperature", "INLET_TEMP_NORMAL"),
            ("Warning", "Network link lost", "Integrated NIC 1 port 2 link is down.", "NetworkDevice.1.0.LinkDown", "Network", "LOM1_PORT2 LINK_DOWN"),
            ("OK", "Lifecycle job completed", "The scheduled inventory collection completed successfully.", "Job.1.0.Completed", "ManagementSubsystem", "LC JOB=INVENTORY STATUS=COMPLETED"),
        ),
    },
    "proliant-dl380": {
        "name": "Virtualization Host DL380-02",
        "manufacturer": "HPE",
        "model": "ProLiant DL380 Gen11",
        "serial": "2M274900DL3802",
        "manager": "HPE iLO 6",
        "firmware": "1.68",
        "uuid": "7f46084e-2b67-4c44-9457-000000003802",
        "base_temp": 59,
        "base_watts": 472,
        "events": (
            ("Warning", "Fan speed increased", "Fan 4 speed increased to maintain adequate system cooling.", "iLO.2.15.FanSpeedHigh", "Fan", "FAN 4 SPEED=78%"),
            ("Critical", "Fan failure", "Fan 6 is not providing sufficient cooling.", "iLO.2.15.FanFailed", "Fan", "FAN 6 STATUS=FAILED"),
            ("OK", "Fan recovered", "Fan 6 is operating normally after replacement or reseat.", "iLO.2.15.FanRecovered", "Fan", "FAN 6 STATUS=OK"),
            ("Warning", "Smart Array predictive failure", "Drive 3 in Box 1 on Smart Array P816i-a reports predictive failure.", "SmartStorage.2.0.PredictiveFailure", "DriveSlot", "SSA BAY=3 PREDICTIVE_FAILURE"),
            ("Warning", "Uncorrectable PCIe error", "A PCIe link error was detected in slot 2 and the link was retrained.", "iLO.2.15.PcieLinkRetrained", "Other", "PCIE SLOT=2 LINK_RETRAIN"),
            ("OK", "Automatic server recovery", "Automatic Server Recovery watchdog is armed and operating normally.", "iLO.2.15.ASROk", "Watchdog", "ASR STATUS=ARMED"),
            ("Warning", "Power meter threshold", "The current power consumption exceeded the configured warning threshold.", "iLO.2.15.PowerThreshold", "Power", "POWER ABOVE_THRESHOLD"),
            ("OK", "Firmware inventory updated", "The firmware inventory was refreshed successfully.", "iLO.2.15.InventoryComplete", "ManagementSubsystem", "FW_INVENTORY COMPLETE"),
        ),
    },
    "thinksystem-sr650": {
        "name": "Database Node SR650-03",
        "manufacturer": "Lenovo",
        "model": "ThinkSystem SR650 V3",
        "serial": "J301SR650003",
        "manager": "Lenovo XClarity Controller 2",
        "firmware": "3.20",
        "uuid": "7f46084e-2b67-4c44-9457-000000006503",
        "base_temp": 67,
        "base_watts": 621,
        "events": (
            ("Warning", "CPU temperature warning", "Processor 2 temperature crossed the upper non-critical threshold.", "XCC.2.0.CpuTempHigh", "Temperature", "CPU2 TEMP=88C THRESHOLD=85C"),
            ("Critical", "CPU temperature critical", "Processor 2 temperature crossed the upper critical threshold.", "XCC.2.0.CpuTempCritical", "Temperature", "CPU2 TEMP=94C THRESHOLD=92C"),
            ("OK", "CPU temperature normal", "Processor 2 temperature returned to the normal range.", "XCC.2.0.CpuTempNormal", "Temperature", "CPU2 TEMP=70C"),
            ("Warning", "RAID array degraded", "Virtual disk 0 is degraded because drive bay 7 is unavailable.", "XCC.2.0.ArrayDegraded", "DriveSlot", "RAID VD=0 DEGRADED BAY=7"),
            ("OK", "RAID rebuild progress", "Virtual disk 0 rebuild reached 75 percent.", "XCC.2.0.RebuildProgress", "DriveSlot", "RAID VD=0 REBUILD=75%"),
            ("Warning", "Memory patrol scrub", "Patrol scrub corrected repeated errors on DIMM 14.", "XCC.2.0.MemoryPatrolScrub", "Memory", "DIMM=14 PATROL_SCRUB CORRECTED"),
            ("Warning", "BMC login failure", "A remote management login attempt failed for user svc-monitor.", "Security.1.0.LoginFailure", "Security", "LOGIN_FAILED USER=svc-monitor"),
            ("OK", "NTP synchronized", "The management controller clock synchronized with its configured NTP server.", "XCC.2.0.NtpSynchronized", "ManagementSubsystem", "NTP SYNC OK"),
        ),
    },
}

if PROFILE_NAME not in PROFILES:
    raise ValueError(
        f"unknown REDFISH_SIMULATOR_PROFILE {PROFILE_NAME!r}; "
        f"choose one of {', '.join(sorted(PROFILES))}"
    )

PROFILE = PROFILES[PROFILE_NAME]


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
NEXT_ENTRY_ID = len(SEED_ENTRIES) + 1
GENERATOR_STARTED_AT = time.time()
GENERATED_COUNT = 0
TELEMETRY_LOCK = threading.RLock()
TELEMETRY = {
    "temperature": PROFILE["base_temp"],
    "watts": PROFILE["base_watts"],
    "fan_rpm": 7200,
    "volts": 230.0,
}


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
    global NEXT_ENTRY_ID
    with ENTRY_LOCK:
        ENTRIES[:] = deepcopy(SEED_ENTRIES)
        NEXT_ENTRY_ID = len(SEED_ENTRIES) + 1
        return len(ENTRIES)


def inject_entry(values: dict) -> dict:
    """Create one event using caller values plus useful simulator defaults."""
    global NEXT_ENTRY_ID
    with ENTRY_LOCK:
        next_id = str(NEXT_ENTRY_ID)
        NEXT_ENTRY_ID += 1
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
        if len(ENTRIES) > MAX_ENTRIES:
            del ENTRIES[: len(ENTRIES) - MAX_ENTRIES]
        return deepcopy(entry)


def generate_event(rng: random.Random | None = None) -> dict:
    """Append one profile-specific event and update related live telemetry."""
    global GENERATED_COUNT
    rng = rng or random.Random()
    severity, name, message, message_id, sensor_type, raw = rng.choice(
        PROFILE["events"]
    )
    component = rng.randint(1, 8)
    source_address = f"10.42.{rng.randint(1, 20)}.{rng.randint(10, 240)}"
    entry = inject_entry(
        {
            "Name": name,
            "Severity": severity,
            "Message": message,
            "MessageId": message_id,
            "MessageArgs": [str(component)],
            "EntryCode": "Deassert" if severity == "OK" else "Assert",
            "SensorType": sensor_type,
            "Raw": f"{raw} SRC={source_address}",
            "Oem": {
                "Simulator": {
                    "Raw": f"{raw} SRC={source_address}",
                    "Profile": PROFILE_NAME,
                    "Sequence": GENERATED_COUNT + 1,
                }
            },
        }
    )
    with TELEMETRY_LOCK:
        temperature_delta = 0
        watts_delta = rng.randint(-16, 22)
        if sensor_type == "Temperature":
            temperature_delta = 14 if severity == "Critical" else 8 if severity == "Warning" else -9
        TELEMETRY["temperature"] = max(
            30, min(98, PROFILE["base_temp"] + temperature_delta + rng.randint(-3, 3))
        )
        TELEMETRY["watts"] = max(
            180, min(1100, PROFILE["base_watts"] + watts_delta)
        )
        TELEMETRY["fan_rpm"] = max(
            3200, min(16000, 7200 + temperature_delta * 250 + rng.randint(-500, 500))
        )
        TELEMETRY["volts"] = round(230 + rng.uniform(-2.2, 2.2), 1)
    GENERATED_COUNT += 1
    return entry


def event_generator(stop_event: threading.Event | None = None) -> None:
    """Continuously produce events until the process (or a test) stops."""
    rng = random.Random(RANDOM_SEED)
    stop_event = stop_event or threading.Event()
    while not stop_event.wait(
        max(0.1, EVENT_INTERVAL_SECONDS + rng.uniform(-EVENT_JITTER_SECONDS, EVENT_JITTER_SECONDS))
    ):
        event = generate_event(rng)
        print(
            f"[{PROFILE_NAME}] generated event {event['Id']}: "
            f"{event['Severity']} - {event['Message']}",
            flush=True,
        )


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
            f"{SERVICE_ROOT_PATH}/Chassis": self._get_chassis_collection,
            CHASSIS_PATH: self._get_chassis,
            THERMAL_PATH: self._get_thermal,
            POWER_PATH: self._get_power,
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
        self._send(
            200,
            {
                "status": "ok",
                "profile": PROFILE_NAME,
                "device": PROFILE["name"],
                "entries": count,
                "generated": GENERATED_COUNT,
                "uptime_seconds": int(time.time() - GENERATOR_STARTED_AT),
                "event_interval_seconds": EVENT_INTERVAL_SECONDS,
            },
        )

    def _get_service_root(self, path: str) -> None:
        self._send(
            200,
            resource(
                path,
                "#ServiceRoot.v1_15_0.ServiceRoot",
                Id="RootService",
                Name="Simulated Redfish Service",
                RedfishVersion="1.18.0",
                UUID=PROFILE["uuid"],
                Systems=collection_member(f"{SERVICE_ROOT_PATH}/Systems"),
                Managers=collection_member(f"{SERVICE_ROOT_PATH}/Managers"),
                Chassis=collection_member(f"{SERVICE_ROOT_PATH}/Chassis"),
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
                Name=PROFILE["name"],
                Manufacturer=PROFILE["manufacturer"],
                Model=PROFILE["model"],
                SerialNumber=PROFILE["serial"],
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
                Name=PROFILE["manager"],
                ManagerType="BMC",
                FirmwareVersion=PROFILE["firmware"],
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

    def _get_chassis_collection(self, path: str) -> None:
        self._send(
            200,
            resource(
                path,
                "#ChassisCollection.ChassisCollection",
                Name="Chassis Collection",
                **{"Members@odata.count": 1},
                Members=[collection_member(CHASSIS_PATH)],
            ),
        )

    def _get_chassis(self, path: str) -> None:
        self._send(
            200,
            resource(
                path,
                "#Chassis.v1_25_0.Chassis",
                Id="1",
                Name=f"{PROFILE['model']} chassis",
                ChassisType="RackMount",
                Manufacturer=PROFILE["manufacturer"],
                Model=PROFILE["model"],
                SerialNumber=PROFILE["serial"],
                Status={"State": "Enabled", "Health": "OK"},
                Thermal=collection_member(THERMAL_PATH),
                Power=collection_member(POWER_PATH),
            ),
        )

    def _get_thermal(self, path: str) -> None:
        with TELEMETRY_LOCK:
            temperature = TELEMETRY["temperature"]
            fan_rpm = TELEMETRY["fan_rpm"]
        health = "Critical" if temperature >= 92 else "Warning" if temperature >= 82 else "OK"
        self._send(
            200,
            resource(
                path,
                "#Thermal.v1_7_3.Thermal",
                Id="Thermal",
                Name="Thermal",
                Status={"State": "Enabled", "Health": health},
                Temperatures=[
                    {
                        "MemberId": "CPU2",
                        "Name": "CPU 2 Temperature",
                        "ReadingCelsius": temperature,
                        "UpperThresholdNonCritical": 82,
                        "UpperThresholdCritical": 92,
                        "Status": {"State": "Enabled", "Health": health},
                    }
                ],
                Fans=[
                    {
                        "MemberId": "Fan4",
                        "Name": "System Fan 4",
                        "Reading": fan_rpm,
                        "ReadingUnits": "RPM",
                        "Status": {"State": "Enabled", "Health": "OK"},
                    }
                ],
            ),
        )

    def _get_power(self, path: str) -> None:
        with TELEMETRY_LOCK:
            watts = TELEMETRY["watts"]
            volts = TELEMETRY["volts"]
        health = "Warning" if watts >= 900 else "OK"
        self._send(
            200,
            resource(
                path,
                "#Power.v1_6_3.Power",
                Id="Power",
                Name="Power",
                Status={"State": "Enabled", "Health": health},
                PowerControl=[
                    {
                        "MemberId": "0",
                        "Name": "System Power Control",
                        "PowerConsumedWatts": watts,
                        "PowerCapacityWatts": 1400,
                        "PowerMetrics": {
                            "MinConsumedWatts": max(0, watts - 85),
                            "MaxConsumedWatts": watts + 110,
                            "AverageConsumedWatts": watts - 20,
                        },
                        "Status": {"State": "Enabled", "Health": health},
                    }
                ],
                Voltages=[
                    {
                        "MemberId": "PSU1Input",
                        "Name": "Power Supply 1 Input Voltage",
                        "ReadingVolts": volts,
                        "LowerThresholdNonCritical": 207,
                        "UpperThresholdNonCritical": 253,
                        "Status": {"State": "Enabled", "Health": "OK"},
                    }
                ],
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
    print(
        f"Redfish {PROFILE_NAME} simulator ({PROFILE['name']}) listening "
        f"on http://{HOST}:{PORT}",
        flush=True,
    )
    print(f"Authentication {'required' if REQUIRE_AUTH else 'disabled'}", flush=True)
    print(
        f"Generating a new event every {EVENT_INTERVAL_SECONDS}s "
        f"(+/- {EVENT_JITTER_SECONDS}s), retaining {MAX_ENTRIES}",
        flush=True,
    )
    threading.Thread(target=event_generator, name="event-generator", daemon=True).start()
    ThreadingHTTPServer((HOST, PORT), RedfishHandler).serve_forever()


if __name__ == "__main__":
    run()
