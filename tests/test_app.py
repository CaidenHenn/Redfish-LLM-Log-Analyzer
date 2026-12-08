import json
import random
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from services.redfish import app


class RedfishHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.RedfishHandler)
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def setUp(self):
        app.reset_entries()

    def request(self, path, method="GET", body=None):
        data = None if body is None else json.dumps(body).encode()
        request = Request(
            f"{self.base_url}{path}",
            data=data,
            method=method,
            headers={"Content-Type": "application/json"} if data else {},
        )
        with urlopen(request, timeout=2) as response:
            payload = response.read()
            return response.status, dict(response.headers), json.loads(payload) if payload else None

    def test_service_discovery_and_paginated_entries(self):
        _, _, root = self.request("/redfish/v1")
        self.assertEqual(root["Systems"]["@odata.id"], "/redfish/v1/Systems")

        _, _, page = self.request(f"{app.SYSTEM_ENTRIES_PATH}?$top=2")
        self.assertEqual(len(page["Members"]), 2)
        self.assertEqual(page["Members@odata.count"], 6)
        self.assertEqual(
            page["Members@odata.nextLink"],
            f"{app.SYSTEM_ENTRIES_PATH}?$skip=2&$top=2",
        )

    def test_manager_view_uses_manager_entry_uris(self):
        _, _, item = self.request(f"{app.MANAGER_ENTRIES_PATH}/2")
        self.assertEqual(item["Id"], "2")
        self.assertEqual(item["@odata.id"], f"{app.MANAGER_ENTRIES_PATH}/2")

    def test_profile_identity_and_live_telemetry_resources(self):
        _, _, system = self.request(app.SYSTEM_PATH)
        self.assertEqual(system["Manufacturer"], app.PROFILE["manufacturer"])
        self.assertEqual(system["Model"], app.PROFILE["model"])

        _, _, thermal = self.request(app.THERMAL_PATH)
        self.assertTrue(thermal["Temperatures"])
        self.assertIn("ReadingCelsius", thermal["Temperatures"][0])

        _, _, power = self.request(app.POWER_PATH)
        self.assertTrue(power["PowerControl"])
        self.assertIn("PowerConsumedWatts", power["PowerControl"][0])

    def test_generator_appends_fresh_profile_event(self):
        before = len(app.entry_snapshot(app.SYSTEM_ENTRIES_PATH))
        entry = app.generate_event(random.Random(7))
        after = len(app.entry_snapshot(app.SYSTEM_ENTRIES_PATH))

        self.assertEqual(after, before + 1)
        self.assertEqual(entry["Id"], "7")
        self.assertIn(entry["Severity"], {"OK", "Warning", "Critical"})
        self.assertEqual(entry["Oem"]["Simulator"]["Profile"], app.PROFILE_NAME)
        self.assertTrue(entry["Created"].endswith("Z"))

    def test_inject_clear_and_reset(self):
        status, headers, item = self.request(
            "/test/inject",
            "POST",
            {"Severity": "Critical", "Message": "Fan stopped"},
        )
        self.assertEqual(status, 201)
        self.assertEqual(item["Id"], "7")
        self.assertEqual(headers["Location"], f"{app.SYSTEM_ENTRIES_PATH}/7")

        status, _, body = self.request(
            f"{app.SYSTEM_LOG_PATH}/Actions/LogService.ClearLog", "POST", {}
        )
        self.assertEqual((status, body), (204, None))
        _, _, health = self.request("/health")
        self.assertEqual(health["entries"], 0)

        _, _, result = self.request("/test/reset", "POST", {})
        self.assertEqual(result, {"reset": True, "count": 6})

    def test_unknown_resource_returns_redfish_error(self):
        with self.assertRaises(HTTPError) as raised:
            self.request("/redfish/v1/DoesNotExist")
        self.assertEqual(raised.exception.code, 404)


if __name__ == "__main__":
    unittest.main()
