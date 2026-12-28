import json
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import Mock, patch

from authorize_toon import callback_code, pasted_callback_code
from gateway import (
    GatewayError, authorize_url, poll, save_store, thermostat_readings, token_request,
)


class GatewayTests(unittest.TestCase):
    callback = "http://127.0.0.1:18081/oauth/callback"

    def test_oauth_profiles_on_authorize_exchange_and_refresh(self):
        for environment, host, tenant, extra_query, extra_form, extra_header in (
            ("production", "api.toon.eu", "eneco", {"issuer": "identity.toon.eu"},
             {"issuer": "identity.toon.eu"}, {"issuer": "identity.toon.eu"}),
            ("acceptance", "api-acc.toon.eu", "eneco-acc", {"x_token_provider": "iWelcome"},
             {}, {"X-Token-Provider": "iWelcome"}),
        ):
            with self.subTest(environment=environment):
                url = urlsplit(authorize_url(environment, "dummy+key", self.callback, "state"))
                self.assertEqual((url.scheme, url.netloc, url.path), ("https", host, "/authorize"))
                self.assertEqual(parse_qs(url.query), {
                    key: [value] for key, value in {
                        "response_type": "code", "client_id": "dummy+key",
                        "redirect_uri": self.callback, "state": "state", "tenant_id": tenant,
                        **extra_query,
                    }.items()
                })
                credentials = {"environment": environment, "client_id": "dummy+key", "client_secret": "dummy&secret"}
                for grant, fields in (
                    ("authorization_code", {"code": "dummy-code", "redirect_uri": self.callback}),
                    ("refresh_token", {"refresh_token": "dummy-refresh"}),
                ):
                    with patch("gateway.request_json", return_value={
                        "access_token": "new", "refresh_token": "rotated", "expires_in": "3600",
                    }) as request, patch("gateway.time.time", return_value=100):
                        result = token_request(credentials, grant, **fields)
                    request.assert_called_once_with(
                        grant, f"https://{host}/token",
                        {"Content-Type": "application/x-www-form-urlencoded", **extra_header},
                        fields={
                            "grant_type": grant, "client_id": "dummy+key", "client_secret": "dummy&secret",
                            "tenant_id": tenant, **extra_form, **fields,
                        },
                    )
                    self.assertEqual(result, {"access_token": "new", "refresh_token": "rotated", "expires_at": 3700})

    def test_expired_acceptance_token_is_persisted_before_status(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "toon.json"
            save_store(path, {
                "environment": "acceptance", "client_id": "key", "client_secret": "secret",
                "access_token": "old", "refresh_token": "keep", "expires_at": 1,
                "agreement": {"id": "test/id", "name": "test Toon"},
            })

            def response(stage, url, headers, **options):
                if stage == "refresh_token":
                    self.assertEqual(options["fields"]["refresh_token"], "keep")
                    return {"access_token": "new", "expires_in": "600"}
                self.assertEqual(url, "https://api-acc.toon.eu/toon/v3/test%2Fid/status")
                self.assertEqual(headers, {
                    "Authorization": "Bearer new", "Accept": "application/json",
                    "X-Agreement-ID": "test/id", "X-Common-Name": "test Toon",
                })
                self.assertEqual(json.loads(path.read_text())["access_token"], "new")
                return {"thermostatInfo": {"currentDisplayTemp": "1914", "currentSetpoint": 1800}}

            with patch("gateway.request_json", side_effect=response) as request:
                with self.assertRaisesRegex(GatewayError, "different environment"):
                    poll(path, "production")
                request.assert_not_called()
                self.assertEqual(thermostat_readings(poll(path, "acceptance")), (19.14, 18.0))
                self.assertEqual(thermostat_readings(poll(path, "acceptance")), (19.14, 18.0))
                self.assertEqual(request.call_count, 3)
            self.assertEqual(json.loads(path.read_text())["refresh_token"], "keep")

    def test_callback_requires_exact_state_and_one_code(self):
        path = "/oauth/callback"
        self.assertIsNone(callback_code(path + "?state=other&code=example", path, "expected"))
        self.assertIsNone(callback_code(path + "?state=expected&state=other&code=example", path, "expected"))
        with self.assertRaises(GatewayError):
            callback_code(path + "?state=expected&code=one&code=two", path, "expected")
        self.assertEqual(callback_code(path + "?state=expected&code=a%2Bb", path, "expected"), "a+b")

    def test_malformed_readings_do_not_publish_zero(self):
        with self.assertRaises(GatewayError):
            thermostat_readings({"thermostatInfo": {"currentSetpoint": 1800}})

    def test_gateway_module_can_load_without_posix_file_locking(self):
        import gateway

        with patch.dict(sys.modules, {"fcntl": None}):
            isolated = runpy.run_path(gateway.__file__)
            with self.assertRaisesRegex(isolated["GatewayError"], "requires POSIX file locking"):
                with isolated["locked_store"](Path("unused")):
                    self.fail("Token store should not open")

    def test_pasted_callback_requires_registered_origin_and_current_state(self):
        query = "?state=expected&code=a%2Bb"
        self.assertEqual(pasted_callback_code(self.callback + query, self.callback, "expected"), "a+b")
        with self.assertRaisesRegex(GatewayError, "registered redirect"):
            pasted_callback_code(self.callback.replace("18081", "18082") + query, self.callback, "expected")
        with self.assertRaisesRegex(GatewayError, "does not match this authorization"):
            pasted_callback_code(self.callback + query, self.callback, "new-state")

    def test_plugin_publishes_poll_but_never_dispatches_gateway_commands(self):
        domoticz = Mock()
        devices = {}

        def create_device(**options):
            device = Mock()
            device.Create.side_effect = lambda: devices.update({options["Unit"]: device})
            return device

        domoticz.Device.side_effect = create_device
        with patch.dict(sys.modules, {"Domoticz": domoticz}):
            import plugin
        parameters = {
            "Mode2": "acceptance", "Mode3": "2", "Mode4": "/run/toon/acceptance.json", "Mode6": "Normal",
        }
        status = {
            "thermostatInfo": {"currentDisplayTemp": 1914, "currentSetpoint": 1800, "activeState": 2},
            "powerUsage": {
                "meterReadingLow": "1234567", "meterReading": 2345678,
                "meterReadingLowProdu": 345678, "meterReadingProdu": 456789,
                "value": 0, "valueProduced": 1234, "valueSolar": 5678,
            },
            "gasUsage": {"meterReading": 123456, "dayUsage": 234},
        }
        hardware = plugin.ToonApiLibPlugin()
        config = plugin.config
        with patch.multiple(plugin, create=True, Devices=devices, Parameters=parameters), \
                patch.object(plugin, "poll", return_value=status) as fetch:
            hardware.on_start()
            devices[config.STD_UNIT_TEMPERATURE].Update.assert_called_once_with(0, "19.14")
            devices[config.STD_UNIT_SET_POINT].Update.assert_called_once_with(0, "18.0")
            devices[config.STD_UNIT_SCENE].Update.assert_called_once_with(2, "20")
            power = devices[config.STD_UNIT_POWER].Update
            gas = devices[config.STD_UNIT_GAS].Update
            power.assert_called_once_with(0, "1234567;2345678;345678;456789;0;1234")
            gas.assert_called_once_with(0, "123456")
            hardware.on_command(config.STD_UNIT_SET_POINT, "Set Level", 22, "")
            self.assertEqual(fetch.call_count, 1)
            domoticz.Error.assert_called_once_with("Toon gateway is read-only; command was not sent")

            status["powerUsage"]["meterReadingLow"] = None
            status["gasUsage"]["meterReading"] = 123500
            for _ in range(12):
                hardware.on_heartbeat()
            self.assertEqual(power.call_count, 1)
            gas.assert_called_with(0, "123500")
            domoticz.Error.assert_called_with("Toon status did not include valid powerUsage meter readings")
