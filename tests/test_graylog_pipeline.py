import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from services.analyzer import analyzer, scoring, state
from services.forwarder import forwarder
from services.forwarder import application
from shared import graylog_client


class GraylogPipelineTests(unittest.TestCase):
    def test_empty_source_file_is_a_valid_idle_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "devices.json"
            path.write_text("", encoding="utf-8")
            self.assertEqual(forwarder.load_devices(path), [])
            self.assertEqual(application.load_applications(path), [])

    def test_start_now_application_baselines_current_records_without_forwarding(self):
        database = __import__("sqlite3").connect(":memory:")
        database.execute("CREATE TABLE forwarded (fingerprint TEXT PRIMARY KEY, forwarded_at TEXT)")
        database.execute(
            "CREATE TABLE source_baselines "
            "(source_id TEXT PRIMARY KEY, history_since TEXT NOT NULL, initialized_at TEXT)"
        )
        app = application.Application(
            "orders", "Orders",
            (application.ApplicationSource("events", "http", {}),),
            application.DEFAULT_FIELDS,
            "new_only", "2026-12-01T12:00:00Z",
        )
        current = {"id": "existing-1", "timestamp": "2026-11-30T12:00:00Z"}

        with patch("services.forwarder.forwarder.read_source", return_value=[current]):
            self.assertEqual(
                forwarder.baseline_existing_application_history(database, app),
                (True, 1),
            )
            self.assertEqual(
                forwarder.baseline_existing_application_history(database, app),
                (False, 0),
            )

        signature, _payload = application.event_gelf(app, app.sources[0], current)
        self.assertTrue(forwarder.was_forwarded(database, signature))
        database.close()

    def test_start_fresh_redfish_baselines_current_events_without_forwarding(self):
        database = __import__("sqlite3").connect(":memory:")
        database.execute("CREATE TABLE forwarded (fingerprint TEXT PRIMARY KEY, forwarded_at TEXT)")
        database.execute(
            "CREATE TABLE source_baselines "
            "(source_id TEXT PRIMARY KEY, history_since TEXT NOT NULL, initialized_at TEXT)"
        )
        device = forwarder.Device(
            "new-device", "New device", service_root_url="https://device.test/redfish/v1",
            log_sources=("https://device.test/redfish/v1/logs",),
            history_mode="new_only", history_since="2026-11-30T12:00:00Z",
        )
        existing = {"Id": "old-1", "Created": "2027-01-01T00:00:00Z", "Message": "Existing"}

        with patch("services.forwarder.forwarder.fetch_collection", return_value=[existing]) as fetch:
            self.assertEqual(
                forwarder.baseline_existing_redfish_history(database, device),
                (True, 1),
            )
            self.assertEqual(
                forwarder.baseline_existing_redfish_history(database, device),
                (False, 0),
            )
            with patch("services.forwarder.forwarder.post_gelf") as post:
                self.assertEqual(
                    forwarder.poll_log_sources(database, device, device.log_sources),
                    (0, []),
                )

        self.assertEqual(fetch.call_count, 2)
        post.assert_not_called()
        self.assertTrue(
            forwarder.was_forwarded(
                database, forwarder.fingerprint(existing, device.device_id)
            )
        )
        database.close()

    def test_forwarder_fastapi_control_contract(self):
        routes = {(route.path, method) for route in forwarder.app.routes for method in route.methods}
        self.assertIn(("/health", "GET"), routes)
        self.assertIn(("/activity", "GET"), routes)
        self.assertIn(("/poll-now", "POST"), routes)
        self.assertIn(("/test-source", "POST"), routes)
        self.assertIn(("/ingestion-state", "GET"), routes)
        self.assertIn(("/ingestion/start", "POST"), routes)
        self.assertIn(("/ingestion/pause", "POST"), routes)
        self.assertEqual(forwarder.health(), {"status": "ok"})
        with patch(
            "services.forwarder.forwarder.check_source_connection",
            return_value={"source_id": "source-1", "ok": True},
        ):
            response = forwarder.test_source(
                forwarder.SourceControlRequest(source_id="source-1")
            )
        self.assertTrue(response["ok"])
        forwarder.INGESTION_ENABLED.clear()
        self.assertEqual(
            forwarder.poll_now(),
            {"poll_triggered": False, "ingestion_running": False},
        )
        with patch("services.forwarder.forwarder.load_configured_sources", return_value=([], [])):
            self.assertEqual(forwarder.start_ingestion(), {"running": True})
        self.assertTrue(forwarder.poll_now()["poll_triggered"])
        self.assertEqual(forwarder.pause_ingestion(), {"running": False})

    def test_ingestion_start_rejects_invalid_configuration(self):
        forwarder.INGESTION_ENABLED.clear()
        with patch(
            "services.forwarder.forwarder.load_configured_sources",
            side_effect=ValueError("history_since is required"),
        ):
            response = forwarder.start_ingestion()

        self.assertEqual(response.status_code, 422)
        self.assertFalse(forwarder.INGESTION_ENABLED.is_set())
        self.assertIn("history_since is required", forwarder.polling_error())
        forwarder.set_polling_error()

    def test_source_configuration_reloads_only_after_file_change(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "devices.json"
            path.write_text('{"devices": []}', encoding="utf-8")
            previous_path = forwarder.DEVICES_FILE
            forwarder.DEVICES_FILE = path
            try:
                with patch(
                    "services.forwarder.forwarder.load_configured_sources",
                    return_value=([], []),
                ) as load:
                    updated = forwarder.reload_sources_if_changed(None)
                    unchanged = forwarder.reload_sources_if_changed(updated.signature)
            finally:
                forwarder.DEVICES_FILE = previous_path

        self.assertEqual(updated.devices, ())
        self.assertEqual(updated.applications, ())
        self.assertIsNone(unchanged)
        load.assert_called_once_with()

    def test_source_activity_is_bounded_and_newest_first(self):
        source_id = "activity-test-source"
        with forwarder.SOURCE_ACTIVITY_LOCK:
            forwarder.SOURCE_ACTIVITY.pop(source_id, None)
        for number in range(105):
            forwarder.record_activity(
                source_id, "application", "info", f"poll {number}"
            )

        items = forwarder.source_activity(source_id, 100)

        self.assertEqual(len(items), 100)
        self.assertEqual(items[0]["message"], "poll 104")
        self.assertEqual(items[-1]["message"], "poll 5")
        with forwarder.SOURCE_ACTIVITY_LOCK:
            forwarder.SOURCE_ACTIVITY.pop(source_id, None)

    def test_application_file_source_normalizes_jsonl(self):
        with tempfile.TemporaryDirectory() as directory:
            log_path = Path(directory) / "app.jsonl"
            log_path.write_text(
                json.dumps({
                    "event_id": "evt-1", "occurred_at": "2026-11-23T12:00:00Z",
                    "level": "error", "component": "checkout",
                    "message": "Payment provider timed out",
                }) + "\n",
                encoding="utf-8",
            )
            source = application.ApplicationSource(
                "app-log", "file", {"type": "file", "path": str(log_path), "format": "jsonl"}
            )
            app = application.Application(
                "orders", "Orders", (source,),
                {**application.DEFAULT_FIELDS, "id": "event_id", "timestamp": "occurred_at", "severity": "level", "category": "component"},
            )
            record = application.read_source(source)[0]
            signature, payload = application.event_gelf(app, source, record)

        self.assertEqual(len(signature), 64)
        self.assertEqual(payload["_pipeline"], "application_raw")
        self.assertEqual(payload["_source_type"], "application")
        self.assertEqual(payload["_severity"], "Critical")
        self.assertEqual(payload["_message_id"], "checkout")

    def test_application_gelf_bounds_oversized_raw_records(self):
        source = application.ApplicationSource("large-log", "file", {})
        app = application.Application(
            "orders", "Orders", (source,), application.DEFAULT_FIELDS
        )
        signature, payload = application.event_gelf(
            app,
            source,
            {"id": "large-1", "message": "failure", "blob": "x" * 500000},
        )

        self.assertEqual(len(signature), 64)
        self.assertEqual(payload["_raw_truncated"], "true")
        self.assertGreater(payload["_raw_size"], application.MAX_RAW_CHARS)
        self.assertEqual(len(payload["_raw_sha256"]), 64)
        self.assertEqual(payload["_raw_json"], "")
        self.assertLess(len(payload["_details"]), 21000)
        self.assertLess(
            len(json.dumps({"version": "1.1", **payload}).encode()),
            65536,
        )

    def test_application_sqlite_table_source_reads_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "events.db"
            database = __import__("sqlite3").connect(database_path)
            database.execute("CREATE TABLE events (id INTEGER, message TEXT, severity TEXT)")
            database.execute("INSERT INTO events VALUES (1, 'Started', 'info')")
            database.execute("INSERT INTO events VALUES (2, 'Failed', 'error')")
            database.commit()
            database.close()
            source = application.ApplicationSource("table", "database", {
                "type": "database", "driver": "sqlite", "path": str(database_path),
                "table": "events", "order_column": "id",
            })
            rows = application.read_source(source)

        self.assertEqual([row["id"] for row in rows], [1, 2])

    @patch("services.forwarder.application.urlopen")
    def test_application_http_source_reads_nested_records(self, urlopen):
        response = MagicMock()
        response.__enter__.return_value = response
        response.__exit__.return_value = False
        urlopen.return_value = response
        with patch(
            "services.forwarder.application.json.load",
            return_value={"events": [{"id": "one"}, {"id": "two"}]},
        ):
            source = application.ApplicationSource("api", "http", {
                "type": "http", "url": "https://example.test/events",
                "records_path": "events",
            })
            records = application.read_source(source)

        self.assertEqual([record["id"] for record in records], ["one", "two"])
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 10.0)

    def test_forwarder_loads_only_redfish_device_types(self):
        document = {
            "devices": [
                {
                    "type": "redfish",
                    "id": "bmc-01",
                    "service_root_url": "https://redfish.example.com/redfish/v1",
                    "log_sources": ["/redfish/v1/Systems/1/LogServices/SEL/Entries"],
                    "history_mode": "all",
                },
                {
                    "type": "syslog",
                    "id": "switch-01",
                    "listen_port": 1514,
                },
                {
                    "id": "untyped-source",
                    "service_root_url": "https://ignored.example.com/redfish/v1",
                },
            ]
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "devices.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            devices = forwarder.load_devices(path)

        self.assertEqual([device.device_id for device in devices], ["bmc-01"])

    def test_forwarder_builds_searchable_gelf(self):
        entry = {
            "Id": "7",
            "Created": "2026-11-17T12:00:00Z",
            "Severity": "Critical",
            "Message": "Fan stopped",
            "MessageId": "Thermal.FanStopped",
            "SensorType": "Fan",
        }
        device = forwarder.Device(
            "server-01",
            "Server 01",
            "https://redfish.example.com/redfish/v1/Systems/1/LogServices/EventLog/Entries",
            manufacturer="Example Manufacturer",
            model="Example Model",
        )
        signature = forwarder.fingerprint(entry, device.device_id)
        message = forwarder.gelf_message(entry, signature, device)
        self.assertEqual(message["_pipeline"], "redfish_raw")
        self.assertEqual(message["_device_id"], "server-01")
        self.assertEqual(message["host"], "server-01")
        self.assertEqual(message["_event_fingerprint"], signature)
        self.assertEqual(message["level"], 2)

    def test_same_entry_on_two_devices_has_distinct_identity(self):
        entry = {
            "Id": "1",
            "Created": "2026-11-17T12:00:00Z",
            "MessageId": "Thermal.FanStopped",
            "Message": "Fan stopped",
        }
        self.assertNotEqual(
            forwarder.fingerprint(entry, "server-01"),
            forwarder.fingerprint(entry, "server-02"),
        )

    def test_space_separated_created_timestamp_is_normalized_for_graylog(self):
        entry = {
            "Id": "529",
            "Created": "2026-10-12 14:09:53 ",
            "Message": "Server event",
        }
        message = forwarder.gelf_message(
            entry,
            forwarder.fingerprint(entry, "server-01"),
            forwarder.Device(
                "server-01",
                "Server 01",
                service_root_url="https://redfish.example.com/redfish/v1",
            ),
        )
        self.assertEqual(message["_event_created"], "2026-10-12T14:09:53")

    def test_normal_timestamp_is_unchanged(self):
        self.assertEqual(
            forwarder.normalize_redfish_date("2026-11-17T12:00:00Z"),
            "2026-11-17T12:00:00Z",
        )

    def test_telemetry_health_and_threshold_issues_are_detected(self):
        document = {
            "Temperatures": [
                {"Name": "CPU 1", "ReadingCelsius": 92, "UpperThresholdCritical": 90},
                {"Name": "CPU 2", "ReadingCelsius": 70, "UpperThresholdCritical": 90},
            ],
            "Status": {"Health": "Warning", "State": "Enabled"},
        }
        findings = forwarder._resource_health(document)
        self.assertEqual(len(findings), 2)
        self.assertIn("UpperThresholdCritical", {item["kind"] for item in findings})
        self.assertIn("health", {item["kind"] for item in findings})

    def test_telemetry_snapshot_uses_separate_pipeline(self):
        device = forwarder.Device("server-01", "Server 01", service_root_url="https://redfish.example.com/redfish/v1")
        message = forwarder.telemetry_gelf(
            device, "https://redfish.example.com/redfish/v1/Chassis/1/Thermal", "thermal",
            {"Name": "Thermal", "Status": {"Health": "OK", "State": "Enabled"}},
        )
        self.assertEqual(message["_pipeline"], "redfish_telemetry")
        self.assertEqual(message["_resource_type"], "thermal")

    def test_forwarder_posts_each_fingerprint_once(self):
        with tempfile.TemporaryDirectory() as directory:
            old_path = forwarder.STATE_PATH
            forwarder.STATE_PATH = Path(directory) / "forwarder.db"
            try:
                database = forwarder.open_state()
                with patch("services.forwarder.forwarder.post_gelf") as post_gelf:
                    self.assertTrue(
                        forwarder.post_if_new(database, "event-1", {"message": "first"})
                    )
                    self.assertFalse(
                        forwarder.post_if_new(database, "event-1", {"message": "duplicate"})
                    )
                post_gelf.assert_called_once_with({"message": "first"})
                database.close()
            finally:
                forwarder.STATE_PATH = old_path

    @patch("shared.graylog_client.request_json")
    def test_search_scripting_rows_are_mapped_by_schema(self, request_json):
        request_json.return_value = {
            "schema": [
                {"field": "event_fingerprint"},
                {"field": "severity"},
            ],
            "datarows": [["abc", "Critical"]],
        }
        rows = graylog_client.search_messages(
            "pipeline:redfish_raw", ["event_fingerprint", "severity"]
        )
        self.assertEqual(rows, [{"event_fingerprint": "abc", "severity": "Critical"}])

    def test_sqlite_state_deduplicates_graylog_results(self):
        with tempfile.TemporaryDirectory() as directory:
            old_path = state.STATE_PATH
            state.STATE_PATH = Path(directory) / "analyzer.db"
            try:
                database = analyzer.open_state()
                row = {
                    "timestamp": "2026-11-17T12:00:00Z",
                    "event_fingerprint": "abc",
                    "device_id": "server-01",
                    "redfish_id": "7",
                    "event_created": "2026-11-17T12:00:00Z",
                    "severity": "Critical",
                    "message": "Fan stopped",
                }
                with patch("services.analyzer.analyzer.search_messages", return_value=[row, row]):
                    self.assertEqual(analyzer.refresh_events(database), 1)
                self.assertEqual(
                    len(state.pending_events(database, analyzer.ANALYSIS_BATCH_SIZE + 1)),
                    1,
                )
                database.close()
            finally:
                state.STATE_PATH = old_path

    def test_analysis_result_is_gelf(self):
        event = {
            "device_id": "server-01",
            "device_name": "Server 01",
            "redfish_id": "7",
            "created": "2026-11-17T12:00:00Z",
            "severity": "Critical",
            "message": "Fan stopped",
            "message_id": "Thermal.FanStopped",
        }
        analysis = scoring.analyze_event("abc", event, [event])
        output = analyzer.analysis_gelf(
            event,
            analysis,
            analyzer.OllamaResult("complete", "Cooling failure", ["Inspect fan"], 0.8, actionable=True),
        )
        self.assertEqual(output["_pipeline"], "redfish_analysis")
        self.assertEqual(output["_device_id"], "server-01")
        self.assertEqual(output["_source_event_id"], "abc")
        self.assertEqual(json.loads(output["_suggested_fixes"]), ["Inspect fan"])
        self.assertEqual(output["_actionable"], "true")
