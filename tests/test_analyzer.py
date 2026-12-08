import io
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from services.analyzer import analyzer, api, scoring, state, system_one


def event(message_id="Thermal.High", severity="Warning", sensor="Temperature", created="2026-11-12T14:00:00Z", device_id="server-01"):
    return {
        "device_id": device_id,
        "message_id": message_id,
        "message": "CPU 1 temperature is 92 C",
        "severity": severity,
        "sensor_type": sensor,
        "entry_type": "Event",
        "created": created,
    }


class DetectionTests(unittest.TestCase):
    def test_fastapi_control_routes_are_registered(self):
        routes = {
            (route.path, method)
            for route in api.app.routes
            for method in route.methods
        }
        self.assertTrue({
            ("/status", "GET"),
            ("/routing-rules", "GET"),
            ("/routing-rules", "PUT"),
            ("/deterministic-policy", "GET"),
            ("/deterministic-policy", "PUT"),
            ("/flow-events", "GET"),
            ("/reanalyze-source", "POST"),
            ("/test/replay", "POST"),
        }.issubset(routes))

    def test_fastapi_reanalyze_endpoint_normalizes_request(self):
        expected = {"source_id": "server-01", "events_queued": 2}
        with patch(
            "services.analyzer.analyzer.requeue_source_history",
            return_value=expected,
        ) as requeue:
            result = api.reanalyze_source(
                api.ReanalyzeRequest(
                    source_id="  server-01  ",
                    history_since="  2026-11-01  ",
                )
            )
        self.assertEqual(result, expected)
        requeue.assert_called_once_with("server-01", "2026-11-01")

    def test_user_routing_rule_overrides_builtin_review_decision(self):
        rule = {
            "id": "ignore-healthcheck", "name": "Ignore healthcheck failure",
            "enabled": True, "source_type": "application", "field": "message",
            "operator": "contains", "value": "healthcheck", "route": "rules_only",
        }
        with analyzer.ROUTING_RULES_LOCK:
            previous = list(analyzer.ROUTING_RULES)
            analyzer.ROUTING_RULES[:] = [rule]
        try:
            analysis = {
                "review_required": True,
                "review_reasons": ["elevated_severity"],
                "is_anomaly": True,
            }
            result = analyzer.apply_user_routing_rule(
                {"source_type": "application", "message": "Healthcheck failed"},
                analysis,
            )
            self.assertFalse(result["review_required"])
            self.assertEqual(result["routing_rule"]["name"], "Ignore healthcheck failure")
        finally:
            with analyzer.ROUTING_RULES_LOCK:
                analyzer.ROUTING_RULES[:] = previous

    def test_routing_rules_persist_in_priority_order(self):
        with tempfile.TemporaryDirectory() as directory:
            old_path = state.STATE_PATH
            state.STATE_PATH = Path(directory) / "analyzer.db"
            rules = [
                {
                    "id": "review-errors", "name": "Review errors", "enabled": True,
                    "source_type": "application", "field": "severity",
                    "operator": "equals", "value": "error", "route": "review",
                },
                {
                    "id": "skip-debug", "name": "Skip debug", "enabled": True,
                    "source_type": "application", "field": "severity",
                    "operator": "equals", "value": "debug", "route": "rules_only",
                },
            ]
            try:
                self.assertEqual(analyzer.save_routing_rules(rules), rules)
                with analyzer.ROUTING_RULES_LOCK:
                    analyzer.ROUTING_RULES.clear()
                self.assertEqual(analyzer.load_routing_rules(), rules)
                self.assertEqual(
                    analyzer.matching_routing_rule({"source_type": "application", "severity": "ERROR"})["id"],
                    "review-errors",
                )
            finally:
                state.STATE_PATH = old_path
                with analyzer.ROUTING_RULES_LOCK:
                    analyzer.ROUTING_RULES.clear()

    def test_deterministic_policy_persists_and_updates_live_scoring(self):
        with tempfile.TemporaryDirectory() as directory:
            old_path = state.STATE_PATH
            with analyzer.DETERMINISTIC_POLICY_LOCK:
                old_policy = analyzer.DETERMINISTIC_POLICY
            state.STATE_PATH = Path(directory) / "analyzer.db"
            policy = {
                **analyzer.deterministic_policy_snapshot(),
                "critical_severity_enabled": False,
                "repeat_threshold": 6,
            }
            try:
                saved = analyzer.save_deterministic_policy(policy)
                self.assertFalse(saved["critical_severity_enabled"])
                self.assertEqual(saved["repeat_threshold"], 6)
                with analyzer.DETERMINISTIC_POLICY_LOCK:
                    analyzer.DETERMINISTIC_POLICY = scoring.CONFIG
                self.assertEqual(analyzer.load_deterministic_policy(), saved)
            finally:
                state.STATE_PATH = old_path
                with analyzer.DETERMINISTIC_POLICY_LOCK:
                    analyzer.DETERMINISTIC_POLICY = old_policy

    def test_requeue_source_history_resets_only_selected_date_window(self):
        with tempfile.TemporaryDirectory() as directory:
            old_path = state.STATE_PATH
            state.STATE_PATH = Path(directory) / "analyzer.db"
            try:
                database = state.open_state()
                records = [
                    ("old", "2026-10-01T00:00:00Z", event(created="2026-10-01T00:00:00Z", device_id="orders-api")),
                    ("new", "2026-11-15T00:00:00Z", event(created="2026-11-15T00:00:00Z", device_id="orders-api")),
                    ("other", "2026-11-15T00:00:00Z", event(created="2026-11-15T00:00:00Z", device_id="other-source")),
                ]
                database.executemany(
                    "INSERT INTO events (event_id, device_id, received_at, event_json, processed) VALUES (?, ?, ?, ?, 1)",
                    [(event_id, body["device_id"], received_at, json.dumps(body)) for event_id, received_at, body in records],
                )
                database.executemany(
                    "INSERT INTO flow_transitions (event_id, stage, occurred_at) VALUES (?, 'rules_only', 1)",
                    [(event_id,) for event_id, _, _ in records],
                )
                database.commit()
                database.close()

                with patch("services.analyzer.analyzer.manager_request", return_value={"jobs_removed": 1}) as request:
                    result = analyzer.requeue_source_history("orders-api", "2026-11-01")

                self.assertEqual(result["events_queued"], 1)
                self.assertEqual(request.call_args.args[2], {"job_ids": ["new"]})
                database = state.open_state()
                states = dict(database.execute("SELECT event_id, processed FROM events"))
                self.assertEqual(states, {"old": 1, "new": 0, "other": 1})
                remaining = {row[0] for row in database.execute("SELECT event_id FROM flow_transitions")}
                self.assertEqual(remaining, {"old", "other"})
                database.close()
            finally:
                state.STATE_PATH = old_path

    def test_reset_testing_state_forgets_processed_events(self):
        with tempfile.TemporaryDirectory() as directory:
            old_path = state.STATE_PATH
            state.STATE_PATH = Path(directory) / "analyzer.db"
            try:
                database = state.open_state()
                database.execute(
                    "INSERT INTO events (event_id, received_at, event_json, processed) "
                    "VALUES ('event-1', 'now', '{}', 1)"
                )
                database.commit()
                database.close()

                self.assertEqual(analyzer.reset_testing_state(), 1)
                database = state.open_state()
                self.assertEqual(database.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)
                database.close()
            finally:
                state.STATE_PATH = old_path

    def test_state_snapshot_reports_real_pipeline_counts(self):
        with tempfile.TemporaryDirectory() as directory:
            old_path = state.STATE_PATH
            state.STATE_PATH = Path(directory) / "analyzer.db"
            try:
                database = state.open_state()
                database.executemany(
                    "INSERT INTO events "
                    "(event_id, received_at, event_json, processed, llm_job_id) "
                    "VALUES (?, 'now', '{}', ?, ?)",
                    [
                        ("pending", 0, ""),
                        ("reasoning", 0, "reasoning"),
                        ("done", 1, ""),
                    ],
                )
                database.commit()
                database.close()

                snapshot = analyzer.state_snapshot()

                self.assertEqual(snapshot["total"], 3)
                self.assertEqual(snapshot["pending_scoring"], 1)
                self.assertEqual(snapshot["system_one_waiting"], 0)
                self.assertEqual(snapshot["waiting_reasoning"], 1)
                self.assertEqual(snapshot["processed"], 1)
            finally:
                state.STATE_PATH = old_path

    def test_state_snapshot_exposes_latest_system_one_screened_event(self):
        with tempfile.TemporaryDirectory() as directory:
            old_path = state.STATE_PATH
            state.STATE_PATH = Path(directory) / "analyzer.db"
            try:
                database = state.open_state()
                body = event()
                analysis = {
                    "analyzed_at": "2026-11-24T20:00:00Z",
                    "pattern": "Thermal.High",
                    "system_one": {"score": 0.1, "confidence": 0.8},
                }
                database.execute(
                    "INSERT INTO events "
                    "(event_id, received_at, event_json, processed, analysis_json, final_route) "
                    "VALUES (?, 'now', ?, 1, ?, 'screened_out')",
                    ("screened-1", json.dumps(body), json.dumps(analysis)),
                )
                database.commit()
                database.close()

                latest = analyzer.state_snapshot()["latest_system_one_screened"]
                self.assertEqual(latest["source_event_id"], "screened-1")
                self.assertEqual(latest["llm_status"], "screened_out")
                self.assertEqual(latest["system_one_score"], 0.1)
            finally:
                state.STATE_PATH = old_path

    def test_pending_events_only_decodes_one_bounded_batch(self):
        with tempfile.TemporaryDirectory() as directory:
            old_path = state.STATE_PATH
            state.STATE_PATH = Path(directory) / "analyzer.db"
            try:
                database = state.open_state()
                database.executemany(
                    "INSERT INTO events (event_id, received_at, event_json) "
                    "VALUES (?, ?, '{}')",
                    [(f"event-{index}", f"{index:04d}") for index in range(8)],
                )
                database.commit()

                pending = state.pending_events(database, limit=3)

                self.assertEqual(len(pending), 3)
                database.close()
            finally:
                state.STATE_PATH = old_path

    def test_critical_event_is_anomaly_with_context(self):
        current = event(severity="Critical", created="2026-11-12T14:02:00Z")
        analysis = scoring.analyze_event("2-0", current, [event(), current])
        self.assertTrue(analysis["is_anomaly"])
        self.assertIn("critical_severity", analysis["reasons"])
        self.assertEqual(analysis["group"], "Temperature")
        self.assertEqual(analysis["context_count"], 2)

    def test_repeated_pattern_and_group_burst_are_detected(self):
        context = [event(created=f"2026-11-12T14:0{i}:00Z") for i in range(4)]
        analysis = scoring.analyze_event("4-0", context[-1], context)
        self.assertEqual(analysis["pattern_count"], 4)
        self.assertIn("repeated_pattern", analysis["reasons"])
        self.assertIn("group_burst", analysis["reasons"])

    def test_disabled_deterministic_checks_route_event_without_review(self):
        context = [event(severity="Critical") for _ in range(4)]
        config = scoring.ScoringConfig(
            critical_severity_enabled=False,
            repeated_pattern_enabled=False,
            group_burst_enabled=False,
        )

        analysis = scoring.analyze_event("disabled", context[-1], context, config)

        self.assertFalse(analysis["review_required"])
        self.assertEqual(analysis["reasons"], [])

    def test_normal_application_volume_is_not_an_anomaly_by_itself(self):
        context = [
            {
                **event(created=f"2026-11-12T14:0{i}:00Z"),
                "source_type": "application",
                "severity": "Unknown",
                "message_id": "application.event",
                "sensor_type": "Application",
            }
            for i in range(4)
        ]
        analysis = scoring.analyze_event("application-1", context[-1], context)

        self.assertFalse(analysis["is_anomaly"])
        self.assertEqual(analysis["reasons"], [])

    def test_scoring_debug_prints_inputs_and_decision(self):
        current = event(severity="Critical")
        output = io.StringIO()
        with patch.object(scoring, "SCORING_DEBUG", True), redirect_stdout(output):
            scoring.analyze_event("debug-event", current, [current])
        log = output.getvalue()
        self.assertIn("[scoring] evaluating event=debug-event", log)
        self.assertIn("device=server-01", log)
        self.assertIn("[scoring] decision event=debug-event", log)
        self.assertIn("reasons=critical_severity", log)

    @patch("services.analyzer.analyzer.submit_llm_job")
    @patch("services.analyzer.analyzer.finalize_event")
    @patch("services.analyzer.analyzer.manager_request")
    @patch("services.analyzer.analyzer.scoring.analyze_event")
    @patch("services.analyzer.analyzer.state.read_context", return_value=[])
    def test_system_one_screens_event_before_reasoning_queue(
        self, _read_context, analyze_event, manager_request,
        finalize_event, submit_llm_job
    ):
        analysis = {
            "source_event_id": "event-1", "anomaly_score": 0.6,
            "reasons": ["repeated_pattern"], "is_anomaly": True,
        }
        score = {
            "model": "qwen-fast", "anomaly_score": 0.2,
            "is_anomaly": False, "confidence": 0.9, "reasons": [],
        }
        analyze_event.return_value = analysis
        manager_request.return_value = score

        database = MagicMock()
        current = event()
        prepared = analyzer.prepare_event(database, "event-1", "now", current)
        decision = analyzer.request_system_one_decision(current, prepared)
        analyzer.apply_system_one_decision(
            database, "event-1", current, prepared, decision
        )

        manager_request.assert_called_once_with(
            "/v1/systemone", "POST", {"event": event(), "analysis": analysis},
            timeout=analyzer.SYSTEM_ONE_TIMEOUT,
        )
        submit_llm_job.assert_not_called()
        self.assertEqual(analysis["system_one"]["routing_reasons"], ["screened_out"])
        self.assertEqual(finalize_event.call_args.args[4].status, "screened_out")

    def test_system_one_pause_is_deferred_without_blocking_the_analyzer(self):
        analysis = {
            "source_event_id": "event-1", "anomaly_score": 0.6,
            "reasons": ["repeated_pattern"], "is_anomaly": True,
        }
        paused = HTTPError("/v1/systemone", 409, "paused", None, None)
        with (
            patch.object(system_one, "ENABLED", True),
            patch(
                "services.analyzer.analyzer.manager_request",
                side_effect=paused,
            ) as manager_request,
        ):
            decision = analyzer.request_system_one_decision(event(), analysis)

        manager_request.assert_called_once()
        self.assertEqual(decision, {"deferred": True})

    @patch("services.analyzer.analyzer.finalize_event")
    @patch("services.analyzer.analyzer.record_flow_transition")
    def test_system_one_model_transition_requires_a_completed_score(
        self, record_transition, _finalize
    ):
        database = MagicMock()
        analysis = {"source_event_id": "event-1"}
        decision = {
            "score": 0.1,
            "confidence": 0.8,
            "model": "fast",
            "reasons": [],
            "routing_reasons": ["screened_out"],
            "reasoning_required": False,
        }

        analyzer.apply_system_one_decision(
            database, "event-1", event(), analysis, decision
        )

        self.assertEqual(
            [call.args[2] for call in record_transition.call_args_list],
            ["system_one_active", "system_one_screened_out"],
        )

    def test_context_excludes_old_events(self):
        old = event(created="2026-11-12T13:00:00Z")
        current = event(created="2026-11-12T14:00:00Z")
        self.assertEqual(scoring.trim_context([old, current]), [current])

    def test_message_id_is_required_for_pattern_detection(self):
        current = event()
        del current["message_id"]
        with self.assertRaises(KeyError):
            scoring.analyze_event("1-0", current, [current])

    def test_context_query_is_isolated_by_device(self):
        database = sqlite3.connect(":memory:")
        database.execute(
            "CREATE TABLE events (event_id TEXT PRIMARY KEY, device_id TEXT, "
            "received_at TEXT, event_json TEXT, processed INTEGER DEFAULT 0)"
        )
        for device_id in ("server-01", "server-02"):
            body = event(device_id=device_id)
            database.execute(
                "INSERT INTO events (event_id, device_id, received_at, event_json) "
                "VALUES (?, ?, ?, ?)",
                (device_id, device_id, body["created"], json.dumps(body)),
            )
        context = state.read_context(
            database,
            "2026-11-12T14:00:00Z",
            "server-01",
            analyzer.scoring.CONFIG.context_size,
        )
        self.assertEqual([item["device_id"] for item in context], ["server-01"])
        database.close()

    def test_row_to_event_maps_graylog_fields(self):
        converted = analyzer.row_to_event(
            {
                "event_fingerprint": "event-1",
                "timestamp": "2026-11-12T14:00:01Z",
                "event_created": "2026-11-12T14:00:00Z",
                "device_id": "server-01",
                "severity": "Warning",
            }
        )

        event_id, received_at, body = converted
        self.assertEqual(event_id, "event-1")
        self.assertEqual(received_at, "2026-11-12T14:00:01Z")
        self.assertEqual(body["created"], "2026-11-12T14:00:00Z")
        self.assertEqual(body["device_id"], "server-01")
        self.assertEqual(body["message"], "")

    @patch("services.analyzer.analyzer.complete_llm_jobs")
    @patch("services.analyzer.analyzer.process_system_one_batch", return_value=0)
    @patch("services.analyzer.analyzer.state.waiting_system_one_events", return_value=[])
    @patch("services.analyzer.analyzer.process_batch")
    @patch("services.analyzer.analyzer.state.pending_events")
    @patch("services.analyzer.analyzer.refresh_events")
    def test_run_once_processes_pending_events(
        self, refresh_events, pending_events, process_batch,
        waiting_system_one_events, process_system_one_batch, complete_llm_jobs
    ):
        database = sqlite3.connect(":memory:")
        queued_event = event()
        pending_events.return_value = [("event-1", queued_event["created"], queued_event)]

        analyzer.run_once(database)

        refresh_events.assert_called_once_with(database)
        pending_events.assert_called_once_with(
            database, analyzer.ANALYSIS_BATCH_SIZE + 1
        )
        process_batch.assert_called_once_with(
            database, [("event-1", queued_event["created"], queued_event)]
        )
        waiting_system_one_events.assert_called_once_with(
            database, analyzer.SYSTEM_ONE_CONCURRENCY
        )
        process_system_one_batch.assert_called_once_with(database, [])
        self.assertEqual(complete_llm_jobs.call_count, 2)
        complete_llm_jobs.assert_called_with(database)
        database.close()

    @patch("services.analyzer.analyzer.apply_system_one_decision")
    @patch("services.analyzer.analyzer.request_system_one_decision")
    def test_process_system_one_batch_leaves_paused_candidates_queued(
        self, request_decision, apply_decision
    ):
        database = MagicMock()
        request_decision.return_value = {"deferred": True}
        analysis = {"source_event_id": "first", "is_anomaly": True}

        candidate = ("first", event(message_id="first"), analysis)
        try:
            # The first pass schedules work without waiting for it.
            advanced = analyzer.process_system_one_batch(database, [candidate])
            self.assertEqual(advanced, 0)
            for future in list(analyzer.SYSTEM_ONE_FUTURES):
                future.result(timeout=1)

            # The next pass harvests the deferred response and leaves the
            # durable database candidate untouched for a later retry.
            advanced = analyzer.process_system_one_batch(database, [candidate])
            self.assertEqual(advanced, 0)
            apply_decision.assert_not_called()
            with analyzer.SYSTEM_ONE_QUEUE_LOCK:
                self.assertNotIn("first", analyzer.SYSTEM_ONE_QUEUE)
        finally:
            analyzer.SYSTEM_ONE_FUTURES.clear()
            with analyzer.SYSTEM_ONE_QUEUE_LOCK:
                analyzer.SYSTEM_ONE_QUEUE.clear()

    @patch("services.analyzer.analyzer.prepare_event")
    def test_process_batch_only_performs_deterministic_scoring(self, prepare):
        database = MagicMock()
        first = event(message_id="first")
        second = event(message_id="second")
        analyses = [
            {"source_event_id": "first", "is_anomaly": True},
            {"source_event_id": "second", "is_anomaly": True},
        ]
        prepare.side_effect = analyses

        analyzer.process_batch(database, [
            ("first", "one", first), ("second", "two", second),
        ])

        self.assertEqual(prepare.call_count, 2)


if __name__ == "__main__":
    unittest.main()
