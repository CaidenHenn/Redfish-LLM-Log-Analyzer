import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from services.llm_manager import api, optimization, reasoning, server, state, system_one


def payload(job_id="job-1"):
    return {
        "job_id": job_id,
        "event": {
            "device_id": "server-01", "device_name": "Server 01",
            "severity": "Critical", "sensor_type": "Fan", "message": "Fan stopped",
        },
        "analysis": {
            "source_event_id": job_id, "anomaly_score": 0.9,
            "reasons": ["critical_severity"], "pattern_count": 1,
            "group_count": 1, "context": [],
            "system_one": {"score": 0.9, "confidence": 0.9, "reasons": ["fan_fault"]},
        },
    }


def explanation():
    return {
        "cause": "Fan failure", "fixes": ["Replace fan"],
        "confidence": 0.95, "actionable": True,
    }


class LlmManagerTests(unittest.TestCase):
    def test_system_one_and_reasoning_do_not_share_an_inference_lock(self):
        self.assertFalse(hasattr(server, "OLLAMA_LOCK"))

    def test_last_reasoning_response_remains_visible_during_next_request(self):
        server.begin_reasoning_exchange("first", {"model": "reasoning"})
        server.finish_reasoning_exchange(response={"message": {"content": "first result"}})
        server.begin_reasoning_exchange("second", {"model": "reasoning"})

        exchange = server.reasoning_exchange_snapshot()
        self.assertEqual(exchange["last"]["event_id"], "first")
        self.assertEqual(exchange["last"]["response"]["message"]["content"], "first result")
        self.assertEqual(exchange["current"]["event_id"], "second")

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.old_path = state.STATE_PATH
        state.STATE_PATH = Path(self.directory.name) / "queue.db"
        state.initialize()
        with server.SYSTEM_ONE_STATE_LOCK:
            server.SYSTEM_ONE_STATE.update(
                {"current": None, "completed": 0, "failed": 0, "recent": []}
            )
        with optimization.STATE_LOCK:
            optimization.RUNTIME_STATE.update(
                {
                    "active": False,
                    "system_entries": 0,
                    "decision_backlog": 0,
                    "last_unloaded_at": "",
                    "error": "",
                }
            )
        server.reset_reasoning_exchange()

    def tearDown(self):
        state.STATE_PATH = self.old_path
        self.directory.cleanup()

    def test_queue_claim_and_complete_are_observable(self):
        server.queue_job(payload("job-1"))
        server.queue_job(payload("job-2"))
        self.assertEqual(server.snapshot()["counts"]["queued"], 2)

        claimed = server.claim_next()
        current = server.snapshot()["current"]
        self.assertEqual(claimed["job_id"], "job-1")
        self.assertEqual(current["status"], "running")
        self.assertEqual(current["phase"], "reasoning analysis")

        server.finish("job-1", "complete", explanation())
        result = server.get_job("job-1")
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["result"]["fixes"], ["Replace fan"])

    @patch("services.llm_manager.reasoning.urlopen")
    def test_manager_uses_only_reasoning_model(self, urlopen):
        response = MagicMock()
        response.__enter__.return_value = response
        response.__exit__.return_value = False
        urlopen.return_value = response
        envelope = {
            "model": server.REASONING_MODEL,
            "message": {
                "thinking": "private chain of thought",
                "content": json.dumps(explanation()),
            },
        }
        with patch("services.llm_manager.reasoning.json.load", return_value=envelope):
            result = reasoning.explain(payload()["event"], payload()["analysis"])
        request_body = json.loads(urlopen.call_args.args[0].data)
        self.assertEqual(request_body["model"], server.REASONING_MODEL)
        self.assertFalse(request_body["think"])
        self.assertEqual(result["cause"], "Fan failure")
        self.assertEqual(
            request_body["messages"][0]["content"],
            "You are a cautious Redfish hardware incident analyst.",
        )
        exchange = server.reasoning_exchange_snapshot()["last"]
        self.assertEqual(exchange["query"]["model"], server.REASONING_MODEL)
        self.assertNotIn("thinking", exchange["response"]["message"])
        self.assertEqual(exchange["response"]["message"]["content"], json.dumps(explanation()))

    @patch("services.llm_manager.system_one.urlopen")
    def test_system_one_endpoint_model_is_scoring_only(self, urlopen):
        response = MagicMock()
        response.__enter__.return_value = response
        response.__exit__.return_value = False
        urlopen.return_value = response
        envelope = {
            "model": system_one.MODEL,
            "answers": {
                "is_anomaly": {"type": "noul", "noul": 0.8},
            },
        }
        with patch("services.llm_manager.system_one.json.load", return_value=envelope):
            result = api.system_one_score(api.SystemOneRequest(**payload()))
        request_body = json.loads(urlopen.call_args.args[0].data)
        self.assertEqual(request_body["model"], system_one.MODEL)
        self.assertIn("state", request_body)
        self.assertEqual(request_body["questions"]["is_anomaly"]["type"], "noul")
        self.assertEqual(result["anomaly_score"], 0.8)
        self.assertAlmostEqual(result["confidence"], 0.6)
        self.assertEqual(result["reasons"], ["critical_severity"])
        self.assertNotIn("cause", result)
        self.assertNotIn("fixes", result)
        exchange = system_one.last_exchange_snapshot()
        self.assertEqual(exchange["query"]["model"], system_one.MODEL)
        self.assertEqual(exchange["response"], envelope)
        self.assertEqual(exchange["error"], "")

    def test_system_one_endpoint_is_registered(self):
        self.assertIn("/v1/systemone", {route.path for route in api.app.routes})

    def test_optimization_settings_are_persisted_and_validated(self):
        with patch("services.llm_manager.optimization._system_entries", return_value=0):
            result = optimization.update_settings(
                {"enabled": True, "high_threshold": 20, "low_threshold": 7}
            )
        self.assertTrue(result["enabled"])
        self.assertEqual(optimization.settings()["high_threshold"], 20)
        self.assertEqual(optimization.settings()["low_threshold"], 7)
        with self.assertRaises(ValueError):
            optimization.update_settings(
                {"enabled": True, "high_threshold": 5, "low_threshold": 5}
            )

    def test_optimization_unloads_system_one_and_resumes_at_low_limit(self):
        with (
            patch("services.llm_manager.optimization._system_entries", return_value=2),
            patch("services.llm_manager.optimization._decision_backlog", return_value=11),
            patch("services.llm_manager.optimization.unload_system_one_model") as unload,
        ):
            status = optimization.update_settings(
                {"enabled": True, "high_threshold": 10, "low_threshold": 5}
            )
        self.assertTrue(status["active"])
        unload.assert_called_once_with()

        with (
            patch("services.llm_manager.optimization._system_entries", return_value=30),
            patch("services.llm_manager.optimization._decision_backlog", return_value=5),
        ):
            status = optimization.evaluate()
        self.assertFalse(status["active"])

    def test_optimization_unloads_idle_system_one_for_reasoning_backlog(self):
        with (
            patch("services.llm_manager.optimization._system_entries", return_value=0),
            patch("services.llm_manager.optimization._decision_backlog", return_value=33),
            patch("services.llm_manager.optimization.unload_system_one_model") as unload,
        ):
            status = optimization.update_settings(
                {"enabled": True, "high_threshold": 10, "low_threshold": 5}
            )
        self.assertTrue(status["active"])
        unload.assert_called_once_with()

    def test_system_one_returns_retryable_conflict_while_paused(self):
        with optimization.STATE_LOCK:
            optimization.RUNTIME_STATE["active"] = True
        response = api.system_one_score(api.SystemOneRequest(**payload()))
        self.assertEqual(response.status_code, 409)
        self.assertIn(b"system_one_paused", response.body)

    def test_status_exposes_prompt_profile_options(self):
        status = server.snapshot()
        self.assertEqual(status["prompt_profile"]["id"], "redfish")
        self.assertEqual(
            {profile["id"] for profile in status["available_prompt_profiles"]},
            {"application", "general", "redfish", "security_event"},
        )

    def test_application_event_selects_application_prompts(self):
        event = {
            "source_type": "application", "source": "api-log",
            "severity": "Critical", "message": "Request failures increased",
        }
        analysis = payload()["analysis"]
        state = json.loads(system_one._state(event, analysis))
        self.assertEqual(state["profile"]["id"], "application")
        self.assertEqual(
            system_one._questions(event)["is_anomaly"]["instructions"],
            "Does this application event represent a meaningful operational anomaly that deserves investigation? Judge only from the event, detector signals, and nearby application context.",
        )

    def test_system_one_context_is_recent_and_compact(self):
        analysis = payload()["analysis"]
        analysis["context"] = [
            {
                "severity": "Normal", "sensor_type": "Fan",
                "message_id": f"Fan.{index}", "message": f"event {index}",
                "created": f"2026-11-20T10:00:{index:02d}Z",
                "raw_json": "x" * 10000, "device_address": "192.0.2.1",
            }
            for index in range(8)
        ]
        state = json.loads(system_one._state(payload()["event"], analysis))
        self.assertEqual(len(state["context"]), system_one.CONTEXT_SIZE)
        self.assertEqual(state["context"][0]["message"], "event 3")
        self.assertEqual(state["context"][-1]["message"], "event 7")
        self.assertEqual(set(state["context"][0]), set(system_one.CONTEXT_FIELDS))
        self.assertNotIn("raw_json", json.dumps(state))

    def test_system_one_state_has_absolute_prompt_limit(self):
        event = {
            "source_type": "application",
            "created": "2026-11-23T12:00:00Z",
            "source": "huge.log",
            "category": "worker",
            "severity": "Error",
            "message": "m" * 100_000,
            "details": "d" * 1_800_000,
        }
        analysis = payload()["analysis"]
        analysis["context"] = [
            {**event, "message": str(index) + "c" * 100_000}
            for index in range(10)
        ]

        encoded = system_one._state(event, analysis)
        state = json.loads(encoded)

        self.assertLessEqual(len(encoded), system_one.MAX_STATE_CHARS)
        self.assertIn("truncated", state["event"]["message"])
        self.assertIn("truncated", state["event"]["details"])
        self.assertLessEqual(len(state["context"]), system_one.CONTEXT_SIZE)

    def test_reset_testing_state_clears_jobs_and_activity(self):
        server.queue_job(payload())
        system_one.begin_exchange("job-1", {"model": system_one.MODEL})
        server.begin_reasoning_exchange("job-1", {"model": server.REASONING_MODEL})
        with server.SYSTEM_ONE_STATE_LOCK:
            server.SYSTEM_ONE_STATE["failed"] = 3
        result = server.reset_testing_state()
        self.assertEqual(result, {"reset": True, "jobs_removed": 1})
        self.assertIsNone(server.get_job("job-1"))
        self.assertEqual(server.system_one_snapshot()["counts"]["failed"], 0)
        self.assertIsNone(system_one.last_exchange_snapshot())
        self.assertEqual(
            server.reasoning_exchange_snapshot(), {"current": None, "last": None}
        )

    def test_remove_completed_jobs_keeps_queued_jobs(self):
        server.queue_job(payload("completed"))
        server.queue_job(payload("queued"))
        with state.connect() as database:
            database.execute("UPDATE jobs SET status = 'complete' WHERE job_id = 'completed'")
            database.commit()

        removed = state.remove_completed_jobs(["completed", "queued"])

        self.assertEqual(removed, 1)
        self.assertIsNone(server.get_job("completed"))
        self.assertEqual(server.get_job("queued")["status"], "queued")

    def test_system_one_activity_is_exposed_in_status(self):
        score = {
            "anomaly_score": 0.8, "is_anomaly": True,
            "confidence": 0.9, "reasons": ["hardware_fault"],
        }
        with patch(
            "services.llm_manager.api.system_one.score_candidate",
            return_value=score,
        ):
            api.system_one_score(api.SystemOneRequest(**payload()))

        activity = server.snapshot()["system_one"]
        self.assertEqual(activity["worker"], "idle")
        self.assertEqual(activity["counts"]["completed"], 1)
        self.assertEqual(activity["recent"][0]["event_id"], "job-1")
        self.assertEqual(activity["recent"][0]["score"], 0.8)

    def test_system_one_status_tracks_multiple_active_requests(self):
        first = server.begin_system_one(
            {"device_id": "one", "message": "first"},
            {"source_event_id": "event-one"},
        )
        second = server.begin_system_one(
            {"device_id": "two", "message": "second"},
            {"source_event_id": "event-two"},
        )

        snapshot = server.system_one_snapshot()
        self.assertEqual(len(snapshot["active"]), 2)
        self.assertEqual(snapshot["worker"], "busy")

        server.finish_system_one(first, "completed", {"anomaly_score": 0.1})
        self.assertEqual(len(server.system_one_snapshot()["active"]), 1)
        server.finish_system_one(second, "completed", {"anomaly_score": 0.2})

    def test_worker_adds_reasoning_metadata(self):
        server.queue_job(payload())
        with patch("services.llm_manager.server.reasoning.explain", return_value=explanation()):
            self.assertTrue(server.worker_step())
        result = server.get_job("job-1")["result"]
        self.assertEqual(result["tier"], "reasoning")
        self.assertTrue(result["reasoning_used"])
        self.assertEqual(result["model"], server.REASONING_MODEL)


if __name__ == "__main__":
    unittest.main()
