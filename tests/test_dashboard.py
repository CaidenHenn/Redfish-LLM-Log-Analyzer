import unittest
import json
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from services.dashboard import api, clients, server as dashboard


class DashboardTests(unittest.TestCase):
    def test_empty_source_file_loads_as_idle_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "devices.json"
            path.write_text("", encoding="utf-8")
            self.assertEqual(dashboard.load_sources_config(path), {"devices": []})

    @patch("services.dashboard.clients.urlopen")
    def test_save_routing_rules_uses_analyzer_endpoint(self, urlopen):
        response = MagicMock()
        response.__enter__.return_value = response
        response.__exit__.return_value = False
        urlopen.return_value = response
        payload = {"rules": []}
        with patch("services.dashboard.clients.json.load", return_value=payload):
            self.assertEqual(dashboard.save_routing_rules(payload), payload)

        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, f"{dashboard.ANALYZER_URL}/routing-rules")
        self.assertEqual(request.method, "PUT")
        self.assertEqual(json.loads(request.data), payload)

    @patch("services.dashboard.clients.urlopen")
    def test_save_deterministic_policy_uses_analyzer_endpoint(self, urlopen):
        response = MagicMock()
        response.__enter__.return_value = response
        response.__exit__.return_value = False
        urlopen.return_value = response
        payload = {"policy": {"repeat_threshold": 5}}
        with patch("services.dashboard.clients.json.load", return_value=payload):
            self.assertEqual(clients.save_deterministic_policy(payload), payload)

        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, f"{clients.ANALYZER_URL}/deterministic-policy")
        self.assertEqual(request.method, "PUT")
        self.assertEqual(json.loads(request.data), payload)

    @patch("services.dashboard.clients.post_json_payload")
    def test_reanalyze_forwards_source_and_date_to_analyzer(self, post_json_payload):
        post_json_payload.return_value = {"events_queued": 12, "jobs_removed": 3}

        result = api.reanalyze_source_history(
            "orders-api",
            api.ReanalyzeRequest(history_since="2026-11-01"),
        )

        self.assertEqual(result["events_queued"], 12)
        self.assertEqual(post_json_payload.call_args.args, (
            f"{dashboard.ANALYZER_URL}/reanalyze-source",
            {"source_id": "orders-api", "history_since": "2026-11-01"},
        ))

    @patch("services.dashboard.clients.urlopen")
    def test_source_activity_requests_bounded_forwarder_feed(self, urlopen):
        response = MagicMock()
        response.__enter__.return_value = response
        response.__exit__.return_value = False
        urlopen.return_value = response
        with patch("services.dashboard.clients.json.load", return_value={"items": []}):
            result = dashboard.load_source_activity("orders api", 500)

        self.assertEqual(result, {"items": []})
        request = urlopen.call_args.args[0]
        self.assertIn("source_id=orders+api", request.full_url)
        self.assertIn("limit=100", request.full_url)

    def test_source_configuration_round_trip_preserves_redacted_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "devices.json"
            document = {"devices": [
                {
                    "type": "application", "id": "orders", "name": "Orders",
                    "sources": [{"id": "log", "type": "file", "path": "/application-sources/orders.jsonl"}],
                },
                {
                    "type": "redfish", "id": "server-01", "name": "Server",
                    "service_root_url": "https://redfish.example.com/redfish/v1",
                    "log_sources": ["/redfish/v1/logs"], "password": "secret",
                },
            ]}
            redacted = dashboard.save_sources_config(document, path)
            self.assertEqual(redacted["devices"][1]["password"], dashboard.REDACTED)

            # Removing a preceding item must not lose a later source's secret.
            redacted["devices"] = [redacted["devices"][1]]
            dashboard.save_sources_config(redacted, path)
            self.assertEqual(json.loads(path.read_text())["devices"][0]["password"], "secret")

    def test_source_configuration_rejects_invalid_application_input(self):
        with self.assertRaisesRegex(ValueError, "requires path"):
            dashboard.validate_sources_config({"devices": [{
                "type": "application", "id": "orders",
                "sources": [{"id": "log", "type": "file", "path": ""}],
            }]})

    @patch("services.dashboard.clients.urlopen")
    def test_load_analyzer_status_uses_control_endpoint(self, urlopen):
        response = MagicMock()
        response.__enter__.return_value = response
        response.__exit__.return_value = False
        urlopen.return_value = response
        with patch("services.dashboard.clients.json.load", return_value={"pending_scoring": 42}):
            self.assertEqual(dashboard.load_analyzer_status()["pending_scoring"], 42)
        self.assertEqual(urlopen.call_args.args[0].full_url, f"{dashboard.ANALYZER_URL}/status")

    @patch("services.dashboard.clients.post_json")
    def test_replay_resets_manager_before_analyzer(self, post_json):
        post_json.side_effect = [
            {"reset": True, "jobs_removed": 4},
            {"reset": True, "events_forgotten": 12},
        ]
        self.assertEqual(dashboard.replay_test_data(), {
            "reset": True, "jobs_removed": 4, "events_queued_for_replay": 12,
        })
        self.assertEqual(post_json.call_args_list[0].args[0], f"{dashboard.LLM_MANAGER_URL}/v1/test/reset")
        self.assertEqual(post_json.call_args_list[1].args[0], f"{dashboard.ANALYZER_URL}/test/replay")

    def test_normalize_marks_completed_llm_query(self):
        item = dashboard.normalize_analysis({
            "timestamp": "2026-11-18T14:00:00Z", "is_anomaly": "true",
            "anomaly_score": 0.9, "anomaly_reasons": '["critical_severity"]',
            "ollama_status": "complete", "suggested_fixes": '["Inspect fan"]',
            "confidence": 0.8, "llm_tier": "reasoning", "reasoning_used": "true",
            "system_one_score": 0.9, "system_one_confidence": 0.85,
            "system_one_reasons": '["hardware_fault"]',
            "routing_reasons": '["deterministic_high_score"]',
        })
        self.assertTrue(item["llm_queried"])
        self.assertEqual(item["reasons"], ["critical_severity"])
        self.assertEqual(item["fixes"], ["Inspect fan"])
        self.assertTrue(item["actionable"])
        self.assertEqual(item["llm_tier"], "reasoning")
        self.assertTrue(item["reasoning_used"])
        self.assertEqual(item["system_one_score"], 0.9)
        self.assertEqual(item["system_one_reasons"], ["hardware_fault"])
        self.assertEqual(item["routing_reasons"], ["deterministic_high_score"])

    def test_no_fault_conclusion_is_not_actionable(self):
        item = dashboard.normalize_analysis({
            "ollama_status": "complete",
            "cause": "There is no evidence to suggest a malfunction, anomaly, or failure.",
            "suggested_fixes": '["Continue routine monitoring"]',
        })
        self.assertFalse(item["actionable"])

    def test_explicit_actionable_false_overrides_suggested_fixes(self):
        item = dashboard.normalize_analysis({
            "ollama_status": "complete", "actionable": "false",
            "cause": "Informational startup sequence",
            "suggested_fixes": '["No intervention required"]',
        })
        self.assertFalse(item["actionable"])

    def test_summary_separates_rules_only_from_llm_calls(self):
        rows = [
            dashboard.normalize_analysis({"ollama_status": "not_needed"}),
            dashboard.normalize_analysis({"ollama_status": "complete", "is_anomaly": "true"}),
            dashboard.normalize_analysis({"ollama_status": "unavailable", "is_anomaly": "true"}),
        ]
        self.assertEqual(dashboard.summary(rows), {
            "total": 3, "anomalies": 2, "llm_calls": 2,
            "llm_complete": 1, "llm_unavailable": 1,
        })

    def test_analysis_page_filters_before_paginating(self):
        items = [
            {
                **dashboard.normalize_analysis({
                    "source_event_id": f"rules-{index}",
                    "source_type": "application",
                    "ollama_status": "not_needed",
                }),
                "fixes": [],
            }
            for index in range(30)
        ]
        queried = dashboard.normalize_analysis({
            "source_event_id": "queried", "source_type": "application",
            "ollama_status": "complete", "llm_tier": "reasoning",
        })
        items.append(queried)

        result = dashboard.analysis_page(
            items, {"route": "queried"}, page=1, page_size=10
        )

        self.assertEqual(result["pagination"]["total"], 1)
        self.assertEqual(result["items"][0]["source_event_id"], "queried")

    def test_analysis_page_applies_column_and_boolean_filters(self):
        items = [
            dashboard.normalize_analysis({
                "source_event_id": "match", "source_type": "application",
                "device_id": "orders-api", "severity": "Error",
                "ollama_status": "complete", "llm_tier": "reasoning",
                "is_anomaly": "true", "actionable": "true",
            }),
            dashboard.normalize_analysis({
                "source_event_id": "other", "source_type": "redfish",
                "device_id": "server-01", "severity": "Warning",
                "ollama_status": "not_needed", "is_anomaly": "false",
            }),
        ]

        result = dashboard.analysis_page(items, {
            "route": "all", "source_type": "application",
            "device_id": "orders-api", "severity": "Error",
            "llm_status": "complete", "llm_tier": "reasoning",
            "anomaly": "true", "actionable": "true",
        }, page=1, page_size=25)

        self.assertEqual([item["source_event_id"] for item in result["items"]], ["match"])
        self.assertEqual(result["filter_options"]["source_type"], ["application", "redfish"])

    def test_analysis_page_sorts_actionable_items_by_source(self):
        items = [
            dashboard.normalize_analysis({
                "source_event_id": "z", "device_name": "Zulu", "actionable": "true",
            }),
            dashboard.normalize_analysis({
                "source_event_id": "a", "device_name": "Alpha", "actionable": "true",
            }),
        ]
        result = dashboard.analysis_page(
            items, {"actionable": "true"}, 1, 25, "source", "asc"
        )
        self.assertEqual([item["device_name"] for item in result["items"]], ["Alpha", "Zulu"])

    def test_actionable_source_options_ignore_current_source_filter(self):
        items = [
            dashboard.normalize_analysis({
                "source_event_id": "a", "device_id": "alpha", "device_name": "Alpha",
                "source_type": "application", "actionable": "true",
            }),
            dashboard.normalize_analysis({
                "source_event_id": "b", "device_id": "bravo", "device_name": "Bravo",
                "source_type": "application", "actionable": "true",
            }),
            dashboard.normalize_analysis({
                "source_event_id": "c", "device_id": "charlie", "device_name": "Charlie",
                "actionable": "false",
            }),
        ]
        result = dashboard.analysis_page(
            items, {"actionable": "true", "device_id": "alpha"}, 1, 25
        )
        self.assertEqual([option["id"] for option in result["source_options"]], ["alpha", "bravo"])

    def test_graylog_placeholder_numbers_are_treated_as_missing(self):
        item = dashboard.normalize_analysis({
            "analyzed_at": "-", "timestamp": "-",
            "event_created": "2026-05-13T15:10:04", "message": "Fan recovered",
            "pattern_count": "-", "anomaly_score": "-", "confidence": "-",
            "manufacturer": "-", "model": "Development server",
        })
        self.assertEqual(item["timestamp"], "2026-05-13T15:10:04")
        self.assertEqual(item["message"], "Fan recovered")
        self.assertEqual(item["device_detail"], "Development server")
        self.assertEqual(item["pattern_count"], 0)
        self.assertEqual(item["score"], 0)
        self.assertIsNone(item["confidence"])

    @patch("services.dashboard.server.search_messages")
    def test_load_analyses_returns_newest_first(self, search):
        search.return_value = [{"source_event_id": "new"}, {"source_event_id": "old"}]
        self.assertEqual([x["source_event_id"] for x in dashboard.load_analyses()], ["new", "old"])

    @patch("services.dashboard.server.search_messages")
    def test_coverage_keeps_latest_record_per_device(self, search):
        search.return_value = [
            {
                "device_id": "server-01", "timestamp": "new", "log_source_count": 3,
                "telemetry_source_count": 12, "status": "ok",
                "log_sources_json": '["https://redfish.example.com/redfish/v1/Systems/1/LogServices/SEL/Entries"]',
                "telemetry_sources_json": '[["https://redfish.example.com/redfish/v1/Chassis/1/Thermal","thermal"]]',
            },
            {"device_id": "server-01", "timestamp": "old", "log_source_count": 1},
        ]
        coverage = dashboard.load_coverage()
        self.assertEqual(coverage[0]["timestamp"], "new")
        self.assertEqual(coverage[0]["log_sources"], 3)
        self.assertEqual(coverage[0]["telemetry_sources"], 12)
        self.assertEqual(coverage[0]["log_source_list"], ["/redfish/v1/Systems/1/LogServices/SEL/Entries"])
        self.assertEqual(coverage[0]["telemetry_source_list"][0]["type"], "thermal")

    @patch("services.dashboard.server.load_raw_events")
    @patch("services.dashboard.server.load_llm_status")
    @patch("services.dashboard.server.load_analyses")
    def test_live_events_show_each_analysis_route(self, analyses, manager, raw):
        analyses.return_value = [
            {"source_event_id": "rules", "is_anomaly": False, "llm_status": "not_needed"},
            {"source_event_id": "done", "is_anomaly": True, "llm_status": "complete"},
        ]
        manager.return_value = {
            "current": {"job_id": "active"}, "queued": [{"job_id": "queued"}],
            "system_one": {"active": [{"event_id": "scoring"}]},
        }
        raw.return_value = [
            {"event_id": name}
            for name in ("scoring", "active", "queued", "rules", "done", "pending")
        ]
        routes = [item["route"] for item in dashboard.load_live_events()]
        self.assertEqual(routes, [
            "system_one_active", "llm_active", "llm_queued", "rules_only",
            "llm_complete", "pending_scoring"
        ])


if __name__ == "__main__":
    unittest.main()
