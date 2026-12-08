"""Contract tests for the UniFi OS speed-test API client."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock


COMPONENT_DIR = (
    Path(__file__).parents[1] / "custom_components" / "ha_unifi_speedtest"
)
PACKAGE_NAME = "ha_unifi_speedtest_under_test"


def _load_module(module_name: str):
    """Load API modules without importing the Home Assistant integration setup."""
    full_name = f"{PACKAGE_NAME}.{module_name}"
    spec = importlib.util.spec_from_file_location(
        full_name,
        COMPONENT_DIR / f"{module_name}.py",
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {module_name}")

    module = importlib.util.module_from_spec(spec)
    sys.modules[full_name] = module
    spec.loader.exec_module(module)
    return module


package = types.ModuleType(PACKAGE_NAME)
package.__path__ = [str(COMPONENT_DIR)]
sys.modules.setdefault(PACKAGE_NAME, package)
api = _load_module("api")


class FakeResponse:
    """Minimal response object used by the API client."""

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class UniFiOSSpeedTestTests(unittest.TestCase):
    """Verify that HTTP success is not mistaken for command success."""

    def setUp(self):
        self.api = api.UniFiOSAPI(
            "https://unifi.example",
            api_key="test-key",
        )
        self.api._site_id = "site-uuid"

    def test_requires_api_key(self):
        with self.assertRaisesRegex(ValueError, "API key is required"):
            api.UniFiOSAPI("https://unifi.example", api_key="")

    def test_sets_api_key_header(self):
        self.assertEqual("test-key", self.api.session.headers["X-API-KEY"])

    def test_connection_uses_site_discovery(self):
        self.api._site_id = None
        self.api._request = Mock(
            return_value=FakeResponse(
                {
                    "data": [
                        {"internalReference": "default", "id": "site-uuid"}
                    ]
                }
            )
        )

        self.assertTrue(self.api.test_connection())
        self.assertEqual(
            "/proxy/network/integration/v1/sites",
            self.api._request.call_args.args[1],
        )

    def test_returns_only_after_unifi_acknowledges_command(self):
        self.api._request = Mock(
            side_effect=[
                FakeResponse({"meta": {"rc": "error"}, "data": []}),
                FakeResponse({"meta": {"rc": "ok"}, "data": []}),
            ]
        )

        result = self.api.start_speed_test("eth4")

        self.assertEqual("ok", result["meta"]["rc"])
        self.assertEqual(2, self.api._request.call_count)
        first_call, second_call = self.api._request.call_args_list
        self.assertEqual(
            {"cmd": "speedtest", "interface_name": "eth4"},
            first_call.kwargs["json"],
        )
        self.assertEqual(
            "/proxy/network/api/s/default/cmd/devmgr",
            second_call.args[1],
        )
        self.assertEqual(
            {"cmd": "speedtest", "interface_name": "eth4"},
            second_call.kwargs["json"],
        )

    def test_start_reports_redirect_without_following_it(self):
        self.api.url = "http://unifi.example"
        redirect = api.Response()
        redirect.status_code = 301
        redirect.headers["Location"] = "https://unifi.example/"
        self.api.session.post = Mock(return_value=redirect)

        with self.assertRaisesRegex(api.SpeedTestStartUnavailable, "HTTP 301.*HTTPS"):
            self.api.start_speed_test("eth4")

        self.api.session.post.assert_called_once()
        self.assertFalse(self.api.session.post.call_args.kwargs["allow_redirects"])

    def test_latest_valid_result_survives_a_wan_interface_change(self):
        self.api._request = Mock(return_value=FakeResponse({"data": [
            {"interface_name": "eth4", "wan_networkgroup": "WAN", "time": 3000,
             "download_mbps": 900, "upload_mbps": 100, "latency_ms": 5},
            {"interface_name": "ppp0", "wan_networkgroup": "WAN", "time": 1000,
             "download_mbps": 500, "upload_mbps": 50, "latency_ms": 12},
            {"interface_name": "eth4", "wan_networkgroup": "WAN", "time": 4000,
             "download_mbps": "0", "upload_mbps": 0, "latency_ms": 0},
            {"interface_name": "eth5", "wan_networkgroup": "WAN2", "time": 2000,
             "xput_down": 950, "xput_up": 100, "speedtest_ping": 5},
        ]}))

        status = self.api.get_speed_test_status()

        self.assertEqual("eth4_WAN", status["primary_wan"])
        self.assertEqual(2, status["total_interfaces"])
        self.assertEqual(
            {"eth4": 900, "eth5": 950},
            {wan["interface_name"]: wan["download"] for wan in status["wan_interfaces"]},
        )

    def test_raises_when_no_endpoint_acknowledges_command(self):
        self.api._request = Mock(
            side_effect=[
                FakeResponse({"meta": {"rc": "error"}, "data": []}),
                FakeResponse({"result": "ignored"}),
                FakeResponse({"data": []}),
                FakeResponse(None),
            ]
        )

        with self.assertRaisesRegex(RuntimeError, "did not acknowledge"):
            self.api.start_speed_test()

        attempted_paths = [
            call.args[1] for call in self.api._request.call_args_list
        ]
        self.assertEqual(
            [
                "/proxy/network/api/s/default/cmd/devmgr/speedtest",
                "/proxy/network/api/s/default/cmd/devmgr",
                "/proxy/network/s/default/cmd/devmgr",
            ],
            attempted_paths,
        )
        self.assertNotIn(
            "/proxy/network/v2/api/site/default/speedtest",
            attempted_paths,
        )

    def test_network_command_not_found_preserves_future_starts_and_polling(self):
        response = api.Response()
        response.status_code = 404
        response._content = b'{"meta":{"rc":"error","msg":"api.err.NotFound"}}'
        fallback = api.Response()
        fallback.status_code = 404

        self.api._request = Mock(side_effect=[
            api.HTTPError(response=response),
            api.HTTPError(response=response),
            api.HTTPError(response=fallback),
            FakeResponse({"meta": {"rc": "ok"}}),
            FakeResponse({"data": []}),
        ])

        with self.assertRaises(api.SpeedTestStartUnavailable):
            self.api.start_speed_test()
        self.assertEqual("ok", self.api.start_speed_test("eth4")["meta"]["rc"])
        self.assertEqual([], self.api.get_speed_test_status()["wan_interfaces"])
        self.assertEqual(5, self.api._request.call_count)

    def test_generic_not_found_does_not_disable_future_starts(self):
        response = api.Response()
        response.status_code = 404
        error = api.HTTPError(response=response)
        self.api._request = Mock(side_effect=[
            error, error, error, FakeResponse({"meta": {"rc": "ok"}}),
        ])

        with self.assertRaises(api.HTTPError):
            self.api.start_speed_test()
        self.assertEqual("ok", self.api.start_speed_test()["meta"]["rc"])

    def test_wan_status_distinguishes_link_down_from_unknown(self):
        self.api._request = Mock(return_value=FakeResponse({"data": [{
            "type": "udm",
            "if_table": [
                {"name": "eth4", "link_state": "down"},
                {"name": "eth1", "up": True},
                {"name": "ppp0"},
            ],
        }]}))

        status = self.api.get_wan_status_map()

        self.assertTrue(status["eth4"]["link_down"])
        self.assertFalse(status["eth1"]["link_down"])
        self.assertFalse(status["ppp0"]["link_down"])

    def test_empty_device_list_returns_empty_wan_status(self):
        self.api._request = Mock(side_effect=[FakeResponse({"data": []})])

        self.assertEqual({}, self.api.get_wan_status_map())

    def test_result_marker_changes_when_stable_id_gets_new_result(self):
        previous = {
            "id": "wan-result",
            "timestamp": "2026-08-25T10:00:00",
            "download": 900.0,
            "upload": 100.0,
            "ping": 8.0,
        }
        current = {
            "id": "wan-result",
            "timestamp": "2026-08-25T11:00:00",
            "download": 925.0,
            "upload": 105.0,
            "ping": 7.0,
        }

        self.assertNotEqual(
            api.speed_test_result_marker(previous),
            api.speed_test_result_marker(current),
        )

    def test_result_marker_uses_measurements_without_timestamp(self):
        previous = {"id": "wan-result", "download": 900.0}
        current = {"id": "wan-result", "download": 925.0}

        self.assertNotEqual(
            api.speed_test_result_marker(previous),
            api.speed_test_result_marker(current),
        )

    def test_result_marker_matches_legacy_stored_id(self):
        current = {
            "id": "wan-result",
            "timestamp": "2026-08-25T11:00:00",
            "download": 925.0,
        }

        self.assertTrue(
            api.speed_test_result_marker_matches("wan-result", current)
        )


if __name__ == "__main__":
    unittest.main()